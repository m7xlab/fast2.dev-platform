{% macro split_and_return_nth_value(column_name, delimiter, ordinal) -%}
    {{ adapter.dispatch('split_and_return_nth_value', 'f2dq')(column_name, delimiter, ordinal) }}
{%- endmacro %}

{% macro default__split_and_return_nth_value(column_name, delimiter, ordinal) -%}
    split_part({{ f2dq.clean_blacklist(column_name, ['"', '`'], '') }}, '{{ delimiter }}', {{ ordinal }})
{%- endmacro %}