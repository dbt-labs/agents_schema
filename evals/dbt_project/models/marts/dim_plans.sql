{{ config(alias='plans') }}
select plan_id, plan_name, tier, monthly_price_cents
from {{ ref('stg_plans') }}
