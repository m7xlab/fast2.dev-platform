{{
    config(
        f2dq_monitored=true,
        f2dq_time_filter='time_created',
        f2dq_anomaly_detector={'name': 'z_score', 'threshold': 2.2},
    )
}}

select o.id, o.amount, o.status, o.time_created, o.customer_id, c.age from 
    {{ ref('orders') }} o
left join {{ ref('customers') }} c 
on o.customer_id = c.id
where
    o.status = 'PENDING_PAYMENT'
