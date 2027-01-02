{{ config(alias='refunds') }}
select refund_id, invoice_id, refunded_at, amount_cents
from {{ source('raw', 'refunds') }}
