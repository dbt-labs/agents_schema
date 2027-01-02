{{ config(alias='usage_daily') }}
select
    e.customer_id,
    toDate(e.occurred_at) as usage_date,
    sum(e.units) as units
from {{ ref('stg_usage_events') }} as e
inner join {{ ref('dim_customers') }} as c on c.customer_id = e.customer_id
where e.event_type != 'healthcheck'
group by e.customer_id, usage_date
