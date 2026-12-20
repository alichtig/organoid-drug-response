-- Curated schema for the organoid drug-response pipeline.
--
-- Design notes
-- ------------
-- The layout is stored once in `layouts` / `layout_wells` rather than being
-- repeated on every well of every plate. A well's compound and concentration
-- are facts about the *layout*, not about the read, so duplicating them onto
-- 384 rows per plate read would let the two drift apart. The `well_results`
-- view rejoins them for anyone who wants the flat shape.
--
-- `plate_runs` is the bench record (one row per plate). `plate_reads` is the
-- instrument record (one row per read, so a plate read twice has two rows).
-- Keeping them separate is what lets MC384-10236's superseded read stay
-- visible instead of being overwritten.
--
-- `corrections` and `annotations` exist so a scientist can answer "what did
-- this change, and on what evidence?" without reading the code. Every
-- correction cites the annotation or document it rests on.

-- --------------------------------------------------------------------------
-- Reference data
-- --------------------------------------------------------------------------

CREATE TABLE models (
    model_id          VARCHAR PRIMARY KEY,
    tissue            VARCHAR,
    diagnosis         VARCHAR,
    established_date  DATE,
    status            VARCHAR,
    raw_model_id      VARCHAR          -- as written in model_registry.csv
);

CREATE TABLE layouts (
    layout_id         VARCHAR PRIMARY KEY,
    revision          VARCHAR,
    dose_ascending    BOOLEAN NOT NULL,  -- TRUE: lowest dose in the first column
    dose_direction    VARCHAR NOT NULL,  -- human-readable form of the above
    notes             VARCHAR            -- the sheet's own notes, joined
);

CREATE TABLE layout_wells (
    layout_id         VARCHAR NOT NULL,
    well_id           VARCHAR NOT NULL,
    row_letter        VARCHAR NOT NULL,
    column_number     INTEGER NOT NULL,
    content_kind      VARCHAR NOT NULL,  -- vehicle|positive|media_only|treatment
    compound          VARCHAR NOT NULL,  -- canonical name
    compound_raw      VARCHAR,           -- as written in the spreadsheet
    concentration_um  DOUBLE,            -- NULL for non-molar controls
    dose_index        INTEGER,           -- 1 = weakest dose in the series
    replicate_block   INTEGER,
    PRIMARY KEY (layout_id, well_id),
    FOREIGN KEY (layout_id) REFERENCES layouts (layout_id)
);

-- --------------------------------------------------------------------------
-- Experimental records
-- --------------------------------------------------------------------------

CREATE TABLE plate_runs (
    plate_barcode     VARCHAR PRIMARY KEY,
    model_id          VARCHAR,
    layout_id         VARCHAR,
    seeded_date       DATE,
    treated_date      DATE,
    read_date         DATE,
    operator          VARCHAR,
    comments          VARCHAR,
    expects_data      BOOLEAN NOT NULL DEFAULT TRUE,
    issues            VARCHAR            -- unresolved discrepancies, '; ' joined
);

CREATE TABLE plate_reads (
    plate_barcode       VARCHAR NOT NULL,
    read_time           TIMESTAMP NOT NULL,
    source_file         VARCHAR NOT NULL,
    layout_id           VARCHAR,
    model_id            VARCHAR,
    protocol            VARCHAR,
    integration_time_s  DOUBLE,
    gain                VARCHAR,
    chamber_temp_c      DOUBLE,
    units               VARCHAR,
    instrument_serial   VARCHAR,
    software_version    VARCHAR,
    session_operator    VARCHAR,
    rotation_corrected  BOOLEAN NOT NULL DEFAULT FALSE,
    superseded          BOOLEAN NOT NULL DEFAULT FALSE,
    superseded_reason   VARCHAR,
    PRIMARY KEY (plate_barcode, read_time)
);

CREATE TABLE plate_qc (
    plate_barcode        VARCHAR NOT NULL,
    read_time            TIMESTAMP NOT NULL,
    vehicle_n            INTEGER,
    positive_n           INTEGER,
    vehicle_mean         DOUBLE,
    vehicle_sd           DOUBLE,
    vehicle_cv_percent   DOUBLE,
    positive_mean        DOUBLE,
    positive_sd          DOUBLE,
    z_prime              DOUBLE,
    signal_window        DOUBLE,
    media_mean           DOUBLE,
    excluded_wells       INTEGER,
    flagged_wells        INTEGER,
    status               VARCHAR NOT NULL,   -- pass|fail
    failure_reasons      VARCHAR,
    warnings             VARCHAR,
    PRIMARY KEY (plate_barcode, read_time),
    FOREIGN KEY (plate_barcode, read_time)
        REFERENCES plate_reads (plate_barcode, read_time)
);

CREATE TABLE wells (
    plate_barcode     VARCHAR NOT NULL,
    read_time         TIMESTAMP NOT NULL,
    well_id           VARCHAR NOT NULL,   -- true plate well, after any rotation
    source_well_id    VARCHAR NOT NULL,   -- grid position as exported
    raw_value         DOUBLE,             -- NULL when the reader gave no number
    reader_flag       VARCHAR,            -- overflow|not_read|unparsed
    excluded          BOOLEAN NOT NULL DEFAULT FALSE,
    exclusion_reason  VARCHAR,
    percent_viability DOUBLE,             -- NULL when excluded or unmeasured
    PRIMARY KEY (plate_barcode, read_time, well_id),
    FOREIGN KEY (plate_barcode, read_time)
        REFERENCES plate_reads (plate_barcode, read_time)
);

-- --------------------------------------------------------------------------
-- Results
-- --------------------------------------------------------------------------

CREATE TABLE dose_response (
    model_id              VARCHAR NOT NULL,
    compound              VARCHAR NOT NULL,
    status                VARCHAR NOT NULL,  -- fitted|censored|no_effect|...
    n_concentrations      INTEGER,
    n_wells               INTEGER,
    min_concentration_um  DOUBLE,
    max_concentration_um  DOUBLE,
    ic50_um               DOUBLE,
    ic50_censored         BOOLEAN NOT NULL DEFAULT FALSE,
    ic50_bound            VARCHAR,           -- '', '>' or '<'
    ic50_display          VARCHAR,           -- e.g. '>1 uM' or 'not determined'
    emax_percent          DOUBLE,
    auc                   DOUBLE,            -- 0-100, lower is more active
    hill_slope            DOUBLE,
    fit_top               DOUBLE,            -- low-dose plateau
    fit_bottom            DOUBLE,            -- high-dose plateau
    r_squared             DOUBLE,
    plates                VARCHAR,           -- contributing barcodes, ',' joined
    notes                 VARCHAR,           -- caveats; why a value is absent
    PRIMARY KEY (model_id, compound)
);

-- --------------------------------------------------------------------------
-- Provenance
-- --------------------------------------------------------------------------

CREATE TABLE corrections (
    correction_id     INTEGER PRIMARY KEY,
    entity            VARCHAR NOT NULL,   -- table the record belongs to
    record_id         VARCHAR NOT NULL,
    field             VARCHAR NOT NULL,
    original_value    VARCHAR,
    corrected_value   VARCHAR,            -- NULL when the record was dropped
    action            VARCHAR NOT NULL,
    reason            VARCHAR NOT NULL,
    evidence          VARCHAR NOT NULL,   -- where the justification came from
    confidence        VARCHAR NOT NULL,   -- certain|probable|uncertain
    detected_at       TIMESTAMP NOT NULL
);

CREATE TABLE annotations (
    annotation_id     VARCHAR PRIMARY KEY,
    kind              VARCHAR NOT NULL,
    plate_barcode     VARCHAR,
    model_id          VARCHAR,
    scope             VARCHAR NOT NULL,
    field             VARCHAR,
    from_value        VARCHAR,
    to_value          VARCHAR,
    reason            VARCHAR NOT NULL,
    source_file       VARCHAR NOT NULL,
    source_entry      VARCHAR NOT NULL,
    source_quote      VARCHAR NOT NULL,   -- the technician's own words
    corroboration     VARCHAR,
    confidence        VARCHAR NOT NULL
);

CREATE TABLE pipeline_runs (
    run_id            VARCHAR PRIMARY KEY,
    started_at        TIMESTAMP NOT NULL,
    finished_at       TIMESTAMP,
    raw_data_dir      VARCHAR NOT NULL,
    packet_id         VARCHAR,
    plate_reads       INTEGER,
    wells_loaded      INTEGER,
    results           INTEGER,
    corrections       INTEGER,
    needs_review      INTEGER
);

-- --------------------------------------------------------------------------
-- Views: the flat shapes people actually query
-- --------------------------------------------------------------------------

-- Wells with their layout meaning rejoined.
CREATE VIEW well_results AS
SELECT
    w.plate_barcode,
    w.read_time,
    r.model_id,
    r.layout_id,
    w.well_id,
    w.source_well_id,
    lw.row_letter,
    lw.column_number,
    lw.content_kind,
    lw.compound,
    lw.concentration_um,
    lw.dose_index,
    lw.replicate_block,
    w.raw_value,
    w.percent_viability,
    w.reader_flag,
    w.excluded,
    w.exclusion_reason,
    r.rotation_corrected,
    r.superseded,
    q.status AS plate_qc_status
FROM wells AS w
JOIN plate_reads AS r
  ON r.plate_barcode = w.plate_barcode AND r.read_time = w.read_time
JOIN layout_wells AS lw
  ON lw.layout_id = r.layout_id AND lw.well_id = w.well_id
LEFT JOIN plate_qc AS q
  ON q.plate_barcode = w.plate_barcode AND q.read_time = w.read_time;

-- Results with model context, for the app's results table.
CREATE VIEW results_with_model AS
SELECT
    d.*,
    m.tissue,
    m.diagnosis
FROM dose_response AS d
LEFT JOIN models AS m ON m.model_id = d.model_id;

-- Only the corrections a human should look at.
CREATE VIEW corrections_needing_review AS
SELECT * FROM corrections
WHERE confidence <> 'certain'
ORDER BY detected_at;
