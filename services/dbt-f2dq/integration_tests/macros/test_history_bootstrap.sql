{% macro drop_f2dq_test_history() %}
    {% set rel = ref('f2dq_test_history') %}
    {% set existing = adapter.get_relation(database=rel.database, schema=rel.schema, identifier=rel.identifier) %}
    {% if existing is not none %}
        {% do adapter.drop_relation(existing) %}
    {% endif %}
{% endmacro %}

{% macro assert_f2dq_test_history_rows(min_rows) %}
    {% set rel = ref('f2dq_test_history') %}
    {% set result = run_query('select count(*) from ' ~ rel) %}
    {% set row_count = result.columns[0].values()[0] | int %}
    {% if row_count < min_rows | int %}
        {{ exceptions.raise_compiler_error("f2dq_test_history has " ~ row_count ~ " rows, expected at least " ~ min_rows) }}
    {% endif %}
{% endmacro %}
