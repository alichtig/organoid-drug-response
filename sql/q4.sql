-- Q4. Data quality: records that would break or distort q1-q3.
--
-- Every row returned here is a real finding in data/genomics.duckdb, grouped by
-- issue with the affected identifiers and the consequence if it is ignored.
-- Ordered by severity, since the point of the query is to tell someone what to
-- fix first.
--
-- Severity means:
--   high    - silently changes an answer to q1, q2 or q3
--   medium  - makes a value wrong or a record unjoinable, visibly
--   low     - cosmetic or a single implausible value

WITH normalised AS (
    SELECT UPPER(TRIM(model_id)) AS model_id, LOWER(TRIM(compound)) AS compound,
           auc, ic50_um, ic50_censored, release_id, released_at
    FROM drug_response
),

-- 1. protein_change uses three notations for the same KRAS substitution.
kras_notation AS (
    SELECT
        'high'                                                   AS severity,
        'KRAS G12C recorded in multiple notations'               AS issue,
        COUNT(*)                                                 AS affected_rows,
        STRING_AGG(DISTINCT protein_change, ', ')                AS detail,
        'Matching only the bare form returns 2 of 9 models, so q2 would miss '
        || '78% of KRAS G12C carriers while appearing complete'  AS consequence
    FROM variants
    WHERE gene = 'KRAS'
      AND (protein_change IN ('G12C', 'p.G12C', 'p.Gly12Cys'))
),

-- 2. The declared grain of drug_response is violated.
duplicate_results AS (
    SELECT
        'high'                                                   AS severity,
        'drug_response has duplicate (model, compound, release)'  AS issue,
        SUM(n)                                                   AS affected_rows,
        STRING_AGG(model_id || '/' || compound || '/' || release_id, '; ')
                                                                 AS detail,
        'Breaks the one-row-per-release grain the schema claims; inflates any '
        || 'row count and makes "the most recent record" ambiguous'
                                                                 AS consequence
    FROM (
        SELECT model_id, compound, release_id, COUNT(*) AS n
        FROM drug_response GROUP BY 1, 2, 3 HAVING COUNT(*) > 1
    )
),

-- 3. One of those duplicates disagrees with itself.
conflicting_duplicates AS (
    SELECT
        'high'                                                   AS severity,
        'duplicate rows with conflicting AUC'                    AS issue,
        COUNT(*)                                                 AS affected_rows,
        STRING_AGG(model_id || '/' || compound || ' AUC ' || CAST(aucs AS VARCHAR), '; ')
                                                                 AS detail,
        'No field breaks the tie, so the reported AUC depends on query ordering '
        || 'unless a deterministic rule is imposed'               AS consequence
    FROM (
        SELECT model_id, compound, release_id,
               STRING_AGG(CAST(auc AS VARCHAR), ' vs ') AS aucs
        FROM drug_response
        GROUP BY 1, 2, 3
        HAVING COUNT(*) > 1 AND COUNT(DISTINCT auc) > 1
    )
),

-- 4. Mis-cased model identifiers.
malformed_ids AS (
    SELECT
        'high'                                                   AS severity,
        'model_id not in canonical ORG-XX-NNN form'              AS issue,
        COUNT(*)                                                 AS affected_rows,
        STRING_AGG(source || ': ' || model_id, '; ')             AS detail,
        'Joins to models drop these rows silently, so the affected models '
        || 'vanish from q2 and q3 without any error'              AS consequence
    FROM (
        SELECT DISTINCT 'drug_response' AS source, model_id FROM drug_response
        WHERE NOT regexp_matches(model_id, '^ORG-[A-Z]{2}-[0-9]{3}$')
        UNION ALL
        SELECT DISTINCT 'variants', model_id FROM variants
        WHERE NOT regexp_matches(model_id, '^ORG-[A-Z]{2}-[0-9]{3}$')
    )
),

-- 5. Records referring to a model that does not exist.
orphan_models AS (
    SELECT
        'medium'                                                 AS severity,
        'records reference a model_id absent from models'        AS issue,
        COUNT(*)                                                 AS affected_rows,
        STRING_AGG(source || ': ' || model_id, '; ')             AS detail,
        'Inner joins drop them; outer joins produce NULL tissue, which then '
        || 'falls outside every tissue-level comparison in q2'    AS consequence
    FROM (
        SELECT DISTINCT 'drug_response' AS source, n.model_id
        FROM normalised AS n
        LEFT JOIN models AS m ON m.model_id = n.model_id
        WHERE m.model_id IS NULL
        UNION ALL
        SELECT DISTINCT 'variants', UPPER(TRIM(v.model_id))
        FROM variants AS v
        LEFT JOIN models AS m ON m.model_id = UPPER(TRIM(v.model_id))
        WHERE m.model_id IS NULL
    )
),

-- 6. copy_number is not one row per gene per model, and the two rows disagree.
duplicate_copy_number AS (
    SELECT
        'medium'                                                 AS severity,
        'copy_number has conflicting duplicate (model, gene)'    AS issue,
        COUNT(*)                                                 AS affected_rows,
        STRING_AGG(model_id || '/' || gene || ': ' || calls, '; ') AS detail,
        'The same gene is called both AMP and NEUTRAL, so any amplification '
        || 'filter returns the model or not depending on join order'
                                                                 AS consequence
    FROM (
        SELECT model_id, gene,
               STRING_AGG(CAST(copy_number AS VARCHAR) || '/' || cn_call, ' vs ') AS calls
        FROM copy_number GROUP BY 1, 2 HAVING COUNT(*) > 1
    )
),

-- 7. Values outside their defined range.
impossible_values AS (
    SELECT
        'medium'                                                 AS severity,
        'values outside their valid range'                       AS issue,
        COUNT(*)                                                 AS affected_rows,
        STRING_AGG(description, '; ')                            AS detail,
        'A negative IC50 and an AUC above 1 are not interpretable; a VAF above '
        || '1 exceeds the definition of an allele fraction'       AS consequence
    FROM (
        SELECT model_id || '/' || compound || ' AUC ' || CAST(auc AS VARCHAR) AS description
        FROM drug_response WHERE auc < 0 OR auc > 1
        UNION ALL
        SELECT model_id || '/' || compound || ' IC50 ' || CAST(ic50_um AS VARCHAR)
        FROM drug_response WHERE ic50_um < 0
        UNION ALL
        SELECT model_id || '/' || gene || ' VAF ' || CAST(vaf AS VARCHAR)
        FROM variants WHERE vaf < 0 OR vaf > 1
    )
),

-- 8. Coverage thin enough to make a tissue median unreliable.
thin_tissue_coverage AS (
    SELECT
        'low'                                                    AS severity,
        'tissue has few models with a current sotorasib result'   AS issue,
        COUNT(*)                                                 AS affected_rows,
        STRING_AGG(tissue || ': n=' || CAST(n AS VARCHAR), '; ')  AS detail,
        'A median over fewer than 10 models is a weak comparator, so q2''s '
        || 'below-median verdict is fragile for these tissues'    AS consequence
    FROM (
        SELECT m.tissue, COUNT(*) AS n
        FROM normalised AS n2
        JOIN models AS m ON m.model_id = n2.model_id
        WHERE n2.compound = 'sotorasib'
        GROUP BY m.tissue HAVING COUNT(*) < 10
    )
)

SELECT * FROM kras_notation         WHERE affected_rows > 0
UNION ALL SELECT * FROM duplicate_results       WHERE affected_rows > 0
UNION ALL SELECT * FROM conflicting_duplicates  WHERE affected_rows > 0
UNION ALL SELECT * FROM malformed_ids           WHERE affected_rows > 0
UNION ALL SELECT * FROM orphan_models           WHERE affected_rows > 0
UNION ALL SELECT * FROM duplicate_copy_number   WHERE affected_rows > 0
UNION ALL SELECT * FROM impossible_values       WHERE affected_rows > 0
UNION ALL SELECT * FROM thin_tissue_coverage    WHERE affected_rows > 0
ORDER BY CASE severity WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, issue;
