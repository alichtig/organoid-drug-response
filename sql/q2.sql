-- Q2. Models carrying KRAS G12C at VAF >= 0.10, and which of those have a
--     sotorasib AUC below the median sotorasib AUC for their own tissue.
--     Current results only.
--
-- The hard part is finding the variant at all. `protein_change` uses three
-- different notations for the same substitution:
--
--     G12C          2 models   (bare, no prefix)
--     p.G12C        6 models   (HGVS one-letter)
--     p.Gly12Cys    1 model    (HGVS three-letter)
--
-- Matching only 'G12C' returns 2 of the 9 -- it would miss 78% of the answer
-- while looking like a complete result. The match below accepts all three
-- forms explicitly rather than with a loose LIKE '%G12C%', which would also
-- match a hypothetical p.G12Cfs or p.AG12C.
--
-- `org-pa-553` carries p.G12C at VAF 0.406 and is one of the mis-cased IDs
-- from q1, so it only appears here because the ID is normalised before joining.
--
-- "Below the median for their tissue" is computed over every model of that
-- tissue with a current sotorasib result, not only the G12C-positive ones:
-- the comparison is against the tissue as a whole, which is what makes a
-- below-median result informative.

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
),
sotorasib AS (
    SELECT model_id, auc, ic50_um, ic50_censored
    FROM current_results
    WHERE compound = 'sotorasib'
),
tissue_median AS (
    SELECT
        m.tissue,
        MEDIAN(s.auc)   AS median_tissue_auc,   -- BigQuery: PERCENTILE_CONT
        COUNT(*)        AS models_in_tissue
    FROM sotorasib AS s
    JOIN models AS m ON m.model_id = s.model_id
    GROUP BY m.tissue
),
g12c AS (
    SELECT
        UPPER(TRIM(model_id)) AS model_id,
        protein_change,
        vaf
    FROM variants
    WHERE gene = 'KRAS'
      AND protein_change IN ('G12C', 'p.G12C', 'p.Gly12Cys')
      AND vaf >= 0.10
)
SELECT
    g.model_id,
    m.tissue,
    m.diagnosis,
    g.protein_change            AS kras_notation_as_recorded,
    g.vaf,
    s.auc                       AS sotorasib_auc,
    s.ic50_um                   AS sotorasib_ic50_um,
    s.ic50_censored             AS sotorasib_ic50_censored,
    t.median_tissue_auc,
    t.models_in_tissue,
    CASE
        WHEN s.auc IS NULL                    THEN 'no current sotorasib result'
        WHEN s.auc < t.median_tissue_auc      THEN 'below tissue median'
        ELSE                                       'at or above tissue median'
    END                         AS sotorasib_vs_tissue
FROM g12c AS g
LEFT JOIN models        AS m ON m.model_id = g.model_id
LEFT JOIN sotorasib     AS s ON s.model_id = g.model_id
LEFT JOIN tissue_median AS t ON t.tissue   = m.tissue
ORDER BY sotorasib_vs_tissue, g.vaf DESC;
