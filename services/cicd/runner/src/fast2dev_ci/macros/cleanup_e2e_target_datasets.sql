{% macro cleanup_e2e_target_datasets() %}
    {# Drop the e2e target schema and every sibling schema prefixed with it
       (custom model schemas, seeds, snapshots, source samples). Only runs on
       test/e2e targets. #}
    {% if target.name != 'e2e' and target.name != 'test' and target.name != 'e2e_test' %}
        {{ log("Skipping e2e target dataset cleanup for non-test environments.", info=True) }}
    {% elif not execute %}
    {% else %}
        {% set engine = target.type %}
        {% if engine == 'bigquery' %}
            {% set prefix = target.dataset %}
            {% set list_query %}
                SELECT schema_name
                FROM `{{ target.database }}.INFORMATION_SCHEMA.SCHEMATA`
                WHERE schema_name = '{{ prefix }}'
                   OR STARTS_WITH(schema_name, '{{ prefix }}_')
                ORDER BY LENGTH(schema_name) DESC
            {% endset %}
        {% else %}
            {% set prefix = target.schema %}
            {% if engine == 'snowflake' %}
                {% set list_query %}
                    SELECT schema_name
                    FROM {{ target.database }}.INFORMATION_SCHEMA.SCHEMATA
                    WHERE schema_name = UPPER('{{ prefix }}')
                       OR schema_name LIKE UPPER('{{ prefix }}_%')
                    ORDER BY LENGTH(schema_name) DESC
                {% endset %}
            {% elif engine in ['redshift', 'postgres'] %}
                {% set list_query %}
                    SELECT schema_name
                    FROM information_schema.schemata
                    WHERE schema_name = '{{ prefix }}'
                       OR schema_name LIKE '{{ prefix }}_%'
                    ORDER BY LENGTH(schema_name) DESC
                {% endset %}
            {% elif engine == 'duckdb' %}
                {% set list_query %}
                    SELECT schema_name
                    FROM information_schema.schemata
                    WHERE catalog_name = '{{ target.database }}'
                      AND (schema_name = '{{ prefix }}'
                       OR schema_name LIKE '{{ prefix }}_%')
                    ORDER BY LENGTH(schema_name) DESC
                {% endset %}
            {% elif engine == 'fabric' %}
                {% set list_query %}
                    SELECT name AS schema_name
                    FROM sys.schemas
                    WHERE name = '{{ prefix }}'
                       OR name LIKE '{{ prefix }}_%'
                    ORDER BY LEN(name) DESC
                {% endset %}
            {% else %}
                {% set list_query = none %}
            {% endif %}
        {% endif %}
        {% if not list_query %}
            {{ log("No e2e target dataset cleanup for engine: " ~ engine, info=True) }}
        {% else %}
            {% set found = run_query(list_query) %}
            {% if found and found.columns[0].values() %}
                {% for schema_name in found.columns[0].values() %}
                    {% if engine == 'bigquery' %}
                        {% set drop_query %}DROP SCHEMA IF EXISTS `{{ target.database }}.{{ schema_name }}` CASCADE;{% endset %}
                    {% elif engine == 'postgres' %}
                        {% set drop_query %}DROP SCHEMA IF EXISTS "{{ schema_name }}" CASCADE;{% endset %}
                    {% elif engine == 'duckdb' %}
                        {% set drop_query %}DROP SCHEMA IF EXISTS "{{ target.database }}"."{{ schema_name }}" CASCADE;{% endset %}
                    {% elif engine == 'fabric' %}
                        {% set drop_query %}DROP SCHEMA IF EXISTS [{{ schema_name }}];{% endset %}
                    {% else %}
                        {% set drop_query %}DROP SCHEMA IF EXISTS {{ target.database }}.{{ schema_name }} CASCADE;{% endset %}
                    {% endif %}
                    {{ log("Deleting e2e dataset: " ~ schema_name, info=True) }}
                    {% do run_query(drop_query) %}
                {% endfor %}
            {% else %}
                {{ log("No e2e target datasets to drop.", info=True) }}
            {% endif %}
        {% endif %}
    {% endif %}
{% endmacro %}
