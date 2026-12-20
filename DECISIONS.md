# Decision Log

Judgment calls about the data and the design, recorded as they were made.
Every entry names the file, plate, well or record involved.

Conventions used below:

- **Confidence** mirrors the `confidence` field on each correction record:
  *certain* (deterministic, no interpretation), *probable* (supported by
  documented evidence), *uncertain* (best available reading; needs a human).
- **BN-nnn** identifiers refer to entries in `annotations/bench_notes.toml`,
  each of which quotes the bench note it was transcribed from.

---

## Data decisions

### D1: Wells the reader could not measure are flagged, never zeroed

- **What I observed:** `MC384-10233` contains `OVRFLW` at wells F17 and F18;
  `MC384-10238` contains a bare `-` at K7. Three non-numeric tokens across the
  three export files.
- **Options I considered:** coerce to 0, coerce to null and drop the row, or
  keep the well with an explicit flag and no numeric value.
- **What I chose and why:** the third. Coercing `OVRFLW` to 0 would read
  downstream as zero luminescence, i.e. complete cell kill, and F17/F18 sit in
  the gemcitabine series on Layout A — so the error would land directly in a
  reported IC50 and make the compound look more potent than it is. Dropping the
  wells silently would hide that two replicates are missing. The well is kept
  with `value = None`, a `flag` of `overflow` or `not_read`, and the original
  token preserved in `raw_token`.
- **Where it's handled:** `pipeline/reader_export.py`, `_parse_well_token`.
- **How a scientist can see it:** the well appears in the well-level table with
  its flag and original token; flagged wells are counted per plate in the run
  log.

### D2: `MC384-10235` was read rotated 180 degrees and the grid is transformed

- **What I observed:** on this plate, Layout A's vehicle columns (1-2) read a
  median 5,871 RLU while its kill-control columns (23-24) read 253,332 —
  exactly inverted. The bench notes say so explicitly: *"10235 went into the
  reader rotated (A1 at the back-right corner) — only noticed after the read."*
- **Options I considered:** discard the plate, report it as failed QC, or
  transform the grid so exported positions map to true plate positions.
- **What I chose and why:** transform. The note identifies the cause precisely,
  the inversion in the controls corroborates it independently, and the read
  itself is otherwise sound. Discarding would throw away the only screen of
  ORG-CR-031 in this batch. Exported well `(row, col)` maps to plate well
  `rotate_180(row, col)`, i.e. A1 to P24.
- **Where it's handled:** `annotations/bench_notes.toml` BN-003;
  `pipeline/annotations.py`, `rotate_well_180`.
- **How a scientist can see it:** a correction row of action `canonicalised`
  against plate `MC384-10235`, citing BN-003 and the quoted note; the app's
  plate view labels the plate as rotation-corrected.

### D3: Row P of `MC384-10234` is excluded as evaporated

- **What I observed:** row P vehicle wells read a median 154,375 RLU against
  approximately 230,000 for rows A-O — a 33% depression confined to a single
  row. The bench notes record the plate on the bottom shelf next to the
  incubator fan with *"Row P of 10234 looked dry when I checked at 5pm."*
- **Options I considered:** keep the row, exclude the row, or attempt a
  row-wise normalisation correction.
- **What I chose and why: exclude.** Row P of Layout A carries the osimertinib
  series, so a uniform signal depression there would be read as drug effect in
  a model (ORG-LU-022, EGFR L858R) that genuinely responds to osimertinib —
  inflating apparent potency in exactly the compound most likely to be reported.
  Rows O and P are a replicate pair, so excluding P leaves the series supported
  by row O rather than destroying it. I rejected a normalisation correction
  because evaporation does not scale signal uniformly and inventing a factor
  would be less honest than losing the replicate.
- **Where it's handled:** `annotations/bench_notes.toml` BN-004.
- **How a scientist can see it:** 24 well-level exclusion records, each citing
  BN-004 and the quoted note; the plate heatmap greys the excluded row.

### D4: Both reads of `MC384-10236` are loaded, with the earlier one superseded

- **What I observed:** the plate appears twice — `LS9_20261107_1015.txt` at
  10:17:05 and `LS9_20261107_1048.txt` at 10:50:14. The bench notes explain it:
  the plate went in before the 10-minute room-temperature equilibration and was
  re-read about 30 minutes later. The two reads are not equivalent:

  | Read | Chamber temp | Vehicle CV | Z'-factor |
  |---|---|---|---|
  | 10:17 | 19.4 C | 28.5% | 0.10 |
  | 10:50 | 23.6 C | 4.5% | 0.85 |

  The cold read also shows a 78% signal difference between its two vehicle
  control blocks, consistent with an unequilibrated plate.
- **Options I considered:** drop the cold read at parse time, keep only the
  passing read, or load both and mark one superseded.
- **What I chose and why:** load both. Dropping the row would be precisely the
  silent fix the brief warns against — a scientist later asking "didn't we read
  that plate twice?" would get no answer from the data. Both reads are stored;
  the 10:17 read carries a `superseded` correction naming the preferred read
  and the reason. Only the 10:50 read feeds dose-response fitting.
- **Where it's handled:** `annotations/bench_notes.toml` BN-005.
- **How a scientist can see it:** the superseded read is visible in the plate
  read table with its status and reason; the QC table shows both with their
  individual metrics.

### D5: `MC384-10237` is flagged, not excluded, and no wells are dropped

- **What I observed:** Z'-factor 0.196 and vehicle CV 25.4%, both far outside
  the range of the other Layout B plates. The bench notes give the cause: *"the
  multichannel was sticking while adding CTG — some wells may have gotten less
  reagent."* There is no re-read of this plate.
- **Options I considered:** exclude the plate entirely, exclude suspect wells,
  or keep it with a QC failure and a flag.
- **What I chose and why:** keep and flag. The note cannot identify *which*
  wells were under-dispensed, so any well-level exclusion would be guesswork
  dressed as a correction. The plate fails the QC rule on its own metrics and
  its results are reported as failing rather than suppressed, so a scientist can
  see both the numbers and the reason they are untrustworthy.
- **Where it's handled:** `annotations/bench_notes.toml` BN-006.
- **How a scientist can see it:** QC table shows FAIL with the metric values and
  the cited note; results derived from this plate carry the plate's QC status.

### D6: `ORG-OV-091` on `MC384-10238` is read as `ORG-OV-019`

- **What I observed:** the run sheet's model ID for this plate does not exist in
  `model_registry.csv`. `ORG-OV-019` does exist and is the only ovary model.
  The technician who seeded the plate wrote: *"10238 is the OV-019 line — I
  think the ID on the run sheet is wrong, please double-check."*
- **Options I considered:** leave the plate unassigned to a model, drop it, or
  infer `ORG-OV-019`.
- **What I chose and why:** infer, at **probable** confidence rather than
  certain. 091 against 019 is a digit transposition, the registry has exactly
  one candidate, and the person who handled the flask named it. But this is an
  inference from a note, not a mechanical reformat, and the note itself asks for
  a double-check — so it is recorded at a confidence level that puts it in
  `needs_review()` rather than disappearing into the canonicalisation noise.
- **Where it's handled:** `annotations/bench_notes.toml` BN-001.
- **How a scientist can see it:** a correction row of action `inferred`,
  confidence `probable`, quoting the note; surfaced in the app's review list.

### D7: Ambiguous dates are resolved against the instrument, not a locale default

- **What I observed:** `run_sheet.csv` mixes three date conventions. Every
  slash-formatted date in the packet has both components <= 12, so none can be
  resolved from its own text:

  | Plate | Run sheet read date | Month-first reading | Day-first reading |
  |---|---|---|---|
  | `MC384-10234` | `11/6/2026` | 6 Nov | 11 Jun |
  | `MC384-10235` | `06/11/2026` | 6 Jun | 6 Nov |

- **Options I considered:** assume US convention throughout, assume per-operator
  convention, use the ordering constraint seeded <= treated <= read, or anchor
  on an independent record.
- **What I chose and why:** anchor on the plate reader. The reader writes its
  own read timestamp, which is a machine record rather than a hand entry.
  Whichever reading of the run sheet's read date matches the reader fixes the
  convention for that row, and the seeded and treated dates are then parsed the
  same way. A locale assumption would have got one of the two rows above wrong
  whichever way I picked; the ordering constraint alone does not separate them,
  since both readings are consistently ordered. Resolved: 10234 is month-first,
  10235 and 10238 are day-first — two rows of the same file using opposite
  conventions, both now correct and both consistent with the bench notes.
- **Where it's handled:** `pipeline/identifiers.py`, `infer_day_first` and
  `resolve_date`.
- **How a scientist can see it:** a `canonicalised` correction per reformatted
  date, recording the original string and the convention applied. Where neither
  reading matches the instrument, `infer_day_first` returns `None` and the row
  is flagged rather than guessed.

### D8: Identifiers are canonicalised, with numeric parts zero-padded

- **What I observed:** every run sheet row but the first deviates from the
  documented format — `mc384-10234`, `MC384 10235`, `MC38410236`,
  `MC384-10237 ` (trailing space), and models `org_lu_22`, `ORG-CR-31`,
  `ORGPA007`. Layout IDs appear as `LAYOUT-A`, `A`, `Layout A`, `B`,
  `LAYOUT-B` and `layout b`.
- **What I chose and why:** all are reformatted to the documented patterns from
  `docs/data_guide.md`. The numeric part of a model ID is zero-padded to three
  digits, because `ORG-LU-22` and `ORG-LU-022` are the same model and would
  otherwise split into two. An unknown tissue code raises rather than passing
  through, since the code set is closed and fixed.
- **Where it's handled:** `pipeline/identifiers.py`;
  `pipeline/layouts.py::canonical_layout_id`.
- **How a scientist can see it:** one `canonicalised` correction per field, at
  `certain` confidence since no interpretation is involved.

### D9: Three Unicode spellings of micromolar are unified

- **What I observed:** `plate_layouts.xlsx` writes micromolar three ways —
  `uM`, `µM` (U+00B5 MICRO SIGN) and `μM` (U+03BC GREEK SMALL LETTER MU). The
  last two are visually identical but compare unequal as strings. Layout A uses
  the micro sign on most rows and Greek mu on the olaparib row.
- **What I chose and why:** normalise with Unicode NFKD, which decomposes
  U+00B5 to U+03BC, before any unit lookup. An unrecognised unit raises rather
  than defaulting to micromolar, because a wrong default shifts every IC50 on
  the plate by a factor of 1000.
- **Where it's handled:** `pipeline/units.py`, `normalise_unit`.
- **How a scientist can see it:** concentrations are reported in micromolar with
  the original text retained in `concentration_raw`.

### D10: `5-FU` and `5-Fluorouracil` are the same compound

- **What I observed:** Layout A row I names the compound `5-FU`; Layout B row M
  names it `5-Fluorouracil`. Olaparib and trametinib also appear in both
  layouts, spelled consistently.
- **What I chose and why:** both canonicalise to `fluorouracil`. Left distinct,
  one drug's results would split into two unrelated dose-response entries —
  plates 10233/10234/10235 under one name and 10236/10237/10238 under another —
  and nobody comparing models across layouts would notice. Canonicalisation is
  an explicit alias table rather than fuzzy matching: `Sotorasib` and
  `Sorafenib` are real but different drugs with similar names, and a fuzzy
  matcher would silently merge them. An unknown name raises.
- **Where it's handled:** `pipeline/compounds.py`, `COMPOUND_ALIASES`.
- **How a scientist can see it:** the raw spreadsheet name is retained on every
  well record alongside the canonical name.

### D11: Dilution direction is read from each sheet's own notes

- **What I observed:** the two layouts run their dilution series in opposite
  directions, stated only in prose. Layout A: *"Highest concentration in the
  FIRST column of each block (col 3 and col 13), then stepping down."* Layout B:
  *"LOWEST concentration in the first column of each block (col 2 and col 14);
  concentration increases left to right."*
- **Options I considered:** hardcode a direction per layout ID, or derive it
  from the notes at parse time.
- **What I chose and why:** derive, and raise if the notes do not state it
  unambiguously. Hardcoding means a revised layout or a new Layout C is
  processed under a stale assumption, and the failure is invisible — an inverted
  curve still fits, and would report a sensitive model as resistant. A loud
  failure on an unrecognised note is the safer default. I verified the derived
  directions against the data: mean signal falls monotonically with dose for
  trametinib and sotorasib on 10233, osimertinib on 10234, trametinib on 10236
  and SN-38 on 10238 — clean sigmoids on both layouts, in opposite column
  directions.
- **Where it's handled:** `pipeline/layouts.py`, `_direction_from_notes`.
- **How a scientist can see it:** each layout's resolved direction is stored and
  shown in the app's plate view.

### D12: The operator conflict on `MC384-10238` is flagged, not resolved

- **What I observed:** `run_sheet.csv` records EH as operator. The bench notes
  show RS dosing 10236-10238 on 11/4 and re-reading 10238 on 11/7, and the
  reader export for that session records `Operator: rsingh`.
- **What I chose and why:** flag at **uncertain** confidence and change nothing.
  The operator does not affect any reported result, and overwriting a signed
  bench record on inference would be a worse error than leaving a known
  discrepancy visible. The lab should reconcile it.
- **Where it's handled:** `annotations/bench_notes.toml` BN-002.

### D13: A pending mycoplasma test is a caveat, not an exclusion

- **What I observed:** the ovary flask looked cloudy before seeding and a
  mycoplasma test was sent; the result is still pending. `run_sheet.csv` carries
  the comment `myco pending` on `MC384-10238`.
- **What I chose and why:** report the results with the caveat attached rather
  than withholding them. Contamination is neither confirmed nor excluded, and
  suppressing results on an unresolved suspicion would be its own distortion of
  the record. Revisit when the test returns.
- **Where it's handled:** `annotations/bench_notes.toml` BN-008.

### D14: `MC384-10239` has no data, and that absence is documented

- **What I observed:** the plate was dropped during transfer and discarded. Its
  run sheet row has empty treatment and read dates, and no reader export
  contains the barcode.
- **What I chose and why:** record it as `no_data_expected` so the gap is
  explained rather than appearing as missing data a reviewer has to chase.
- **Where it's handled:** `annotations/bench_notes.toml` BN-007.

### D15: An annotation that no longer matches the data stops the run

- **What I observed:** BN-001 corrects `ORG-OV-091` to `ORG-OV-019` on
  `MC384-10238`. If someone later fixes the run sheet at source, the annotation
  would still be present and would be applied to whatever value is there now.
- **Options I considered:** apply the correction unconditionally, skip it
  silently when the source no longer matches, or require the recorded
  `from_value` to match and raise otherwise.
- **What I chose and why:** require the match and raise. A silent skip would be
  invisible on the day the annotations file drifts out of date, and an
  unconditional apply could overwrite a correct value with a stale one. The
  error message names the annotation ID and both values, so the fix is obvious:
  delete the annotation once the source is corrected.
- **Where it's handled:** `pipeline/run_sheet.py`, the `CORRECT_FIELD` branch of
  `load_run_sheet`; test `test_a_stale_annotation_raises_rather_than_misapplying`.
- **How a scientist can see it:** the run stops with the annotation ID in the
  message rather than producing results from a stale rule.

### D16: Annotation corrections are applied before registry validation

- **What I observed:** the run sheet's `ORG-OV-091` is both malformed with
  respect to the registry and corrected by a bench note. The order of those two
  operations changes the output.
- **What I chose and why:** apply the annotation first, then validate against
  the registry. Validating first would raise a "model not in registry" issue on
  every run for a plate whose model is in fact known, training whoever reads the
  issue list to ignore it. The ordering is asserted by a test rather than left
  to the reading order of the function.
- **Where it's handled:** `pipeline/run_sheet.py`; test
  `test_the_corrected_model_is_no_longer_flagged_as_missing`.

### D17: Run dates must be loadable only after the reader exports

- **What I observed:** resolving the ambiguous run sheet dates requires the
  instrument's own read timestamp (D7), so the run sheet cannot be loaded
  independently of the reader exports.
- **What I chose and why:** make the dependency explicit in the signature —
  `load_run_sheet` takes a `reader_read_dates` mapping — rather than having the
  loader reach for the export files itself. With no reader date available, an
  ambiguous date resolves to `None` and the row carries an issue, instead of
  defaulting to a locale. This is a genuine ordering constraint in the pipeline,
  not an implementation accident, so it is visible in the type signature.
- **Where it's handled:** `pipeline/run_sheet.py`, `load_run_sheet`; test
  `test_without_reader_dates_ambiguous_rows_are_flagged_not_guessed`.

### D18: Normalisation uses both controls, and media-only wells are not subtracted

- **What I observed:** `docs/data_guide.md` defines vehicle wells as 100%
  viability and positive-control wells as 0%. Layout B additionally provides
  media-only wells (columns 12-13, no cells) described as usable for background;
  Layout A has none. In the data, media-only wells read 549-807 RLU while
  staurosporine wells read 2,971-4,462 RLU, so the kill control retains real
  residual signal above true background.
- **Options I considered:** normalise to the vehicle alone; normalise between
  vehicle and positive control; or subtract media-only background first and then
  normalise.
- **What I chose and why:** normalise between the two controls,
  `100 * (x - positive_mean) / (vehicle_mean - positive_mean)`, and report
  media-only as background without subtracting it. Background subtraction is
  only possible on Layout B, and applying it there but not on Layout A would make
  the two incomparable -- which matters directly, because trametinib, olaparib
  and fluorouracil are screened on both. A consistent two-point normalisation
  across all plates is worth more than a marginally better floor on half of them.
  The media mean is still stored per plate, so the comparison can be revisited.
- **Where it's handled:** `pipeline/qc.py::percent_viability`;
  `pipeline/normalise.py`.
- **How a scientist can see it:** `media_mean` appears in the per-plate QC row,
  and a plate whose media background exceeds its positive control mean raises a
  QC warning.

### D19: Percent viability is not clipped to 0-100

- **What I observed:** vehicle control wells scatter around their own mean by
  construction, so roughly half of them normalise above 100%, and treatment
  wells at the top dose can fall slightly below 0%.
- **Options I considered:** clip to [0, 100] for presentation, or report the
  computed value.
- **What I chose and why:** report it. A value of 112% is a true statement about
  control variability on that plate; clipping would hide it, and worse, would
  bias any curve fitted through those points towards an artificially tidy
  plateau. Clipping also destroys the information that would reveal a
  normalisation error in the first place.
- **Where it's handled:** `pipeline/qc.py::percent_viability`; test
  `test_values_above_one_hundred_are_not_clipped`.

### D20: Plate QC is four independent checks, and a failing plate is reported

- **What I observed:** no single metric catches everything this batch does
  wrong. The rotated plate passes Z' (A4); a plate can have an adequate Z' and
  still have an unusable vehicle CV; and `MC384-10237`'s defect is recorded only
  in a bench note.
- **What I chose and why:** a plate passes only if all four hold --
  Z' >= 0.5, vehicle CV <= 20%, vehicle mean above positive-control mean, and at
  least 4 usable control wells of each kind -- plus a signal window of at least
  3x, and no plate-level bench-note failure. Thresholds are the conventional
  screening values and are module constants, not literals, so they are visible
  and adjustable in one place. A failing plate is reported with its metrics and
  its reasons rather than suppressed, so a scientist sees both the numbers and
  why they are untrustworthy.
- **Where it's handled:** `pipeline/qc.py`, `assess`.
- **How a scientist can see it:** the per-plate QC table carries every metric,
  the status, and a semicolon-separated list of failure reasons.
- **Outcome on this batch:**

  | Plate | Read | Z' | Vehicle CV | QC |
  |---|---|---|---|---|
  | `MC384-10233` | 14:05 | 0.789 | 6.6% | PASS |
  | `MC384-10234` | 14:11 | 0.815 | 5.8% | PASS (row P excluded, 30 controls) |
  | `MC384-10235` | 14:16 | 0.775 | 7.1% | PASS (after rotation) |
  | `MC384-10236` | 10:17 | 0.100 | 28.5% | FAIL, superseded |
  | `MC384-10237` | 10:22 | 0.196 | 25.4% | FAIL (BN-006 and metrics) |
  | `MC384-10236` | 10:50 | 0.854 | 4.5% | PASS |
  | `MC384-10238` | 10:55 | 0.807 | 6.1% | PASS |

  Five reads feed dose-response fitting. `MC384-10237` fails, so ORG-BR-045 has
  no usable screen in this batch -- reported as unscreened rather than resistant.

### D21: Excluded wells are removed before control statistics are computed

- **What I observed:** row P of `MC384-10234` contains two vehicle wells (P1,
  P2) and two positive-control wells (P23, P24). Excluding the row therefore
  changes the plate's own normalisation anchors.
- **What I chose and why:** compute control means and QC from surviving wells
  only. Including evaporated control wells in the vehicle mean would drag the
  100% anchor down and inflate every normalised value on the plate -- the
  exclusion would then partly defeat itself. The surviving control count is
  reported (30 rather than 32) so the reduction is visible rather than implicit.
- **Where it's handled:** `pipeline/normalise.py`, `_control_values`; test
  `test_excluded_control_wells_leave_the_control_count`.

### D22: AUC is defined explicitly, and computed from observed means

- **What I observed:** the brief requires AUC but leaves its definition to me,
  and "AUC" means several incompatible things in drug-response work.
- **Definition used:** the trapezoidal area under observed mean percent
  viability against **log10** concentration, divided by the log-concentration
  span, on a 0-100 scale. 100 means full viability at every tested dose (no
  effect); 0 means complete kill at every dose. Lower is more active.
- **Why these choices:**
  - *Log10 concentration*, because serial dilutions are evenly spaced in log, so
    each dilution step gets equal weight. Integrating in linear concentration
    would let the top one or two doses dominate the statistic entirely.
  - *Divided by the span*, so curves tested over different ranges stay
    comparable. Layout A spans 1 uM to 5.1e-5 uM for trametinib while Layout B
    spans the same compound differently; without scaling, range differences
    would masquerade as potency differences.
  - *Observed means rather than the fitted curve*, so the number stays
    meaningful when the fit is poor -- which is exactly when a summary is most
    likely to be over-read. AUC is therefore reported even for curves where no
    IC50 can be determined.
- **Where it's handled:** `pipeline/curves.py`, `normalised_auc`.
- **How a scientist can see it:** the results table reports AUC alongside the
  tested concentration range, and the README states the definition.

### D23: An IC50 outside the tested range is censored, never extrapolated

- **What I observed:** 9 of 40 model x compound series never reach 50% viability
  within the tested concentrations, and 2 more show almost no response at all.
  A four-parameter logistic will happily return a precise-looking IC50 for any
  of them by extrapolating beyond the data.
- **Options I considered:** report the extrapolated value, report nothing, or
  report a bound.
- **What I chose and why:** report a bound. The value is set to the highest (or
  lowest) tested concentration with `ic50_censored = True` and a bound character,
  so the results table shows `>1 uM` rather than a fabricated `3.7 uM`.
  Extrapolating a logistic past its data is how a compound that was never shown
  to work acquires a precise potency estimate. Where the maximum observed effect
  is under 25% inhibition the status is `no_effect` and no IC50 is reported at
  all, though Emax and AUC still are.
- **Where it's handled:** `pipeline/curves.py`, `fit_dose_response`.
- **How a scientist can see it:** `ic50_censored`, `ic50_bound` and
  `ic50_display` are separate columns, so the censoring survives a CSV export
  rather than being a formatting detail.

### D24: IC50 is solved for 50% viability, not read off the inflection point

- **What I observed:** the fitted `log_ic50` parameter is the curve's inflection
  point, which coincides with 50% viability only when the fitted top is exactly
  100 and the bottom exactly 0. Real control variability makes that rare: fitted
  tops in this batch range from 95.3 to 105.1 and bottoms from -50.0 to 58.5.
- **What I chose and why:** solve the fitted curve explicitly for the
  concentration at which viability equals 50, rather than reporting the
  inflection parameter. For a curve with top 90 and bottom 20, the inflection
  sits at 55% viability and the true 50% crossing is at a measurably higher
  concentration. There is a test asserting the crossing by substituting the
  reported IC50 back into the fitted curve and checking it returns 50%.
- **Where it's handled:** `pipeline/curves.py`, the crossing solve in
  `fit_dose_response`; test
  `test_ic50_is_solved_for_fifty_percent_not_taken_from_the_inflection`.

### D25: Emax comes from the data, not the fitted asymptote

- **What I observed:** the fitted bottom is an extrapolation to infinite dose and
  in four fits converged to its own constraint (-50% viability), which is not a
  physically meaningful level.
- **What I chose and why:** Emax is `100 - min(observed mean viability)` across
  the tested concentrations, reported as percent inhibition. It is a statement
  about what was measured rather than about where the curve would go. When a
  fitted parameter rests on its constraint, a note is attached saying the shape
  parameters should not be interpreted -- this fires on four of the 40 series.
- **Where it's handled:** `pipeline/curves.py`; test
  `test_emax_comes_from_observed_data_not_the_fitted_asymptote`.

### D26: Genotype-matched responses were used to validate the whole pipeline

- **What I observed:** the model registry records driver mutations, which gives
  an independent prediction of which compounds should work. If the pipeline
  were wrong anywhere -- dose direction, unit conversion, well mapping,
  normalisation -- these would not line up.

  | Model | Genotype | Expectation | Result |
  |---|---|---|---|
  | ORG-LU-014 | KRAS G12C | sotorasib active | IC50 0.078 uM |
  | ORG-LU-022 | EGFR L858R | osimertinib active | IC50 0.017 uM |
  | ORG-LU-022 | not G12C | sotorasib inactive | censored > 10 uM |
  | ORG-OV-019 | BRCA1 | olaparib active | IC50 1.21 uM |
  | ORG-PA-007, ORG-LU-014, ORG-CR-031 | BRCA1 wild type | olaparib inactive | censored > 30 uM |
  | ORG-CR-031 | KRAS G12D | sotorasib inactive | censored > 10 uM |

- **Why this matters:** every one of these is a prediction the pipeline could
  have failed, and none of them is enforced by any test. They are the strongest
  available evidence that the chain from raw RLU to reported IC50 is correct,
  and they are a biological check rather than a software one.

### D27: KRAS G12C is matched across three notations in the genomics database

- **What I observed:** `variants.protein_change` in `data/genomics.duckdb`
  records the same substitution three ways -- `G12C` (2 models), `p.G12C`
  (6 models) and `p.Gly12Cys` (1 model, three-letter amino acid code). The
  table also mixes bare and `p.`-prefixed notation generally: 16 rows bare, 94
  prefixed.
- **Why it matters more than it looks:** matching only `protein_change = 'G12C'`
  returns 2 of the 9 carriers, and the two it finds are **both** sotorasib
  non-responders. The naive query returns 2 models, 0 below their tissue median,
  and supports the conclusion that KRAS G12C does not predict sotorasib
  sensitivity. The correct query returns 8 models, 6 below tissue median, and
  supports the opposite. The notation inconsistency does not merely lose rows;
  it inverts the scientific answer, while producing a query that runs without
  error and returns plausible-looking output.
- **What I chose and why:** match the three observed forms explicitly rather
  than with `LIKE '%G12C%'`, which would also catch a hypothetical `p.G12Cfs`
  (a frameshift, a different variant) or `p.AG12C`. An explicit list fails
  loudly-by-omission if a fourth notation appears, which is preferable to a
  pattern that silently widens.
- **Where it's handled:** `sql/q2.sql`; reported as a high-severity finding by
  `sql/q4.sql`.
- **How a scientist can see it:** q2 returns a
  `kras_notation_as_recorded` column, so the notation each model was found
  under is visible in the result rather than hidden by the normalisation.

### D28: `drug_response` does not match its documented grain

- **What I observed:** the brief describes `drug_response` as one row per model
  x compound per release. Four triples appear twice. Three are exact duplicates;
  `ORG-LU-665 / gemcitabine / R2026.3` has two rows with **different AUC values**
  (0.445 and 0.655) and every other field identical.
- **Options I considered:** average the conflicting values, return both rows,
  or pick one deterministically and report the conflict.
- **What I chose and why:** pick deterministically (lowest AUC) and flag it in
  q4. Averaging invents a number that was never measured. Returning both breaks
  the one-row-per-pair contract that q1 exists to provide, and would silently
  double-count the model in q3. An arbitrary pick that varied between runs would
  make the whole results table unreproducible, which is worse than a documented
  arbitrary rule. The right fix is upstream and belongs to whoever owns the
  release.
- **Where it's handled:** `sql/q1.sql`, `sql/q3.sql`, reported by `sql/q4.sql`.

### D29: Mis-cased model IDs are normalised before joining, not after

- **What I observed:** `org-cr-304` in `drug_response` and `org-pa-553` in
  `variants`, against a registry that uses `ORG-CR-304` and `ORG-PA-553`.
- **What I chose and why:** `UPPER(TRIM(...))` inside every CTE, before any
  join. Normalising afterwards would be too late -- the join would already have
  dropped the row, and the loss is silent, with no error and no NULL to notice.
  `org-pa-553` is a KRAS G12C carrier at VAF 0.406, so without this it is one of
  the eight models in q2 that simply would not appear.
- **Where it's handled:** all four queries; reported by `sql/q4.sql`.

### D30: Release recency comes from `released_at`, not from sorting release IDs

- **What I observed:** release IDs are `R2026.1`, `R2026.2`, `R2026.3`, which
  sort correctly as text today.
- **What I chose and why:** order by the `released_at` timestamp instead. A
  future release numbered `R2026.10` would sort before `R2026.2` as a string and
  quietly return stale results for every model -- a failure that would not raise
  an error and would be very hard to spot in a results table. The cost of using
  the timestamp is nothing.
- **Where it's handled:** `sql/q1.sql`, `sql/q2.sql`, `sql/q3.sql`.

---

## Design decisions

### A1: Bench notes reach the pipeline as a hand-transcribed annotations file

- **Decision:** each consequential bench note is transcribed once, by hand, into
  `annotations/bench_notes.toml`, carrying the verbatim quote it rests on, the
  dated entry it came from, a confidence level, and any independent
  corroboration from the data. The pipeline reads only this file and never
  parses the prose.
- **Why:** the notes are informal free text written by three people in two date
  formats. Parsing them at runtime, by rules or by a language model, would be
  unreproducible and unauditable — the same sentence could be read differently
  between runs and a reviewer could not tell why. Transcription makes every
  behaviour traceable to a specific sentence and makes disagreement with a
  reading reviewable in a diff.
- **Trade-offs:** a new bench note requires a human edit before it affects
  processing, so the file can fall behind the lab. Mitigated by the loader
  failing loudly on malformed entries and by the test suite loading the real
  file, so a typo breaks the build. Notes with no operational consequence are
  recorded as `no_action` so the file also documents what was read and
  considered.

### A2: Every change emits a correction record with an explicit confidence

- **Decision:** canonicalisation, unit conversion, inference, exclusion and
  conflict resolution all emit a `Correction` carrying the original and new
  value, the action, the reason, the evidence it rests on, and a confidence of
  certain, probable or uncertain. These are written to the structured log and
  persisted to a database table. The log is append-only.
- **Why:** the brief states that silent fixes count against you even when the
  result is correct. Confidence is part of the record because expanding
  `ORGPA007` to `ORG-PA-007` is mechanical while inferring `ORG-OV-019` rests on
  a technician's note — collapsing both into "fixed" would erase the distinction
  a reviewer most needs. `needs_review()` returns only the non-certain entries.
- **Trade-offs:** more rows than a simple log, and every correction site must
  supply evidence, which is deliberate friction.

### A3: Parsers raise on malformed input rather than returning partial data

- **Decision:** a short row, a missing row, a duplicate row, a missing plate ID,
  a plate count that disagrees with the file's own declaration, an unassigned
  well, a double-assigned well, or a point count that contradicts the layout
  notes all raise.
- **Why:** a half-parsed plate carrying 360 wells instead of 384 would flow
  through normalisation and curve fitting without anything noticing. A crash is
  recoverable; a plausible wrong number is not.
- **Trade-offs:** a malformed file stops the run instead of yielding partial
  results. Acceptable, because the pipeline is re-runnable from raw files.

### A4: Control polarity is checked separately from the Z'-factor

- **Decision:** QC asserts that vehicle control signal exceeds positive control
  signal, as a check distinct from Z' and CV.
- **Why:** this is the most useful thing I learned from the data. The Z'-factor
  for rotated plate `MC384-10235` is **0.775 both before and after the rotation
  correction** — identical, because Z' is computed from the absolute difference
  between control means and is therefore blind to which control is which. A
  plate read upside down passes standard plate QC with an excellent score. Only
  a directional check catches it.
- **Trade-offs:** none meaningful; it is one comparison.

### A5: Tests build synthetic fixtures instead of reading the packet data

- **Decision:** unit tests construct their own reader exports and layout
  workbooks in `tests/conftest.py`. The exceptions are deliberate: the test
  suite loads the real `annotations/bench_notes.toml` to guard the
  transcription.
- **Why:** each test then states one behaviour in isolation and can inject
  values the packet does not contain — a `SATURATED` token, an eight-column
  block, contradictory layout notes — none of which could be exercised against
  fixed data. It also keeps the suite from depending on files the brief says
  not to modify.
- **Trade-offs:** fixtures must be kept faithful to the real format. Addressed
  by validating the parsers against the real files during development and by
  the real-file annotation tests.

### A6: TOML for the annotations file

- **Decision:** `annotations/bench_notes.toml`, read with `tomllib`.
- **Why:** `tomllib` is in the Python standard library from 3.11, so this adds
  no dependency to the container, and unlike JSON the format supports comments —
  which matters for a file whose purpose is to explain itself to a reviewer.
- **Trade-offs:** read-only in the standard library, which is all the pipeline
  needs; a writer would require a third-party package.

### A7: The 4PL orientation is asserted by tests, not left implicit

- **Decision:** `four_parameter_logistic` is written so that `top` is the
  low-dose plateau and `bottom` the high-dose plateau, and three tests assert
  that the curve decreases with concentration and approaches the named
  asymptotes.
- **Why:** I had the orientation inverted on the first attempt --
  `bottom + (top - bottom)/...` returns `bottom` at low dose, i.e. a curve that
  *rises* with concentration. The fits still converged, because the optimiser
  simply swapped the two asymptotes to minimise residuals, and the reported
  IC50 values were unchanged for symmetric curves. What it broke was the
  explicit 50%-crossing solve (D24), which depends on knowing which parameter is
  which, and the interpretability of `fit_top` and `fit_bottom` in the results
  table. A latent bug that produces correct-looking numbers is the dangerous
  kind, which is why the convention is now pinned by assertions rather than by a
  comment.
- **Trade-offs:** none; three short tests.

### A8: The layout is stored once, not repeated onto every well

- **Decision:** `layouts` and `layout_wells` hold the compound, concentration,
  dose index and replicate block for each well of each layout. The `wells`
  table holds only what the *read* produced -- raw value, reader flag,
  exclusion, normalised viability -- and the `well_results` view rejoins them.
- **Why:** a well's compound and concentration are facts about the layout, not
  about the read. Copying them onto 384 rows per plate read would store the same
  fact 2,688 times in this batch alone and let the copies drift from the
  spreadsheet. The brief asks for a schema with no duplicated facts, and this is
  the one place the duplication would otherwise be large. A test asserts that
  `wells` has no `compound` or `concentration_um` column, so the normalisation
  cannot be quietly undone later for convenience.
- **Trade-offs:** every well-level query needs a join. Mitigated by the
  `well_results` view, which is what the app and the ad-hoc queries actually use.

### A9: Bench record and instrument record are separate tables

- **Decision:** `plate_runs` is one row per plate (what the bench recorded);
  `plate_reads` is one row per read (what the instrument produced), keyed on
  `(plate_barcode, read_time)`.
- **Why:** `MC384-10236` was read twice. With a single table keyed on barcode,
  the second read would overwrite the first and the duplicate would disappear --
  the exact silent fix D4 exists to avoid. Separating them lets both reads
  persist with their own QC rows and temperatures, with one marked superseded.
- **Trade-offs:** a two-column key on four tables.

### A10: The database is rebuilt from scratch on every run

- **Decision:** `create_database` deletes any existing file and reapplies the
  schema.
- **Why:** the brief requires the pipeline to be re-runnable from raw files to
  database with a single command. An incrementally-updated database would make
  "re-runnable" mean something weaker, and would let a stale row from an earlier
  run survive a change to the annotations or the QC rule. Outputs go to
  `outputs/`, never into `data/`, so the packet stays exactly as received.
- **Trade-offs:** no incremental loading. Irrelevant at this scale -- a full
  rebuild is a few seconds -- and would need revisiting for a real screening
  cadence.

### A11: Review warnings are grouped before being logged

- **Decision:** corrections needing human review are grouped by field, action,
  confidence and evidence, and logged once per group with a count and up to
  five example records.
- **Why:** row P of `MC384-10234` alone produces 24 identical review entries.
  Emitting 24 copies of one warning is how a reader learns to skip warnings
  entirely, which would then hide the two genuinely distinct items (the inferred
  model ID and the operator conflict). The grouped output is three lines, and
  the full 26 rows are still in the `corrections` table and the
  `corrections_needing_review` view for anyone who wants them.
- **Trade-offs:** the console no longer lists every affected well; the database
  still does.

### A12: The container runs as root

- **Decision:** no `USER` directive; the image runs as root.
- **Why:** `outputs/` and `logs/` are bind-mounted so the reviewers can inspect
  the database and logs on the host after a container exits. A fixed non-root
  UID in the image collides with host directory ownership differently on Docker
  Desktop, OrbStack, Colima and rootless Podman, all four of which
  `docs/submission_checklist.md` says may be used. A failed write to `outputs/`
  would break the evaluation outright, whereas the security benefit of dropping
  privileges in a local analysis container that exposes no network service and
  handles synthetic data is small.
- **Trade-offs:** files written to the bind mounts are root-owned on a Linux
  host. In a real deployment I would pass the host UID in at build time instead.

### A13: Python is pinned to 3.12 in the image, with floors in requirements

- **Decision:** `FROM python:3.12-slim`, while `requirements.txt` sets lower
  bounds rather than exact pins.
- **Why:** the images must build on both `arm64` and `amd64`. numpy, scipy and
  duckdb all publish manylinux wheels for both architectures at Python 3.12;
  on a newer Python a wheel may not exist yet, and pip would fall back to
  compiling scipy from source inside a slim image with no toolchain. Pinning the
  interpreter buys the wheel guarantee; floors on the packages avoid the
  opposite failure, where an exact pin happens to lack a wheel for one
  architecture. The code itself needs 3.11 or newer for `tomllib`.
- **Trade-offs:** the container's Python differs from my local 3.15, so a
  version-specific bug could in principle appear in one and not the other. The
  container is the environment that is evaluated, so that is the one that is
  pinned.

### A14: The Challenge 2 database is opened read-only

- **Decision:** `sql/run_queries.py` connects to `data/genomics.duckdb` with
  `read_only=True`.
- **Why:** the packet database is covered by `data/MANIFEST.sha256`, which the
  reviewers verify on a fresh clone, so it must come out byte-identical. I
  measured what a read-write open does rather than assuming: with DuckDB 2.0.1 a
  connection running only SELECTs leaves the file unchanged and writes no WAL,
  so read-only is not strictly necessary for the queries as written. It is used
  anyway because `requirements.txt` sets only a floor on the DuckDB version, the
  file was created with 1.1, and a storage-format upgrade on a read-write open
  with a newer release would rewrite it. It also makes the guarantee structural
  rather than contingent on every future query staying read-only.
- **Trade-offs:** none for this use.

### A15: The app framework is Streamlit

- **Decision:** Streamlit for the app, Altair for the figures.
- **Why:** the follow-up interview includes making a small change to the app
  live. Streamlit's model -- a script that re-runs top to bottom, with widgets
  returning plain values -- is the one I can read aloud and modify under
  observation without a build step or a client/server split. Altair comes with
  Streamlit, so the figures add no dependency beyond the app framework itself.
- **Trade-offs:** the whole script re-runs on every interaction, so expensive
  work must be cached deliberately (`@st.cache_data`, cleared after a write).
  A FastAPI app with a hand-written front end would give finer control and no
  rerun model, at the cost of several hundred more lines of code I would then
  have to defend line by line.

### A16: Manual entries live in a separate database from the pipeline's

- **Decision:** the app writes to `outputs/app_data.duckdb`; the pipeline owns
  `outputs/organoid.duckdb` and never reads or writes the former destructively.
- **Why:** the pipeline rebuilds its database from scratch on every run (A10),
  because "re-runnable from raw files with a single command" has to mean the
  database is a pure function of its inputs. Anything a technician typed would
  be destroyed by the next pipeline run if it lived there. Separating them keeps
  both properties: the generated database stays reproducible, and manual entries
  survive. A test reopens the store to assert the entries persist.
- **Trade-offs:** the app reads two databases and overlays one on the other,
  which is more code than a single store. The alternative -- making the pipeline
  merge rather than rebuild -- would trade a clear invariant for a convenience.

### A17: Exclusions are overlaid at query time, not only on the next pipeline run

- **Decision:** when a technician excludes a well, the app removes it from the
  heatmap and from the replicate means behind the dose-response curve
  immediately, by filtering at read time.
- **Why:** the brief requires that the outputs reflect the change when a
  technician enters or excludes data. Waiting for a pipeline re-run would make
  the app a viewer of stale results rather than a review tool. The exclusion is
  also persisted, so a later pipeline run can bake it in rather than relying on
  the overlay forever.
- **Trade-offs:** the figures can differ from the stored `dose_response` table
  between a manual exclusion and the next pipeline run. The app states which
  plate reads contributed, so the difference is visible rather than silent.

### A18: An exclusion is withdrawn, never deleted

- **Decision:** `withdraw_exclusion` marks the row withdrawn and writes a second
  audit entry; nothing is removed.
- **Why:** a deleted exclusion leaves no trace that a well was once removed from
  analysis, which is exactly the fact an audit trail exists to preserve. A
  withdrawal with its own reason tells a later reader both that the well was
  excluded and that someone judged that wrong.
- **Trade-offs:** the store grows monotonically. At this scale that is free.

### A19: The heatmap colour scale is pinned to 0-100%, not fitted per plate

- **Decision:** percent viability uses a fixed `[0, 100]` domain with clamping;
  raw RLU keeps an automatic domain.
- **Why:** I rendered the figure and looked at it, which is how this surfaced.
  With an automatic domain each plate gets its own scale, so the same shade
  means a different viability on each one and two plates cannot be compared by
  eye -- which is most of what a heatmap is for in a review tool. Control wells
  scatter above 100%, so the top end is clamped rather than allowed to stretch
  the scale; the exact value is still in the tooltip and the well table.
- **Trade-offs:** a plate whose values all sat outside 0-100 would render flat.
  That would itself be a QC failure, and the QC view would say so.

### A20: Missing wells are grey, not a step of the magnitude ramp

- **Decision:** excluded and unmeasured wells are drawn in neutral grey with an
  overlaid glyph, outside the sequential scale.
- **Why:** giving them a step of the ramp -- the lightest, say -- would make
  "no measurement" look like "no viable cells", which is the same error as
  coercing `OVRFLW` to zero (D1), committed visually instead of numerically.
  The glyph means the distinction survives greyscale printing and colour-vision
  deficiency.
- **Trade-offs:** two extra layers in the chart.

### A21: QC status is a glyph and a word, never a colour alone

- **Decision:** pass and fail render as a tick or cross with the word beside it,
  and failing plates are listed with their reasons rather than only highlighted.
- **Why:** roughly one in twelve men has a colour-vision deficiency, and this is
  a tool for bench scientists who will read it quickly. Status colours are also
  reserved in the palette so a status hue never impersonates a data series.
- **Trade-offs:** none.

### A22: The app puts the repository root on sys.path itself

- **Decision:** `app/main.py` inserts the repository root into `sys.path` before
  importing `app.*` and `pipeline.*`.
- **Why:** `streamlit run app/main.py` inserts the *script's* directory onto
  `sys.path`, not the repository root and not the working directory. So
  `from app import charts` raises `ModuleNotFoundError` in the container no
  matter what the working directory is. Doing it in the script keeps the app
  launchable identically from the container, from a shell in any directory, and
  from the test harness, without depending on `PYTHONPATH` being set correctly
  in each of them.
- **Trade-offs:** a path manipulation at the top of a module is usually a smell.
  It is justified here because a Streamlit entry script is run as a script
  rather than imported as a module, so it has no package context to rely on.
- **How I found it, and what the first test missed:** I verified the server
  returned HTTP 200 and concluded the app worked. It did not -- Streamlit
  renders client-side, so an HTTP 200 only proves the server started, not that
  the script ran. The first regression test I wrote for it was also wrong: it
  ran the import via `python -c`, which prepends the current directory to
  `sys.path`, so it passed whether or not the fix was present. The test now runs
  with `-P` and an empty `PYTHONPATH` so the only path entry is the script's own
  directory, which is what `streamlit run` actually provides. I confirmed it
  fails when the fix is removed, which is the only way to know a regression test
  tests anything.

---

## Problems found but not fixed

| Problem | Where | Affects reported results? | What I'd do |
|---|---|---|---|
| Operator recorded as EH on the run sheet but RS in the bench notes and the reader export | `run_sheet.csv` row `MC384-10238`; `bench_notes.md` 11/4 and 11/7; `LS9_20261107_1048.txt` | No | Ask the lab which is correct; add a validation rule comparing run sheet operator against the reader session login |
| Mycoplasma test on ORG-OV-019 still pending after a cloudy flask | `bench_notes.md` 11/4; `run_sheet.csv` comment on `MC384-10238` | Possibly, if positive | Hold the result as provisional until the test returns; re-screen if positive |
| `MC384-10237` fails QC with no re-read available (Z' 0.196, vehicle CV 25.4%) | `LS9_20261107_1015.txt` | Yes — ORG-BR-045 has no usable screen in this batch | Re-run the plate; until then report ORG-BR-045 as unscreened rather than resistant |
| `ORG-CR-013` is in the registry but never screened in this batch | `model_registry.csv` | No | Confirm whether it was intended to be included |
| `Trametinb` typo persists in the source spreadsheet | `plate_layouts.xlsx` LAYOUT-A row 11 | No, canonicalised on read | Fix the spreadsheet so the canonical alias is not load-bearing |
| Change log sheet rows are not in date order (2026-03-02, 2026-10-21, 2026-09-30) | `plate_layouts.xlsx` "Change log" | No | Minor; sort on next edit |
| Layout A rev 3 changed paclitaxel top concentration to 100 nM on 2026-10-21 | `plate_layouts.xlsx` "Change log" | Not for this batch, which postdates the revision | Check whether any earlier screens were processed against rev 2 concentrations and need reanalysis |
| Layout A rev 2 swapped erlotinib for osimertinib | `plate_layouts.xlsx` "Change log" | No | Same as above — relevant only to historical data |
| Vehicle CV is above 20% on both `MC384-10236` reads and on `MC384-10237` | reader exports | Yes, via QC status | Investigate dispensing consistency on the Layout B plates generally |
| `ORG-LU-876` / ERBB2 is called both AMP (CN 17) and NEUTRAL (CN 2) in `copy_number` | `data/genomics.duckdb` | Not for q1-q4, but any amplification filter is order-dependent | Ask which call is correct; add a uniqueness constraint on (model_id, gene) |
| `ORG-LU-999` has drug-response results but no row in `models` | `data/genomics.duckdb` | Drops out of any tissue-level query without error | Confirm whether the model was retired or the ID is a typo |
| AUC of 1.12 (`ORG-LU-391` / paclitaxel), IC50 of −0.5 µM (`ORG-LU-391` / oxaliplatin), VAF of 1.3 (`ORG-LU-591` / TP53) | `data/genomics.duckdb` | Single rows; too few to move a median | Add range validation upstream; these indicate a gap that will eventually produce a worse value |
| Breast (n=4) and Ovary (n=5) have too few sotorasib results for a reliable tissue median | `data/genomics.duckdb` | Would weaken q2 if a G12C carrier fell in either tissue; none does | Report tissue medians with their n, or pool thin tissues |
| The app has no authentication; the audit trail records initials a user types in, not a verified identity | `app/main.py` | No, but it limits what the audit trail can prove | Take the actor from SSO in any real deployment; the store's schema already carries the field |
| A manual exclusion changes the app's figures immediately but not the stored `dose_response` table until the pipeline re-runs | `app/queries.py` | Figures and the results table can disagree in that window | Have the pipeline read `outputs/app_data.duckdb` as an input, which the store is already shaped for |

---

## If I had more time

In priority order:

1. **Per-well QC rather than per-plate only.** Spatial effects like the row P
   evaporation on `MC384-10234` were caught here because a technician wrote them
   down. An automated row and column trend test on vehicle wells would catch the
   ones nobody noticed, and is the single highest-value addition.
2. **Reconcile the reader session operator against the run sheet automatically.**
   The data to catch the `MC384-10238` discrepancy is already parsed; it just is
   not compared.
3. **Replicate-level agreement metrics.** Layout A gives four replicate wells per
   concentration across two blocks. Reporting between-block variance per
   compound would flag plates where a curve is driven by one outlying block.
4. **Bootstrap confidence intervals on IC50.** A point estimate from ten
   concentrations with a partial response is weakly determined, and reporting it
   without an interval invites over-reading.
5. **Make the annotations file reviewable in the app.** It is currently a file
   in the repo; a read-only view of the transcribed notes and their quotes would
   let a bench scientist check the transcription without reading TOML.
