with
    source as (
        select * from {{ source('__SOURCE_NAME__', '__SOURCE_TABLE__') }}
        ),
    final as (
        select __FIELDS__
    from source
)
select * from final
