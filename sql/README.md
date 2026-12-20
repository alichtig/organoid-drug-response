# Challenge 2 — Genomics and drug-response SQL

Four queries against `data/genomics.duckdb`, run with:

```bash
docker compose run --rm sql        # writes outputs/sql/q1.csv .. q4.csv
```

or locally with `python -m sql.run_queries`. The database is opened
**read-only** so the packet file stays byte-identical for
`shasum -a 256 -c data/MANIFEST.sha256` (see `DECISIONS.md` A14).

Explore the data before trusting any of these: the brief's schema description
is not what the tables actually contain, and the gap between the two changes
answers. Findings are in `q4.sql` and summarised below.

---

## q1 — Current results

**Result:** 515 rows, one per model × compound, from 736 source rows.

For each model × compound, the record from the most recent release in which
that pair appears. Three problems had to be handled:

- **The declared grain is wrong.** `drug_response` is described as one row per
  model × compound per release, but four such triples appear twice. Three are
  exact duplicates; `ORG-LU-665 / gemcitabine / R2026.3` carries **two
  different AUC values** (0.445 and 0.655) with every other field identical.
  Nothing in the data breaks that tie, so the query picks deterministically
  (lowest AUC) and q4 reports the conflict. Determinism matters more than
  correctness here: an arbitrary pick that varies between runs would make the
  whole results table unreproducible.
- **`model_id` casing is inconsistent.** `org-cr-304` appears in
  `drug_response`. Left alone, every join to `models` silently drops it.
  Normalised with `UPPER(TRIM(...))`.
- **Recency comes from `released_at`, not from sorting `release_id` as text.**
  The IDs happen to sort correctly today, but a release numbered `R2026.10`
  would sort before `R2026.2` and quietly return stale results.

---

## q2 — Targeted therapy response

**Result:** 8 models carry KRAS G12C at VAF ≥ 0.10; **6 of those 8** have a
sotorasib AUC below the median for their tissue.

This is the query where exploring first mattered most. `protein_change`
records the same substitution three ways:

| Notation | Models |
|---|---|
| `G12C` | 2 |
| `p.G12C` | 6 |
| `p.Gly12Cys` | 1 |

Matching only `protein_change = 'G12C'` returns 2 of the 9 — and the failure is
worse than losing rows, because **it inverts the conclusion**:

| | Models | Below tissue median | Reads as |
|---|---|---|---|
| Naive `= 'G12C'` | 2 | 0 | G12C does *not* predict sotorasib sensitivity |
| All three notations | 8 | 6 | G12C *does* predict sotorasib sensitivity |

The two models stored in the bare notation happen to be the two
non-responders. A query that looked correct, ran without error and returned
plausible rows would have supported exactly the wrong scientific claim.

The three forms are matched explicitly rather than with `LIKE '%G12C%'`, which
would also catch a hypothetical `p.G12Cfs` (a frameshift, not this variant) or
`p.AG12C`. `org-pa-553` carries `p.G12C` at VAF 0.406 and appears only because
the ID is normalised before joining.

The tissue median is computed over every model of that tissue with a current
sotorasib result, not only the G12C-positive ones — the comparison is against
the tissue as a whole, which is what makes "below median" informative. Breast
(n=4) and Ovary (n=5) have thin coverage, so a median there is a weak
comparator; q4 flags this, and no G12C carrier falls in either tissue, so it
does not affect this result.

---

## q3 — Compound summary

**Result:** 10 compounds, 49–53 models each.

Models tested, models with a censored IC50, and median AUC per compound.
"Every model counts once" is the whole difficulty: a model appears in up to
three releases, and four triples are duplicated at source. Both are handled by
building on the q1 deduplication, with `COUNT(DISTINCT model_id)` as a second
guard so the counts stay right even if that deduplication were removed.

The censored proportion is reported alongside the median AUC rather than
separately, because it changes how the median should be read:

| Compound | Models | Censored IC50 | Median AUC |
|---|---|---|---|
| gemcitabine | 49 | 0% | 0.440 |
| paclitaxel | 51 | 0% | 0.526 |
| trametinib | 53 | 0% | 0.579 |
| oxaliplatin | 53 | 0% | 0.606 |
| 5-fluorouracil | 51 | 0% | 0.611 |
| alpelisib | 53 | 26% | 0.748 |
| olaparib | 52 | 64% | 0.804 |
| adagrasib | 53 | 79% | 0.840 |
| sotorasib | 49 | 76% | 0.843 |
| osimertinib | 51 | 77% | 0.847 |

The split is sharp and biologically sensible: the five cytotoxics have no
censored IC50s and low AUCs — they kill most organoids. The targeted agents
(osimertinib, sotorasib, adagrasib, olaparib) are censored in 64–79% of models,
because they only work where the matching alteration is present. A median AUC
of 0.843 for sotorasib is not "sotorasib is weak"; it is "sotorasib does
nothing in the three quarters of models that are not KRAS G12C", which is
exactly what q2 shows from the other direction.

---

## q4 — Data quality

**Result:** 8 issue groups. Every one is a real finding in this database,
ordered by whether it changes an answer above.

| Severity | Issue | Affected |
|---|---|---|
| high | KRAS G12C in three notations | 9 variant rows |
| high | `drug_response` duplicate (model, compound, release) | 8 rows / 4 triples |
| high | duplicate rows with conflicting AUC | ORG-LU-665 / gemcitabine |
| high | `model_id` not in canonical form | `org-cr-304`, `org-pa-553` |
| medium | `copy_number` conflicting duplicate | ORG-LU-876 / ERBB2: 17/AMP vs 2/NEUTRAL |
| medium | record references a non-existent model | `ORG-LU-999` |
| medium | values outside their valid range | AUC 1.12, IC50 −0.5, VAF 1.3 |
| low | thin tissue coverage for a median | Breast n=4, Ovary n=5 |

Two are worth singling out. **ORG-LU-876 / ERBB2** is called both `AMP`
(copy number 17) and `NEUTRAL` (copy number 2) — an amplification filter
returns this model or not depending on join order, which is the kind of
irreproducibility that is very hard to notice downstream. And **ORG-LU-999**
has drug-response results but no row in `models`, so it survives q1 and then
disappears from q2 and q3 the moment tissue is needed, without any error.

The out-of-range values are each a single row: an AUC of 1.12 where the column
is bounded at 1, an IC50 of −0.5 µM, and a VAF of 1.3 where an allele fraction
cannot exceed 1. None is large enough to move a median, but each indicates a
validation gap upstream that will eventually produce a worse value.

---

## DuckDB vs BigQuery

The production target is BigQuery. Differences worked around or noted:

| Feature | DuckDB (used here) | BigQuery equivalent |
|---|---|---|
| Median | `MEDIAN(auc)` | `PERCENTILE_CONT(auc, 0.5) OVER ()`, or `APPROX_QUANTILES(auc, 2)[OFFSET(1)]` for an approximate value on large tables |
| Regex match | `regexp_matches(x, p)` | `REGEXP_CONTAINS(x, p)` |
| String cast | `CAST(x AS VARCHAR)` | `CAST(x AS STRING)` |
| `QUALIFY` | supported | supported — no change needed |
| String concat `\|\|` | supported | supported |
| `STRING_AGG(DISTINCT …)` | supported | supported, but cannot be combined with `ORDER BY` in the same call |

`MEDIAN` is the only one that needs real thought. `PERCENTILE_CONT` in
BigQuery is a window function, not an aggregate, so the `tissue_median` CTE in
q2 becomes a `SELECT DISTINCT tissue, PERCENTILE_CONT(auc, 0.5) OVER (PARTITION
BY tissue)` rather than a `GROUP BY`. On a cohort of this size the exact form
is cheap; at a scale where it is not, `APPROX_QUANTILES` trades a small error
for a large cost saving, and a tissue-median comparator is tolerant of that
error.

Everything else here is standard SQL and ports unchanged. No DuckDB-specific
list, struct or `UNNEST` syntax is used.

## Partitioning and clustering in BigQuery

These tables are small now (736 drug-response rows), so none of this matters
yet — but the question is how to keep the queries cheap as the cohort grows,
and the answer depends on what each query actually scans.

**`drug_response`** — the table every query touches.

```sql
PARTITION BY DATE(released_at)
CLUSTER BY model_id, compound
```

*Partition by release date* because a release is the natural unit of arrival
and of deletion, and because the common production query is "the current
release" or "since date X", which prunes to one or two partitions. Note that q1
as written does **not** benefit from pruning: it scans every release to find the
latest per pair. In production I would either add an explicit
`WHERE released_at >= <cutoff>` or maintain a `current_drug_response` view
materialised per release, which turns q1 from a full scan into a single
partition read.

*Cluster by `model_id, compound`* in that order, because it matches the
`PARTITION BY model_id, compound` of the window function in q1 and q3 — clustered
storage co-locates the rows each window partition needs — and because
`model_id` is the higher-cardinality, more frequently filtered column, so it
belongs first.

**`variants`**

```sql
CLUSTER BY gene, model_id
```

No date partitioning: variants have no natural time dimension here and the
table is small relative to a partition's minimum useful size. Clustering by
`gene` first is deliberate — q2 filters `gene = 'KRAS'`, and gene is the
selective predicate, reducing the scan to a fraction of blocks before
`model_id` narrows further. Clustering the other way round would help a
per-model variant lookup instead, which is the other common access pattern; if
both matter, `gene` first is the better default because the gene filter is
usually far more selective than a single model.

**`models` and `patients`** — 60 and 56 rows. Leave unpartitioned and
unclustered: both sit far below BigQuery's ~1 GB threshold where clustering
begins to pay, and partitioning a tiny table adds metadata overhead with no
pruning benefit. If the cohort reached millions, `CLUSTER BY tissue` would
support q2's tissue-level aggregation.

**`copy_number` and `expression`** — `CLUSTER BY gene, model_id` for the same
reason as `variants`, since gene-level filters dominate. `expression` is the
one most likely to grow enough to warrant partitioning; if a release dimension
were added to it, partitioning by that release date would mirror
`drug_response`.

A general note: clustering only helps when queries filter or aggregate on the
clustering columns in prefix order. The choices above are made against the
access patterns in q1–q4 and the obvious production variants of them, not
chosen generically — a clustering key that no query uses costs storage
reorganisation and buys nothing.
