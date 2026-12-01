{{ config(materialized='view', enabled=var('enable_gcp_billing_export'), tags=['bigquery_usage', 'billing']) }}
-- Billing export limited to the monitored projects (var billing_export_project_ids).
-- The package billing models read this view too (gcp_billing_export_* vars point here).
{%- set project_ids = var('billing_export_project_ids', []) %}
select *
from {{ source('billing_export', 'gcp_billing_export') }}
{%- if project_ids %}
where project.id in ({% for p in project_ids %}'{{ p }}'{% if not loop.last %}, {% endif %}{% endfor %})
{%- endif %}
