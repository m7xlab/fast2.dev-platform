{{ config(materialized='table', enabled=var('enable_gcp_billing_export'), tags=['bigquery_usage', 'billing']) }}
-- BigQuery spend per day and category from the billing export, once per report time zone.
select
    tz.time_zone,
    tz.time_zone_label,
    date(b.usage_start_time, tz.time_zone) as day,
    case
        when lower(b.sku.description) like '%storage%' then 'storage'
        when lower(b.sku.description) like '%streaming%' or lower(b.sku.description) like '%write api%' then 'streaming'
        when lower(b.sku.description) like '%analysis%' or lower(b.sku.description) like '%slot%' or lower(b.sku.description) like '%compute%' then 'compute'
        else 'other'
    end as cost_category,
    b.currency,
    sum(b.cost) as cost,
    sum(b.cost) + sum(ifnull((select sum(c.amount) from unnest(b.credits) as c), 0)) as net_cost
from {{ ref('fast2dev_bq_billing_export') }} as b
cross join {{ fast2dev_bq_time_zones() }} as tz
where b.service.description = 'BigQuery'
group by 1, 2, 3, 4, 5
