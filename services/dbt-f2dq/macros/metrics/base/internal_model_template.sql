{% macro f2dq_last_base_metrics_part() %}

-- depends_on: {{ ref('f2dq_columns') }}

{{
    config(
        materialized='table',
    )
}}

{{ f2dq.empty_last_base_metrics() }}

{% endmacro %}

{% macro f2dq_last_base_metrics_thread(num) %}
    {% set part_name = 'f2dq_last_base_metrics_part' ~ num %}
    {{ f2dq.generate_depends(['f2dq_selected', 'f2dq_monitored', 'f2dq_columns', 'f2dq_run_started_at', part_name]) }}

    {{
        config(
            materialized='table',
        )
    }}

    {% if not f2dq.in_compile() %}
        {{ f2dq.metrics_base_compute_for_thread(num, part_name) }}
    {% endif %}

    {{ f2dq.empty_last_base_metrics() }}

{% endmacro %}