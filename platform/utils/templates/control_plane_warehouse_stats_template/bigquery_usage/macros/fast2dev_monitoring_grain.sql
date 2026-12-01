{#- Prints FAST2DEV_GRAIN=<state> for scripts/run_monitoring.py.

    dbt_bigquery_monitoring 0.27.0 groups repeated queries by query fingerprint instead of
    raw query text. Tables built before that keep the old grain until they are fully
    refreshed. Tables built by this project carry the label
    fast2dev_monitoring_grain=fingerprint; an existing table without it is "old". -#}
{% macro fast2dev_monitoring_grain() %}
    {%- set rel = ref('dbt_bigquery_monitoring', 'jobs_costs_incremental') -%}
    {%- set existing = adapter.get_relation(database=rel.database, schema=rel.schema, identifier=rel.identifier) -%}
    {%- if existing is none -%}
        {{ print('FAST2DEV_GRAIN=absent') }}
    {%- else -%}
        {%- set query -%}
            select option_value
            from `{{ rel.database }}`.`{{ rel.schema }}`.INFORMATION_SCHEMA.TABLE_OPTIONS
            where table_name = '{{ rel.identifier }}' and option_name = 'labels'
        {%- endset -%}
        {%- set result = run_query(query) -%}
        {%- set labels = result.columns[0].values()[0] if result and result.rows | length > 0 else '' -%}
        {%- set current = 'fast2dev_monitoring_grain' in labels and 'fingerprint' in labels -%}
        {{ print('FAST2DEV_GRAIN=' ~ ('current' if current else 'old')) }}
    {%- endif -%}
{% endmacro %}
