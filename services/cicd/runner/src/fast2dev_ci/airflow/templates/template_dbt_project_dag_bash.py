import sys
import json
import re
import os
from datetime import timedelta, date, datetime
import pendulum

os.environ.setdefault("PYTHONWARNINGS", "ignore")

try:
    from airflow.sdk import DAG
except ImportError:
    from airflow.models import DAG
from airflow.utils.trigger_rule import TriggerRule
try:
    from airflow.sdk import Variable
except ImportError:
    from airflow.models import Variable


def airflow_variable_get(key, default=None, deserialize_json=False):
    """AF3 SDK uses default=; AF2 ORM uses default_var=."""
    try:
        return Variable.get(key, default=default, deserialize_json=deserialize_json)
    except TypeError:
        return Variable.get(key, default_var=default, deserialize_json=deserialize_json)
    except KeyError:
        return default
try:
    from airflow.sdk.log import mask_secret
except ImportError:
    try:
        from airflow._shared.secrets_masker import mask_secret
    except ImportError:
        try:
            from airflow.utils.log.secrets_masker import mask_secret
        except ImportError:
            def mask_secret(value):  # Airflow 3 has no secrets_masker module
                return value
try:  # Airflow 3
    from airflow.providers.standard.operators.python import PythonOperator
except ImportError:  # Airflow 2
    from airflow.operators.python import PythonOperator
from airflow.logging_config import log
from fast2dev_dbt_runner.airbyte_task_group_builder import TaskBuilder
from fast2dev_dbt_runner.dbt_manifest_parser_bash_operator import DbtManifestParser
from airflow.models.param import Param
from airflow.exceptions import AirflowFailException
from airflow.utils.state import State
from airflow.utils.task_group import TaskGroup

sys.tracebacklimit = 0

app_version = "2.0"

# PROJECT_VARS_LIST - Secrets which are stored in Airflow variables as secret.
PROJECT_VARS_LIST = "AIRFLOW_VARS_SECRETS"


def convert_to_lower(str_obj):
    return str_obj.lower() if str_obj else None


def as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        v = value.strip().lower()
        if v in {"true", "1", "yes", "y", "on"}:
            return True
        if v in {"false", "0", "no", "n", "off", ""}:
            return False
    return default


def define_env_variables():
    all_vars = Variable.get(PROJECT_VARS_LIST, deserialize_json=True)
    for k, v in dict(all_vars).items():
        if re.search(r'\b(SECRET|TOKEN)\b', k, flags=re.I):
            mask_secret(v)
    return all_vars


airflow_vars = define_env_variables()
airflow_vars.setdefault("PYTHONWARNINGS", "ignore")
os.environ["PYTHONWARNINGS"] = "ignore"
DAG_FOLDER_NAME = airflow_vars.get("DBT_PROJECT_NAME")

if airflow_vars.get("TARGET") == 'test':
    DBT_FOLDER_NAME = DAG_FOLDER_NAME + '_' + airflow_vars.get("BRANCH_SLUG", airflow_vars.get("GIT_BRANCH"))
else:
    DBT_FOLDER_NAME = DAG_FOLDER_NAME

use_extra_e2e_pool = as_bool(airflow_vars.get("EXTRA_E2E_POOL"), default=False)
task_queue = "e2e" if airflow_vars.get("TARGET") == "test" and use_extra_e2e_pool else None
task_pool = "e2e_pool" if airflow_vars.get("TARGET") == "test" and use_extra_e2e_pool else None

if airflow_vars["PLATFORM"].lower() == "airflow":
    DBT_DIR_DAG_LEVEL = f"/opt/airflow/dags/repo/dags/{DAG_FOLDER_NAME}"
    DBT_DIR_MAIN_LEVEL = f"/opt/airflow/dags/repo/dags/main"

elif airflow_vars["PLATFORM"].lower() == "composer":
    DBT_DIR_DAG_LEVEL = f"/home/airflow/gcs/dags/{DAG_FOLDER_NAME}"
    DBT_DIR_MAIN_LEVEL = f"/home/airflow/gcs/dags/main"

# path to the directory containing the manifest file
if os.path.isfile(f"{DBT_DIR_DAG_LEVEL}/{airflow_vars['MANIFEST_NAME']}.json"):
    MANIFEST_PATH = f"{DBT_DIR_DAG_LEVEL}/{airflow_vars['MANIFEST_NAME']}.json"
else:
    MANIFEST_PATH = f"{DBT_DIR_MAIN_LEVEL}/{airflow_vars['MANIFEST_NAME']}.json"

# DAG_ID - Name of Dag in Airflow UI.
DAG_ID = airflow_vars.get("DAG_ID")
# DAG_TAG - Tag name of Dag in Airflow UI.
DAG_TAG = airflow_vars.get("DAG_TAG")
if not isinstance(DAG_TAG, list):
    DAG_TAG = [DAG_TAG]

# DBT_TAG - DBT Project models tag, if only tagged modules needs to run.
DBT_TAG = airflow_vars.get("DBT_TAGS") or airflow_vars.get("DBT_TAG") 
DBT_TAG_ANCESTORS = airflow_vars.get("DBT_TAG_ANCESTORS", True)
DBT_TAG_DESENDANTS = airflow_vars.get("DBT_TAG_DESENDANTS", False) 
DBT_SNAPSHOT = convert_to_lower(airflow_vars.get("DBT_SNAPSHOT"))
DBT_SNAPSHOT_SHARDING = convert_to_lower(airflow_vars.get("DBT_SNAPSHOT_SHARDING"))
DBT_SEED = convert_to_lower(airflow_vars.get("DBT_SEED"))
DBT_SEED_SHARDING = convert_to_lower(airflow_vars.get("DBT_SEED_SHARDING"))
DBT_SOURCE = convert_to_lower(airflow_vars.get("DBT_SOURCE", "True"))
DBT_SOURCE_SHARDING = convert_to_lower(airflow_vars.get("DBT_SOURCE_SHARDING", "True"))
DBT_MODEL = convert_to_lower(airflow_vars.get("DBT_MODEL", "True"))
DBT_MODEL_SHARDING = convert_to_lower(airflow_vars.get("DBT_MODEL_SHARDING", "True"))
DBT_MODEL_DEPENDS_ON_SNAPSHOT = convert_to_lower(airflow_vars.get("DBT_MODEL_DEPENDS_ON_SNAPSHOT", "False"))
DBT_DEPS = convert_to_lower(airflow_vars.get("DBT_DEPS", "True"))
DATA_QUALITY = convert_to_lower(airflow_vars.get("DATA_QUALITY"))
DAG_OWNER = airflow_vars.get("DAG_OWNER", "fast2.dev")
DAG_START_DATE = airflow_vars.get("DAG_START_DATE", "2024-01-01T00:00:00+00:00")


# Cluster variables
NAMESPACE = airflow_vars.get("NAMESPACE")

AIRBYTE_REPLICATION_FLAG = airflow_vars.get("AIRBYTE_REPLICATION_FLAG", "False")
if isinstance(AIRBYTE_REPLICATION_FLAG, str) and AIRBYTE_REPLICATION_FLAG.lower() == "true":
    AIRBYTE_REPLICATION_FLAG = True
else:
    AIRBYTE_REPLICATION_FLAG = False
AIRBYTE_CONNECTION_IDS = airflow_vars.get("AIRBYTE_CONNECTION_ID")
if not isinstance(AIRBYTE_CONNECTION_IDS, list):
    AIRBYTE_CONNECTION_IDS = [AIRBYTE_CONNECTION_IDS]

# Project level variables
use_controller = airflow_vars.get("USE_CONTROLLER", None)

DAG_SCHEDULE_INTERVAL = (
    None if use_controller is not None
    else airflow_vars.get("DAG_SCHEDULE_INTERVAL")
)
# EXTERNAL_RUN_DATETIME_FORMAT = "%Y-%m-%d"
# AIRFLOW_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"

# Get timezone from Airflow config or fallback to variable
try:
    from airflow.configuration import conf
    DAG_TIMEZONE = conf.get('core', 'default_timezone', fallback=None)
    if not DAG_TIMEZONE or DAG_TIMEZONE == 'system':
        DAG_TIMEZONE = airflow_vars.get("DAG_TIMEZONE", "UTC")
except Exception:
    DAG_TIMEZONE = airflow_vars.get("DAG_TIMEZONE", "UTC")

xcom_execution_date = '{{ti.xcom_pull(task_ids="show_input_data", key="execution_date")}}'
xcom_full_refresh_model = '{{ti.xcom_pull(task_ids="show_input_data", key="full_refresh_model")}}'
xcom_full_refresh_source = '{{ti.xcom_pull(task_ids="show_input_data", key="full_refresh_source")}}'
xcom_full_refresh_seed = '{{ti.xcom_pull(task_ids="show_input_data", key="full_refresh_seed")}}'
xcom_full_refresh_snapshot = '{{ti.xcom_pull(task_ids="show_input_data", key="full_refresh_snapshot")}}'

# create DbtManifestParser class object
dag_parser = DbtManifestParser(
    manifest_path=MANIFEST_PATH,  # json object that contains data from manifest.json
    dbt_tag=DBT_TAG,
    dbt_project_dir=DBT_FOLDER_NAME,
    airflow_vars=airflow_vars,
    debug=airflow_vars.get("DEBUG", "").lower() == "true",  # Get DEBUG flag from Airflow variables
    dbt_tag_ancestors=DBT_TAG_ANCESTORS,
    dbt_tag_descendants=DBT_TAG_DESENDANTS
)
# Validate START_DATE
try:
    START_DATE = dag_parser.get_valid_start_date(DAG_START_DATE)
except ValueError as e:
    raise ValueError(f"Error in START_DATE: {e}")

# Convert start_date to timezone-aware datetime
dag_tz = pendulum.timezone(DAG_TIMEZONE)
if START_DATE.tzinfo is None:
    # If start_date is naive, localize it to the specified timezone
    START_DATE = pendulum.instance(START_DATE).in_timezone(dag_tz)
else:
    # If start_date already has timezone, convert it to the specified timezone
    START_DATE = pendulum.instance(START_DATE).in_timezone(dag_tz)

airbyte_builder = TaskBuilder(
    connection_ids=AIRBYTE_CONNECTION_IDS,
    max_sync_age_hours=airflow_vars.get("AIRBYTE_SYNC_MAX_AGE_HOURS"),
)

# Create a DAG Object
with DAG(
        DAG_ID,  # dag id
        catchup=False, # disable catchup
        schedule=DAG_SCHEDULE_INTERVAL,
        start_date=START_DATE,  # start date, parameter, this is the
        # point from where the scheduler will start filling in the dates
        max_active_tasks=100,
        default_args={
            "retries": 2,  # survive a single worker/API bounce during e2e
            "retry_delay": timedelta(seconds=30),  # delay between retries
            "owner": DAG_OWNER,
            **({"queue": task_queue} if task_queue else {}),
            **({"pool": task_pool} if task_pool else {}),
        },
        params={"full_refresh": Param(False, type="boolean"),
                "model_name": "",
                "execution_date": Param("", type="string", description="YYYY-MM-DD. Empty: the date of the run's data interval end.")},
        tags=DAG_TAG,  # a tag name per dag, to allows quick filtering in the DAG view.
) as dag:
    def f_cleanup_temp_airflow_vars(temp_airflow_vars):
        Variable.delete(temp_airflow_vars)


    def check_all_tasks_status(**context):
        """Fail the DAG if any sibling task failed (Airflow 2 DagRun + Airflow 3 Task SDK)."""
        dag_run = context.get("dag_run")
        failed = []
        get_tis = getattr(dag_run, "get_task_instances", None) if dag_run is not None else None
        if callable(get_tis):
            failed = [
                getattr(ti, "task_id", "?")
                for ti in get_tis()
                if getattr(ti, "state", None) == "failed"
                and getattr(ti, "task_id", None) != "check_all_tasks_status"
            ]
        else:
            try:
                from airflow.sdk.execution_time.task_runner import RuntimeTaskInstance
                dag = context.get("dag")
                dag_id = getattr(dag, "dag_id", None) or context.get("dag_id")
                run_id = getattr(dag_run, "run_id", None) if dag_run is not None else context.get("run_id")
                states = RuntimeTaskInstance.get_task_states(
                    dag_id=dag_id,
                    run_ids=[run_id] if run_id else None,
                )
                stack = [states]
                while stack:
                    obj = stack.pop()
                    if isinstance(obj, dict):
                        for key, value in obj.items():
                            if isinstance(value, (dict, list, tuple)):
                                stack.append(value)
                            elif str(value).lower() == "failed" and key != "check_all_tasks_status":
                                failed.append(str(key))
                    elif isinstance(obj, (list, tuple)):
                        stack.extend(obj)
            except Exception:
                return
        if failed:
            raise AirflowFailException("DAG failed because one or more tasks have failed.")

    def f_show_input_data(**kwargs):
        dag = kwargs["dag"]
        dag_id = getattr(dag, "_dag_id", None) or getattr(dag, "dag_id", None)
        dag_run = kwargs.get("dag_run")
        conf = getattr(dag_run, "conf", None) or {}

        temp_dict = {}
        interval_end = kwargs.get("data_interval_end") or getattr(dag_run, "data_interval_end", None)
        if interval_end is None:
            datetime_argument = date.today().isoformat()
        else:
            datetime_argument = interval_end.strftime("%Y-%m-%d")
        if conf.get("execution_date"):
            log.info(f"dag_run.conf:  {conf}")
            try:
                datetime.strptime(conf["execution_date"], "%Y-%m-%d")
                datetime_argument = conf["execution_date"]
                log.info(f"date_argument from input dag_run.config:  {datetime_argument}")
            except ValueError:
                raise ValueError("Incorrect data format, should be YYYY-MM-DD")
        elif interval_end is not None:
            log.info(f"date_argument data_interval_end (execution_date):  {datetime_argument}")
        else:
            log.info(f"DAG was run by schedule:  {datetime_argument}")

        if airflow_vars.get("DBT_DAG_RUN_DATE"):
            airflow_vars["DBT_DAG_RUN_DATE"] = datetime_argument
            Variable.set(key=f"{PROJECT_VARS_LIST}", value=json.dumps(airflow_vars))
            log.info(f"{PROJECT_VARS_LIST}.DBT_DAG_RUN_DATE attribute was updated: {datetime_argument}")

        if "full_refresh" in conf:
            full_refresh_value = conf["full_refresh"]
            log.info(f"full_refresh:  {full_refresh_value}")
            temp_dict["full_refresh"] = full_refresh_value
            kwargs["ti"].xcom_push(key="full_refresh_model", value=full_refresh_value)
            kwargs["ti"].xcom_push(key="full_refresh_source", value=full_refresh_value)
            kwargs["ti"].xcom_push(key="full_refresh_seed", value=full_refresh_value)
            kwargs["ti"].xcom_push(key="full_refresh_snapshot", value=full_refresh_value)

        if "model_name" in conf:
            full_refresh_model_name = conf["model_name"]
            kwargs["ti"].xcom_push(key="full_refresh_model_name", value=full_refresh_model_name)
            temp_dict["full_refresh_model_name"] = full_refresh_model_name
            log.info(f"full_refresh_model_name:  {full_refresh_model_name}")

        if temp_dict:
            Variable.set(key=f"temp_var_{DAG_ID}", value=json.dumps(temp_dict))
        kwargs["ti"].xcom_push(key="execution_date", value=datetime_argument)

    show_input_data = PythonOperator(
        task_id="show_input_data",
        python_callable=f_show_input_data,
    )

    # Optional Airbyte group at the very beginning of the DAG
    if AIRBYTE_CONNECTION_IDS and AIRBYTE_REPLICATION_FLAG:
        airbyte_group = airbyte_builder.build_tasks(
            connection_ids=AIRBYTE_CONNECTION_IDS
        )
        upstream_task = airbyte_group
    else:
        upstream_task = None


    # Optionally install dbt dependencies (dbt deps) at the beginning of the DAG.
    # Controlled via Airflow variable DBT_DEPS (default: True).
    if DBT_DEPS == "true":
        dbt_deps_task = dag_parser.create_dbt_bash_task(
            dbt_command="deps",
            node_name="install_dbt_dependencies",
            node_alias="install_dbt_dependencies",
            running_rule=TriggerRule.ALL_SUCCESS,
        )
        if upstream_task:
            upstream_task >> dbt_deps_task
        upstream_task = dbt_deps_task

    # Add debug task if DEBUG is true
    if airflow_vars.get("DEBUG", "").lower() == "true":
        dbt_debug_task = dag_parser.create_dbt_bash_task(
            dbt_command="debug",
            node_name="check_datawarehouse_connection",
            node_alias="check_datawarehouse_connection",
            running_rule=TriggerRule.ALL_SUCCESS,
        )
        if upstream_task:
            upstream_task >> dbt_debug_task >> show_input_data
        else:
            dbt_debug_task >> show_input_data
    else:
        if upstream_task:
            upstream_task >> show_input_data

    task_list = []
    temp_var = airflow_variable_get(f"temp_var_{DAG_ID}", default=None, deserialize_json=True)
    full_refresh_model_name_list = temp_var.get("full_refresh_model_name") if temp_var else []
    if temp_var:
        DBT_SEED = "false" if full_refresh_model_name_list and DBT_SEED_SHARDING == "false" else DBT_SEED
        DBT_SNAPSHOT = "false" if full_refresh_model_name_list and DBT_SNAPSHOT_SHARDING == "false" else DBT_SNAPSHOT
        DBT_SOURCE = "false" if full_refresh_model_name_list and DBT_SOURCE_SHARDING == "false" else DBT_SOURCE

    # Batch-mode snapshot dependency handling.
    # When models run as a single batch (DBT_MODEL_SHARDING=false) a plain
    # `dbt run` cannot include snapshots, so a `model -> snapshot -> model` chain
    # would run the downstream model before the snapshot. If DBT_MODEL_DEPENDS_ON_SNAPSHOT
    # is enabled and a model actually depends on a snapshot, we replace the separate
    # model-run + snapshot batches with a single `dbt build` (which orders models,
    # snapshots and tests by lineage in one process). Sharded mode is unaffected.
    use_build_batch = (
        DBT_MODEL == "true"
        and DBT_MODEL_SHARDING != "true"
        and DBT_MODEL_DEPENDS_ON_SNAPSHOT == "true"
        and dag_parser.is_resource_type_in_manifest("snapshot")
        and dag_parser.manifest_has_model_depends_on_snapshot()
    )
    if use_build_batch:
        log.info("DBT_MODEL_DEPENDS_ON_SNAPSHOT batch mode: using a single 'dbt build' "
                 "for models + snapshots so snapshot ordering is preserved.")

    if dag_parser.is_resource_type_in_manifest("seed"):
        if DBT_SEED == "true":
            if DBT_SEED_SHARDING == "true":
                dbt_seed_files = dag_parser.create_dbt_task_groups(
                    group_name="seeds",
                    resource_type="seed",
                    dbt_command="seed",
                    running_rule=TriggerRule.ALL_SUCCESS,
                    task_params={"full_refresh": xcom_full_refresh_seed,
                                 "full_refresh_model_name": full_refresh_model_name_list})
                task_list.append(dbt_seed_files)
            else:
                dbt_seed_all_files = dag_parser.create_dbt_batch_task(
                    resource_type="seed",
                    dbt_command="seed",
                    running_rule=TriggerRule.ALL_SUCCESS,
                    task_params={"full_refresh": xcom_full_refresh_seed,
                                 "full_refresh_model_name": full_refresh_model_name_list}
                )
                task_list.append(dbt_seed_all_files)
        else:
            log.info("dbt seed not enabled.")

    if dag_parser.is_resource_type_in_manifest("source"):
        if DBT_SOURCE == "true":
            if DBT_SOURCE_SHARDING == "true":
                dbt_sources_models = dag_parser.create_dbt_task_groups(
                    group_name="sources",
                    resource_type="source",
                    dbt_command="source freshness",
                    running_rule=TriggerRule.ALL_SUCCESS,
                    task_params={"full_refresh": xcom_full_refresh_source,
                                 "full_refresh_model_name": full_refresh_model_name_list,
                                 "DBT_VAR": "'execution_date': '" + xcom_execution_date + "'"})
                task_list.append(dbt_sources_models)
            else:
                dbt_source_all_files = dag_parser.create_dbt_batch_task(
                    resource_type="source",
                    dbt_command="source freshness",
                    running_rule=TriggerRule.ALL_SUCCESS,
                    task_params={"full_refresh": xcom_full_refresh_source,
                                 "full_refresh_model_name": full_refresh_model_name_list,
                                 "DBT_VAR": "'execution_date': '" + xcom_execution_date + "'"})
                task_list.append(dbt_source_all_files)

    if dag_parser.is_resource_type_in_manifest("model"):
        if DBT_MODEL == "true":
            if use_build_batch:
                # Single `dbt build` over models + snapshots (interleaved by lineage).
                # The separate snapshot batch below is skipped to avoid re-running it.
                dbt_build_all_models = dag_parser.create_dbt_build_batch_task(
                    running_rule=TriggerRule.ALL_SUCCESS,
                    task_params={"full_refresh": xcom_full_refresh_model,
                                 "full_refresh_model_name": full_refresh_model_name_list,
                                 "DBT_VAR": '{execution_date: ' + xcom_execution_date + '}'})
                task_list.append(dbt_build_all_models)
            elif DBT_MODEL_SHARDING == "true":
                dbt_run_models = dag_parser.create_dbt_task_groups(
                    group_name="models",
                    resource_type="model",
                    dbt_command="run",
                    running_rule=TriggerRule.ALL_SUCCESS,
                    task_params={"full_refresh": xcom_full_refresh_model,
                                 "full_refresh_model_name": full_refresh_model_name_list,
                                 "DBT_VAR": '{execution_date: ' + xcom_execution_date + '}'})
                task_list.append(dbt_run_models)
            else:
                dbt_run_all_models = dag_parser.create_dbt_batch_task(
                    resource_type="model",
                    dbt_command="run",
                    running_rule=TriggerRule.ALL_SUCCESS,
                    task_params={"full_refresh": xcom_full_refresh_model,
                                 "full_refresh_model_name": full_refresh_model_name_list,
                                 "DBT_VAR": '{execution_date: ' + xcom_execution_date + '}'})
                task_list.append(dbt_run_all_models)
        else:
            log.info("dbt model not enabled.")

    """ run method create_dbt_task that run command dbt snapshot
            snapshot: dbt command -> dbt snapshot
    """
    if dag_parser.is_resource_type_in_manifest("snapshot") and not use_build_batch:
        if DBT_SNAPSHOT == "true":
            if DBT_SNAPSHOT_SHARDING == "true":
                dbt_snapshot_models = dag_parser.create_dbt_task_groups(
                    group_name="snapshots",
                    resource_type="snapshot",
                    dbt_command="snapshot",
                    running_rule=TriggerRule.ALL_DONE,
                    task_params={"full_refresh": xcom_full_refresh_snapshot,
                                 "full_refresh_model_name": full_refresh_model_name_list}
                    # , Variable.get(PROJECT_VARS_LIST, deserialize_json=True)
                )
                task_list.append(dbt_snapshot_models)
            else:
                dbt_snapshot_all_models = dag_parser.create_dbt_batch_task(
                    resource_type="snapshot",
                    dbt_command="snapshot",
                    running_rule=TriggerRule.ALL_DONE,
                    task_params={"full_refresh": xcom_full_refresh_snapshot,
                                 "full_refresh_model_name": full_refresh_model_name_list}
                    # , Variable.get(PROJECT_VARS_LIST, deserialize_json=True)
                )
                task_list.append(dbt_snapshot_all_models)
        else:
            log.info("dbt snapshot not enabled.")

    if DATA_QUALITY == "true":
        f2dq_models = dag_parser.create_dbt_bash_task(dbt_command="f2dq",
                                                         node_name="f2dq_quality_checks",
                                                         node_alias="f2dq_quality_checks",
                                                         running_rule=TriggerRule.ALL_DONE)
        task_list.append(f2dq_models)

    task_list = list(filter(None, task_list))

    # Add cleanup task with ALL_DONE trigger rule to ensure it runs regardless of task status
    if airflow_variable_get(f"temp_var_{DAG_ID}", default=None):
        cleanup_temp_airflow_vars = PythonOperator(
            task_id="cleanup_temp_airflow_vars",
            python_callable=f_cleanup_temp_airflow_vars,
            op_kwargs={"temp_airflow_vars": f"temp_var_{DAG_ID}"},
            trigger_rule=TriggerRule.ALL_DONE,  # Run regardless of upstream task status
        )
        if task_list:
            task_list[-1] >> cleanup_temp_airflow_vars
        else:
            show_input_data >> cleanup_temp_airflow_vars

    # Create a final task to check all task statuses
    check_status = PythonOperator(
        task_id="check_all_tasks_status",
        python_callable=check_all_tasks_status,
        trigger_rule=TriggerRule.ALL_DONE,  # This ensures it runs even if some tasks fail
    )

    if task_list:
        for task_group in task_list:
            if isinstance(task_group, TaskGroup):
                # if task_group is TaskGroup
                for task_id in task_group:
                    if not task_id.upstream_task_ids:
                        if task_list.index(task_group) == 0:
                            show_input_data >> task_group
                        if task_list.index(task_group) > 0:
                            task_list[task_list.index(task_group) - 1] >> task_group
                        if task_list.index(task_group) + 1 < len(task_list):
                            task_group >> task_list[task_list.index(task_group) + 1]
            else:
                # if task_group is task (seed_all_files, snapshot_all_files)
                idx = task_list.index(task_group)
                if idx == 0:
                    show_input_data >> task_group
                if idx > 0:
                    task_list[idx - 1] >> task_group
                if idx + 1 < len(task_list):
                    task_group >> task_list[idx + 1]

        task_list[-1] >> check_status
    else:
        show_input_data >> check_status
