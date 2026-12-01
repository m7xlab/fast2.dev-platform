{{
    config(
        materialized='table',
    )
}}

{{ f2dq.empty_last_table_samples() }}