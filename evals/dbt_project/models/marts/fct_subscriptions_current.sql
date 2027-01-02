{{ config(alias='subscriptions_current') }}
select
    s.subscription_id,
    s.customer_id,
    s.plan_id,
    s.status,
    s.status = 'active' as is_active,
    s.started_at,
    s.ended_at
from {{ ref('stg_subscriptions') }} as s final
inner join {{ ref('dim_customers') }} as c on c.customer_id = s.customer_id
where not s.is_deleted
