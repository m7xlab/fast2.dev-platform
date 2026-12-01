{% macro pub_insert_into_f2dq_monitored() %}
    {% set monitored = f2dq.pub_monitored_from_graph() %}
    {% do f2dq.insert_list_to_table(
        this,
        monitored,
        ['name', 'schema', 'database', 'time_filter', 'metrics_groups', 'additional_metrics', 'metrics', 'columns', 'anomaly_detector', 'owners', 'selected']
    ) %}

    {{ return('') }}

{% endmacro %}