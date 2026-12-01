

{% macro quote_column(col_name) %}
    {{ adapter.dispatch('quote_column', 'f2dq')(col_name) }}
{% endmacro %}

{% macro default__quote_column(col_name) %}
    "{{ col_name }}"
{% endmacro %}

{% macro bigquery__quote_column(col_name) %}
    `{{ col_name }}`
{% endmacro %}