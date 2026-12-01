{{ config(materialized='table', enabled=var('enable_gcp_billing_export'), tags=['bigquery_usage', 'billing']) }}
-- One row per time zone and Monday-to-Sunday week. The weekly limit is the median of all complete weeks.
-- Filter on time_zone; never sum across time zones.
with daily as (
    select
        time_zone,
        time_zone_label,
        date_trunc(day, isoweek) as week_start,
        day,
        currency,
        sum(net_cost) as net_cost,
        sum(if(cost_category = 'compute', net_cost, 0)) as compute_cost,
        sum(if(cost_category = 'storage', net_cost, 0)) as storage_cost,
        sum(if(cost_category = 'streaming', net_cost, 0)) as streaming_cost,
        sum(if(cost_category = 'other', net_cost, 0)) as other_cost
    from {{ ref('fast2dev_bq_daily_spend') }}
    group by 1, 2, 3, 4, 5
),

weeks as (
    select
        time_zone,
        time_zone_label,
        week_start,
        date_add(week_start, interval 6 day) as week_end,
        any_value(currency) as currency,
        count(distinct day) as days_with_data,
        sum(net_cost) as total_cost,
        sum(compute_cost) as compute_cost,
        sum(storage_cost) as storage_cost,
        sum(streaming_cost) as streaming_cost,
        sum(other_cost) as other_cost
    from daily
    group by 1, 2, 3, 4
),

flagged as (
    select
        *,
        days_with_data = 7 and week_end < current_date(time_zone) as is_complete_week,
        week_start = date_trunc(current_date(time_zone), isoweek) as is_current_week
    from weeks
),

with_limit as (
    select
        *,
        percentile_cont(if(is_complete_week, total_cost, null), 0.5) over (partition by time_zone) as weekly_limit,
        total_cost / days_with_data * 7 as full_week_pace,
        lag(total_cost) over (partition by time_zone order by week_start) as prev_week_cost
    from flagged
)

select
    time_zone,
    time_zone_label,
    week_start,
    week_end,
    currency,
    days_with_data,
    is_complete_week,
    is_current_week,
    total_cost,
    compute_cost,
    storage_cost,
    streaming_cost,
    other_cost,
    full_week_pace,
    weekly_limit,
    prev_week_cost,
    safe_divide(if(is_complete_week, total_cost, full_week_pace), prev_week_cost) - 1 as change_vs_prev_week_pct,
    safe_divide(if(is_complete_week, total_cost, full_week_pace), weekly_limit) - 1 as vs_limit_pct,
    if(is_complete_week, total_cost, full_week_pace) > weekly_limit as is_over_limit
from with_limit
