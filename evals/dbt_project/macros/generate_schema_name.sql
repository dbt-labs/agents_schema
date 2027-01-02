{# Use the configured schema as the ClickHouse database name as-is, with no target-schema prefix, so the
   physical tables are exactly `staging.*` and `analytics.*`. #}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}{{ target.schema }}{%- else -%}{{ custom_schema_name | trim }}{%- endif -%}
{%- endmacro %}
