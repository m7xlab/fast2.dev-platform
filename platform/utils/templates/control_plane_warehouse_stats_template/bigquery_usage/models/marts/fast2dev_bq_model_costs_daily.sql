{{ config(materialized='table', tags=['bigquery_usage', 'estimate']) }}
-- Estimated query cost per dbt model per day, once per report time zone. Filter on time_zone.
select
    tz.time_zone,
    tz.time_zone_label,
    date(hour, tz.time_zone) as day,
    split(dbt_model_name, '.')[safe_offset(0)] as dbt_project,
    dbt_model_name,
    sum(total_query_cost) as query_cost,
    sum(query_count) as run_count,
    sum(total_bytes_billed) / pow(1024, 4) as tib_billed,
    safe_divide(sum(avg_duration_seconds * query_count), sum(query_count)) as avg_duration_seconds
from {{ ref('models_costs_incremental') }}
cross join {{ fast2dev_bq_time_zones() }} as tz
where dbt_model_name is not null
group by 1, 2, 3, 4, 5
