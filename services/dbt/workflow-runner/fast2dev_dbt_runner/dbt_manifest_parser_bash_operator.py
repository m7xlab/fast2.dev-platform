import logging
import fast2dev_dbt_runner.utils as utils
from fast2dev_dbt_runner.cached_manifest_loader import load_dbt_manifest_cached
from fast2dev_dbt_runner.shared_task_guard import build_shared_task_guard, guard_task_kwargs
from fast2dev_dbt_runner._compat import TaskGroup, TriggerRule
from fast2dev_dbt_runner.bash_operator.dbt_operator import (
    DbtSeedOperator,
    DbtSnapshotOperator,
    DbtRunOperator,
    DbtBuildOperator,
    DbtTestOperator,
    DbtDepsOperator,
    DbtSourceFreshnessOperator,
    DbtF2dqOperator,
    DbtDebugOperator
)

class DbtManifestParser:
    """
    A class analyses dbt project and parses manifest.json and creates the respective task groups
    """

    def __init__(
            self,
            dbt_project_dir,
            dbt_tag,
            airflow_vars,
            manifest_path=None,
            debug=False,
            **kwargs
    ) -> None:
        self.dbt_project_dir = dbt_project_dir
        self.dbt_tag = utils.check_dbt_tag(dbt_tag)
        self.airflow_vars = airflow_vars
        self.manifest_path = manifest_path
        self.dbt_tag_ancestors = kwargs.get("dbt_tag_ancestors", False)
        self.dbt_tag_descendants = kwargs.get("dbt_tag_descendants", False)
        self.dbt_model_depends_on_snapshot = airflow_vars.get("DBT_MODEL_DEPENDS_ON_SNAPSHOT", "False")
        self.manifest_data = load_dbt_manifest_cached(self.manifest_path,
                                                                          dbt_tag=self.dbt_tag,
                                                                          dbt_tag_ancestors=self.dbt_tag_ancestors,
                                                                          dbt_tag_descendants=self.dbt_tag_descendants,
                                                                          dbt_model_depends_on_snapshot=self.dbt_model_depends_on_snapshot)
        self.shared_task_guard = build_shared_task_guard(airflow_vars, manifest_path)
        self.dbt_tasks = {}
        self.fqn_unique_list = []
        self.existing_task_groups = {}
        self.log = logging.getLogger(__name__)
        self.debug = debug

    DATAHUB_KEYS = ("DATAHUB_ENABLED", "DATAHUB_GMS_URL", "DATAHUB_GMS_TOKEN", "DATAHUB_ENV",
                    "DBT_PROJECT_NAME", "DATA_WAREHOUSE_PLATFORM")

    def datahub_env(self):
        if self.airflow_vars.get("TARGET") == "test":
            return None
        env = {k: str(self.airflow_vars[k]) for k in self.DATAHUB_KEYS if self.airflow_vars.get(k) is not None}
        return env or None

    def is_resource_type_in_manifest(self, resource_type):
        return utils.is_resource_type_in_manifest(self.manifest_data, resource_type)
    
    def get_valid_start_date(self, start_date_raw):
        return utils.get_valid_start_date(start_date_raw)

    def create_dbt_bash_task(self, dbt_command, running_rule, task_params=None, node_name=None, node_alias=None,
                             parent_group=None, shared_node=False):
        try:
            running_rule, guard_kwargs = guard_task_kwargs(self.shared_task_guard, running_rule, shared_node)

            if self.airflow_vars.get("TARGET"):
                target = self.airflow_vars.get("TARGET")
            else:
                target = None

            if self.airflow_vars.get("GIT_BRANCH"):
                git_branch = self.airflow_vars.get("GIT_BRANCH")
            else:
                git_branch = None

            # Get warehouse type from airflow variables
            warehouse_type = self.airflow_vars.get("DATA_WAREHOUSE_PLATFORM")
            if warehouse_type:
                if self.debug:
                    self.log.info(f"Using DATA_WAREHOUSE_PLATFORM={warehouse_type} for warehouse type")

            if dbt_command == 'run':
                dbt_run = DbtRunOperator(
                    task_id=node_alias,
                    models=node_name,
                    dbt_project_dir=self.dbt_project_dir,
                    target=target,
                    git_branch=git_branch,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    task_group=parent_group,
                    trigger_rule=running_rule,
                    debug=self.debug,
                    empty=utils.empty_run(self.airflow_vars),
                    **guard_kwargs
                )
            elif dbt_command == 'build':
                task_id = node_alias if node_alias else "build_all_models"
                dbt_run = DbtBuildOperator(
                    task_id=task_id,
                    models=node_name,
                    dbt_project_dir=self.dbt_project_dir,
                    target=target,
                    git_branch=git_branch,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    trigger_rule=running_rule,
                    task_group=parent_group,
                    debug=self.debug,
                    empty=utils.empty_run(self.airflow_vars)
                )
            elif dbt_command == 'test':
                dbt_run = DbtTestOperator(
                    task_id=node_alias,
                    models=node_name,
                    dbt_project_dir=self.dbt_project_dir,
                    target=target,
                    git_branch=git_branch,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    trigger_rule=running_rule,
                    task_group=parent_group,
                    debug=self.debug,
                    **guard_kwargs
                )
            elif dbt_command == 'seed':
                task_id = node_alias if node_name and node_alias else "seed_all_models"
                models = node_name if node_name and node_alias else None

                dbt_run = DbtSeedOperator(
                    task_id=task_id,
                    models=models,
                    dbt_project_dir=self.dbt_project_dir,
                    target=target,
                    git_branch=git_branch,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    trigger_rule=running_rule,
                    task_group=parent_group,
                    debug=self.debug,
                    **guard_kwargs
                )
            elif dbt_command == 'snapshot':
                task_id = node_alias if node_name and node_alias else "snapshot_all_models"
                models = node_name if node_name and node_alias else None

                dbt_run = DbtSnapshotOperator(
                    task_id=task_id,
                    models=models,
                    dbt_project_dir=self.dbt_project_dir,
                    target=target,
                    git_branch=git_branch,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    task_group=parent_group,
                    trigger_rule=running_rule,
                    debug=self.debug,
                    **guard_kwargs
                )
            elif dbt_command == 'source freshness':
                task_id = node_alias if node_name and node_alias else "source_all_models"
                models = node_name if node_name and node_alias else None

                dbt_run = DbtSourceFreshnessOperator(
                    task_id=task_id,
                    models=models,
                    dbt_project_dir=self.dbt_project_dir,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    task_group=parent_group,
                    trigger_rule=running_rule,
                    debug=self.debug,
                    **guard_kwargs
                )
            elif dbt_command == 'f2dq':
                dbt_run = DbtF2dqOperator(
                    task_id='f2dq_quality_checks',
                    dbt_project_dir=self.dbt_project_dir,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    task_group=parent_group,
                    trigger_rule=running_rule,
                    debug=self.debug
                )
            elif dbt_command == 'deps':
                dbt_run = DbtDepsOperator(
                    task_id=node_alias,
                    dbt_project_dir=self.dbt_project_dir,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    trigger_rule=running_rule,
                    debug=self.debug
                )
            elif dbt_command == 'debug':
                dbt_run = DbtDebugOperator(
                    task_id=node_alias,
                    dbt_project_dir=self.dbt_project_dir,
                    target=target,
                    git_branch=git_branch,
                    warehouse_type=warehouse_type,
                    env=self.datahub_env(),
                    task_group=parent_group,
                    trigger_rule=running_rule,
                    debug=self.debug
                )
            else:
                self.log.error(f"Invalid dbt command: {dbt_command}")
                raise ValueError(f"Invalid dbt command: {dbt_command}")

            return dbt_run

        except Exception as e:
            self.log.error(f"Failed to create dbt task: {str(e)}")
            raise

    def create_task_groups(self, parent_group, fqn, node, task_name, task_alias, dbt_command, running_rule,
                           task_params):
        """
        Recursively creates task groups from FQN and adds the task to the final group.
        """
        if not fqn:
            # Base case: If FQN is empty, add a task
            if node not in self.dbt_tasks:
                self.dbt_tasks[node] = self.create_dbt_bash_task(dbt_command=dbt_command,
                                                                 running_rule=running_rule,
                                                                 task_params=task_params,
                                                                 node_name=task_name,
                                                                 node_alias=task_alias,
                                                                 parent_group=parent_group,
                                                                 shared_node=True)
            return

        # Get the current level and create a subgroup
        current_level = fqn[0]
        if current_level != "f2dq":
            subgroup = getattr(parent_group, current_level, None)

            # If the subgroup does not exist, create it
            if not subgroup:
                subgroup = TaskGroup(group_id=current_level, parent_group=parent_group)
                setattr(parent_group, current_level, subgroup)

            # Recurse into the next level
            self.create_task_groups(subgroup, fqn[1:], node, task_name, task_alias, dbt_command, running_rule,
                                    task_params)

    def set_dependencies(self, resource_type):
        """
         Sets the dependencies between tasks based on the `depends_on` attribute in the manifest data.
        """
        for node in self.manifest_data.keys():
            if resource_type in self.manifest_data[node]['group_type']:
                # Only set dependencies for nodes that were actually created as tasks
                if node not in self.dbt_tasks:
                    continue
                
                for upstream_node in self.manifest_data[node].get("depends_on", []):
                    if self.dbt_tasks.get(upstream_node, []):
                        self.dbt_tasks[upstream_node] >> self.dbt_tasks[node]

    def manifest_has_model_depends_on_snapshot(self):
        """True when a selected model directly depends on a snapshot (batch build trigger)."""
        return utils.manifest_has_model_depends_on_snapshot(self.manifest_data)

    def get_model_names_for_resource_types(self, resource_types, task_params=None):
        """
        Collects node names from the filtered manifest for the given resource type(s).
        Returns a space-separated string suitable for dbt --select, or None if empty.
        """
        if isinstance(resource_types, str):
            resource_types = [resource_types]
        resource_types = set(resource_types)

        if task_params is None:
            task_params = {}
        task_params = {k: v for k, v in task_params.items() if v}

        manifest = self.manifest_data
        if "full_refresh_model_name" in task_params:
            manifest = utils.filter_models(manifest, task_params["full_refresh_model_name"])

        model_names = []
        for node_id, node_data in manifest.items():
            if node_data.get("resource_type") in resource_types:
                model_names.append(node_data["name"])
        return " ".join(model_names) if model_names else None

    def get_model_names_for_resource_type(self, resource_type, task_params=None):
        """
        Collects all model names from the filtered manifest for a given resource type.
        Returns a space-separated string suitable for dbt --select.
        """
        return self.get_model_names_for_resource_types([resource_type], task_params)

    def create_dbt_batch_task(self, resource_type, dbt_command, running_rule, task_params=None):
        """
        Creates a single Airflow task that runs all models of the given resource_type
        in one batch using dbt --select "model1 model2 model3 ...".
        Bypasses per-model lineage — dbt handles internal dependency ordering.
        """
        select_string = self.get_model_names_for_resource_type(resource_type, task_params)
        if not select_string:
            return None

        task_alias = "freshness_all_sources" if dbt_command == "source freshness" else f"{dbt_command}_all_models"
        return self.create_dbt_bash_task(
            dbt_command=dbt_command,
            running_rule=running_rule,
            task_params=task_params,
            node_name=select_string,
            node_alias=task_alias
        )

    def create_dbt_build_batch_task(self, running_rule, task_params=None,
                                    resource_types=("model", "snapshot")):
        """
        Creates a single ``dbt build --select "<models> <snapshots>"`` batch task.

        Used in non-sharded mode when DBT_MODEL_DEPENDS_ON_SNAPSHOT is enabled and a
        model depends on a snapshot. ``dbt build`` runs the selected models and
        snapshots (and their tests) in lineage order in one process, so a
        ``model -> snapshot -> model`` chain resolves correctly - which a separate
        ``dbt run`` + ``dbt snapshot`` cannot do. Selection is the explicit node
        list already resolved in the manifest (tag + ancestors), so scope is
        identical to the run batch it replaces, just with snapshots interleaved.
        """
        select_string = self.get_model_names_for_resource_types(list(resource_types), task_params)
        if not select_string:
            return None

        return self.create_dbt_bash_task(
            dbt_command="build",
            running_rule=running_rule,
            task_params=task_params,
            node_name=select_string,
            node_alias="build_all_models"
        )

    def create_dbt_task_groups(
            self,
            group_name,
            resource_type,
            dbt_command,
            running_rule,
            task_params={}):
        """
        Parse out a JSON file and populates the task groups with dbt tasks
        Args:
            group_name: name of Task Groups uses for DAGs graph view in the Airflow UI.
            resource_type: type of manifest nodes group: model, seed, snapshot
            package_name: project name, tag that define by which certain records
            from the manifest nodes will be selected
            dbt_command: dbt command run or test
            running_rule: trigger rule
            task_params: parameters that was added in the task
        Returns: task group
        """
        task_params = {k: v for k, v in task_params.items() if v}  # Filter out empty values
        if "full_refresh_model_name" in task_params:
            self.manifest_data = utils.filter_models(self.manifest_data, task_params["full_refresh_model_name"])

        if utils.is_resource_type_in_manifest(self.manifest_data, resource_type):
            # Initialize the root TaskGroup from `group_name` (should be a TaskGroup instance, not a string)
            selected = {
                node_id: node_data["fqn"][:-1]
                for node_id, node_data in self.manifest_data.items()
                if group_name[:-1] in node_data["group_type"]
                and "f2dq" not in node_data["fqn"][:-1]
                and not (resource_type == "source" and node_data.get("resource_type") == "test")
            }
            group_paths = utils.acyclic_group_paths(
                selected,
                [(upstream, node_id) for node_id in selected
                 for upstream in self.manifest_data[node_id].get("depends_on", [])],
            )
            with TaskGroup(group_id=group_name, parent_group=None) as root_group:
                for node_id, node_data in self.manifest_data.items():
                    # Skip tests when creating source task groups - tests should run separately, not as part of source freshness
                    if resource_type == "source" and node_data.get('resource_type') == 'test':
                        continue
                    if group_name[:-1] in node_data["group_type"]:
                        # Extract FQN and task name
                        fqn = group_paths.get(node_id, node_data["fqn"][:-1])
                        task_name = node_data["name"]
                        task_alias = node_data["alias"]
                        # Use a per-node command so it does not leak across loop
                        # iterations (a model iterated after a test must stay 'run').
                        node_command = dbt_command
                        node_running_rule = running_rule
                        if node_data['resource_type'] == "test":
                            node_command = "test"
                        elif node_data['resource_type'] == "snapshot":
                            node_command = "snapshot"
                            # Snapshots woven into the models group (DBT_MODEL_DEPENDS_ON_SNAPSHOT)
                            # should run regardless of upstream success/failure.
                            if node_data.get("woven_into_models") or resource_type == "model":
                                node_running_rule = TriggerRule.ALL_DONE
                        elif node_data['resource_type'] == "source":
                            task_name = f"source:{node_data['schema']}.{task_name}"
                            node_command = "source freshness"
                        # Create the dynamic task groups under root_group
                        self.create_task_groups(root_group, fqn, node_id, task_name, task_alias, node_command,
                                                node_running_rule,
                                                task_params)
            self.set_dependencies(resource_type)
            # Guard against an empty group (e.g. all snapshots were woven into the
            # model group). The DAG drops None via list(filter(None, task_list)).
            if not root_group.children:
                return None
            return root_group
