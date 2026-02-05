-- Inputs:
--   {SILVER}/BTVS_*.parquet
-- Output:
--   {OUT}/btvs_ama_mart.parquet

-- Base rows (cluster-friendly order)
CREATE OR REPLACE TABLE btvs_base AS
SELECT
  CAST(timestamp AS TIMESTAMPTZ)           AS ts,
  DATE_TRUNC('day', timestamp)::DATE       AS day,
  ROUND(tune_energy)::INT                  AS tune_energy,
  AMA1, AMA2, AMA3
FROM read_parquet('{SILVER}/BTVS_*.parquet')
WHERE timestamp IS NOT NULL
  AND tune_energy IS NOT NULL
  {WHERE_RECENT}
ORDER BY tune_energy, ts;

-- Per-day robust bands (per energy)
CREATE OR REPLACE TABLE _btvs_ama_daily AS
SELECT
  day,
  tune_energy,
  quantile_cont(AMA1, 0.01) AS AMA1_q01,
  quantile_cont(AMA1, 0.99) AS AMA1_q99,
  quantile_cont(AMA2, 0.01) AS AMA2_q01,
  quantile_cont(AMA2, 0.99) AS AMA2_q99,
  quantile_cont(AMA3, 0.01) AS AMA3_q01,
  quantile_cont(AMA3, 0.99) AS AMA3_q99
FROM btvs_base
GROUP BY day, tune_energy;

-- 7-day rolling mean/std over calendar days (per energy)
CREATE OR REPLACE TABLE _btvs_ama_roll AS
WITH day_agg AS (
  SELECT
    day,
    tune_energy,
    avg(AMA1) AS AMA1_day_mean,
    stddev_pop(AMA1) AS AMA1_day_std,
    avg(AMA2) AS AMA2_day_mean,
    stddev_pop(AMA2) AS AMA2_day_std,
    avg(AMA3) AS AMA3_day_mean,
    stddev_pop(AMA3) AS AMA3_day_std
  FROM btvs_base
  GROUP BY day, tune_energy
)
SELECT
  day,
  tune_energy,
  -- AMA1
  avg(AMA1_day_mean) OVER (
    PARTITION BY tune_energy ORDER BY day
    RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW
  ) AS AMA1_roll_mean_7d,
  avg(AMA1_day_std)  OVER (
    PARTITION BY tune_energy ORDER BY day
    RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW
  ) AS AMA1_roll_std_7d,
  -- AMA2
  avg(AMA2_day_mean) OVER (
    PARTITION BY tune_energy ORDER BY day
    RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW
  ) AS AMA2_roll_mean_7d,
  avg(AMA2_day_std)  OVER (
    PARTITION BY tune_energy ORDER BY day
    RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW
  ) AS AMA2_roll_std_7d,
  -- AMA3
  avg(AMA3_day_mean) OVER (
    PARTITION BY tune_energy ORDER BY day
    RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW
  ) AS AMA3_roll_mean_7d,
  avg(AMA3_day_std)  OVER (
    PARTITION BY tune_energy ORDER BY day
    RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW
  ) AS AMA3_roll_std_7d
FROM day_agg;

-- Final mart (wide; ready for fast filtering)
CREATE OR REPLACE TABLE btvs_ama_mart AS
SELECT
  b.ts AS timestamp,
  b.day,
  b.tune_energy,
  b.AMA1, b.AMA2, b.AMA3,
  d.AMA1_q01, d.AMA1_q99,
  d.AMA2_q01, d.AMA2_q99,
  d.AMA3_q01, d.AMA3_q99,
  r.AMA1_roll_mean_7d, r.AMA1_roll_std_7d,
  r.AMA2_roll_mean_7d, r.AMA2_roll_std_7d,
  r.AMA3_roll_mean_7d, r.AMA3_roll_std_7d
FROM btvs_base b
LEFT JOIN _btvs_ama_daily d USING (day, tune_energy)
LEFT JOIN _btvs_ama_roll  r USING (day, tune_energy)
ORDER BY tune_energy, timestamp;

-- Persist to Parquet (ZSTD)
COPY (SELECT * FROM btvs_ama_mart)
TO '{OUT}/btvs_ama_mart.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
