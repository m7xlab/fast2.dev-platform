
{%- macro quote_string(str) %}
    {{ adapter.dispatch('quote_string', 'f2dq')(str) }}
{% endmacro %}

{%- macro default__quote_string(str) %}
    $${{ str }}$$
{% endmacro %}


{%- macro quote_new_line() %}{{ adapter.dispatch('quote_new_line', 'f2dq')() }}{% endmacro %}

{%- macro default__quote_new_line() %}'\134\134n'{% endmacro %}