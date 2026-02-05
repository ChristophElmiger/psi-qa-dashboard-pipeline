-- Input:  {SILVER}/BTVS_*_summary_f3.parquet
-- Output: {OUT}/btvs_fma_pairs_mart.parquet
-- NOTE: stand-in NaNs already handled in SILVER → no extra cleaning here.

CREATE OR REPLACE TABLE btvs_fma_pairs_mart AS
SELECT
  CAST(timestamp AS TIMESTAMPTZ) AS timestamp,
  CAST(FMA1xL AS DOUBLE) AS FMA1xL,
  CAST(FMA1xR AS DOUBLE) AS FMA1xR,
  CAST(DMAD1L AS DOUBLE) AS DMAD1L,
  CAST(DMAD1R AS DOUBLE) AS DMAD1R
FROM read_parquet('{SILVER}/BTVS_*_summary_f3.parquet')
WHERE timestamp IS NOT NULL
  {WHERE_RECENT}
ORDER BY timestamp;

COPY (SELECT * FROM btvs_fma_pairs_mart)
TO '{OUT}/btvs_fma_pairs_mart.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
