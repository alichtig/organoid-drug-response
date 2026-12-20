-- Q3. Per compound: models tested, models with a censored IC50, and median AUC.
--
-- "Make sure every model counts once" is the whole difficulty. Two things would
-- otherwise double-count:
--
-- 1. A model appears in up to three releases, so counting rows counts the same
--    model up to three times. This query counts over current results only (the
--    q1 logic), so each model contributes one row per compound.
-- 2. Four (model, compound, release) triples are duplicated in the source, one
--    of them with conflicting AUC values. The same deduplication handles both.
--
-- COUNT(DISTINCT model_id) is used rather than COUNT(*) as a second guard, so
-- the counts stay correct even if the deduplication above were removed.
--
-- `models_censored` counts models whose *current* IC50 is censored, i.e. where
-- the reported IC50 is a bound rather than a determined value. A high
-- proportion means the compound's potency was never established within the
-- tested range for most models, which changes how the median AUC should be
-- read -- so it is reported alongside, not separately.

WITH current_results AS (
    SELECT
        UPPER(TRIM(model_id)) AS model_id,
        LOWER(TRIM(compound)) AS compound,
        auc,
        ic50_um,
        ic50_censored
    FROM drug_response
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY UPPER(TRIM(model_id)), LOWER(TRIM(compound))
        ORDER BY released_at DESC, auc ASC, ic50_um ASC
    ) = 1
)
SELECT
    compound,
    COUNT(DISTINCT model_id)                                        AS models_tested,
    COUNT(DISTINCT CASE WHEN ic50_censored THEN model_id END)       AS models_censored_ic50,
    ROUND(
        100.0 * COUNT(DISTINCT CASE WHEN ic50_censored THEN model_id END)
        / NULLIF(COUNT(DISTINCT model_id), 0), 1)                   AS percent_censored,
    ROUND(MEDIAN(auc), 4)                                           AS median_auc,
    ROUND(MIN(auc), 4)                                              AS min_auc,
    ROUND(MAX(auc), 4)                                              AS max_auc
FROM current_results
GROUP BY compound
ORDER BY median_auc;
