"""Meridian Organoid Core - drug-response review app.

Run with ``docker compose up app`` and open http://localhost:8080, or locally:

    streamlit run app/main.py --server.port 8080

Six views, reachable from the sidebar:

  Overview       counts, QC at a glance, corrections needing review
  Plate view     heatmap of a selected plate read, with its wells (figure + table)
  Dose-response  curve for a selected model x compound (figure)
  Results        IC50 / Emax / AUC per model x compound, exportable (table)
  Data entry     register a plate run, or exclude a well with a reason
  Audit trail    every manual change: who, what, when, why

Written for bench scientists rather than programmers: every view says what it
is for, QC status is a word and a glyph rather than a colour, and anything the
pipeline could not determine is shown as an explicit caveat instead of a blank.
"""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

# `streamlit run app/main.py` inserts the SCRIPT's directory onto sys.path, not
# the repository root, so `from app import ...` and `from pipeline import ...`
# cannot resolve however the working directory is set. Putting the repo root on
# the path here keeps the app launchable the same way from the container, from
# a shell in any directory, and from the test harness, without depending on
# PYTHONPATH being set correctly in each of them.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import pandas as pd
import streamlit as st

from app import charts, queries
from app.store import PlateRunEntry, Store
from app.validation import Severity, validate_exclusion, validate_plate_run

DB_PATH = Path(os.environ.get("ORGANOID_DB", "outputs/organoid.duckdb"))
STORE_PATH = Path(os.environ.get("ORGANOID_APP_DB", "outputs/app_data.duckdb"))
RAW_EXPORT_DIR = Path(os.environ.get("ORGANOID_RAW_DIR", "data/raw")) / "reader_exports"

st.set_page_config(page_title="Organoid drug response", page_icon=None, layout="wide")


# --------------------------------------------------------------------------
# Connections
# --------------------------------------------------------------------------

@st.cache_resource
def get_connection():
    return queries.connect(DB_PATH)


@st.cache_resource
def get_store() -> Store:
    return Store(STORE_PATH)


def refresh() -> None:
    """Drop cached query results after a write so views reflect the change."""
    st.cache_data.clear()


@st.cache_data
def cached_qc() -> pd.DataFrame:
    return queries.qc_table(get_connection())


@st.cache_data
def cached_results() -> pd.DataFrame:
    return queries.results_table(get_connection())


@st.cache_data
def cached_reads() -> pd.DataFrame:
    return queries.plate_reads(get_connection())


# --------------------------------------------------------------------------
# Shared chrome
# --------------------------------------------------------------------------

def sidebar_actor() -> str:
    """Who is making changes.

    There is no authentication here. A real deployment would take the user from
    SSO; asking for initials keeps the audit trail honest about the fact that it
    records a claim rather than a verified identity. See README, Known
    limitations.
    """
    st.sidebar.markdown("### Who are you?")
    actor = st.sidebar.text_input(
        "Your initials",
        value=st.session_state.get("actor", ""),
        help="Recorded against every change you make. Required before saving anything.",
        key="actor",
    ).strip().upper()
    if not actor:
        st.sidebar.caption("Enter your initials to enable data entry.")
    return actor


def show_problems(problems) -> None:
    for problem in problems:
        if problem.severity is Severity.ERROR:
            st.error(f"**{problem.field}** - {problem.message}")
        else:
            st.warning(f"**{problem.field}** - {problem.message}")


# --------------------------------------------------------------------------
# Views
# --------------------------------------------------------------------------

def view_overview() -> None:
    st.title("Drug-response overview")
    st.caption(
        "What this batch produced, and anything a person needs to look at before "
        "trusting it."
    )

    connection = get_connection()
    qc = cached_qc()
    results = cached_results()

    passed = int((qc["status"] == "pass").sum())
    columns = st.columns(4)
    columns[0].metric("Plate reads", len(qc))
    columns[1].metric("Passed QC", f"{passed} of {len(qc)}")
    columns[2].metric("Model x compound results", len(results))
    columns[3].metric(
        "Censored IC50s", int(results["ic50_censored"].fillna(False).astype(bool).sum())
    )

    st.markdown("#### Plates that failed QC")
    failed = qc[qc["status"] != "pass"]
    if failed.empty:
        st.success("Every plate read passed.")
    else:
        for _, row in failed.iterrows():
            st.error(
                f"**{row['plate_barcode']}** read {row['read_time']:%Y-%m-%d %H:%M} "
                f"({row['model_id']}) - {row['failure_reasons']}"
            )
        st.caption(
            "A failing plate contributes no results. If a model appears nowhere in "
            "the results table, this is usually why - it means unscreened, not "
            "resistant."
        )

    st.markdown("#### Corrections needing human review")
    st.caption(
        "Changes the pipeline made that rest on judgement rather than on a "
        "mechanical rule. Each cites the bench note it came from."
    )
    review = queries.corrections(connection, needing_review_only=True)
    if review.empty:
        st.info("No corrections need review.")
    else:
        grouped = (
            review.groupby(["field", "action", "confidence", "evidence"], as_index=False)
            .agg(records=("record_id", "count"), example=("record_id", "first"))
            .sort_values("confidence")
        )
        st.dataframe(grouped, width="stretch", hide_index=True)


def view_plate() -> None:
    st.title("Plate view")
    st.caption("Signal across a plate, well by well.")

    connection = get_connection()
    store = get_store()
    reads = cached_reads()
    if reads.empty:
        st.warning("No plate reads in the database.")
        return

    reads = reads.copy()
    reads["label"] = reads.apply(
        lambda r: f"{r['plate_barcode']}  {r['read_time']:%Y-%m-%d %H:%M}  "
        f"({r['model_id']}, {r['qc_status']})"
        + ("  [superseded]" if r["superseded"] else "")
        + ("  [rotation corrected]" if r["rotation_corrected"] else ""),
        axis=1,
    )
    controls = st.columns([3, 2])
    label = controls[0].selectbox("Plate read", reads["label"].tolist())
    value_column = controls[1].radio(
        "Show", ["percent_viability", "raw_value"], horizontal=True,
        format_func=lambda c: "Normalised viability %" if c == "percent_viability" else "Raw RLU",
    )
    chosen = reads[reads["label"] == label].iloc[0]

    if chosen["superseded"]:
        st.warning(
            "This read was superseded by a later read of the same plate. It is kept "
            "for the record and does not contribute to any result."
        )
    if chosen["rotation_corrected"]:
        st.info(
            "This plate was read rotated 180 degrees. Well positions below are the "
            "true plate positions; the grid position the reader wrote is in the "
            "well table as 'source_well_id'."
        )

    manual = store.excluded_well_ids(chosen["plate_barcode"])
    reasons = store.exclusion_reasons(chosen["plate_barcode"])
    wells = queries.plate_wells(
        connection,
        chosen["plate_barcode"],
        chosen["read_time"],
        manual_exclusions=manual,
        manual_reasons=reasons,
    )

    st.altair_chart(
        charts.plate_heatmap(
            wells,
            value_column=value_column,
            title=f"{chosen['plate_barcode']} - {chosen['model_id']} - layout {chosen['layout_id']}",
        ),
        width="content",
    )
    st.caption(
        "Grey cells with a cross have no value: excluded, or never measured by the "
        "reader. They are not shown as zero, because missing is not the same as dead."
    )

    excluded_count = int(wells["excluded"].sum())
    st.markdown(
        f"**{len(wells)} wells** - {excluded_count} excluded "
        f"({len(manual)} of them from this app)"
    )
    with st.expander("Well table"):
        st.dataframe(
            wells[
                [
                    "well_id", "source_well_id", "content_kind", "compound",
                    "concentration_um", "dose_index", "replicate_block", "raw_value",
                    "percent_viability", "reader_flag", "excluded", "exclusion_reason",
                ]
            ],
            width="stretch",
            hide_index=True,
        )


def view_dose_response() -> None:
    st.title("Dose-response")
    st.caption("Observed replicate means with the fitted curve.")

    connection = get_connection()
    store = get_store()
    models = queries.available_models(connection)
    if not models:
        st.warning("No results in the database. Run the pipeline first.")
        return

    columns = st.columns(2)
    model_id = columns[0].selectbox("Model", models)
    compounds = queries.compounds_for_model(connection, model_id)
    compound = columns[1].selectbox("Compound", compounds)

    exclusions = {
        barcode: store.excluded_well_ids(barcode)
        for barcode in queries.known_barcodes(connection)
    }
    points = queries.dose_points(
        connection, model_id, compound, manual_exclusions_by_plate=exclusions
    )
    fit = queries.fit_for(connection, model_id, compound)

    if points.empty:
        st.warning(
            f"No usable wells for {model_id} / {compound}. Every contributing plate "
            "either failed QC, was superseded, or had its wells excluded."
        )
        return

    st.altair_chart(
        charts.dose_response_chart(points, fit, title=f"{model_id} - {compound}"),
        width="content",
    )

    if fit:
        metrics = st.columns(4)
        metrics[0].metric("IC50", fit.get("ic50_display") or "not determined")
        emax = fit.get("emax_percent")
        metrics[1].metric("Emax", f"{emax:.1f}%" if pd.notna(emax) else "-")
        auc = fit.get("auc")
        metrics[2].metric("AUC", f"{auc:.1f}" if pd.notna(auc) else "-")
        r2 = fit.get("r_squared")
        metrics[3].metric("R squared", f"{r2:.3f}" if pd.notna(r2) else "-")

        if fit.get("ic50_censored"):
            st.warning(
                f"The IC50 is censored: viability never crosses 50% within the tested "
                f"range, so {fit.get('ic50_display')} is a bound, not a measured "
                "potency."
            )
        if fit.get("notes"):
            for note in str(fit["notes"]).split("; "):
                st.caption(f"Caveat: {note}")
    st.caption(
        "The fitted line is drawn only across the concentrations actually tested. "
        "Error bars are the standard deviation across replicate wells."
    )


def view_results() -> None:
    st.title("Results")
    st.caption("IC50, Emax and AUC for every model x compound in this batch.")

    results = cached_results().copy()
    columns = st.columns(3)
    only_fitted = columns[0].checkbox("Determined IC50 only", value=False)
    tissue = columns[1].selectbox(
        "Tissue", ["All"] + sorted(results["tissue"].dropna().unique().tolist())
    )
    compound = columns[2].selectbox(
        "Compound", ["All"] + sorted(results["compound"].dropna().unique().tolist())
    )

    view = results
    if only_fitted:
        view = view[~view["ic50_censored"].fillna(False).astype(bool)]
        view = view[view["ic50_um"].notna()]
    if tissue != "All":
        view = view[view["tissue"] == tissue]
    if compound != "All":
        view = view[view["compound"] == compound]

    display = view[
        [
            "model_id", "tissue", "compound", "status", "ic50_display",
            "emax_percent", "auc", "hill_slope", "r_squared", "n_concentrations",
            "plates", "notes",
        ]
    ].rename(
        columns={
            "ic50_display": "IC50",
            "emax_percent": "Emax %",
            "auc": "AUC",
            "hill_slope": "Hill",
            "r_squared": "R2",
            "n_concentrations": "Conc.",
        }
    )
    st.dataframe(display, width="stretch", hide_index=True)
    st.caption(
        f"{len(view)} of {len(results)} results shown. An IC50 written with a "
        "'>' is censored: the curve never reached 50% viability within the tested "
        "range, so the value is a bound rather than a measurement."
    )
    st.download_button(
        "Download as CSV",
        data=display.to_csv(index=False).encode("utf-8"),
        file_name="dose_response_results.csv",
        mime="text/csv",
    )


def view_data_entry(actor: str) -> None:
    st.title("Data entry")
    connection = get_connection()
    store = get_store()

    if not actor:
        st.info("Enter your initials in the sidebar to record changes.")

    register_tab, exclude_tab, upload_tab = st.tabs(
        ["Register a plate run", "Exclude a well", "Upload a reader export"]
    )

    # -- register ---------------------------------------------------------
    with register_tab:
        st.caption(
            "Record a plate that has been seeded. The barcode, model and layout are "
            "checked against the registry before anything is saved."
        )
        known_models = queries.known_models(connection)
        known_layouts = queries.known_layouts(connection)
        existing = queries.known_barcodes(connection) | store.registered_barcodes()

        with st.form("register_run"):
            columns = st.columns(3)
            plate_barcode = columns[0].text_input("Plate barcode", placeholder="MC384-10240")
            model_id = columns[1].text_input("Model ID", placeholder="ORG-LU-014")
            layout_id = columns[2].text_input("Layout", placeholder="A")

            dates = st.columns(3)
            seeded = dates[0].date_input("Seeded", value=date.today())
            treated = dates[1].date_input("Treated", value=None)
            read = dates[2].date_input("Read", value=None)

            operator = st.text_input("Operator initials", placeholder="JK")
            notes = st.text_area("Notes", placeholder="Anything unusual about this plate")
            submitted = st.form_submit_button("Register run", disabled=not actor)

        if submitted:
            validated, problems = validate_plate_run(
                plate_barcode=plate_barcode,
                model_id=model_id,
                layout_id=layout_id,
                seeded_date=seeded,
                treated_date=treated,
                read_date=read,
                operator=operator,
                notes=notes,
                known_models=known_models,
                known_layouts=known_layouts,
                existing_barcodes=existing,
            )
            show_problems(problems)
            if validated is None:
                st.error("Nothing was saved. Fix the errors above and submit again.")
            else:
                store.register_plate_run(
                    PlateRunEntry(
                        plate_barcode=validated.plate_barcode,
                        model_id=validated.model_id,
                        layout_id=validated.layout_id,
                        seeded_date=validated.seeded_date,
                        treated_date=validated.treated_date,
                        read_date=validated.read_date,
                        operator=validated.operator,
                        notes=validated.notes,
                    ),
                    actor=actor,
                )
                refresh()
                st.success(
                    f"Registered {validated.plate_barcode} for {validated.model_id}. "
                    "Drop its reader export into data/raw/reader_exports/ and re-run "
                    "the pipeline to load its results."
                )

        registered = store.plate_runs()
        if not registered.empty:
            st.markdown("#### Runs registered in this app")
            st.dataframe(registered, width="stretch", hide_index=True)

    # -- exclude ----------------------------------------------------------
    with exclude_tab:
        st.caption(
            "Remove a well from analysis. A reason is required and is stored with "
            "the exclusion, so anyone reading the results later can see why."
        )
        reads = cached_reads()
        if reads.empty:
            st.warning("No plate reads to exclude wells from.")
        else:
            barcode = st.selectbox(
                "Plate", sorted(reads["plate_barcode"].unique().tolist()), key="exclude_plate"
            )
            already = store.excluded_well_ids(barcode)

            with st.form("exclude_well"):
                columns = st.columns([1, 3])
                well_id = columns[0].text_input("Well", placeholder="F17")
                reason = columns[1].text_input(
                    "Reason", placeholder="Meniscus visible, signal unreliable"
                )
                excluded = st.form_submit_button("Exclude well", disabled=not actor)

            if excluded:
                problems = validate_exclusion(
                    well_id=well_id, reason=reason, already_excluded=already
                )
                show_problems(problems)
                if any(p.blocking for p in problems):
                    st.error("Nothing was saved.")
                else:
                    store.exclude_well(
                        plate_barcode=barcode,
                        well_id=well_id.strip().upper(),
                        reason=reason,
                        actor=actor,
                    )
                    refresh()
                    st.success(
                        f"Excluded {well_id.strip().upper()} on {barcode}. The plate "
                        "view and dose-response curves now omit it."
                    )

            active = store.active_exclusions(barcode)
            if not active.empty:
                st.markdown("#### Wells excluded in this app")
                st.dataframe(
                    active[["well_id", "reason", "excluded_by", "excluded_at"]],
                    width="stretch", hide_index=True,
                )
                with st.form("withdraw_exclusion"):
                    choice = st.selectbox(
                        "Withdraw an exclusion",
                        active["exclusion_id"].tolist(),
                        format_func=lambda eid: active.loc[
                            active["exclusion_id"] == eid, "well_id"
                        ].iloc[0],
                    )
                    why = st.text_input("Reason for withdrawing")
                    withdrawn = st.form_submit_button("Withdraw", disabled=not actor)
                if withdrawn:
                    if not why.strip():
                        st.error("A reason is required to withdraw an exclusion.")
                    else:
                        store.withdraw_exclusion(
                            exclusion_id=choice, actor=actor, reason=why
                        )
                        refresh()
                        st.success(
                            "Withdrawn. The original exclusion is kept in the audit "
                            "trail rather than deleted."
                        )

    # -- upload (stretch) -------------------------------------------------
    with upload_tab:
        st.caption(
            "Upload a LumiScan 9000 export. The file is validated and saved into "
            "data/raw/reader_exports/, then picked up by the next pipeline run."
        )
        uploaded = st.file_uploader("Reader export (.txt)", type=["txt"])
        if uploaded is not None:
            content = uploaded.getvalue().decode("utf-8", errors="replace")
            problems = _validate_export(content)
            if problems:
                for message in problems:
                    st.error(message)
                st.error("Nothing was saved.")
            elif not actor:
                st.info("Enter your initials in the sidebar to save this file.")
            else:
                target = RAW_EXPORT_DIR / uploaded.name
                if target.exists():
                    st.error(
                        f"{uploaded.name} already exists. Rename the file rather than "
                        "overwriting a record of a read that already happened."
                    )
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
                    store.record_audit(
                        actor=actor,
                        action="upload_reader_export",
                        target=uploaded.name,
                        reason="reader export uploaded via the app",
                        details={"bytes": len(content)},
                    )
                    st.success(
                        f"Saved {uploaded.name}. Run `docker compose run --rm pipeline` "
                        "to load it."
                    )


def _validate_export(content: str) -> list[str]:
    """Check an uploaded file parses as a reader export before saving it."""
    import tempfile

    from pipeline.reader_export import ReaderExportError, parse_reader_export

    problems: list[str] = []
    lines = content.splitlines()
    if not lines or "LumiScan" not in lines[0]:
        problems.append(
            "This does not look like a LumiScan 9000 export - the first line should "
            "name the instrument."
        )
        return problems
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as handle:
        handle.write(content)
        temp_path = handle.name
    try:
        plates = parse_reader_export(temp_path)
    except ReaderExportError as exc:
        problems.append(f"The file could not be parsed: {exc}")
    else:
        st.info(
            f"Parsed {len(plates)} plate read(s): "
            + ", ".join(p.plate_id_raw for p in plates)
        )
    finally:
        Path(temp_path).unlink(missing_ok=True)
    return problems


def view_audit() -> None:
    st.title("Audit trail")
    st.caption(
        "Every change made through this app: who did it, what they changed, when, "
        "and why. Entries are never edited or deleted."
    )
    trail = get_store().audit_trail()
    if trail.empty:
        st.info("No manual changes have been made yet.")
        return
    st.dataframe(trail, width="stretch", hide_index=True)
    st.caption(f"{len(trail)} entries, newest first.")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main() -> None:
    try:
        get_connection()
    except queries.PipelineDatabaseMissing as exc:
        st.title("Organoid drug response")
        st.error(str(exc))
        st.stop()

    actor = sidebar_actor()
    st.sidebar.markdown("---")
    view = st.sidebar.radio(
        "View",
        ["Overview", "Plate view", "Dose-response", "Results", "Data entry", "Audit trail"],
    )
    st.sidebar.markdown("---")
    st.sidebar.caption(
        f"Reading {DB_PATH.name}. Manual entries are stored separately in "
        f"{STORE_PATH.name} so a pipeline re-run cannot destroy them."
    )

    if view == "Overview":
        view_overview()
    elif view == "Plate view":
        view_plate()
    elif view == "Dose-response":
        view_dose_response()
    elif view == "Results":
        view_results()
    elif view == "Data entry":
        view_data_entry(actor)
    else:
        view_audit()


main()
