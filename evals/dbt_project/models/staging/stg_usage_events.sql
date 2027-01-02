{{ config(alias='usage_events') }}
select event_id, customer_id, occurred_at, units, event_type
from {{ source('raw', 'usage_events') }}
