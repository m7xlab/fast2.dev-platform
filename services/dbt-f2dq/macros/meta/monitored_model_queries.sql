{% macro get_tables() %}
    select *
    from {{ ref('f2dq_selected') }}
    order by name, schema, database, time_filter
{% endmacro %}

{% macro get_schemas() %}
    select distinct schema, database
    from {{ ref('f2dq_selected') }}
{% endmacro %}