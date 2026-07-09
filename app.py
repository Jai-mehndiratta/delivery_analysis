"""
app.py -- Flask web application for the Stock Delivery Analyser.

Run with::

    python app.py

Then open http://127.0.0.1:5000 in a browser.
"""

from __future__ import annotations

import logging
import sys
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file

from analyzer import analyze_delivery
from config import (
    BSE_DIR,
    LOG_DATEFMT,
    LOG_FORMAT,
    NSE_DIR,
    OUTPUT_DIR,
    OUTPUT_FILENAME,
)
from downloader import download_all
from exporter import export_analysis
from parser import build_daily_master

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format=LOG_FORMAT,
    datefmt=LOG_DATEFMT,
    stream=sys.stdout,
)
logger = logging.getLogger("app")

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Thread-safe task store
# ---------------------------------------------------------------------------

_task_lock = threading.Lock()
_tasks: dict[str, dict] = {}


def _create_task() -> str:
    task_id = uuid.uuid4().hex[:12]
    with _task_lock:
        _tasks[task_id] = {
            "status": "idle",
            "progress": 0,
            "message": "Waiting to start ...",
            "log": [],
            "output_file": None,
            "error": None,
        }
    return task_id


def _update_task(task_id: str, **kwargs) -> None:
    with _task_lock:
        if task_id in _tasks:
            _tasks[task_id].update(kwargs)


def _append_log(task_id: str, msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    with _task_lock:
        if task_id in _tasks:
            _tasks[task_id]["log"].append(f"[{ts}] {msg}")


# ---------------------------------------------------------------------------
# Background pipeline
# ---------------------------------------------------------------------------

def _progress_callback(task_id: str):
    def cb(msg: str, fraction: float) -> None:
        progress = round(fraction * 20)
        _update_task(task_id, progress=progress, message=msg)
        _append_log(task_id, msg)
    return cb


def _run_pipeline(task_id: str, start_date: date, end_date: date) -> None:
    try:
        _update_task(task_id, status="running", progress=0,
                     message="Starting download ...")
        _append_log(task_id, f"Date range: {start_date} -> {end_date}")

        # ---- Phase 1: Download (0-20 %) ------------------------------------
        _append_log(task_id, "Phase 1/4: Downloading files ...")
        dl_result = download_all(
            start_date, end_date,
            progress_callback=_progress_callback(task_id),
        )

        dl_counts = dl_result["downloaded"]
        total_dl = sum(dl_counts.values())
        _append_log(task_id,
                    f"Downloaded: {total_dl} files "
                    f"(NSE BhavCopy: {dl_counts['nse_bhavcopy']}, "
                    f"NSE MTO: {dl_counts['nse_mto']}, "
                    f"BSE BhavCopy: {dl_counts['bse_bhavcopy']}, "
                    f"BSE Delivery: {dl_counts['bse_delivery']})")
        weekends = len(dl_result["skipped_weekends"])
        no_data = len(dl_result.get("skipped_no_data", []))
        if weekends:
            _append_log(task_id, f"Weekends skipped: {weekends}")
        if no_data:
            _append_log(task_id, f"No-data days: {no_data}")

        # ---- Phase 2: Parse (20-50 %) --------------------------------------
        _update_task(task_id, progress=20, message="Parsing files ...")
        _append_log(task_id, "Phase 2/4: Parsing downloaded files ...")

        # Only include files whose trading date falls within the selected
        # range (files are cached globally, so the directory may contain
        # dates outside the user's window).
        from parser import _extract_date_from_filename as _file_date

        def _in_range(fp: Path) -> bool:
            d = _file_date(fp)
            return d is not None and start_date <= d <= end_date

        nse_bhavcopy_files = sorted(
            f for f in list(NSE_DIR.glob("BhavCopy_NSE_CM_*.csv"))
            + list(NSE_DIR.glob("cm*bhav.csv"))  # legacy cached files
            if _in_range(f)
        )
        nse_mto_files = sorted(
            f for f in NSE_DIR.glob("MTO*.DAT") if _in_range(f)
        )
        bse_bhavcopy_files = sorted(
            f for f in list(BSE_DIR.glob("BhavCopy_BSE_CM_*.CSV"))
            + list(BSE_DIR.glob("BSE_BhavCopy*.csv"))  # legacy cached
            if _in_range(f)
        )
        bse_delivery_files = sorted(
            f for f in BSE_DIR.glob("BSE_Delivery*.csv") if _in_range(f)
        )

        _append_log(task_id,
                    f"Found: {len(nse_bhavcopy_files)} NSE BhavCopy, "
                    f"{len(nse_mto_files)} NSE MTO, "
                    f"{len(bse_bhavcopy_files)} BSE BhavCopy, "
                    f"{len(bse_delivery_files)} BSE Delivery")

        trading_dates_set: set[date] = set()
        d = start_date
        while d <= end_date:
            if d.weekday() not in (5, 6):
                trading_dates_set.add(d)
            d += timedelta(days=1)

        _update_task(task_id, progress=35, message="Merging NSE data ...")
        _append_log(task_id,
                    "Merging NSE BhavCopy + MTO on (Date, Symbol, Series) ...")

        _update_task(task_id, progress=45,
                     message="Combining NSE + BSE ...")
        _append_log(task_id,
                    "Combining NSE + BSE (summing volumes, never appending) ...")

        master, vstats = build_daily_master(
            nse_bhavcopy_files, nse_mto_files,
            bse_bhavcopy_files, bse_delivery_files,
            trading_dates_set,
        )

        if master.empty:
            _update_task(
                task_id, status="error",
                error="No data could be processed.  "
                      "Check that the date range contains trading days."
            )
            _append_log(task_id,
                        "ERROR: Master DataFrame is empty after parsing.")
            return

        _update_task(task_id, progress=50,
                     message="Data combined successfully.")
        _append_log(task_id, f"Daily Master: {len(master)} rows.")

        # ---- Phase 3: Analyse (50-75 %) ------------------------------------
        _update_task(task_id, progress=55, message="Running analysis ...")
        _append_log(task_id,
                    "Phase 3/4: Calculating per-symbol statistics ...")

        all_stocks, top_n, midcap, liq_removed = analyze_delivery(master)

        if all_stocks.empty:
            _update_task(task_id, status="error",
                         error="Analysis produced no results.")
            return

        vstats.final_stocks_analysed = len(all_stocks)
        vstats.rows_after_liquidity_filter = liq_removed

        _update_task(task_id, progress=75, message="Analysis complete.")
        _append_log(task_id,
                    f"Analysed {len(all_stocks)} symbols "
                    f"({liq_removed} removed by liquidity filter, "
                    f"{len(midcap)} in midcap range).")

        # ---- Phase 4: Export (80-100 %) ------------------------------------
        _update_task(task_id, progress=80,
                     message="Writing Excel data ...")
        _append_log(task_id, "Phase 4/4: Writing Excel workbook ...")

        # Write sheets (fast — pandas to_excel)
        _update_task(task_id, progress=85,
                     message="Formatting workbook ...")

        output_path = export_analysis(
            master, all_stocks, top_n, midcap,
            vstats, liq_removed,
        )

        _update_task(task_id, progress=95,
                     message="Finalising ...")
        _append_log(task_id, f"Report saved: {output_path.name}")

        _update_task(
            task_id,
            status="completed",
            progress=100,
            message="Report ready!",
            output_file=str(output_path),
        )
        _append_log(task_id,
                    "DONE -- Click 'Download Report' to get the file.")

    except Exception as exc:
        logger.exception("Pipeline error for task %s", task_id)
        _update_task(task_id, status="error",
                     error=f"Unexpected error: {exc}")
        _append_log(task_id, f"FATAL ERROR: {exc}")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index() -> str:
    return render_template("index.html")


@app.route("/api/generate", methods=["POST"])
def api_generate():
    data = request.get_json(silent=True) or {}
    start_str = data.get("start_date", "").strip()
    end_str = data.get("end_date", "").strip()

    errors = []
    try:
        start_date = datetime.strptime(start_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        errors.append("Invalid or missing start_date.  Use YYYY-MM-DD.")
    try:
        end_date = datetime.strptime(end_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        errors.append("Invalid or missing end_date.  Use YYYY-MM-DD.")
    if errors:
        return jsonify({"error": " ".join(errors)}), 400

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    task_id = _create_task()
    thread = threading.Thread(
        target=_run_pipeline,
        args=(task_id, start_date, end_date),
        daemon=True,
    )
    thread.start()

    logger.info("Task %s started for %s -> %s", task_id, start_date, end_date)
    return jsonify({"task_id": task_id})


@app.route("/api/status/<task_id>")
def api_status(task_id: str):
    with _task_lock:
        task = _tasks.get(task_id)
    if task is None:
        return jsonify({"error": "Unknown task_id"}), 404
    return jsonify(task)


@app.route("/api/download/<task_id>")
def api_download(task_id: str):
    with _task_lock:
        task = _tasks.get(task_id)
    if task is None:
        return jsonify({"error": "Unknown task_id"}), 404
    if task["status"] != "completed":
        return jsonify({"error": "Report not ready yet."}), 409
    filepath = task.get("output_file")
    if not filepath or not Path(filepath).exists():
        return jsonify({"error": "Output file not found on disk."}), 404
    return send_file(
        filepath,
        as_attachment=True,
        download_name=OUTPUT_FILENAME,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logger.info("Starting Stock Delivery Analyser at http://127.0.0.1:5000")
    NSE_DIR.mkdir(parents=True, exist_ok=True)
    BSE_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    app.run(host="127.0.0.1", port=5000, debug=False)
