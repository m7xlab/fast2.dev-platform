{{ config(materialized='table', tags=['bigquery_usage', 'estimate']) }}
-- Current storage size and monthly cost forecast per dataset, logical vs physical billing.
select
    project_id,
    dataset_id,
    total_logical_tb * 1024 as logical_gib,
    total_physical_tb * 1024 as physical_gib,
    logical_cost_monthly_forecast,
    physical_cost_monthly_forecast,
    prefer_physical_pricing_model,
    storage_pricing_model_difference as pricing_model_cost_difference
from {{ ref('dataset_with_cost') }}
