WITH hyster AS (
    {HYSTERESIS_TUNE_DAILY}
)
SELECT
    day,
    param,
    sum(diff) AS diff_sum,
    avg(diff) AS diff_mean,
    avg(abs(diff)) AS diff_abs_mean,
    sqrt(avg(diff * diff)) AS diff_rms,
    max(abs(diff)) AS diff_max_abs,
    count(*)::INTEGER AS n_tunes
FROM hyster
GROUP BY day, param
ORDER BY day, param
