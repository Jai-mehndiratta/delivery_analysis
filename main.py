"""
main.py -- Entry point for the Delivery Analysis Tool.

Orchestrates the full pipeline:

1. Prompt the user for a start date and end date.
2. Discover files in ``input/NSE/`` and ``input/BSE/``.
3. Parse & merge all data into a master DataFrame.
4. Calculate per-symbol delivery statistics.
5. Export results to ``output/Delivery_Analysis.xlsx``.
"""

from __future__ import annotations

import logging
import sys
from datetime import date, datetime

from analyzer import analyze_delivery
from config import LOG_DATEFMT, LOG_FORMAT, OUTPUT_DIR
from downloader import discover_files
from exporter import export_analysis
from parser import build_master_dataframe

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format=LOG_FORMAT,
    datefmt=LOG_DATEFMT,
    stream=sys.stdout,
)
logger = logging.getLogger("delivery_analysis")


# ---------------------------------------------------------------------------
# User-input helpers
# ---------------------------------------------------------------------------

def _prompt_date(label: str) -> date:
    """Prompt the user for a date and keep asking until a valid
    ``YYYY-MM-DD`` string is entered.

    Parameters
    ----------
    label : str
        Human-readable name for the date (e.g. ``"Start"``).

    Returns
    -------
    date
    """
    while True:
        raw = input(f"Enter {label} Date (YYYY-MM-DD): ").strip().lstrip("﻿")
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            logger.warning(
                "Invalid date '%s'.  Please use YYYY-MM-DD format.",
                raw,
            )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    """Run the delivery analysis pipeline."""
    logger.info("=" * 60)
    logger.info("  DELIVERY PERCENTAGE ANALYSIS")
    logger.info("=" * 60)

    # ---- 1. Get date range -------------------------------------------------
    print("\n" + "-" * 40)
    start_date = _prompt_date("Start")
    end_date = _prompt_date("End")

    if start_date > end_date:
        logger.warning(
            "Start date %s is after end date %s -- swapping them.",
            start_date,
            end_date,
        )
        start_date, end_date = end_date, start_date

    logger.info("Date range: %s  ->  %s", start_date.isoformat(), end_date.isoformat())

    # ---- 2. Discover files -------------------------------------------------
    discovered = discover_files(start_date, end_date)

    if discovered.total_count == 0:
        logger.warning(
            "No files found in the date range %s - %s.  "
            "Please place files in '%s' or '%s' and try again.",
            start_date.isoformat(),
            end_date.isoformat(),
            "input/NSE/",
            "input/BSE/",
        )
        return

    # ---- 3. Parse & merge --------------------------------------------------
    master = build_master_dataframe(discovered)

    if master.empty:
        logger.warning(
            "Master DataFrame is empty after parsing.  "
            "Check that your input files contain valid data."
        )
        return

    # ---- 4. Analyse --------------------------------------------------------
    analysis = analyze_delivery(master)

    if analysis.empty:
        logger.warning("Analysis produced no results.")
        return

    # ---- 5. Export ---------------------------------------------------------
    output_path = export_analysis(analysis)

    print("\n" + "=" * 60)
    print(f"  ANALYSIS COMPLETE")
    print(f"  Output: {output_path}")
    print(f"  Symbols analysed: {len(analysis)}")
    print(f"  Top 5 by Avg Delivery %:")
    for i, row in analysis.head(5).iterrows():
        print(
            f"    {i + 1:>2}. {row['Symbol']:<12s}  "
            f"{row['Avg Delivery %']:>8.2f}%"
        )
    print("=" * 60 + "\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
        sys.exit(0)
    except Exception:
        logger.exception("Unhandled error - aborting.")
        sys.exit(1)
