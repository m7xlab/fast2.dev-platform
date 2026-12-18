import re
import json
import datetime

QUALITY_PACKAGE = "f2dq"


def days_ago(n, hour=0, minute=0, second=0, microsecond=0):
    """Timezone-aware stand-in for Airflow 2's removed ``airflow.utils.dates.days_ago``.

    Returns UTC midnight (or the given clock) ``n`` days before now. Never imports
    ``airflow.utils.dates`` — that module still exists in Airflow 3.2 but no longer
    exports ``days_ago``, which raises ``ImportError: cannot import name 'days_ago'``.
    """
    now = datetime.datetime.now(datetime.timezone.utc).replace(
        hour=hour, minute=minute, second=second, microsecond=microsecond
    )
    return now - datetime.timedelta(days=int(n))


def get_valid_start_date(start_date_raw):
    """
        Tries to parse the START_DATE from Airflow Variables.
        Supports:
        - days_ago() function
        - ISO format (YYYY-MM-DDTHH:MM:SS)
    """
    # Check if start_date_raw follows days_ago(N) pattern
    if re.fullmatch(r"days_ago\(\d+\)", start_date_raw):
        days_value = int(start_date_raw[9:-1])  # Extract the number from days_ago(N)
        return days_ago(days_value)

    # Check if start_date_raw follows the correct ISO format
    try:
        parsed = datetime.datetime.fromisoformat(start_date_raw)
    except ValueError:
        raise ValueError(
            f"Invalid start_date format: {start_date_raw}. Must be ISO format (YYYY-MM-DDTHH:MM:SS) or 'days_ago(N)'.")
    # date-only ISO ("2026-10-04") can yield datetime.date on some Python builds.
    # DAG.start_date accepts datetime; DAG.params must never receive a date object.
    if isinstance(parsed, datetime.date) and not isinstance(parsed, datetime.datetime):
        parsed = datetime.datetime(parsed.year, parsed.month, parsed.day, tzinfo=datetime.timezone.utc)
    elif parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def json_safe_param(value):
    """Coerce date/datetime values to ISO strings for Airflow 3 DAG.params.

    Airflow 3 Param defaults must be JSON-serializable. ``datetime.date``
    (including ``date.today()``) fails with ParamValidationError even though
    its ``str()`` looks like ``'2026-10-04'``. Use this (or ``.isoformat()``)
    for params; ``dag.start_date`` may stay a datetime.
    """
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    return value


# CHANGE INPUT PARAM EVERYWHERE
def is_resource_type_in_manifest(manifest_data, resource_type):
    if any(resource_type in sub_dict.values() for sub_dict in manifest_data.values()):
        return 1


def check_dbt_tag(dbt_tag):
    """
    Cover next cases: ->>>> ADD TO DOC AND TO TEMPLATES
    None->[]
    ""->[]
    "tag"->["tag"]
    ["tag1", ""]->["tag1"]
    ["", " "]->[]
    """
    if isinstance(dbt_tag, str):
        dbt_tag = [dbt_tag.strip()] if dbt_tag.strip() else []
    elif isinstance(dbt_tag, list):
        dbt_tag = [tag.strip() for tag in dbt_tag if tag.strip()]
    else:
        dbt_tag = []
    return dbt_tag

def to_bool(value):
    """Convert string value to boolean."""
    if isinstance(value, bool):
        return value 
    if not isinstance(value, str):
        raise ValueError(f"Expected string or bool, got {type(value)}")

    true_vals = {"true", "1", "yes", "y", "on"}
    false_vals = {"false", "0", "no", "n", "off"}

    val = value.strip().lower()
    if val in true_vals:
        return True
    elif val in false_vals:
        return False
    else:
        raise ValueError(f"Cannot convert string to bool: {value}")


E2E_TARGETS = ("test", "e2e", "e2e_test")


def empty_run(airflow_vars):
    """dbt runs with --empty only in an E2E DAG (test target) that asks for it; production never does."""
    target = str(airflow_vars.get("TARGET") or "").strip().lower()
    return target in E2E_TARGETS and flag_enabled(airflow_vars, "E2E_MODE_EMPTY")


def flag_enabled(airflow_vars, name):
    """A True/False Airflow variable; unset or unreadable values count as off."""
    value = airflow_vars.get(name)
    if value is None or value == "":
        return False
    try:
        return to_bool(value)
    except ValueError:
        return False

# CHANGE INPUT PARAM EVERYWHERE
def filter_models(manifest_data, models_list):
    filtered_dict = {}
    for i in manifest_data.keys():
        if manifest_data[i]['name'] in models_list:
            filtered_dict[i] = manifest_data[i]
        if manifest_data[i]['depends_on'] and manifest_data[i]['resource_type'] == 'test':
            for depends_on_model in manifest_data[i]['depends_on']:
                if depends_on_model.split(".")[-1] in models_list:
                    filtered_dict[i] = manifest_data[i]
    return filtered_dict


def change_to_test_in_models_depends_on(nodes_list):
    models_tests_dict = {}
    for k, v in nodes_list.items():
        if v["resource_type"] == 'test':
            for depends_on_model in v['depends_on']:
                models_tests_dict.setdefault(depends_on_model, []).append(k)

    for k, v in nodes_list.items():
        temp_models_list = []
        if v["resource_type"] != 'test':
            for i in v['depends_on']:
                if i.split(".")[1] != "f2dq":
                    if i not in temp_models_list:
                        if i in models_tests_dict:
                            temp_models_list.extend(models_tests_dict[i])
                        else:
                            temp_models_list.append(i)
                if temp_models_list:
                    v['depends_on'] = list(set(temp_models_list))
    return nodes_list


def weave_snapshots_into_model_group(nodes_list):
    """
    Re-group snapshots (and their tests) that a selected model depends on so they
    run interleaved inside the 'model' task group instead of the separate snapshot
    phase.

    This mirrors how tests are already interleaved: grouping is driven by
    ``group_type`` rather than ``resource_type``. A snapshot is considered
    "model-blocking" when some selected model has the snapshot's node id in its
    raw ``depends_on``. For each such snapshot we add ``"model"`` to its
    ``group_type`` (and drop ``"snapshot"`` so it is not also built in the
    snapshot phase). Tests that test those snapshots are moved too, so the
    ``snapshot -> its tests -> downstream model`` ordering is preserved (matching
    ``dbt build`` semantics).

    NOTE: must run on the raw ``depends_on`` (before
    ``change_to_test_in_models_depends_on`` rewrites model deps to point at tests),
    otherwise a snapshot that has tests would no longer be visible as a direct
    model dependency.
    """
    snapshot_ids = {k for k, v in nodes_list.items() if v["resource_type"] == "snapshot"}
    if not snapshot_ids:
        return nodes_list

    blocking = set()
    for v in nodes_list.values():
        if v["resource_type"] == "model":
            blocking.update(dep for dep in v["depends_on"] if dep in snapshot_ids)
    if not blocking:
        return nodes_list

    test_ids = {
        k for k, v in nodes_list.items()
        if v["resource_type"] == "test" and any(dep in blocking for dep in v["depends_on"])
    }

    for nid in blocking | test_ids:
        group_type = nodes_list[nid]["group_type"]
        if "model" not in group_type:
            group_type.append("model")
        if "snapshot" in group_type:
            group_type.remove("snapshot")
        if nid in blocking:
            nodes_list[nid]["woven_into_models"] = True
    return nodes_list


def manifest_has_model_depends_on_snapshot(nodes_list):
    """
    Return True when some selected model directly depends on a snapshot.

    Used to decide whether the batch (non-sharded) path must switch from the
    default ``dbt run`` + ``dbt snapshot`` phases to a single ``dbt build`` so the
    ``model -> snapshot -> model`` ordering is honoured. Detection is on
    ``resource_type`` (unchanged by weaving) so it works whether or not the
    snapshot has been woven into the model group.
    """
    snapshot_ids = {k for k, v in nodes_list.items() if v.get("resource_type") == "snapshot"}
    if not snapshot_ids:
        return False
    for v in nodes_list.values():
        if v.get("resource_type") == "model":
            if any(dep in snapshot_ids for dep in v.get("depends_on", [])):
                return True
    return False


def get_file_tests(nodes_list):
    for k, v in nodes_list.items():
        if v["resource_type"] == 'test':
            for i in v.get('depends_on'):
                if v.get('file_key_name'):
                    if v.get('file_key_name') not in i.split("."):
                        v['depends_on'].remove(i)
                        v['group_type'].remove(i.split(".")[0])
    return nodes_list


def check_node_cycle_for_tests(nodes_list):
    tmp_list = []
    new_depends_on_list = []
    for k, v in nodes_list.items():
        if v["resource_type"] == 'test':

            has_model = any(node.startswith("model") for node in v["depends_on"])
            has_source = any(node.startswith("source") for node in v["depends_on"])
            if has_model and has_source:
                v['depends_on'] = [node for node in v['depends_on'] if not node.startswith("source")]

            for node in v["depends_on"]:
                for parent_node_k, parent_node_v in nodes_list.items():
                    if parent_node_k == node:
                        for item in parent_node_v["depends_on"]:
                            if item not in tmp_list:
                                tmp_list.append(item)

            for node in v["depends_on"]:
                if node not in tmp_list:
                    new_depends_on_list.append(node)
            v["depends_on"] = new_depends_on_list
            new_depends_on_list = []
            tmp_list = []
    return nodes_list


# NEED TO BE BEFORE change_to_test_in_models_depends_on
def remove_ephemeral_dependencies(manifest_data_transformed):
    # Identify ephemeral models
    ephemeral_models = {
        node_id for node_id, node in manifest_data_transformed.items()
        if node.get("resource_type") == "model" and node.get("materialized", {}) == "ephemeral"
    }

    # Build a lookup for ephemeral -> its non-ephemeral ancestors. An ephemeral
    # model can read another ephemeral model (several levels deep), so its
    # parents are resolved recursively: otherwise a node would keep a
    # dependency on an ephemeral node that is deleted below and lose the edge
    # to the real model behind it.
    ephemeral_to_parents = {}

    def resolve_ephemeral(node_id, visiting=frozenset()):
        if node_id in ephemeral_to_parents:
            return ephemeral_to_parents[node_id]
        resolved = []
        for dep in manifest_data_transformed[node_id].get("depends_on") or []:
            if dep in ephemeral_models:
                if dep not in visiting:  # guard against cycles
                    resolved.extend(resolve_ephemeral(dep, visiting | {node_id}))
            elif dep not in resolved:
                resolved.append(dep)
        ephemeral_to_parents[node_id] = list(dict.fromkeys(resolved))
        return ephemeral_to_parents[node_id]

    for ephemeral_id in ephemeral_models:
        resolve_ephemeral(ephemeral_id)

    # Remove ephemeral models tests
    tests_to_remove = {
        node_id for node_id, node in manifest_data_transformed.items()
        if node.get("resource_type") == "test" and any(
            dep in ephemeral_models for dep in manifest_data_transformed[node_id].get("depends_on"))

    }
    # Replace ephemeral dependencies
    for node_id, node in manifest_data_transformed.items():
        new_deps = []
        for dep in node["depends_on"]:
            if dep in ephemeral_models:
                # Replace with ephemeral's parents (if they exist)
                lifted = ephemeral_to_parents.get(dep, [])
                if lifted:
                    new_deps.extend(lifted)
            else:
                new_deps.append(dep)
        # Deduplicate dependencies
        node["depends_on"] = list(set(new_deps))

    # Delete ephemeral models and their tests
    nodes_to_remove = ephemeral_models.union(tests_to_remove)
    cleaned_manifest = {
        node_id: node for node_id, node in manifest_data_transformed.items()
        if node_id not in nodes_to_remove
    }
    return cleaned_manifest


def filter_tasks_by_tag(manifest_data, dbt_tag):
    return {k: v for k, v in manifest_data.items() if any(tag in v["tags"] for tag in dbt_tag)}


def get_tests_for_tagged_models(manifest_data, filtered_manifest):
    dependent_node_list = {}
    for node_id, node in manifest_data.items():
        if node.get('resource_type') == 'test':
            for dependent_node in node.get('depends_on'):
                for filtered_item in filtered_manifest.keys():
                    if filtered_item == dependent_node:
                        if node_id not in dependent_node_list.keys():
                            dependent_node_list[node_id] = node
    result = filtered_manifest | dependent_node_list
    return result


def collect_relatives(manifest_data, model_id, relatives_map, visited):
    # Recursively collect all relatives
    for item in relatives_map.get(model_id, []):
        if item not in visited and item in manifest_data:
            visited.add(item)
            collect_relatives(manifest_data, item, relatives_map, visited)


def get_tagged_models(manifest_data, relatives_map, dbt_tag):
    # Find models with the given tag
    filtered_tasks = filter_tasks_by_tag(manifest_data, dbt_tag)
    tagged_models = list(filtered_tasks.keys())
    result = set(tagged_models)
    for model in tagged_models:
        collect_relatives(manifest_data, model, relatives_map, result) 
    return {node_id: manifest_data[node_id] for node_id in result}


def get_models_with_tag_and_parents(manifest_data, dbt_tag):
    # Take parents
    parent_map = {
        node_id: node.get("depends_on", {})
        for node_id, node in manifest_data.items()
    }
    result = get_tagged_models(manifest_data, parent_map, dbt_tag)
    result_with_test = get_tests_for_tagged_models(manifest_data, result)
    return result_with_test


def get_models_with_tag_and_children(manifest_data, dbt_tag):
    # Build a child map: for each model, who depends on it
    child_map = {}
    for node_id, node in manifest_data.items():
        for dep in node.get("depends_on", {}):
            if dep not in child_map:
                child_map[dep] = []
            child_map[dep].append(node_id)
    result = get_tagged_models(manifest_data, child_map, dbt_tag)
    result_with_test = get_tests_for_tagged_models(manifest_data, result)
    return result_with_test



def schedule_interval_to_seconds(interval):
    """
    Convert an Airflow schedule_interval to seconds between runs.
    Smaller value = runs more frequently (considered to "run first").
    Unknown / None / @once → +inf (lowest ownership priority).
    """
    if interval is None:
        return float("inf")
    if isinstance(interval, (int, float)):
        return float(interval)
    if isinstance(interval, datetime.timedelta):
        return float(interval.total_seconds())

    if not isinstance(interval, str):
        return float("inf")

    s = interval.strip()
    if not s:
        return float("inf")

    presets = {
        "@once": float("inf"),
        "@continuous": 0.0,
        "@hourly": 3600.0,
        "@daily": 86400.0,
        "@weekly": 604800.0,
        "@monthly": 2592000.0,
        "@yearly": 31536000.0,
        "@annually": 31536000.0,
    }
    if s.lower() in presets:
        return presets[s.lower()]

    m = re.fullmatch(
        r"(?i)(\d+(?:\.\d+)?)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d)",
        s,
    )
    if m:
        amount = float(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("s"):
            return amount
        if unit.startswith("m") and not unit.startswith("mo"):
            return amount * 60.0
        if unit.startswith("h"):
            return amount * 3600.0
        if unit.startswith("d"):
            return amount * 86400.0

    parts = s.split()
    if len(parts) in (5, 6):
        minute, hour = parts[0], parts[1]
        if re.fullmatch(r"\*/(\d+)", minute):
            return float(int(re.fullmatch(r"\*/(\d+)", minute).group(1)) * 60)
        if minute.isdigit() and re.fullmatch(r"\*/(\d+)", hour):
            return float(int(re.fullmatch(r"\*/(\d+)", hour).group(1)) * 3600)
        if minute.isdigit() and hour == "*":
            return 3600.0
        if minute.isdigit() and hour.isdigit():
            return 86400.0

    return float("inf")


def get_models_with_tag(manifest_data, dbt_tag):
    filtered_tasks = filter_tasks_by_tag(manifest_data, dbt_tag)
    result_with_test = get_tests_for_tagged_models(manifest_data, filtered_tasks)
    return result_with_test


def change_macros_dependencies_to_source_dependencies(current_node, source_dict):
    depends_list = []
    depends_list_full_path = []
    if current_node['config'].get('depends_on'):
        depends_list = depends_list + current_node['config'].get('depends_on')

    if current_node["depends_on"].get("macros"):
        for i in current_node["depends_on"].get("macros"):
            if i and i.split('.')[-1] == "generate_columns_from_airbyte_yml":
                source_table_name = current_node["name"].replace("stg", "raw")
                depends_list.append(source_table_name)
    depends_list = list(set(depends_list))
    for key in depends_list:
        for k, v in source_dict.items():
            if key in v['name']:
                depends_list_full_path.append(k)
    if current_node["depends_on"].get("nodes"):
        depends_list_full_path = list(set(depends_list_full_path + current_node["depends_on"].get("nodes")))
    return depends_list_full_path


def load_dbt_manifest(manifest_path,
                      dbt_tag=[],
                      dbt_tag_ancestors=False,
                      dbt_tag_descendants=False,
                      dbt_model_depends_on_snapshot=False):
    """
    Helper function to load the dbt manifest file.
    Returns: A JSON object containing the dbt manifest content.
    """
    with open(manifest_path, encoding="utf-8") as file:
        file_content = json.load(file)

        node_dependency = {
            k: v
            for k, v in file_content["nodes"].items()
            if k.split(".")[0] in ["model", "seed", "snapshot", "test", "source"]
            and v.get("package_name") != QUALITY_PACKAGE}
        for v in node_dependency.values():
            deps = v.get("depends_on") or {}
            if deps.get("nodes"):
                deps["nodes"] = [n for n in deps["nodes"] if n.split(".")[1:2] != [QUALITY_PACKAGE]]

        get_sources = {
            k: v
            for k, v in file_content["sources"].items()
            if k.split(".")[0] in ["source"] and (v.get("freshness")
                                                  and ((v.get("freshness").get("warn_after")
                                                        and v.get("freshness").get("warn_after").get("count"))
                                                       or (v.get("freshness").get("error_after")
                                                           and v.get("freshness").get("error_after").get("count"))))
        }

        get_source_new_dict = {
            k: {
                "name": v["name"],
                "alias": v["name"],
                "package_name": v["package_name"],
                "resource_type": v["resource_type"],
                "schema": v["schema"],
                "fqn": v["fqn"],
                "group_type": ["source"],
                "depends_on": [],
                "tags": v["tags"],
                "file_key_name": ""
            }
            for k, v in get_sources.items()}

        node_dependency_unique = {
            k: {
                "name": v["name"],
                "alias": v["alias"],
                "package_name": v["package_name"],
                "resource_type": v["resource_type"],
                "materialized": v.get("config").get("materialized"),
                "schema": v["schema"],
                "fqn": v["fqn"],
                "group_type": [v["resource_type"]] if v["resource_type"] != "test" else list(
                    set([i.split('.')[0] for i in v["depends_on"].get("nodes", [])])),
                "depends_on": change_macros_dependencies_to_source_dependencies(v, get_source_new_dict),
                "tags": v["tags"],
                "file_key_name": v.get("file_key_name", "").split(".")[-1]
            }
            for k, v in node_dependency.items()
            if 'depends_on' in v}

        node_dependency_unique = check_node_cycle_for_tests(node_dependency_unique)
        node_dependency_unique = {**node_dependency_unique, **get_source_new_dict}
        if dbt_tag:
            if to_bool(dbt_tag_ancestors) and not to_bool(dbt_tag_descendants):
                node_dependency_unique_filtered = get_models_with_tag_and_parents(node_dependency_unique, dbt_tag)
            if to_bool(dbt_tag_descendants) and not to_bool(dbt_tag_ancestors):
                node_dependency_unique_filtered = get_models_with_tag_and_children(node_dependency_unique, dbt_tag)
            if to_bool(dbt_tag_ancestors) and to_bool(dbt_tag_descendants):
                node_dependency_unique_filtered = {**get_models_with_tag_and_parents(node_dependency_unique, dbt_tag), **get_models_with_tag_and_children(node_dependency_unique, dbt_tag)} 
            if not to_bool(dbt_tag_ancestors) and not to_bool(dbt_tag_descendants):
                node_dependency_unique_filtered = get_models_with_tag(node_dependency_unique, dbt_tag)
        else:
            node_dependency_unique_filtered = node_dependency_unique

        node_without_ephemeral = remove_ephemeral_dependencies(node_dependency_unique_filtered)
        node_with_get_file = get_file_tests(node_without_ephemeral)
        if to_bool(dbt_model_depends_on_snapshot):
            node_with_get_file = weave_snapshots_into_model_group(node_with_get_file)
        result = change_to_test_in_models_depends_on(node_with_get_file)

    return result


def _strongly_connected(nodes, edges):
    """Tarjan's algorithm; returns the components with more than one member."""
    index, low, on_stack, stack, result = {}, {}, set(), [], []
    counter = [0]
    graph = {n: [] for n in nodes}
    for a, b in edges:
        graph[a].append(b)

    def visit(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in graph[v]:
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            component = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                component.append(w)
                if w == v:
                    break
            if len(component) > 1:
                result.append(component)

    for v in nodes:
        if v not in index:
            visit(v)
    return result


def acyclic_group_paths(node_paths, edges):
    """Folder paths for task groups whose groups never depend on each other in a cycle.

    ``node_paths`` maps a node to its group path (the dbt FQN without project and model
    name, e.g. ``["analytics_team", "intermediate"]``); ``edges`` are ``(upstream, downstream)``
    node pairs. When sibling groups depend on each other in both directions (a model in
    ``intermediate`` reads one in ``marts`` and the other way round), Airflow sees a
    TaskGroup cycle, which it rejects from 3.5 on. Such siblings are merged into one group
    named after its members (``intermediate-marts``); every other path stays as it is.
    """
    paths = {node: list(path) for node, path in node_paths.items()}
    edges = [(a, b) for a, b in edges if a in paths and b in paths and a != b]

    for _ in range(len(paths) + 1):
        sibling_edges = {}
        for a, b in edges:
            pa, pb = paths[a], paths[b]
            depth = 0
            while depth < len(pa) and depth < len(pb) and pa[depth] == pb[depth]:
                depth += 1
            if depth == len(pa) and depth == len(pb):
                continue
            member_a = pa[depth] if depth < len(pa) else ("task", a)
            member_b = pb[depth] if depth < len(pb) else ("task", b)
            sibling_edges.setdefault(tuple(pa[:depth]), set()).add((member_a, member_b))

        merged = False
        for parent, pairs in sibling_edges.items():
            members = sorted({m for pair in pairs for m in pair}, key=str)
            for component in _strongly_connected(members, sorted(pairs, key=str)):
                groups = sorted(m for m in component if isinstance(m, str))
                if not groups:
                    continue
                name = "-".join(groups)
                level = len(parent)
                for node, path in paths.items():
                    if list(path[:level]) != list(parent):
                        continue
                    if len(path) > level and path[level] in groups:
                        path[level] = name
                    elif len(path) == level and ("task", node) in component:
                        path.append(name)
                merged = True
        if not merged:
            return paths
    return paths
