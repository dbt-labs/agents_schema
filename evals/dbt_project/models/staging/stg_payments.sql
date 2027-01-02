{{ config(alias='payments') }}
select payment_id, invoice_id, paid_at, amount_cents, method
from {{ source('raw', 'payments') }}
