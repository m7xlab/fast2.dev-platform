
select 
    name, schema, database, time_filter, metrics, columns, anomaly_detector, owners
from {{ ref('f2dq_monitored')}}
where 
    selected = true