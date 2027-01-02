{{ config(alias='support_tickets') }}
select
    t.ticket_id,
    t.customer_id,
    t.opened_at,
    t.closed_at,
    dateDiff('hour', t.opened_at, t.closed_at) as resolution_hours,
    t.priority,
    t.status,
    t.channel
from {{ ref('stg_support_tickets') }} as t
inner join {{ ref('dim_customers') }} as c on c.customer_id = t.customer_id
where not t.is_internal
