{{ config(alias='customers') }}
select
    customer_id,
    name as customer_name,
    segment,
    country,
    is_test,
    created_at,
    _fivetran_deleted as is_deleted
from {{ source('raw', 'customers') }}
