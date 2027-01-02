{{ config(alias='customers') }}
select customer_id, customer_name, segment, country, created_at
from {{ ref('stg_customers') }}
where not is_test and not is_deleted
