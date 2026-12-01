"""Airflow 3.2 import shims. Cluster is v3-only; fallbacks keep unit tests importable."""

try:
    from airflow.sdk import BaseOperator, TaskGroup
except ImportError:
    from airflow.models import BaseOperator
    from airflow.utils.task_group import TaskGroup

try:
    from airflow.sdk.bases.hook import BaseHook
except ImportError:
    from airflow.hooks.base import BaseHook

try:
    from airflow.sdk.exceptions import AirflowException, AirflowFailException
except ImportError:
    from airflow.exceptions import AirflowException, AirflowFailException

try:
    from airflow.providers.standard.operators.empty import EmptyOperator
except ImportError:
    from airflow.operators.empty import EmptyOperator

try:
    from airflow.providers.standard.operators.python import (
        BranchPythonOperator,
        PythonOperator,
    )
except ImportError:
    from airflow.operators.python import BranchPythonOperator, PythonOperator

try:
    from airflow.sdk import TriggerRule
except ImportError:
    from airflow.utils.trigger_rule import TriggerRule

__all__ = [
    "AirflowException",
    "AirflowFailException",
    "BaseHook",
    "BaseOperator",
    "BranchPythonOperator",
    "EmptyOperator",
    "PythonOperator",
    "TaskGroup",
    "TriggerRule",
]
