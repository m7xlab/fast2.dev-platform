
{% macro escape_seq_for_json(chr) %}{{adapter.dispatch('escape_seq_for_json', 'f2dq')(chr)}}{% endmacro %}

{% macro default__escape_seq_for_json(chr) %}'\\\{{chr}}'{% endmacro %}