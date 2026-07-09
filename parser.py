"""
parser.py -- Parse NSE & BSE files, merge NSE BhavCopy + MTO on
(Date, Symbol, Series), combine NSE + BSE by summing volumes, and
produce a clean daily-master DataFrame.

Equity filtering uses *all* available fields -- SctySrs, MTO Series,
ISIN patterns, symbol patterns, and instrument-type columns -- to
exclude debt, NCDs, gold bonds, government securities, InvITs, REITs,
and ETFs.

BSE parsers are fully isolated in :func:`parse_bse_bhavcopy` and
:func:`parse_bse_delivery`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from config import (
    BH_INSTRUMENT_TYPE_COLS,
    BSE_EQUITY_SERIES,
    COL_CLOSE,
    COL_DATE,
    COL_DELIVERABLE_QTY,
    COL_DELIVERY_PERCENT,
    COL_DELIVERY_VALUE,
    COL_EXCHANGE,
    COL_ISIN,
    COL_SERIES,
    COL_SYMBOL,
    COL_TRADED_VALUE,
    COL_VOLUME,
    MASTER_COLUMNS,
    MTO_EQUITY_SERIES,
    NON_EQUITY_ISIN_PATTERNS,
    NON_EQUITY_SYMBOL_PATTERNS,
    NSE_EQUITY_SERIES,
)

logger = logging.getLogger(__name__)

# ======================================================================
# Validation accumulator
# ======================================================================


@dataclass
class ValidationStats:
    """Collects statistics across the pipeline for the Validation sheet."""

    nse_bhavcopy_files: int = 0
    nse_mto_files: int = 0
    bse_bhavcopy_files: int = 0
    bse_delivery_files: int = 0
    total_bhavcopy_rows: int = 0
    total_mto_rows: int = 0
    rows_after_merge: int = 0
    rows_after_equity_filter: int = 0
    rows_after_liquidity_filter: int = 0
    final_stocks_analysed: int = 0
    missing_bhavcopy_dates: list[str] = field(default_factory=list)
    missing_mto_dates: list[str] = field(default_factory=list)
    duplicate_symbols: list[str] = field(default_factory=list)
    duplicate_dates: list[str] = field(default_factory=list)
    files_skipped: list[str] = field(default_factory=list)
    non_equity_symbols_removed: list[str] = field(default_factory=list)


# ======================================================================
# Helpers
# ======================================================================


def _normalise_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip().upper() for c in df.columns]
    return df


def _safe_read_csv(filepath: Path, **kwargs: Any) -> pd.DataFrame:
    for enc in ("utf-8", "latin-1", "cp1252", "utf-8-sig", "iso-8859-1"):
        try:
            return pd.read_csv(filepath, encoding=enc, **kwargs)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return pd.read_csv(filepath, **kwargs)


def _clean_str(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip().str.upper().str.strip("'\"")


def _to_numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


# ======================================================================
# Non-equity detection  (multi-field)
# ======================================================================

# Pre-compiled regex patterns
_NON_EQUITY_SYM_RE = [re.compile(p, re.IGNORECASE) for p in NON_EQUITY_SYMBOL_PATTERNS]
_NON_EQUITY_ISN_RE = [re.compile(p, re.IGNORECASE) for p in NON_EQUITY_ISIN_PATTERNS]


def _is_non_equity_by_pattern(symbol: str, isin: str) -> bool:
    """Return ``True`` if *symbol* or *isin* matches known non-equity patterns."""
    s = str(symbol).strip().upper()
    i = str(isin).strip().upper()

    for pat in _NON_EQUITY_SYM_RE:
        if pat.search(s):
            return True
    for pat in _NON_EQUITY_ISN_RE:
        if pat.search(i):
            return True
    return False


def _is_equity_by_bhavcopy_fields(
    series_val: str,
    symbol: str,
    isin: str,
    extra_fields: dict[str, str],
) -> bool:
    """Decide whether a BhavCopy row represents ordinary listed equity.

    Uses *all* available signals:
    1. SctySrs must be in the equity set.
    2. Symbol must not match debt / NCD / gold-bond patterns.
    3. ISIN must not match government-security patterns.
    4. Instrument-type columns (FinInstrmTp, …) must not signal non-equity.
    """
    s = str(series_val).strip().upper()

    # Primary filter: SctySrs
    if s not in NSE_EQUITY_SERIES:
        return False

    # Secondary: pattern-based exclusion
    if _is_non_equity_by_pattern(symbol, isin):
        return False

    # Tertiary: instrument-type columns (if present)
    for _key, val in extra_fields.items():
        v = str(val).strip().upper()
        if v in {"DEBT", "NCD", "GS", "GB", "GOVTSEC", "GOLD", "BOND",
                 "REIT", "INVIT", "ETF", "MUTFUND", "PREFERENCE"}:
            return False
        if "DEBENTURE" in v or "BOND" in v or "GOVERNMENT" in v:
            return False
        if "ETF" in v or "MUTUAL" in v or "EXCHANGE TRADED" in v:
            return False
        # AMC-managed products (gold/silver/liquid funds mislabeled as EQ)
        if "AMC" in v and any(
            w in v for w in ("GOLD", "SILVER", "LIQUID", "NASDAQ",
                             "NIFTY", "SENSEX", "BANK", "ETF")
        ):
            return False
        # Commodity ETF wrappers
        if "EDEL" in v and "SILVER" in v:
            return False

    return True

    return True


def _is_equity_by_mto_fields(
    mto_series: str,
    isin: str,
) -> bool:
    """Decide whether an MTO row represents equity.

    Uses:
    1. MTO Series must be in the equity settlement set.
    2. ISIN must not match government / non-equity patterns.
    """
    ms = str(mto_series).strip().upper()
    if ms not in MTO_EQUITY_SERIES:
        return False
    if _is_non_equity_by_pattern("", isin):
        return False
    return True


def _is_bse_equity(series_val: str, symbol: str, isin: str,
                   extra_fields: dict[str, str] | None = None) -> bool:
    """Decide whether a BSE BhavCopy row is ordinary listed equity.

    BSE uses different SctySrs codes: A/B/T/Z/M/MS/MT = equity.
    Also checks FinInstrmNm for ETF/mutual-fund keywords.
    """
    s = str(series_val).strip().upper()
    if s not in BSE_EQUITY_SERIES:
        return False
    if _is_non_equity_by_pattern(symbol, isin):
        return False
    # ETF / mutual fund check via instrument name
    if extra_fields:
        for _key, val in extra_fields.items():
            v = str(val).strip().upper()
            if "ETF" in v or "MUTUAL" in v or "EXCHANGE TRADED" in v:
                return False
            if "AMC" in v and any(
                w in v for w in ("GOLD", "SILVER", "LIQUID", "NASDAQ",
                                 "NIFTY", "SENSEX", "BANK")
            ):
                return False
    return True


# ======================================================================
# NSE BhavCopy parser
# ======================================================================

_BHAVCOPY_COL_MAP: dict[str, str] = {
    # Symbol
    "SYMBOL": COL_SYMBOL,
    "TCKRSYMB": COL_SYMBOL,
    # ISIN
    "ISIN": COL_ISIN,
    # Series
    "SERIES": COL_SERIES,
    "SCTYSRS": COL_SERIES,
    # Close
    "CLOSE": COL_CLOSE,
    "CLOSE_PRICE": COL_CLOSE,
    "CLSPRIC": COL_CLOSE,
    "CLOSEPRICE": COL_CLOSE,
    "LAST_PRICE": COL_CLOSE,
    # Volume
    "TOTTRDQTY": COL_VOLUME,
    "TTL_TRD_QNTY": COL_VOLUME,
    "TTLTRADGVOL": COL_VOLUME,
    "TURNOVERVOL": COL_VOLUME,
    "VOLUME": COL_VOLUME,
    "TRADEDQTY": COL_VOLUME,
    # Delivery % (available in UDiFF format)
    "DELIV_PER": COL_DELIVERY_PERCENT,
    "DELIVERY_PER": COL_DELIVERY_PERCENT,
    # Total Traded Value (market-cap proxy)
    "TTLTRFVAL": COL_TRADED_VALUE,
    "TOTTRDVAL": COL_TRADED_VALUE,
    # Date
    "TRADDT": COL_DATE,
    "TICKDT": COL_DATE,
    "TIMESTAMP": COL_DATE,
    "DATE": COL_DATE,
    "TCKRDATE": COL_DATE,
}


def parse_nse_bhavcopy(filepath: Path) -> pd.DataFrame:
    """Parse a single NSE BhavCopy CSV.

    Returns columns: Date, ISIN, Symbol, Series, Close, Volume.
    Only rows passing multi-field equity checks are kept.
    """
    logger.debug("  Parsing NSE BhavCopy: %s", filepath.name)
    try:
        raw = _safe_read_csv(filepath)
    except Exception as exc:
        logger.error("  Failed to read %s: %s", filepath.name, exc)
        return pd.DataFrame()

    if raw.empty:
        return pd.DataFrame()

    raw = _normalise_columns(raw)

    # Build rename map
    rename_map: dict[str, str] = {}
    for src, dst in _BHAVCOPY_COL_MAP.items():
        if src in raw.columns and src not in rename_map:
            rename_map[src] = dst

    needed = {COL_SYMBOL, COL_CLOSE, COL_VOLUME}
    if not needed.issubset(set(rename_map.values())):
        logger.warning("  %s: missing required columns.", filepath.name)
        return pd.DataFrame()

    # Select renamed columns + keep instrument-type columns for ETF detection
    selected_cols = list(rename_map.keys())
    for col in BH_INSTRUMENT_TYPE_COLS:
        if col in raw.columns and col not in selected_cols:
            selected_cols.append(col)
    df = raw[selected_cols].rename(columns=rename_map).copy()

    # ---- Clean strings ------------------------------------------------------
    df[COL_SYMBOL] = _clean_str(df[COL_SYMBOL])
    if COL_ISIN in df.columns:
        df[COL_ISIN] = _clean_str(df[COL_ISIN])
    else:
        df[COL_ISIN] = df[COL_SYMBOL]

    if COL_SERIES in df.columns:
        df[COL_SERIES] = _clean_str(df[COL_SERIES])
    else:
        df[COL_SERIES] = "EQ"

    # ---- Multi-field equity filter -----------------------------------------
    extra_col_names = [c for c in BH_INSTRUMENT_TYPE_COLS if c in df.columns]
    mask = df.apply(
        lambda row: _is_equity_by_bhavcopy_fields(
            row[COL_SERIES],
            row[COL_SYMBOL],
            row[COL_ISIN],
            {k: row.get(k, "") for k in extra_col_names},
        ),
        axis=1,
    )
    before = len(df)
    df = df.loc[mask].copy()
    logger.debug("    Equity filter: %d -> %d rows", before, len(df))

    # ---- Coerce numerics ---------------------------------------------------
    df[COL_CLOSE] = _to_numeric(df[COL_CLOSE])
    df[COL_VOLUME] = _to_numeric(df[COL_VOLUME])

    # ---- Date --------------------------------------------------------------
    if COL_DATE in df.columns:
        df[COL_DATE] = pd.to_datetime(df[COL_DATE], errors="coerce").dt.date
    else:
        df[COL_DATE] = _extract_date_from_filename(filepath)

    df = df.dropna(subset=[COL_DATE, COL_SYMBOL])
    df = df.drop_duplicates(subset=[COL_DATE, COL_ISIN, COL_SERIES])

    keep = [COL_DATE, COL_ISIN, COL_SYMBOL, COL_SERIES, COL_CLOSE,
            COL_VOLUME, COL_TRADED_VALUE]
    return df[[c for c in keep if c in df.columns]]


def _extract_date_from_filename(filepath: Path) -> date | None:
    """Try to extract a trading date from various filename patterns."""
    name = filepath.name.upper().replace(".CSV", "").replace(".DAT", "").replace(".ZIP", "")
    # UDiFF: BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000
    m = re.search(r"_(\d{4})(\d{2})(\d{2})_F_", name)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    # cmDDMONYYYY  (legacy BhavCopy)
    m = re.search(r"CM(\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(\d{4})", name)
    if m:
        try:
            return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %b %Y").date()
        except ValueError:
            pass
    # MTO_DDMMYYYY
    m = re.search(r"MTO[_-](\d{2})(\d{2})(\d{4})", name)
    if m:
        try:
            return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %m %Y").date()
        except ValueError:
            pass
    # Generic DDMMYYYY  (avoid false positives by requiring 8-digit run)
    m = re.search(r"[_-](\d{2})(\d{2})(\d{4})[_.]", name)
    if m:
        try:
            return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %m %Y").date()
        except ValueError:
            pass
    return None


# ======================================================================
# NSE MTO parser
# ======================================================================

_MTO_COLS = [
    "RecordType", "SrNo", "SecurityName", "Series",
    "TradedQty", "DeliverableQty", "DeliveryPercent",
]


def parse_nse_mto(filepath: Path) -> pd.DataFrame:
    """Parse a single NSE MTO ``.DAT`` file.

    Skips 4 header lines.  Extracts trade date from line 3.
    ``SecurityName`` is treated as the ISIN.

    Only rows with equity MTO series (EQ, E1) are kept.
    Additional ISIN-pattern filtering removes government securities.
    """
    logger.debug("  Parsing NSE MTO: %s", filepath.name)

    # Extract trade date from line 3
    trade_date: date | None = None
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i == 2:
                    m = re.search(r"Trade Date\s*<(\d{2})-(\w{3})-(\d{4})>",
                                  line, re.IGNORECASE)
                    if m:
                        try:
                            trade_date = datetime.strptime(
                                f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %b %Y"
                            ).date()
                        except ValueError:
                            pass
                    break
    except Exception:
        pass

    if trade_date is None:
        trade_date = _extract_date_from_filename(filepath)

    # Parse CSV body
    try:
        raw = _safe_read_csv(filepath, skiprows=4, header=None, names=_MTO_COLS)
    except Exception as exc:
        logger.error("  Failed to read MTO %s: %s", filepath.name, exc)
        return pd.DataFrame()

    if raw.empty:
        return pd.DataFrame()

    df = raw.copy()

    # Clean
    df[COL_ISIN] = _clean_str(df["SecurityName"])
    mto_series = _clean_str(df["Series"])
    df[COL_VOLUME] = _to_numeric(df["TradedQty"])
    df[COL_DELIVERABLE_QTY] = _to_numeric(df["DeliverableQty"])
    df[COL_DELIVERY_PERCENT] = _to_numeric(df["DeliveryPercent"])

    # Only RecordType 20 (delivery records)
    df = df[df["RecordType"].astype(str).str.strip() == "20"]

    # ---- Equity filter on MTO side -----------------------------------------
    mask = mto_series.apply(
        lambda s: _is_equity_by_mto_fields(s, "")
    )
    # Also apply ISIN-based filter
    isin_mask = df[COL_ISIN].apply(
        lambda i: not _is_non_equity_by_pattern("", i)
    )
    before = len(df)
    df = df.loc[mask & isin_mask].copy()
    logger.debug("    MTO equity filter: %d -> %d rows", before, len(df))

    df = df.dropna(subset=[COL_ISIN])

    if trade_date:
        df[COL_DATE] = trade_date

    keep = [COL_DATE, COL_ISIN, COL_VOLUME,
            COL_DELIVERABLE_QTY, COL_DELIVERY_PERCENT]
    df = df[[c for c in keep if c in df.columns]].drop_duplicates(
        subset=[COL_DATE, COL_ISIN]
    )

    # Preserve the MTO series for downstream (needed for merge key)
    # We keep it as a separate column name to avoid clashing with BhavCopy Series
    return df


# ======================================================================
# BSE parsers  (ISOLATED)
# ======================================================================

_BSE_BHAV_COL_MAP: dict[str, list[str]] = {
    COL_DATE:    ["TRADDT", "BIZDT", "DATE", "TRADING_DATE", "TIMESTAMP"],
    COL_SYMBOL:  ["TCKRSYMB", "SYMBOL", "SC_NAME", "SC_CODE", "SECURITY", "TICKER"],
    COL_ISIN:    ["ISIN"],
    COL_CLOSE:   ["CLSPRIC", "CLOSE_PRICE", "CLOSE", "CLOSEPRICE", "LAST_PRICE"],
    COL_TRADED_VALUE: ["TTLTRFVAL", "TOTTRDVAL", "TURNOVER"],
    COL_VOLUME:  ["TTLTRADGVOL", "TOTTRDQTY", "NO_OF_SHRS", "VOLUME", "TRADEDQTY",
                  "TTL_TRD_QNTY"],
    COL_SERIES:  ["SCTYSRS", "SERIES", "SC_GROUP", "SC_TYPE", "SECURITY_TYPE"],
}

_BSE_DEL_COL_MAP: dict[str, list[str]] = {
    COL_DATE:              ["DATE", "TRADING_DATE", "TRADDT", "TIMESTAMP"],
    COL_SYMBOL:            ["SC_NAME", "SC_CODE", "SYMBOL", "SECURITY", "ISIN"],
    COL_VOLUME:            ["TRADEDQTY", "NO_OF_SHRS", "VOLUME", "TURNOVER"],
    COL_DELIVERABLE_QTY:   ["DELIVERABLEQTY", "DELIV_QTY", "DELIVERYQTY", "DLVR_QTY"],
    COL_DELIVERY_PERCENT:  ["DELIVERYPERCENT", "DELIVERY_PERCENT", "DELIV_PERCENT",
                             "DLVR_PCNT", "DELIVERY%"],
}


def _parse_bse_generic(
    filepath: Path,
    col_map: dict[str, list[str]],
    label: str,
) -> pd.DataFrame:
    """Generic BSE CSV parser -- maps BSE columns to standard names."""
    logger.debug("  Parsing %s: %s", label, filepath.name)
    try:
        raw = _safe_read_csv(filepath)
    except Exception as exc:
        logger.error("  Failed to read %s: %s", filepath.name, exc)
        return pd.DataFrame()

    if raw.empty:
        return pd.DataFrame()

    # Reject HTML
    first_line = str(raw.iloc[0, 0]) if len(raw.columns) > 0 else ""
    if first_line.strip().upper().startswith("<!DOCTYPE") or \
       first_line.strip().startswith("<html"):
        logger.warning("  %s contains HTML -- skipping.", filepath.name)
        return pd.DataFrame()

    raw = _normalise_columns(raw)

    rename_map: dict[str, str] = {}
    for std_name, bse_headers in col_map.items():
        for hdr in bse_headers:
            if hdr in raw.columns and hdr not in rename_map:
                rename_map[hdr] = std_name
                break

    df = raw[list(rename_map.keys())].rename(columns=rename_map).copy()

    if COL_SYMBOL in df.columns:
        df[COL_SYMBOL] = _clean_str(df[COL_SYMBOL])
    if COL_ISIN not in df.columns:
        df[COL_ISIN] = df.get(COL_SYMBOL, pd.Series(dtype=str))
    else:
        df[COL_ISIN] = _clean_str(df[COL_ISIN])
    if COL_DATE in df.columns:
        df[COL_DATE] = pd.to_datetime(df[COL_DATE], errors="coerce").dt.date
    if COL_CLOSE in df.columns:
        df[COL_CLOSE] = _to_numeric(df[COL_CLOSE])
    if COL_VOLUME in df.columns:
        df[COL_VOLUME] = _to_numeric(df[COL_VOLUME])
    if COL_SERIES not in df.columns:
        df[COL_SERIES] = "EQ"

    for col_ in (COL_DELIVERABLE_QTY, COL_DELIVERY_PERCENT):
        if col_ in df.columns:
            df[col_] = _to_numeric(df[col_])

    # Apply BSE-specific equity filtering
    if COL_SERIES in df.columns:
        # Collect instrument-name columns for ETF detection
        extra_cols = {}
        for c in BH_INSTRUMENT_TYPE_COLS:
            if c in df.columns:
                extra_cols[c] = df[c]
        mask = df.apply(
            lambda row: _is_bse_equity(
                row.get(COL_SERIES, ""),
                row.get(COL_SYMBOL, ""),
                row.get(COL_ISIN, ""),
                {k: row.get(k, "") for k in extra_cols},
            ),
            axis=1,
        )
        before = len(df)
        df = df.loc[mask].copy()
        logger.debug("    BSE equity filter: %d -> %d rows", before, len(df))

    df = df.dropna(subset=[COL_DATE, COL_SYMBOL])

    return df


def parse_bse_bhavcopy(filepath: Path) -> pd.DataFrame:
    """Parse a BSE BhavCopy CSV.  **Isolated**."""
    return _parse_bse_generic(filepath, _BSE_BHAV_COL_MAP, "BSE BhavCopy")


def parse_bse_delivery(filepath: Path) -> pd.DataFrame:
    """Parse a BSE Delivery Position CSV.  **Isolated**."""
    return _parse_bse_generic(filepath, _BSE_DEL_COL_MAP, "BSE Delivery")


# ======================================================================
# NSE merge:  BhavCopy + MTO   (key: Date, Symbol, Series)
# ======================================================================

def _build_nse_dataframe(
    bhavcopy_files: list[Path],
    mto_files: list[Path],
    vstats: ValidationStats,
) -> pd.DataFrame:
    """Parse all NSE files and merge BhavCopy with MTO.

    Steps:
    1. Parse all BhavCopy files.
       - Build a global  ISIN -> (Symbol, Series)  lookup.
       - Build a per-ISIN  date -> Close  lookup for backfill.
    2. Parse all MTO files.
       - Filter to equity settlement series.
       - Filter by the equity-ISIN whitelist from BhavCopy.
    3. Map ISIN to (Symbol, Series) using the lookup.
    4. Attach Close from same-date BhavCopy, or nearest-date backfill.
    5. Merge on (Date, Symbol, Series).
    """
    vstats.nse_bhavcopy_files = len(bhavcopy_files)
    vstats.nse_mto_files = len(mto_files)

    # ---- 1. Parse all BhavCopies -------------------------------------------
    bh_frames: list[pd.DataFrame] = []
    for fp in bhavcopy_files:
        df = parse_nse_bhavcopy(fp)
        if not df.empty:
            bh_frames.append(df)
        else:
            vstats.files_skipped.append(f"BhavCopy: {fp.name}")

    # Build ISIN -> (Symbol, Series) lookup (most common mapping across all dates)
    isin_to_symbol: dict[str, str] = {}
    isin_to_series: dict[str, str] = {}
    # Build ISIN -> sorted list of (date, Close) for backfill
    isin_close_history: dict[str, list[tuple[date, float]]] = {}

    if bh_frames:
        bh_all = pd.concat(bh_frames, ignore_index=True)
        vstats.total_bhavcopy_rows = len(bh_all)

        # ISIN -> Symbol (most frequent)
        sym_map = bh_all.groupby(COL_ISIN)[COL_SYMBOL].agg(
            lambda x: x.value_counts().index[0]
        )
        isin_to_symbol = sym_map.to_dict()

        # ISIN -> Series (most frequent)
        ser_map = bh_all.groupby(COL_ISIN)[COL_SERIES].agg(
            lambda x: x.value_counts().index[0]
        )
        isin_to_series = ser_map.to_dict()

        # ISIN -> Close history (sorted by date for backfill)
        isin_tradedval_history: dict[str, list[tuple[date, float]]] = {}
        for isin_val, grp in bh_all.groupby(COL_ISIN):
            closes = [
                (d, c) for d, c in zip(grp[COL_DATE], grp[COL_CLOSE])
                if pd.notna(d) and pd.notna(c)
            ]
            closes.sort(key=lambda x: x[0])
            isin_close_history[isin_val] = closes
            if COL_TRADED_VALUE in grp.columns:
                tvs = [
                    (d, tv) for d, tv in zip(grp[COL_DATE], grp[COL_TRADED_VALUE])
                    if pd.notna(d) and pd.notna(tv)
                ]
                tvs.sort(key=lambda x: x[0])
                isin_tradedval_history[isin_val] = tvs

    # ---- 2. Parse all MTOs -------------------------------------------------
    mto_frames: list[pd.DataFrame] = []
    for fp in mto_files:
        df = parse_nse_mto(fp)
        if not df.empty:
            mto_frames.append(df)
        else:
            vstats.files_skipped.append(f"MTO: {fp.name}")

    if not mto_frames:
        logger.warning("No valid MTO data parsed.")
        return pd.DataFrame()

    mto_all = pd.concat(mto_frames, ignore_index=True)
    vstats.total_mto_rows = len(mto_all)

    # ---- 3. Match MTO to BhavCopy equity set ------------------------------
    # The MTO SecurityName column can contain EITHER ISIN codes OR trading
    # symbols depending on the format version.  Build both lookups.
    equity_isins: set[str] = set()
    symbol_to_isin: dict[str, str] = {}
    symbol_to_series: dict[str, str] = {}

    if bh_frames:
        bh_all = pd.concat(bh_frames, ignore_index=True)
        equity_isins = set(bh_all[COL_ISIN].dropna().unique())
        # Symbol -> ISIN mapping (first ISIN per symbol)
        for _, row_ in bh_all[[COL_ISIN, COL_SYMBOL, COL_SERIES]].dropna(
            subset=[COL_ISIN, COL_SYMBOL]
        ).drop_duplicates(subset=[COL_SYMBOL]).iterrows():
            sym = str(row_[COL_SYMBOL]).strip().upper()
            symbol_to_isin[sym] = str(row_[COL_ISIN]).strip().upper()
            symbol_to_series[sym] = str(row_[COL_SERIES]).strip().upper()

        equity_symbols: set[str] = set(symbol_to_isin.keys())

        before = len(mto_all)

        # Try matching MTO SecurityName against ISIN set first, then symbol set
        mto_sec = mto_all[COL_ISIN]  # SecurityName from MTO

        matched_isin = mto_sec.isin(equity_isins)
        matched_sym = mto_sec.isin(equity_symbols)

        # For rows where SecurityName is a symbol (not ISIN), map to the
        # correct ISIN from BhavCopy
        mto_all.loc[matched_sym & ~matched_isin, COL_ISIN] = (
            mto_all.loc[matched_sym & ~matched_isin, COL_ISIN].map(symbol_to_isin)
        )
        # Re-check after mapping
        matched_isin = mto_all[COL_ISIN].isin(equity_isins)

        non_eq = mto_all[~matched_isin]
        if not non_eq.empty:
            sample = non_eq[COL_ISIN].unique()[:20]
            logger.info("  Excluding %d non-equity rows (sample: %s)",
                        len(non_eq), ", ".join(sample))
            vstats.non_equity_symbols_removed = list(sample)

        mto_all = mto_all[matched_isin].copy()
        logger.info("  BhavCopy whitelist filter: %d -> %d rows", before, len(mto_all))

    vstats.rows_after_equity_filter = len(mto_all)

    if mto_all.empty:
        logger.warning("No equity MTO data after filtering.")
        return pd.DataFrame()

    # ---- 4. Map ISIN -> (Symbol, Series) ----------------------------------
    mto_all[COL_SYMBOL] = mto_all[COL_ISIN].map(isin_to_symbol).fillna(
        mto_all[COL_ISIN].map(
            {v: k for k, v in symbol_to_isin.items()}  # reverse: ISIN -> Symbol
        )
    )
    mto_all[COL_SERIES] = mto_all[COL_ISIN].map(isin_to_series)

    # Final fallback
    mto_all[COL_SYMBOL] = mto_all[COL_SYMBOL].fillna(mto_all[COL_ISIN])
    mto_all[COL_SERIES] = mto_all[COL_SERIES].fillna("EQ")

    # ---- 5. Attach Close price --------------------------------------------
    # Priority: (a) same-date BhavCopy, (b) nearest available BhavCopy date
    closes: list[float] = []
    for _, row in mto_all.iterrows():
        isin_val = row[COL_ISIN]
        row_date = row[COL_DATE]
        c = _lookup_close(isin_close_history.get(isin_val, []), row_date)
        closes.append(c)
    mto_all[COL_CLOSE] = closes
    mto_all[COL_CLOSE] = _to_numeric(mto_all[COL_CLOSE])

    # Attach TradedValue from same-date BhavCopy
    traded_vals: list[float] = []
    for _, row in mto_all.iterrows():
        isin_val = row[COL_ISIN]
        row_date = row[COL_DATE]
        tv = _lookup_close(isin_tradedval_history.get(isin_val, []), row_date)
        traded_vals.append(tv)
    mto_all[COL_TRADED_VALUE] = traded_vals
    mto_all[COL_TRADED_VALUE] = _to_numeric(mto_all[COL_TRADED_VALUE])

    # ---- 6. Assemble result -----------------------------------------------
    mto_all[COL_EXCHANGE] = "NSE"
    mto_all[COL_DELIVERY_VALUE] = mto_all[COL_CLOSE] * mto_all[COL_DELIVERABLE_QTY]

    # Drop rows without a valid date or symbol
    mto_all = mto_all.dropna(subset=[COL_DATE, COL_SYMBOL])

    # Detect duplicates: same Date + Symbol appearing more than once
    dup_mask = mto_all.duplicated(subset=[COL_DATE, COL_SYMBOL], keep=False)
    if dup_mask.any():
        dup_syms = mto_all.loc[dup_mask, COL_SYMBOL].unique()[:30]
        vstats.duplicate_symbols = list(dup_syms)
        logger.info("  Duplicate (Date, Symbol) rows detected: %d symbols affected",
                     len(dup_syms))
        # Keep first occurrence for duplicates
        mto_all = mto_all.drop_duplicates(subset=[COL_DATE, COL_SYMBOL], keep="first")

    vstats.rows_after_merge = len(mto_all)

    keep = [
        COL_DATE, COL_SYMBOL, COL_SERIES, COL_EXCHANGE,
        COL_CLOSE, COL_VOLUME, COL_DELIVERABLE_QTY,
        COL_DELIVERY_PERCENT, COL_DELIVERY_VALUE, COL_TRADED_VALUE,
    ]
    result = mto_all[[c for c in keep if c in mto_all.columns]].copy()

    # Final numeric coercion
    for col_ in (COL_CLOSE, COL_VOLUME, COL_DELIVERABLE_QTY,
                 COL_DELIVERY_PERCENT, COL_DELIVERY_VALUE):
        result[col_] = _to_numeric(result[col_])

    logger.info("  NSE merged: %d rows.", len(result))
    return result


def _lookup_close(
    history: list[tuple[date, float]],
    target_date: date,
) -> float:
    """Return the Close price for *target_date* from *history*.

    - Exact match: return that Close.
    - Nearest earlier date: return that Close.
    - If no history at all: return NaN.
    """
    if not history:
        return float("nan")

    # Exact match
    for d, c in history:
        if d == target_date:
            return c

    # Nearest earlier date
    earlier = [(d, c) for d, c in history if d < target_date]
    if earlier:
        return earlier[-1][1]  # most recent before target

    # If no earlier, use the first available (nearest future)
    return history[0][1]


# ======================================================================
# BSE merge
# ======================================================================

def _build_bse_dataframe(
    bhavcopy_files: list[Path],
    delivery_files: list[Path],
    vstats: ValidationStats,
) -> pd.DataFrame:
    """Parse BSE files and merge BhavCopy with Delivery on (Date, Symbol)."""
    vstats.bse_bhavcopy_files = len(bhavcopy_files)
    vstats.bse_delivery_files = len(delivery_files)

    bh_frames = [parse_bse_bhavcopy(fp) for fp in bhavcopy_files]
    bh_frames = [d for d in bh_frames if not d.empty]

    dl_frames = [parse_bse_delivery(fp) for fp in delivery_files]
    dl_frames = [d for d in dl_frames if not d.empty]

    if not bh_frames and not dl_frames:
        return pd.DataFrame()

    bh_all = pd.concat(bh_frames, ignore_index=True) if bh_frames else pd.DataFrame()
    dl_all = pd.concat(dl_frames, ignore_index=True) if dl_frames else pd.DataFrame()

    # Merge BhavCopy + Delivery
    if not bh_all.empty and not dl_all.empty:
        dl_cols = [c for c in [COL_DATE, COL_SYMBOL, COL_VOLUME,
                               COL_DELIVERABLE_QTY, COL_DELIVERY_PERCENT]
                   if c in dl_all.columns]
        merged = pd.merge(bh_all, dl_all[dl_cols],
                          on=[COL_DATE, COL_SYMBOL], how="outer",
                          suffixes=("_bh", "_dl"))
        vol_bh, vol_dl = f"{COL_VOLUME}_bh", f"{COL_VOLUME}_dl"
        if vol_bh in merged.columns and vol_dl in merged.columns:
            merged[COL_VOLUME] = merged[vol_bh].fillna(merged[vol_dl])
            merged = merged.drop(columns=[vol_bh, vol_dl])
        elif vol_bh in merged.columns:
            merged[COL_VOLUME] = merged[vol_bh]
            merged = merged.drop(columns=[vol_bh])
        elif vol_dl in merged.columns:
            merged[COL_VOLUME] = merged[vol_dl]
            merged = merged.drop(columns=[vol_dl])
    elif not bh_all.empty:
        merged = bh_all.copy()
        for col_ in (COL_DELIVERABLE_QTY, COL_DELIVERY_PERCENT):
            merged[col_] = float("nan")
    else:
        merged = dl_all.copy()

    if COL_CLOSE not in merged.columns:
        merged[COL_CLOSE] = float("nan")
    if COL_SERIES not in merged.columns:
        merged[COL_SERIES] = "EQ"

    for col_ in (COL_CLOSE, COL_VOLUME, COL_DELIVERABLE_QTY,
                 COL_DELIVERY_PERCENT):
        merged[col_] = _to_numeric(merged.get(col_, float("nan")))

    merged[COL_DELIVERY_VALUE] = merged[COL_CLOSE] * merged[COL_DELIVERABLE_QTY]
    merged[COL_EXCHANGE] = "BSE"
    merged = merged.dropna(subset=[COL_DATE, COL_SYMBOL])

    keep = [COL_DATE, COL_SYMBOL, COL_SERIES, COL_EXCHANGE,
            COL_CLOSE, COL_VOLUME, COL_DELIVERABLE_QTY,
            COL_DELIVERY_PERCENT, COL_DELIVERY_VALUE]
    return merged[[c for c in keep if c in merged.columns]]


# ======================================================================
# COMBINE  NSE + BSE  (summing, never appending)
# ======================================================================

def combine_nse_bse(nse_df: pd.DataFrame, bse_df: pd.DataFrame) -> pd.DataFrame:
    """Combine NSE and BSE by **summing** volumes and deliverable quantities
    per (Date, Symbol).

    * Combined Volume      = NSE Volume + BSE Volume
    * Combined Del Qty     = NSE Del Qty + BSE Del Qty
    * Combined Del %       = (Combined Del Qty / Combined Volume) * 100
    * Close                = NSE Close (fallback BSE)
    * Delivery Value       = Close * Combined Del Qty

    Returns one row per (Date, Symbol).
    """
    if nse_df.empty and bse_df.empty:
        return pd.DataFrame(columns=MASTER_COLUMNS)

    def _agg(df: pd.DataFrame, prefix: str) -> pd.DataFrame:
        if df.empty:
            return pd.DataFrame()
        agg_cols = {
            COL_VOLUME: "sum",
            COL_DELIVERABLE_QTY: "sum",
            COL_TRADED_VALUE: "sum",
            COL_CLOSE: "first",
            COL_SERIES: "first",
        }
        agg_cols = {k: v for k, v in agg_cols.items() if k in df.columns}
        agg = df.groupby([COL_DATE, COL_SYMBOL], as_index=False).agg(agg_cols)
        rename_cols = {
            COL_VOLUME: f"{prefix}_Vol",
            COL_DELIVERABLE_QTY: f"{prefix}_DelQty",
            COL_TRADED_VALUE: f"{prefix}_TradVal",
            COL_CLOSE: f"{prefix}_Close",
            COL_SERIES: f"{prefix}_Series",
        }
        agg = agg.rename(columns={k: v for k, v in rename_cols.items()
                                  if k in agg.columns})
        return agg

    nse_agg = _agg(nse_df, "NSE")
    bse_agg = _agg(bse_df, "BSE")

    if not nse_agg.empty and not bse_agg.empty:
        combined = pd.merge(nse_agg, bse_agg,
                            on=[COL_DATE, COL_SYMBOL], how="outer")
    elif not nse_agg.empty:
        combined = nse_agg.copy()
    else:
        combined = bse_agg.copy()

    for col_ in ("NSE_Vol", "NSE_DelQty", "NSE_TradVal",
                 "BSE_Vol", "BSE_DelQty", "BSE_TradVal"):
        if col_ not in combined.columns:
            combined[col_] = 0.0

    combined[COL_TRADED_VALUE] = (
        combined.get("NSE_TradVal", 0.0).fillna(0.0) +
        combined.get("BSE_TradVal", 0.0).fillna(0.0)
    )
    combined[COL_VOLUME] = (
        combined.get("NSE_Vol", 0.0).fillna(0.0) +
        combined.get("BSE_Vol", 0.0).fillna(0.0)
    )
    combined[COL_DELIVERABLE_QTY] = (
        combined.get("NSE_DelQty", 0.0).fillna(0.0) +
        combined.get("BSE_DelQty", 0.0).fillna(0.0)
    )

    # Delivery % = (Del Qty / Volume) * 100
    mask = combined[COL_VOLUME] > 0
    combined[COL_DELIVERY_PERCENT] = 0.0
    combined.loc[mask, COL_DELIVERY_PERCENT] = (
        combined.loc[mask, COL_DELIVERABLE_QTY] /
        combined.loc[mask, COL_VOLUME] * 100.0
    )

    # Close: prefer NSE
    if "NSE_Close" in combined.columns and "BSE_Close" in combined.columns:
        combined[COL_CLOSE] = combined["NSE_Close"].fillna(combined["BSE_Close"])
    elif "NSE_Close" in combined.columns:
        combined[COL_CLOSE] = combined["NSE_Close"]
    elif "BSE_Close" in combined.columns:
        combined[COL_CLOSE] = combined["BSE_Close"]
    else:
        combined[COL_CLOSE] = float("nan")

    # Series: prefer NSE
    if "NSE_Series" in combined.columns and "BSE_Series" in combined.columns:
        combined[COL_SERIES] = combined["NSE_Series"].fillna(combined["BSE_Series"])
    elif "NSE_Series" in combined.columns:
        combined[COL_SERIES] = combined["NSE_Series"]
    elif "BSE_Series" in combined.columns:
        combined[COL_SERIES] = combined["BSE_Series"]
    else:
        combined[COL_SERIES] = "EQ"

    combined[COL_DELIVERY_VALUE] = combined[COL_CLOSE] * combined[COL_DELIVERABLE_QTY]
    combined[COL_EXCHANGE] = "COMBINED"

    # Drop intermediate columns
    combined = combined.drop(
        columns=[c for c in combined.columns
                 if c.startswith("NSE_") or c.startswith("BSE_")]
    )

    for col_ in (COL_CLOSE, COL_VOLUME, COL_DELIVERABLE_QTY,
                 COL_DELIVERY_PERCENT, COL_DELIVERY_VALUE):
        combined[col_] = _to_numeric(combined[col_])

    combined = combined.sort_values([COL_DATE, COL_SYMBOL]).reset_index(drop=True)
    final = [c for c in MASTER_COLUMNS if c in combined.columns]
    logger.info("Combined NSE+BSE: %d rows.", len(combined))
    return combined[final]


# ======================================================================
# Public API
# ======================================================================

def build_daily_master(
    nse_bhavcopy_files: list[Path],
    nse_mto_files: list[Path],
    bse_bhavcopy_files: list[Path],
    bse_delivery_files: list[Path],
    trading_dates: set[date],
) -> tuple[pd.DataFrame, ValidationStats]:
    """Parse all files and return (daily_master, validation_stats).

    The daily master has one row per (Date, Symbol) with combined NSE+BSE
    values.  ValidationStats carries the audit trail.
    """
    vstats = ValidationStats()

    logger.info("Building NSE DataFrame (%d BhavCopy + %d MTO files) ...",
                len(nse_bhavcopy_files), len(nse_mto_files))
    nse_df = _build_nse_dataframe(nse_bhavcopy_files, nse_mto_files, vstats)

    logger.info("Building BSE DataFrame (%d BhavCopy + %d Delivery files) ...",
                len(bse_bhavcopy_files), len(bse_delivery_files))
    bse_df = _build_bse_dataframe(bse_bhavcopy_files, bse_delivery_files, vstats)

    if nse_df.empty and bse_df.empty:
        logger.warning("No data from either exchange.")
        return pd.DataFrame(columns=MASTER_COLUMNS), vstats

    master = combine_nse_bse(nse_df, bse_df)

    # Detect date duplicates
    if not master.empty:
        dup_date_mask = master.duplicated(subset=[COL_DATE, COL_SYMBOL], keep=False)
        if dup_date_mask.any():
            dup_syms = master.loc[dup_date_mask, COL_SYMBOL].unique()
            vstats.duplicate_dates = list(dup_syms[:30])

    return master, vstats
