WITH
  mx AS (
    SELECT greatest(
      (SELECT max(timestamp) FROM read_parquet('{MS_GLOB}')),
      (SELECT max(timestamp) FROM read_parquet('{PR_GLOB}')),
      (SELECT max(timestamp) FROM read_parquet('{FP_GLOB}'))
    ) AS mx
  ),
  mn AS (
    SELECT least(
      (SELECT min(timestamp) FROM read_parquet('{MS_GLOB}')),
      (SELECT min(timestamp) FROM read_parquet('{PR_GLOB}')),
      (SELECT min(timestamp) FROM read_parquet('{FP_GLOB}'))
    ) AS mn
  )
SELECT mn.mn AS mn, mx.mx AS mx
FROM mn, mx
