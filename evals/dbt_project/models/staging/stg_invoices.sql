{{ config(alias='invoices') }}
select
    invoice_id,
    customer_id,
    subscription_id,
    issued_at,
    amount_gross_cents,
    discount_cents,
    status,
    _fivetran_deleted as is_deleted
from {{ source('raw', 'invoices') }}
