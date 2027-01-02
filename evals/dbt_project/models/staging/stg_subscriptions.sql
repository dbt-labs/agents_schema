{{ config(alias='subscriptions', engine='ReplacingMergeTree(_version)', order_by='subscription_id') }}
select
    subscription_id,
    customer_id,
    plan_id,
    status,
    started_at,
    ended_at,
    _fivetran_deleted as is_deleted,
    _version
from {{ source('raw', 'subscriptions') }}
