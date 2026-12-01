{{
    config(
        materialized='table',
        unique_key = 'table_name',
        post_hook="{% if execute %}{{ pub_insert_into_f2dq_monitored() }}{% endif %}"
    )
}}

{{
    f2dq.empty_table_generic([
        ('name', 'string'),
        ('schema', 'string'),
        ('database', 'string'),
        ('time_filter', 'string'),
        ('metrics_groups', 'string'),
        ('additional_metrics', 'string'),
        ('metrics', 'string'),
        ('columns', 'string'),
        ('anomaly_detector', 'string'),
        ('owners', 'string'),
        ('selected', 'boolean')
    ])
}}