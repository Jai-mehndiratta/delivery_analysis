"""
exporter.py -- Write analysis results to a formatted 5-sheet Excel workbook.

Uses **xlsxwriter** (C extension) instead of openpyxl so the GIL is released
during writes and memory stays low — openpyxl kept ~720K Cell objects in RAM
for a 30-day report, exceeding Render's 512 MB limit.

Sheets:
* **Daily Master**  -- combined daily data for debugging / verification
* **All Stocks**    -- every symbol's per-symbol statistics
* **Top 20**        -- top 20 by composite score (after liquidity filter)
* **Midcap Top 30** -- midcap range (5000–100000 Cr proxy)
* **Validation**    -- audit trail: files, rows, filters, missing data
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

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
# xlsxwriter format definitions (built once, reused across sheets)
# ---------------------------------------------------------------------------

def _make_formats(workbook) -> dict:
    """Create reusable format objects for an xlsxwriter Workbook."""
    return {
        "header": workbook.add_format({
            "bold": True,
            "font_color": "white",
            "bg_color": "#2F5496",
            "border": 1,
            "align": "center",
            "valign": "vcenter",
            "text_wrap": True,
        }),
        "pct": workbook.add_format({
            "num_format": "0.00",
            "align": "center",
            "border": 1,
        }),
        "int": workbook.add_format({
            "num_format": "#,##0",
            "align": "center",
            "border": 1,
        }),
        "dec": workbook.add_format({
            "num_format": "#,##0.00",
            "align": "center",
            "border": 1,
        }),
        "score": workbook.add_format({
            "num_format": "0.0000",
            "align": "center",
            "border": 1,
        }),
        "text": workbook.add_format({
            "align": "center",
            "border": 1,
        }),
        "bold_text": workbook.add_format({
            "bold": True,
            "border": 1,
        }),
    }


def _format_xlsx_sheet(
    worksheet,
    workbook,
    headers: list[str],
    num_rows: int,
    pct_cols: list[str] | None = None,
    int_cols: list[str] | None = None,
    dec_cols: list[str] | None = None,
    score_cols: list[str] | None = None,
    df: pd.DataFrame | None = None,
) -> None:
    """Apply header styling, column number formats, widths, freeze & filter.

    All formatting is done at column level (O(num_cols)) — there are **no**
    per-cell loops, so the function completes in milliseconds regardless of
    row count.
    """
    num_cols = len(headers)
    if num_cols == 0 or num_rows == 0:
        return

    fmts = _make_formats(workbook)

    # ---- Overwrite header row with styled format -------------------------
    for col_idx, hdr in enumerate(headers):
        worksheet.write(0, col_idx, str(hdr), fmts["header"])

    # ---- Map header name → column index ----------------------------------
    header_map: dict[str, int] = {str(h): i for i, h in enumerate(headers)}

    # ---- Apply column-level number formats (O(1) per column) -------------
    for label_list, fmt_key in [
        (pct_cols or [], "pct"),
        (int_cols or [], "int"),
        (dec_cols or [], "dec"),
        (score_cols or [], "score"),
    ]:
        for hdr in label_list:
            if hdr in header_map:
                col = header_map[hdr]
                worksheet.set_column(col, col, None, fmts[fmt_key])

    # Apply text format (with border) to columns without special fmt
    for col_idx in range(num_cols):
        hdr = headers[col_idx]
        already_fmt = False
        for label_list in (pct_cols or [], int_cols or [], dec_cols or [],
                           score_cols or []):
            if hdr in label_list:
                already_fmt = True
                break
        if not already_fmt:
            worksheet.set_column(col_idx, col_idx, None, fmts["text"])

    # ---- Auto-fit column widths (from header + DataFrame sample) ---------
    for col_idx in range(num_cols):
        max_width = len(str(headers[col_idx])) + 2
        if df is not None and col_idx < len(df.columns):
            col_name = df.columns[col_idx]
            # Sample up to 200 non-null values
            sample = df[col_name].dropna().head(200)
            for val in sample:
                cell_len = len(str(val))
                if cell_len > max_width:
                    max_width = cell_len
        # Cap width at 40 chars
        worksheet.set_column(col_idx, col_idx, min(max_width + 2, 40))

    # ---- Freeze header + auto-filter -------------------------------------
    worksheet.freeze_panes(1, 0)
    worksheet.autofilter(0, 0, num_rows, num_cols - 1)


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
    """Write the complete 5-sheet workbook using xlsxwriter.

    xlsxwriter streams data to disk in C and releases the GIL, so the
    server stays responsive and memory stays under Render's 512 MB limit
    even for 30-day reports.
    """
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = OUTPUT_DIR / OUTPUT_FILENAME

    logger.info("Exporting analysis to %s (engine=xlsxwriter) ...", output_path)

    with pd.ExcelWriter(output_path, engine="xlsxwriter") as writer:
        # ---- Sheet 1: Daily Master ---------------------------------------
        dm_headers = [str(c) for c in daily_master.columns]
        daily_master.to_excel(writer, sheet_name=SHEET_DAILY_MASTER, index=False,
                              header=True, startrow=0)
        _format_xlsx_sheet(
            writer.sheets[SHEET_DAILY_MASTER], writer.book,
            dm_headers, len(daily_master),
            pct_cols=[COL_DELIVERY_PERCENT],
            int_cols=[COL_VOLUME, COL_DELIVERABLE_QTY],
            dec_cols=[COL_CLOSE, COL_DELIVERY_VALUE, COL_TRADED_VALUE],
            df=daily_master,
        )

        # ---- Sheet 2: All Stocks -----------------------------------------
        as_headers = [str(c) for c in all_stocks.columns]
        all_stocks.to_excel(writer, sheet_name=SHEET_ALL_STOCKS, index=False)
        _format_xlsx_sheet(
            writer.sheets[SHEET_ALL_STOCKS], writer.book,
            as_headers, len(all_stocks),
            pct_cols=[COL_AVG_DELIVERY_PCT],
            int_cols=[COL_AVG_VOLUME, COL_AVG_DELIVERABLE_QTY, COL_TRADING_DAYS],
            dec_cols=[COL_AVG_DELIVERY_VALUE, COL_AVG_TRADED_VALUE, COL_AVG_CLOSE],
            df=all_stocks,
        )

        # ---- Sheet 3: Top 30 ---------------------------------------------
        tn_headers = [str(c) for c in top_n.columns]
        top_n.to_excel(writer, sheet_name=SHEET_TOP20, index=False)
        _format_xlsx_sheet(
            writer.sheets[SHEET_TOP20], writer.book,
            tn_headers, len(top_n),
            pct_cols=[COL_AVG_DELIVERY_PCT],
            int_cols=[COL_AVG_VOLUME, COL_AVG_DELIVERABLE_QTY, COL_TRADING_DAYS],
            dec_cols=[COL_AVG_DELIVERY_VALUE, COL_AVG_TRADED_VALUE, COL_AVG_CLOSE],
            df=top_n,
        )

        # ---- Sheet 4: Midcap Top 30 --------------------------------------
        mc_headers = [str(c) for c in midcap.columns]
        midcap.to_excel(writer, sheet_name=SHEET_MIDCAP, index=False)
        _format_xlsx_sheet(
            writer.sheets[SHEET_MIDCAP], writer.book,
            mc_headers, len(midcap),
            pct_cols=[COL_AVG_DELIVERY_PCT],
            int_cols=[COL_AVG_VOLUME, COL_AVG_DELIVERABLE_QTY, COL_TRADING_DAYS],
            dec_cols=[COL_AVG_DELIVERY_VALUE, COL_AVG_TRADED_VALUE, COL_AVG_CLOSE],
            df=midcap,
        )

        # ---- Sheet 5: Validation -----------------------------------------
        _write_validation_sheet(writer, vstats, liquidity_filtered_count,
                                len(daily_master), len(all_stocks))

    logger.info("Export complete: 5 sheets, %d symbols.", len(all_stocks))
    return output_path


# ---------------------------------------------------------------------------
# Validation sheet
# ---------------------------------------------------------------------------

def _write_validation_sheet(
    writer: pd.ExcelWriter,
    vstats: ValidationStats,
    liquidity_filtered: int,
    daily_master_rows: int,
    all_stocks_count: int,
) -> None:
    """Build the Validation worksheet using xlsxwriter's native API."""
    def _s(val: object) -> str:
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

    sheet_name = SHEET_VALIDATION
    # Let pandas write the raw data first so the sheet is created
    df = pd.DataFrame(rows, columns=["Metric", "Value"])
    df.to_excel(writer, sheet_name=sheet_name, index=False)

    ws = writer.sheets[sheet_name]
    wb = writer.book

    bold_fmt = wb.add_format({"bold": True, "border": 1})
    normal_fmt = wb.add_format({"border": 1})

    for row_idx, (label, value) in enumerate(rows):
        is_header = str(label).startswith("===") or label == ""
        fmt = bold_fmt if is_header else normal_fmt
        ws.write(row_idx, 0, label, fmt)
        ws.write(row_idx, 1, value, fmt)

    ws.set_column(0, 0, 42)
    ws.set_column(1, 1, 78)
    ws.freeze_panes(1, 0)
