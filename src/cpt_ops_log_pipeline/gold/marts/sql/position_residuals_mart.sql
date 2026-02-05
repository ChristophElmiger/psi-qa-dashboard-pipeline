-- Inputs:
--   {SILVER}/Position_residuals_*.parquet
--   {SILVER}/Field_parameters_*.parquet
-- Output:
--   {OUT}/position_residuals_mart.parquet
--
-- Keys used for the join:
--   timestamp, patient_id, fraction, field
--
-- Notes:
-- - Residual metrics: treat sentinel values 99999 / 999999 as NULL.
-- - Gantry angle is averaged per key to ensure a many-to-one join target.

-- Base: Position residuals (cleaned + narrowed)
CREATE OR REPLACE TABLE pos_base AS
SELECT
  CAST(timestamp AS TIMESTAMPTZ)                    AS ts,
  patient_id,
  CAST(fraction AS INT)                             AS fraction,
  field,
  -- clean sentinels and cast to DOUBLE
  CAST(CASE WHEN u_mean_unweighted IN (99999, 999999) THEN NULL ELSE u_mean_unweighted END AS DOUBLE) AS u_mean_unweighted,
  CAST(CASE WHEN u_mean_weighted   IN (99999, 999999) THEN NULL ELSE u_mean_weighted   END AS DOUBLE) AS u_mean_weighted,
  CAST(CASE WHEN t_mean_unweighted IN (99999, 999999) THEN NULL ELSE t_mean_unweighted END AS DOUBLE) AS t_mean_unweighted,
  CAST(CASE WHEN t_mean_weighted   IN (99999, 999999) THEN NULL ELSE t_mean_weighted   END AS DOUBLE) AS t_mean_weighted
FROM read_parquet('{SILVER}/Position_residuals_*.parquet')
WHERE timestamp IS NOT NULL
  AND patient_id IS NOT NULL
  AND fraction IS NOT NULL
  AND field IS NOT NULL
  {WHERE_RECENT}
;

-- Field parameters aggregated to one row per key (many-to-one)
CREATE OR REPLACE TABLE fp_agg AS
SELECT
  CAST(timestamp AS TIMESTAMPTZ) AS ts,
  patient_id,
  CAST(fraction AS INT)          AS fraction,
  field,
  -- round then store as SMALLINT (int16)
  MIN(CAST(ROUND(CAST(gantry_angle AS DOUBLE)) AS SMALLINT)) AS gantry_angle
FROM read_parquet('{SILVER}/Field_parameters_*.parquet')
WHERE timestamp IS NOT NULL
  AND patient_id IS NOT NULL
  AND fraction IS NOT NULL
  AND field IS NOT NULL
GROUP BY ts, patient_id, fraction, field;

-- Final mart
CREATE OR REPLACE TABLE position_residuals_mart AS
SELECT
  p.ts AS timestamp,
  f.gantry_angle,
  p.u_mean_unweighted,
  p.u_mean_weighted,
  p.t_mean_unweighted,
  p.t_mean_weighted
FROM pos_base p
LEFT JOIN fp_agg f
  USING (ts, patient_id, fraction, field)
ORDER BY timestamp
;

-- Persist to Parquet (ZSTD)
COPY (SELECT * FROM position_residuals_mart)
TO '{OUT}/position_residuals_mart.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
