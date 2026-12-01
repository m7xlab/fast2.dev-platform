{% macro is_model_contains_ml(model_name) -%}
  {%- set contains_ml = False -%}
  {%- set ml_keywords = ['CREATE MODEL', 'PREDICT', 'TRAIN', 'ML.'] -%}
  {%- for node in graph.nodes -%}
    {%- if graph.nodes[node].name == model_name -%}
      {%- set model_sql = graph.nodes[node].raw_code -%}
    {%- endif -%}
    {%- for item in ml_keywords -%}
      {%- if item in model_sql -%}
        {%- set contains_ml = True -%}
        {%- do return(contains_ml) -%}
      {%- endif -%}
    {%- endfor -%}
  {%- endfor -%}
  {{- contains_ml -}}
{%- endmacro %}

{% macro source(source_name, table_name) -%}
  {%- set relation = builtins.source(source_name, table_name) -%}
  {%- if execute and target.name in ('test', 'e2e', 'e2e_test') and is_model_contains_ml(this.name) != True -%}
    {%- set base_schema = target.dataset if target.type == 'bigquery' else target.schema -%}
    {%- set sample = adapter.get_relation(
          database=target.database,
          schema=base_schema ~ '_' ~ source_name,
          identifier=relation.identifier) -%}
    {%- if sample is not none -%}
      {%- set relation = sample -%}
    {%- endif -%}
  {%- endif -%}
  {{- relation -}}
{%- endmacro %}
