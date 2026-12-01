{{
    config(
        materialized='incremental',
        on_schema_change='sync_all_columns',
    )
}}

{{ f2dq.empty_table_generic(f2dq.test_history_columns()) }}
