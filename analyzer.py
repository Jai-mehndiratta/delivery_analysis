"""
analyzer.py -- Compute per-symbol delivery statistics.

**Method B**:  Avg Delivery % = sum(DeliverableQty) / sum(Volume) * 100
This is the *volume-weighted* delivery percentage -- the ratio of totals,
not the average of daily percentages.

Ranks are assigned by **Avg Delivery % descending**.

A liquidity + market-cap-proxy filter is applied ONLY to the Top-20 subset.
"""

from __future__ import annotations

import logging

import pandas as pd

from config import (
    COL_AVG_CLOSE,
    COL_AVG_DELIVERABLE_QTY,
    COL_AVG_DELIVERY_PCT,
    COL_AVG_DELIVERY_VALUE,
    COL_AVG_TRADED_VALUE,
    COL_AVG_VOLUME,
    COL_CLOSE,
    COL_DELIVERABLE_QTY,
    COL_DELIVERY_PERCENT,
    COL_DELIVERY_VALUE,
    COL_RANK,
    COL_SYMBOL,
    COL_TRADED_VALUE,
    COL_TRADING_DAYS,
    COL_VOLUME,
    MKT_CAP_PROXY_MAX,
    MKT_CAP_PROXY_MIN,
    MIN_AVG_DELIVERY_VALUE,
    MIN_AVG_TRADED_VALUE,
    MIN_AVG_VOLUME,
    TOP_N,
)

logger = logging.getLogger(__name__)

ANALYSIS_COLUMNS: list[str] = [
    COL_RANK,
    COL_SYMBOL,
    COL_AVG_DELIVERY_PCT,
    COL_AVG_DELIVERY_VALUE,
    COL_AVG_VOLUME,
    COL_AVG_DELIVERABLE_QTY,
    COL_AVG_TRADED_VALUE,
    COL_AVG_CLOSE,
    COL_TRADING_DAYS,
]


def analyze_delivery(
    master: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, int]:
    """Calculate per-symbol delivery statistics.

    **Method B** -- Avg Delivery % = sum(DeliverableQty) / sum(Volume) * 100
    Ranks by Avg Delivery % descending.

    Returns (all_stocks, top_n, midcap_top_n, liquidity_filtered_count).
    """
    if master.empty:
        logger.warning("Master DataFrame is empty.")
        empty = pd.DataFrame(columns=ANALYSIS_COLUMNS)
        return empty, empty, empty, 0

    df = master.copy()

    for col in (COL_DELIVERY_PERCENT, COL_DELIVERABLE_QTY,
                COL_VOLUME, COL_CLOSE, COL_DELIVERY_VALUE, COL_TRADED_VALUE):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    if COL_DELIVERY_VALUE not in df.columns or df[COL_DELIVERY_VALUE].isna().all():
        df[COL_DELIVERY_VALUE] = df[COL_CLOSE] * df[COL_DELIVERABLE_QTY]

    logger.info(
        "Analysing delivery for %d rows across %d unique symbols ...",
        len(df), df[COL_SYMBOL].nunique(),
    )

    # ---- GroupBy -----------------------------------------------------------
    result: pd.DataFrame = df.groupby(COL_SYMBOL, as_index=False).agg(
        **{
            "sum_volume":           (COL_VOLUME, "sum"),
            "sum_deliverable_qty":  (COL_DELIVERABLE_QTY, "sum"),
            COL_AVG_DELIVERY_VALUE: (COL_DELIVERY_VALUE, "mean"),
            COL_AVG_TRADED_VALUE:   (COL_TRADED_VALUE, "mean"),
            COL_AVG_CLOSE:          (COL_CLOSE, "mean"),
            COL_TRADING_DAYS:       (COL_SYMBOL, "count"),
        }
    )

    # Method B: Avg Delivery % = sum(DeliverableQty) / sum(Volume) * 100
    mask = result["sum_volume"] > 0
    result[COL_AVG_DELIVERY_PCT] = 0.0
    result.loc[mask, COL_AVG_DELIVERY_PCT] = (
        result.loc[mask, "sum_deliverable_qty"]
        / result.loc[mask, "sum_volume"] * 100.0
    )

    result[COL_AVG_VOLUME] = (
        result["sum_volume"] / result[COL_TRADING_DAYS]
    ).round(0)

    result[COL_AVG_DELIVERABLE_QTY] = (
        result["sum_deliverable_qty"] / result[COL_TRADING_DAYS]
    ).round(0)

    result = result.drop(columns=["sum_volume", "sum_deliverable_qty"])

    # ---- Round -------------------------------------------------------------
    result[COL_AVG_DELIVERY_PCT]   = result[COL_AVG_DELIVERY_PCT].round(2)
    result[COL_AVG_VOLUME]         = result[COL_AVG_VOLUME].round(0)
    result[COL_AVG_DELIVERABLE_QTY] = result[COL_AVG_DELIVERABLE_QTY].round(0)
    result[COL_AVG_DELIVERY_VALUE] = result[COL_AVG_DELIVERY_VALUE].round(2)
    result[COL_AVG_TRADED_VALUE]   = result[COL_AVG_TRADED_VALUE].round(2)
    result[COL_AVG_CLOSE]          = result[COL_AVG_CLOSE].round(2)

    # ---- Sort by Avg Delivery % descending ---------------------------------
    result = result.sort_values(COL_AVG_DELIVERY_PCT, ascending=False)
    result = result.reset_index(drop=True)
    result.insert(0, COL_RANK, range(1, len(result) + 1))

    # ---- Liquidity + market-cap-proxy filter (Top 20 ONLY) -----------------
    vol_ok = result[COL_AVG_VOLUME].fillna(0) >= MIN_AVG_VOLUME
    dv_ok = result[COL_AVG_DELIVERY_VALUE].fillna(0) >= MIN_AVG_DELIVERY_VALUE
    tv_ok = result[COL_AVG_TRADED_VALUE].fillna(0) >= MIN_AVG_TRADED_VALUE if MIN_AVG_TRADED_VALUE > 0 else True

    liq_mask = vol_ok & dv_ok & tv_ok
    before_liq = len(result)
    liquid = result.loc[liq_mask].copy()

    if liquid.empty:
        logger.warning(
            "Liquidity filter removed all %d stocks. Showing Top 20 unfiltered.",
            before_liq,
        )
        liquid = result.head(20).copy()
        liq_removed = 0
    else:
        liq_removed = before_liq - len(liquid)

    liquid = liquid.reset_index(drop=True)
    liquid[COL_RANK] = range(1, len(liquid) + 1)

    # ---- Midcap filter (5000 Cr – 100000 Cr) ------------------------------
    mid_ok = (
        (liquid[COL_AVG_TRADED_VALUE].fillna(0) >= MKT_CAP_PROXY_MIN) &
        (liquid[COL_AVG_TRADED_VALUE].fillna(0) <= MKT_CAP_PROXY_MAX)
    )
    midcap = liquid.loc[mid_ok].head(TOP_N).copy()
    midcap = midcap.reset_index(drop=True)
    midcap[COL_RANK] = range(1, len(midcap) + 1)

    # ---- Final column ordering ---------------------------------------------
    all_cols = [c for c in ANALYSIS_COLUMNS if c in result.columns]
    result = result[all_cols]
    liquid = liquid[[c for c in all_cols if c in liquid.columns]].head(TOP_N)
    midcap = midcap[[c for c in all_cols if c in midcap.columns]]

    logger.info(
        "Analysis complete: %d symbols.  "
        "Delivery %% range: %.2f - %.2f.  "
        "Liquidity filter removed %d.  Midcap matches: %d.",
        len(result),
        result[COL_AVG_DELIVERY_PCT].min(),
        result[COL_AVG_DELIVERY_PCT].max(),
        liq_removed,
        len(midcap),
    )

    return result, liquid, midcap, liq_removed
