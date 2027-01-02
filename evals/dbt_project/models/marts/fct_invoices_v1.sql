{{ config(alias='invoices_v1') }}
select
    invoice_id,
    customer_id,
    issued_at,
    amount_gross_cents - discount_cents as net_amount_cents,
    status
from {{ ref('stg_invoices') }}
where not is_deleted
