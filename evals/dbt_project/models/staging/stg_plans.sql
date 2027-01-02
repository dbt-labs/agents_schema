{{ config(alias='plans') }}
select plan_id, name as plan_name, tier, monthly_price_cents
from {{ source('raw', 'plans') }}
