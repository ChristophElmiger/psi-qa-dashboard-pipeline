WITH core AS (
    SELECT
        timestamp,
        tune_id,
        abs(tune_id) AS tune_id_abs,
        CAST(floor(abs(tune_id) / 1000) AS INTEGER) AS tune_energy,
        CASE WHEN tune_id >= 0 THEN 1 ELSE -1 END AS sign,
        CAST(date_trunc('day', timezone('{TZ}', timestamp)) AS DATE) AS day,
        {PARAM_LIST}
    FROM read_parquet('{SRC}')
    WHERE timestamp >= '{TS_START}'::TIMESTAMPTZ
      AND timestamp <  '{TS_END}'::TIMESTAMPTZ
      AND {VALID_PREDICATE}
),
long AS (
    SELECT
        day,
        tune_id,
        tune_id_abs,
        tune_energy,
        sign,
        param,
        value
    FROM core
    UNPIVOT(value FOR param IN ({PARAM_LIST}))
    WHERE value IS NOT NULL
)
