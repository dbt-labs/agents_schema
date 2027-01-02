{{ config(alias='invoices') }}
with refunds as (
    select invoice_id, sum(amount_cents) as refund_cents
    from {{ ref('stg_refunds') }}
    group by invoice_id
)
select
    i.invoice_id as invoice_id,
    i.customer_id as customer_id,
    i.subscription_id,
    i.issued_at,
    toYear(addMonths(i.issued_at, 11)) as fiscal_year,
    i.amount_gross_cents as gross_amount_cents,
    i.discount_cents,
    ifNull(r.refund_cents, 0) as refund_cents,
    i.amount_gross_cents - i.discount_cents - ifNull(r.refund_cents, 0) as net_revenue_cents,
    i.status
from {{ ref('stg_invoices') }} as i
inner join {{ ref('dim_customers') }} as c on c.customer_id = i.customer_id
left join refunds as r on r.invoice_id = i.invoice_id
where i.status != 'void' and not i.is_deleted
