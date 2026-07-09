"""
config.py -- Application-wide constants, paths, URL templates, and filters.

All module-level constants are defined here.  No other module hardcodes
paths, series names, column labels, download URLs, or filter thresholds.
"""

from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR: Path = Path(__file__).resolve().parent
INPUT_DIR: Path = BASE_DIR / "input"
NSE_DIR: Path = INPUT_DIR / "NSE"
BSE_DIR: Path = INPUT_DIR / "BSE"
OUTPUT_DIR: Path = BASE_DIR / "output"

# ---------------------------------------------------------------------------
# Equity identification
# ---------------------------------------------------------------------------

# BhavCopy SctySrs values that represent ordinary listed equity shares (NSE).
NSE_EQUITY_SERIES: frozenset[str] = frozenset({"EQ", "BE", "BZ", "SM", "ST", "E1"})

# BSE uses completely different SctySrs codes from NSE.
# A=Equity, B=Trade-for-trade, T=Trade-for-trade, Z=Blocked equity,
# M/MS/MT=SME equity.  Everything else (F=Debt, G=GovtSec, P=Preference,
# X/XT=Debt, R=Rights, IF=InvIT, E=ETF, ZP=Preference) is non-equity.
BSE_EQUITY_SERIES: frozenset[str] = frozenset({"A", "B", "T", "Z", "M", "MS", "MT"})

# MTO  Series  values that represent equity settlement types.
MTO_EQUITY_SERIES: frozenset[str] = frozenset({"EQ", "E1", "BE", "BZ", "SM", "ST"})

# BhavCopy columns that may carry instrument-type signals beyond SctySrs.
# The parser checks these (when present) to second-guess series labels.
BH_INSTRUMENT_TYPE_COLS: list[str] = [
    "FININSTRMTP", "FININSTRMNM", "INSTRUMENTTYPE", "INSTRUMENT",
    "SECURITYTYPE", "SECURITY_TYPE",
]

# ---------------------------------------------------------------------------
# Non-equity symbol / ISIN pattern detection
# ---------------------------------------------------------------------------
# These regexes are matched against the *uppercased* Symbol and ISIN.
# A match on ANY pattern flags the security as non-equity regardless of
# its SctySrs / MTO Series label.

NON_EQUITY_SYMBOL_PATTERNS: list[str] = [
    # NCD / debenture: digits + company-abbrev + digits (e.g. 1050IIFL29, 1039UCL26)
    r"^\d{4}[A-Z]{2,6}\d{2,4}[A-Z]?$",
    # NCD / debenture: company-abbrev + 4-8 digits (e.g. IHFL261224, IIFL210425)
    r"^[A-Z]{2,6}\d{4,8}$",
    # Any symbol with 5+ consecutive digits (dated instruments of all kinds)
    r"\d{5,}",
    # Gold bonds:  SGB prefix
    r"^SGB",
    # Government securities:  digits + GS/CG + year
    r"^\d{4,6}(GS|CG)\d{2,4}$",
    # ETFs: symbols ending in ETF, BEES, or common ETF/Gold/Silver wrappers
    r"ETF$",
    r"BEES$",
    r"^LIQUID",           # all liquid funds (LIQUIDBEES, LIQUIDETF, LIQUIDCASE, LIQUIDADD, …)
    r"^GOLDBEES$",
    r"^SILVERBEES$",
    # Preference shares / warrants with suffixes
    r"(PREF|WARRANT|RIGHT)$",
    # Bonds / NCDs with explicit labels
    r"(NCD|BOND|DEBENTURE|DEB)$",
]

NON_EQUITY_ISIN_PATTERNS: list[str] = [
    # ISINs for government securities often contain GS / CG markers
    r"INE\d{3}[A-Z]?GS",
    r"INE\d{3}[A-Z]?CG",
]

# ---------------------------------------------------------------------------
# Standardised column names
# ---------------------------------------------------------------------------
COL_DATE: str = "Date"
COL_EXCHANGE: str = "Exchange"
COL_SYMBOL: str = "Symbol"
COL_CLOSE: str = "Close"
COL_VOLUME: str = "Volume"
COL_DELIVERABLE_QTY: str = "DeliverableQty"
COL_DELIVERY_PERCENT: str = "DeliveryPercent"
COL_DELIVERY_VALUE: str = "DeliveryValue"
COL_TRADED_VALUE: str = "TradedValue"
COL_SERIES: str = "Series"
COL_ISIN: str = "ISIN"

# Daily-master columns (order matters for Excel output)
MASTER_COLUMNS: list[str] = [
    COL_DATE,
    COL_EXCHANGE,
    COL_SYMBOL,
    COL_SERIES,
    COL_CLOSE,
    COL_VOLUME,
    COL_DELIVERABLE_QTY,
    COL_DELIVERY_PERCENT,
    COL_DELIVERY_VALUE,
    COL_TRADED_VALUE,
]

# ---------------------------------------------------------------------------
# Analysis output column names
# ---------------------------------------------------------------------------
COL_RANK: str = "Rank"
COL_COMPOSITE_SCORE: str = "Composite Score"
COL_AVG_DELIVERY_PCT: str = "Avg Delivery %"
COL_AVG_VOLUME: str = "Avg Volume"
COL_AVG_DELIVERABLE_QTY: str = "Avg Deliverable Qty"
COL_AVG_DELIVERY_VALUE: str = "Avg Delivery Value"
COL_AVG_TRADED_VALUE: str = "Avg Traded Value"
COL_AVG_CLOSE: str = "Avg Close"
COL_TRADING_DAYS: str = "Trading Days"

# ---------------------------------------------------------------------------
# Liquidity filters (applied to Top 20 *after* analysis)
# ---------------------------------------------------------------------------
MIN_AVG_VOLUME: int = 100_000
MIN_AVG_DELIVERY_VALUE: float = 50_000_000.0

# Market-cap proxy: BhavCopy files do NOT contain shares outstanding, so
# actual market cap cannot be calculated.  TtlTrfVal (total traded rupee
# value per day) is used as the closest available proxy.
# A ~5000 cr market-cap stock typically trades 5-50 cr per day.
# Set to 0 to disable.
MIN_AVG_TRADED_VALUE: float = 5_00_00_000.0   # Rs 5 crore avg daily traded value

# ---------------------------------------------------------------------------
# Composite score weights (must sum to 1.0)
# ---------------------------------------------------------------------------
SCORE_WEIGHT_DELIVERY_PCT: float = 0.40
SCORE_WEIGHT_DELIVERY_VALUE: float = 0.30
SCORE_WEIGHT_VOLUME: float = 0.20
SCORE_WEIGHT_TRADING_DAYS: float = 0.10

# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
OUTPUT_FILENAME: str = "Delivery_Analysis.xlsx"
SHEET_DAILY_MASTER: str = "Daily Master"
SHEET_ALL_STOCKS: str = "All Stocks"
SHEET_TOP20: str = "Top 20"
SHEET_VALIDATION: str = "Validation"
TOP_N: int = 30
SHEET_MIDCAP: str = "Midcap Top 30"

# Midcap market-cap proxy range (5000 Cr – 100000 Cr market cap)
# approximates to ~5 Cr – 50 Cr avg daily traded value.
MKT_CAP_PROXY_MIN: float = 5_00_00_000.0    # Rs 5 Cr
MKT_CAP_PROXY_MAX: float = 50_00_00_000.0   # Rs 50 Cr

# ---------------------------------------------------------------------------
# NSE download URL templates  (UDiFF format, post-July 2024)
# ---------------------------------------------------------------------------
# BhavCopy zip:  BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip
# CSV inside contains: SYMBOL, SERIES, ISIN, CLOSE_PRICE, TOTTRDQTY,
# TOTTRDVAL, DELIV_PER, ...
NSE_BHAVCOPY_URL: str = (
    "https://nsearchives.nseindia.com/content/cm"
    "/BhavCopy_NSE_CM_0_0_0_{datestr}_F_0000.csv.zip"
)
# Legacy fallback (pre-July 2024):
NSE_BHAVCOPY_URL_LEGACY: str = (
    "https://archives.nseindia.com/content/historical/EQUITIES"
    "/{year}/{MON}/cm{day}{MON}{year}bhav.csv.zip"
)
# MTO delivery data:  MTO_{day}{month}{year}.DAT
NSE_MTO_URL: str = (
    "https://archives.nseindia.com/archives/equities/mto"
    "/MTO_{day}{month}{year}.DAT"
)

# ---------------------------------------------------------------------------
# BSE download URL templates  (UDiFF format, post-July 2024)
# ---------------------------------------------------------------------------
# BSE BhavCopy:  direct CSV (not ZIP)
BSE_BHAVCOPY_URLS: list[str] = [
    "https://www.bseindia.com/download/BhavCopy/Equity"
    "/BhavCopy_BSE_CM_0_0_0_{datestr}_F_0000.CSV",
]
# BSE Delivery:  NOT directly downloadable (requires Selenium scraping).
# Leave empty; the pipeline will log a warning and continue.
BSE_DELIVERY_URLS: list[str] = []

# ---------------------------------------------------------------------------
# HTTP / network
# ---------------------------------------------------------------------------
REQUEST_TIMEOUT: int = 30
MAX_RETRIES: int = 3
RETRY_BACKOFF: float = 1.5
USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_FORMAT: str = "%(asctime)s [%(levelname)-8s] %(name)s: %(message)s"
LOG_DATEFMT: str = "%Y-%m-%d %H:%M:%S"
