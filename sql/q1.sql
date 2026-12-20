-- Q1. Current results: the most recent drug-response record per model x compound.
--
-- Three problems in `drug_response` have to be handled or this query is wrong:
--
-- 1. The table is NOT one row per model x compound per release, as the brief's
--    schema claims. Four (model, compound, release) triples appear twice.
--    Three of those pairs are exact duplicates; one -- ORG-LU-665 /
--    gemcitabine / R2026.3 -- carries two different AUC values (0.445 and
--    0.655) with everything else identical. No field in the data breaks that
--    tie, so this query picks deterministically (lowest AUC) and q4 reports the
--    conflict for a human to resolve. Picking deterministically matters more
--    than picking correctly here: an arbitrary choice that changes between runs
--    would make the whole results table unreproducible.
--
-- 2. `model_id` is not consistently cased. `org-cr-304` appears in
--    drug_response while the registry has `ORG-CR-304`. Left as-is, every
--    downstream join silently drops that model's results. IDs are normalised
--    with UPPER(TRIM(...)); q4 reports which rows needed it.
--
-- 3. ORG-LU-999 has results but no row in `models`. It survives this query --
--    it is a real drug-response record -- but will drop out of any query that
--    joins to `models`. q4 reports it.
--
-- Recency is taken from `released_at` rather than by sorting `release_id` as
-- text: the IDs happen to sort correctly today (R2026.1 < R2026.2 < R2026.3),
-- but a release numbered R2026.10 would sort before R2026.2 and quietly return
-- stale results.

WITH normalised AS (
    SELECT
        UPPER(TRIM(model_id))  AS model_id,
        LOWER(TRIM(compound))  AS compound,
        auc,
        ic50_um,
        ic50_censored,
        release_id,
        released_at
    FROM drug_response
)
SELECT
    model_id,
    compound,
    auc,
    ic50_um,
    ic50_censored,
    release_id,
    released_at
FROM normalised
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY model_id, compound
    ORDER BY released_at DESC, auc ASC, ic50_um ASC
) = 1
ORDER BY model_id, compound;
