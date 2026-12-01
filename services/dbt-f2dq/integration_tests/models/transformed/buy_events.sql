{{
    config(
        f2dq_monitored=true,
        f2dq_time_filter='creation_time',
        f2dq_anomaly_detector={'name': 'z_score', 'threshold': 0.5},
        materialized='table',
        tags=['testtag']
    )
}}
select *
from {{ ref('sample_with_anomaly') }}
where event_type = 'buy'