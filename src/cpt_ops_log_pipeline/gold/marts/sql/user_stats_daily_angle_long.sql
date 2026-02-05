WITH base AS (
  SELECT
    day,
    gantry_angle,
    {METRIC_COLS}
  FROM read_parquet('{USER_STATS_FILE}')
  WHERE day >= '{DAY_START}'::DATE
    AND day <  '{DAY_END}'::DATE
    AND gantry_angle IS NOT NULL
),
long AS (
  SELECT
    day,
    gantry_angle,
    metric,
    value
  FROM base
  UNPIVOT(value FOR metric IN ({METRIC_COLS}))
  WHERE value IS NOT NULL
)
SELECT
  day,
  gantry_angle,
  metric,
  median(value) AS value_median,
  avg(value)    AS value_mean,
  count(*)::INTEGER AS n,
  CASE
    WHEN count(*) >= {MIN_N} THEN median(value)
    ELSE NULL
  END AS value_median_masked
FROM long
GROUP BY day, gantry_angle, metric
ORDER BY metric, gantry_angle, day
