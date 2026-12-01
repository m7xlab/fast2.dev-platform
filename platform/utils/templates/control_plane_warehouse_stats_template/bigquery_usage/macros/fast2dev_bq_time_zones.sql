{#- Time zones every fast2dev_bq_* mart is reported in: Google billing time (Pacific)
    plus the customer's report time zone (var report_time_zone). -#}
{% macro fast2dev_bq_time_zones() %}
    {%- set tz = var('report_time_zone', 'UTC') -%}
    {%- set label = var('report_time_zone_label', '') or tz -%}
    unnest([
        struct('America/Los_Angeles' as time_zone, 'Billing (Pacific)' as time_zone_label)
        {%- if tz != 'America/Los_Angeles' %},
        struct('{{ tz }}' as time_zone, '{{ label }}' as time_zone_label)
        {%- endif %}
    ])
{% endmacro %}
