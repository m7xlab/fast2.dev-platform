{#
    Retention for the accumulating f2dq tables.

    Runs as an on-run-end hook, but only when the invocation built at least
    one f2dq model (so ordinary project runs pay nothing). Deletes rows whose
    write timestamp is older than `f2dq:retention_days` days. `null` or `0`
    keeps everything.

    `f2dq_columns_over_time` always keeps its latest snapshot so schema-change
    detection still has a baseline after a long pause.
#}

{% macro f2dq_retention_targets() %}
    {{ return([
        {'model': 'f2dq_base_metrics', 'column': 'computed_on', 'keep_latest': false},
        {'model': 'f2dq_z_score', 'column': 'computed_on', 'keep_latest': false},
        {'model': 'f2dq_schema_changes', 'column': 'detected_time', 'keep_latest': false},
        {'model': 'f2dq_columns_over_time', 'column': 'detected_time', 'keep_latest': true},
        {'model': 'f2dq_test_history', 'column': 'run_at', 'keep_latest': false},
    ]) }}
{% endmacro %}


{% macro apply_retention(results=none) %}
    {% if not execute %}
        {{ return('') }}
    {% endif %}

    {% set days = var('f2dq:retention_days', none) %}
    {% if days is none or days | int <= 0 %}
        {{ return('') }}
    {% endif %}
    {% set days = days | int %}

    {% if flags.WHICH not in ['run', 'build'] %}
        {{ return('') }}
    {% endif %}

    {% if results is not none %}
        {% set ns = namespace(touched=false) %}
        {% for res in results %}
            {% if res.node is defined and res.node.package_name == 'f2dq' and res.node.resource_type == 'model' %}
                {% set ns.touched = true %}
            {% endif %}
        {% endfor %}
        {% if not ns.touched %}
            {{ return('') }}
        {% endif %}
    {% endif %}

    {% set cutoff %}
        cast({{ dbt.dateadd('day', -1 * days, dbt.current_timestamp()) }} as {{ f2dq.timestamp_type() }})
    {% endset %}

    {% for target in f2dq.f2dq_retention_targets() %}
        {% set node = graph.nodes.values()
            | selectattr('package_name', 'equalto', 'f2dq')
            | selectattr('name', 'equalto', target.model)
            | first %}
        {% if node %}
            {% set relation = adapter.get_relation(
                database=node.database,
                schema=node.schema,
                identifier=node.alias or node.name) %}
            {% if relation %}
                {% set delete_sql %}
                    delete from {{ relation }}
                    where {{ target.column }} < {{ cutoff }}
                    {% if target.keep_latest %}
                      and {{ target.column }} < (select max({{ target.column }}) from {{ relation }})
                    {% endif %}
                {% endset %}
                {% do run_query(delete_sql) %}
                {% do log('f2dq retention: pruned ' ~ relation ~ ' older than ' ~ days ~ ' days', info=false) %}
            {% endif %}
        {% endif %}
    {% endfor %}
{% endmacro %}
