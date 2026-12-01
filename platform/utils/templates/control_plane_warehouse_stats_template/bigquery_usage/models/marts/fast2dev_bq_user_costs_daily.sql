{{ config(materialized='table', tags=['bigquery_usage', 'estimate']) }}
-- Estimated query cost per user or service account per day, once per report time zone (job metadata, on-demand pricing).
select
    tz.time_zone,
    tz.time_zone_label,
    date(hour, tz.time_zone) as day,
    user_email,
    sum(total_query_cost) as query_cost,
    sum(query_count) as query_count,
    sum(total_bytes_processed) / pow(1024, 4) as tib_processed,
    sum(total_slot_ms) / 1000 / 3600 as slot_hours
from {{ ref('users_costs_incremental') }}
cross join {{ fast2dev_bq_time_zones() }} as tz
group by 1, 2, 3, 4
