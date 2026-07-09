"""
exporter.py -- Write analysis results to a formatted 4-sheet Excel workbook.

Sheets:
* **Daily Master**  -- combined daily data for debugging / verification
* **All Stocks**    -- every symbol's per-symbol statistics
* **Top 20**        -- top 20 by composite score (after liquidity filter)
* **Validation**    -- audit trail: files, rows, filters, missing data
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from analyzer import ANALYSIS_COLUMNS
from config import (
    COL_AVG_CLOSE,
    COL_AVG_DELIVERABLE_QTY,
    COL_AVG_DELIVERY_PCT,
    COL_AVG_DELIVERY_VALUE,
    COL_AVG_TRADED_VALUE,
    COL_AVG_VOLUME,
    COL_CLOSE,
    COL_DATE,
    COL_DELIVERABLE_QTY,
    COL_DELIVERY_PERCENT,
    COL_DELIVERY_VALUE,
    COL_EXCHANGE,
    COL_RANK,
    COL_SERIES,
    COL_SYMBOL,
    COL_TRADED_VALUE,
    COL_TRADING_DAYS,
    COL_VOLUME,
    OUTPUT_DIR,
    OUTPUT_FILENAME,
    SHEET_ALL_STOCKS,
    SHEET_DAILY_MASTER,
    SHEET_MIDCAP,
    SHEET_TOP20,
    SHEET_VALIDATION,
)
from parser import ValidationStats

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Style constants
# ---------------------------------------------------------------------------

_HEADER_FONT = Font(name="Calibri", bold=True, size=11, color="FFFFFF")
_HEADER_FILL = PatternFill(start_color="2F5496", end_color="2F5496", fill_type="solid")
_HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="center", wrap_text=True)
_THIN_BORDER = Border(
    left=Side(style="thin"), right=Side(style="thin"),
    top=Side(style="thin"), bottom=Side(style="thin"),
)
_DATA_ALIGNMENT = Alignment(horizontal="center", vertical="center")
_FMT_PCT = "0.00"
_FMT_INT = "#,##0"
_FMT_DEC = "#,##0.00"
_FMT_SCORE = "0.0000"


# Threshold above which per-cell formatting is skipped to avoid GIL stalls
# that starve the Flask request thread and cause 502 Bad Gateway on Render.
_MAX_FORMAT_ROWS = 5_000


def _format_sheet(
    ws: Worksheet,
    pct_cols: list[str] | None = None,
    int_cols: list[str] | None = None,
    dec_cols: list[str] | None = None,
    score_cols: list[str] | None = None,
    max_format_rows: int = _MAX_FORMAT_ROWS,
) -> None:
    """Apply consistent formatting: bold headers, borders, number formats,
    auto-fit column widths, freeze top row, enable auto-filter.

    For sheets with more than *max_format_rows* data rows, per-cell
    border & alignment formatting is only applied to the first
    *max_format_rows* rows so the workbook writes quickly and the
    server stays responsive to HTTP requests.
    """
    num_rows = ws.max_row - 1
    num_cols = ws.max_column
    if num_rows < 0:
        return

    # ---- Header row (always formatted) ---------------------------------------
    for col_idx in range(1, num_cols + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _HEADER_ALIGNMENT
        cell.border = _THIN_BORDER

    # ---- Data rows (skip per-cell for huge sheets) ---------------------------
    format_limit = min(num_rows, max_format_rows) + 2  # +2 for 1-based offset
    for row_idx in range(2, format_limit):
        for col_idx in range(1, num_cols + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.alignment = _DATA_ALIGNMENT
            cell.border = _THIN_BORDER
        # Yield the GIL every 500 rows so the Flask request thread can
        # handle status polls and download requests.
        if row_idx % 500 == 0:
            time.sleep(0)

    # ---- Header -> column index map ------------------------------------------
    header_map: dict[str, int] = {}
    for col_idx in range(1, num_cols + 1):
        val = str(ws.cell(row=1, column=col_idx).value)
        header_map[val] = col_idx

    # ---- Number formats (only formatted rows) --------------------------------
    for label_list, fmt in [
        (pct_cols or [], _FMT_PCT),
        (int_cols or [], _FMT_INT),
        (dec_cols or [], _FMT_DEC),
        (score_cols or [], _FMT_SCORE),
    ]:
        for hdr in label_list:
            if hdr in header_map:
                col = header_map[hdr]
                for row_idx in range(2, format_limit):
                    ws.cell(row=row_idx, column=col).number_format = fmt

    # ---- Auto-fit widths (sample first 100 rows) -----------------------------
    for col_idx in range(1, num_cols + 1):
        max_width = 8
        for row_idx in range(1, min(num_rows + 2, 100)):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                max_width = max(max_width, len(str(val)))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_width + 4, 35)

    # ---- Freeze + filter -----------------------------------------------------
    ws.freeze_panes = "A2"
    if num_rows > 0:
        ws.auto_filter.ref = f"A1:{get_column_letter(num_cols)}{num_rows + 1}"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def export_analysis(
    daily_master: pd.DataFrame,
    all_stocks: pd.DataFrame,
    top_n: pd.DataFrame,
    midcap: pd.DataFrame,
    vstats: ValidationStats,
    liquidity_filtered_count: int,
) -> Path:
    """Write the complete 5-sheet workbook."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = OUTPUT_DIR / OUTPUT_FILENAME

    logger.info("Exporting analysis to %s ...", output_path)

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        # ---- Sheet 1: Daily Master -----------------------------------------
        daily_master.to_excel(writer, sheet_name=SHEET_DAILY_MASTER, index=False)
        _format_sheet(
            writer.sheets[SHEET_DAILY_MASTER],
            pct_cols=[COL_DELIVERY_PERCENT],
            int_cols=[COL_VOLUME, COL_DELIVERABLE_QTY],
            dec_cols=[COL_CLOSE, COL_DELIVERY_VALUE, COL_TRADED_VALUE],
        )

        # ---- Sheet 2: All Stocks -------------------------------------------
        all_stocks.to_excel(writer, sheet_name=SHEET_ALL_STOCKS, index=False)
        _format_sheet(
            writer.sheets[SHEET_ALL_STOCKS],
            pct_cols=[COL_AVG_DELIVERY_PCT],
            int_cols=[COL_AVG_VOLUME, COL_AVG_DELIVERABLE_QTY, COL_TRADING_DAYS],
            dec_cols=[COL_AVG_DELIVERY_VALUE, COL_AVG_TRADED_VALUE, COL_AVG_CLOSE],
        )

        # ---- Sheet 3: Top 30 -----------------------------------------------
        top_n.to_excel(writer, sheet_name=SHEET_TOP20, index=False)
        _format_sheet(
            writer.sheets[SHEET_TOP20],
            pct_cols=[COL_AVG_DELIVERY_PCT],
            int_cols=[COL_AVG_VOLUME, COL_AVG_DELIVERABLE_QTY, COL_TRADING_DAYS],
            dec_cols=[COL_AVG_DELIVERY_VALUE, COL_AVG_TRADED_VALUE, COL_AVG_CLOSE],
        )

        # ---- Sheet 4: Midcap Top 30 (5000–100000 Cr) -----------------------
        midcap.to_excel(writer, sheet_name=SHEET_MIDCAP, index=False)
        _format_sheet(
            writer.sheets[SHEET_MIDCAP],
            pct_cols=[COL_AVG_DELIVERY_PCT],
            int_cols=[COL_AVG_VOLUME, COL_AVG_DELIVERABLE_QTY, COL_TRADING_DAYS],
            dec_cols=[COL_AVG_DELIVERY_VALUE, COL_AVG_TRADED_VALUE, COL_AVG_CLOSE],
        )

        # ---- Sheet 5: Validation -------------------------------------------
        _write_validation_sheet(writer, vstats, liquidity_filtered_count,
                                len(daily_master), len(all_stocks))

    logger.info("Export complete: 5 sheets, %d symbols.", len(all_stocks))
    return output_path


def _write_validation_sheet(
    writer: pd.ExcelWriter,
    vstats: ValidationStats,
    liquidity_filtered: int,
    daily_master_rows: int,
    all_stocks_count: int,
) -> None:
    """Build the Validation worksheet with key-value audit data."""
    def _s(val: object) -> str:
        """Convert a value to its natural string representation."""
        if isinstance(val, bool):
            return "Yes" if val else "No"
        if isinstance(val, int):
            return f"{val:,}"
        if isinstance(val, float):
            if val == int(val):
                return f"{int(val):,}"
            return f"{val:,.2f}"
        return str(val) if val is not None else ""

    rows: list[tuple[str, str]] = []

    def add(label: str, value: object) -> None:
        rows.append((label, _s(value)))

    add("=== INPUT FILES ===", "")
    add("NSE BhavCopy files processed", vstats.nse_bhavcopy_files)
    add("NSE MTO files processed", vstats.nse_mto_files)
    add("BSE BhavCopy files processed", vstats.bse_bhavcopy_files)
    add("BSE Delivery files processed", vstats.bse_delivery_files)
    add("Files skipped (parse errors)", len(vstats.files_skipped))
    add("", "")
    add("=== ROW COUNTS ===", "")
    add("Total BhavCopy rows (raw)", vstats.total_bhavcopy_rows)
    add("Total MTO rows (raw)", vstats.total_mto_rows)
    add("Rows after equity filter", vstats.rows_after_equity_filter)
    add("Rows after merge", vstats.rows_after_merge)
    add("Daily Master rows (combined NSE+BSE)", daily_master_rows)
    add("Final stocks analysed (All Stocks)", all_stocks_count)
    add("Removed by liquidity filter", liquidity_filtered)
    add("", "")
    add("=== DATA QUALITY ===", "")
    add("Duplicate (Date, Symbol) symbols",
        ", ".join(vstats.duplicate_symbols[:20]) if vstats.duplicate_symbols
        else "None")
    add("Duplicate dates after combine",
        ", ".join(vstats.duplicate_dates[:20]) if vstats.duplicate_dates
        else "None")
    add("Non-equity ISINs excluded (sample)",
        ", ".join(vstats.non_equity_symbols_removed[:30])
        if vstats.non_equity_symbols_removed else "None")
    add("", "")
    add("=== FILES SKIPPED ===", "")
    if vstats.files_skipped:
        for i, f in enumerate(vstats.files_skipped, 1):
            add(f"  {i}", f)
    else:
        add("  (none)", "-")

    df = pd.DataFrame(rows, columns=["Metric", "Value"])
    df.to_excel(writer, sheet_name=SHEET_VALIDATION, index=False)

    ws = writer.sheets[SHEET_VALIDATION]
    # Bold the section headers
    for row_idx in range(1, len(rows) + 2):
        cell = ws.cell(row=row_idx, column=1)
        val = str(cell.value or "")
        if val.startswith("===") or val == "":
            cell.font = Font(name="Calibri", bold=True, size=11)
        cell.border = _THIN_BORDER
        ws.cell(row=row_idx, column=2).border = _THIN_BORDER

    ws.column_dimensions["A"].width = 40
    ws.column_dimensions["B"].width = 75
    ws.freeze_panes = "A2"
