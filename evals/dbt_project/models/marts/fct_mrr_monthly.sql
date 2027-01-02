{{ config(alias='mrr_monthly') }}
with months as (
    select
        addMonths(toDate('2023-01-01'), number) as month_start,
        addDays(addMonths(toDate('2023-01-01'), number + 1), -1) as month_end
    from numbers(60)
    where addMonths(toDate('2023-01-01'), number) <= toDate('{{ var("as_of") }}')
)
select
    m.month_start,
    s.customer_id,
    sum(p.monthly_price_cents) as mrr_cents
from months as m
inner join {{ ref('fct_subscriptions_current') }} as s
    on s.started_at <= m.month_end and (s.ended_at is null or s.ended_at > m.month_end)
inner join {{ ref('dim_plans') }} as p on p.plan_id = s.plan_id
group by m.month_start, s.customer_id
