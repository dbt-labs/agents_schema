{{ config(alias='support_tickets') }}
select ticket_id, customer_id, opened_at, closed_at, priority, status, channel, is_internal
from {{ source('raw', 'support_tickets') }}
