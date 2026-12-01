select
    table_name,
    column_name,
    metric,
    value as last_value,
    interval_length_sec,
    computed_on
from 
    {{ ref('f2dq_base_metrics') }}
where
    time_window_end = {{- time_window_end() -}}

