WITH
ms AS (
  SELECT
    CAST(date_trunc('day', timezone('{TZ}', timestamp)) AS DATE) AS day,
    patient_id,
    fraction,
    pt_corr,
    m1_total_dose,
    m2_total_dose,
    m1_dose_dev_mu,
    m2_dose_dev_mu,
    m1_mean_dev_mu,
    m2_mean_dev_mu,
    m1_mean_dev_pct,
    m2_mean_dev_pct
  FROM read_parquet('{MS_GLOB}')
  WHERE timestamp >= '{TS_START}'::TIMESTAMPTZ
    AND timestamp <  '{TS_END}'::TIMESTAMPTZ
),
pr AS (
  SELECT
    CAST(date_trunc('day', timezone('{TZ}', timestamp)) AS DATE) AS day,
    patient_id,
    fraction,
    field,
    u_mean_unweighted,
    u_std_unweighted,
    t_mean_unweighted,
    t_std_unweighted,
    u_mean_weighted,
    u_std_weighted,
    t_mean_weighted,
    t_std_weighted
  FROM read_parquet('{PR_GLOB}')
  WHERE timestamp >= '{TS_START}'::TIMESTAMPTZ
    AND timestamp <  '{TS_END}'::TIMESTAMPTZ
),
fp AS (
  SELECT
    CAST(date_trunc('day', timezone('{TZ}', timestamp)) AS DATE) AS day,
    patient_id,
    fraction,
    field,
    gantry_angle,
    num_spots,
    min_beam_energy,
    max_beam_energy,
    u_scanning_range,
    t_scanning_range
  FROM read_parquet('{FP_GLOB}')
  WHERE timestamp >= '{TS_START}'::TIMESTAMPTZ
    AND timestamp <  '{TS_END}'::TIMESTAMPTZ
)
SELECT
  fp.day,
  fp.patient_id,
  fp.fraction,
  fp.field,

  fp.gantry_angle,
  fp.num_spots,
  fp.min_beam_energy,
  fp.max_beam_energy,
  fp.u_scanning_range,
  fp.t_scanning_range,

  pr.u_mean_unweighted,
  pr.u_std_unweighted,
  pr.t_mean_unweighted,
  pr.t_std_unweighted,
  pr.u_mean_weighted,
  pr.u_std_weighted,
  pr.t_mean_weighted,
  pr.t_std_weighted,

  ms.pt_corr,
  ms.m1_total_dose,
  ms.m2_total_dose,
  ms.m1_dose_dev_mu,
  ms.m2_dose_dev_mu,
  ms.m1_mean_dev_mu,
  ms.m2_mean_dev_mu,
  ms.m1_mean_dev_pct,
  ms.m2_mean_dev_pct
FROM fp
LEFT JOIN pr
  ON fp.day = pr.day
 AND fp.patient_id = pr.patient_id
 AND fp.fraction = pr.fraction
 AND fp.field = pr.field
LEFT JOIN ms
  ON fp.day = ms.day
 AND fp.patient_id = ms.patient_id
 AND fp.fraction = ms.fraction
