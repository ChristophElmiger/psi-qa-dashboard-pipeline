{CORE_LONG}
SELECT
    day,
    tune_energy,
    param,
    median(value) AS value_median,
    avg(value)    AS value_mean,
    quantile_cont(value, 0.05) AS value_q05,
    quantile_cont(value, 0.95) AS value_q95,
    count(*)::INTEGER AS n
FROM long
GROUP BY day, tune_energy, param
ORDER BY tune_energy, day, param
