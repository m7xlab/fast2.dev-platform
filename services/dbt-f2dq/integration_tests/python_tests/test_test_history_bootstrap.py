import os
import copy
from .utils.run import dbt_command
from .test_monitoring import DBT_VARS


def test_test_history_created_on_first_test_run(db, source_schema):
    dbt_vars = copy.deepcopy(DBT_VARS)
    dbt_vars.update({'source_schema': source_schema})

    assert os.system('dbt deps') == 0

    dbt_command('dbt run-operation drop_f2dq_test_history', db, dbt_vars)
    dbt_command('dbt seed --select monitoring', db, dbt_vars)
    dbt_command('dbt run --select transformed', db, dbt_vars)
    dbt_command('dbt test --select transformed', db, dbt_vars)
    dbt_command("dbt run-operation assert_f2dq_test_history_rows --args '{min_rows: 1}'", db, dbt_vars)
