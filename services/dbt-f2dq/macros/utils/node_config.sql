{% macro f2dq_node_config(el, key, default=none) %}
    {# Read f2dq_<key> from node config, then config.meta / node.meta. #}
    {% set k = 'f2dq_' ~ key %}
    {% if el.config is mapping and el.config.get(k) is not none %}
        {{ return(el.config.get(k)) }}
    {% endif %}
    {% set conf_meta = el.config.get('meta', {}) if el.config is mapping else {} %}
    {% if conf_meta is mapping and conf_meta.get(k) is not none %}
        {{ return(conf_meta.get(k)) }}
    {% endif %}
    {% set node_meta = el.get('meta', {}) if el is mapping else {} %}
    {% if node_meta is mapping and node_meta.get(k) is not none %}
        {{ return(node_meta.get(k)) }}
    {% endif %}
    {{ return(default) }}
{% endmacro %}
