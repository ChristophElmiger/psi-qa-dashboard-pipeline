-- BTVS L/R pairs (daily medians)
--
-- Output columns:
--   day, tune_energy, pair, left_col, right_col,
--   left_median, right_median, delta_median, n
--
-- Placeholders rendered by the mart orchestrator:
--   {SILVER}       : silver directory (POSIX path)
--   {WHERE_RECENT} : optional time filter (includes leading AND) from render_sql_safe()
--   {VALID_SQL}    : validity predicate

WITH src AS (
    SELECT
        date_trunc('day', timestamp)::DATE AS day,
        CAST(round(tune_energy) AS INTEGER) AS tune_energy,
        timestamp,
        is_valid,
        FMA1xL,
        FMA1xR,
        DMAD1L,
        DMAD1R
    FROM read_parquet('{SILVER}/BTVS_*_summary_f3.parquet')
    WHERE 1=1
      {WHERE_RECENT}
      AND ({VALID_SQL})
),
long AS (
    SELECT
        day,
        tune_energy,
        'FMA1x' AS pair,
        'FMA1xL' AS left_col,
        'FMA1xR' AS right_col,
        CAST(FMA1xL AS DOUBLE) AS left_val,
        CAST(FMA1xR AS DOUBLE) AS right_val
    FROM src

    UNION ALL

    SELECT
        day,
        tune_energy,
        'DMAD1' AS pair,
        'DMAD1L' AS left_col,
        'DMAD1R' AS right_col,
        CAST(DMAD1L AS DOUBLE) AS left_val,
        CAST(DMAD1R AS DOUBLE) AS right_val
    FROM src
)
SELECT
    day,
    tune_energy,
    pair,
    left_col,
    right_col,
    median(left_val) AS left_median,
    median(right_val) AS right_median,
    median(left_val) - median(right_val) AS delta_median,
    count(left_val) AS n
FROM long
GROUP BY
    day,
    tune_energy,
    pair,
    left_col,
    right_col
ORDER BY
    pair,
    tune_energy,
    day
