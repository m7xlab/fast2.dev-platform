{{ config(materialized='table', enabled=var('enable_gcp_billing_export'), tags=['bigquery_usage', 'billing']) }}
-- One row per time zone: the current week against the previous complete week and the weekly limit.
with weeks as (
    select * from {{ ref('fast2dev_bq_weekly_spend') }}
),

cur as (
    select * from weeks
    where is_current_week
),

prev as (
    select * from weeks
    where is_complete_week
    qualify row_number() over (partition by time_zone order by week_start desc) = 1
),

lim as (
    select
        time_zone,
        any_value(time_zone_label) as time_zone_label,
        any_value(currency) as currency,
        any_value(weekly_limit) as weekly_limit,
        countif(is_complete_week) as weeks_in_limit
    from weeks
    group by 1
)

select
    lim.time_zone,
    lim.time_zone_label,
    lim.currency,
    current_date(lim.time_zone) as as_of_date,
    lim.weekly_limit,
    lim.weeks_in_limit,
    cur.week_start as current_week_start,
    cur.days_with_data as current_week_days,
    ifnull(cur.total_cost, 0) as current_week_cost,
    ifnull(cur.full_week_pace, 0) as current_week_pace,
    prev.week_start as prev_week_start,
    prev.total_cost as prev_week_cost,
    safe_divide(cur.full_week_pace, prev.total_cost) - 1 as pace_vs_prev_week_pct,
    safe_divide(cur.full_week_pace, lim.weekly_limit) - 1 as pace_vs_limit_pct,
    safe_divide(prev.total_cost, lim.weekly_limit) - 1 as prev_week_vs_limit_pct,
    case
        when cur.full_week_pace > lim.weekly_limit then 'alert'
        when prev.total_cost > lim.weekly_limit then 'warning'
        else 'ok'
    end as alert_status
from lim
left join cur on cur.time_zone = lim.time_zone
left join prev on prev.time_zone = lim.time_zone
