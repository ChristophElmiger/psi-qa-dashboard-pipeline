{CORE_LONG}
SELECT
    day,
    tune_id_abs AS tune_id,
    tune_energy,
    median(value) FILTER (WHERE sign = 1)  AS pos,
    median(value) FILTER (WHERE sign = -1) AS neg,
    (median(value) FILTER (WHERE sign = 1) - median(value) FILTER (WHERE sign = -1)) AS diff,
    param
FROM long
GROUP BY day, tune_id_abs, tune_energy, param
HAVING pos IS NOT NULL AND neg IS NOT NULL
