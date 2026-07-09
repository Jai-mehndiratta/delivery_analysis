"""
downloader.py -- Automatic NSE & BSE file downloader.

Downloads BhavCopy and MTO/Delivery files for a given date range.
- Skips weekends (Saturday / Sunday).
- Skips exchange holidays (when the server returns 404 or an empty body).
- Caches files on disk -- never re-downloads what already exists.
"""

from __future__ import annotations

import logging
import time
import zipfile
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from typing import Callable

import requests

from config import (
    BSE_DIR,
    MAX_RETRIES,
    NSE_DIR,
    REQUEST_TIMEOUT,
    RETRY_BACKOFF,
    USER_AGENT,
)

logger = logging.getLogger(__name__)

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": USER_AGENT})

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_MONTH_ABBRS: list[str] = [
    "", "JAN", "FEB", "MAR", "APR", "MAY", "JUN",
    "JUL", "AUG", "SEP", "OCT", "NOV", "DEC",
]
_WEEKEND_DAYS: frozenset[int] = frozenset({5, 6})


def _is_weekend(d: date) -> bool:
    return d.weekday() in _WEEKEND_DAYS


def _url_date_parts(d: date) -> dict[str, str]:
    return {
        "day": f"{d.day:02d}",
        "month": f"{d.month:02d}",
        "year": str(d.year),
        "MON": _MONTH_ABBRS[d.month],
        "Mon": _MONTH_ABBRS[d.month].capitalize(),
        "yy": str(d.year)[2:],
    }


def _download_bytes(url: str, description: str) -> bytes | None:
    """GET *url* with retries.  Returns body bytes or ``None``."""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = _SESSION.get(url, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 200 and resp.content:
                logger.debug("  %s: HTTP 200 (%d bytes)", description, len(resp.content))
                return resp.content
            if resp.status_code == 404:
                logger.debug("  %s: HTTP 404 - skipping.", description)
                return None
            logger.debug("  %s: HTTP %d (attempt %d/%d)",
                         description, resp.status_code, attempt, MAX_RETRIES)
        except requests.RequestException as exc:
            logger.warning("  %s: request error (attempt %d/%d): %s",
                           description, attempt, MAX_RETRIES, exc)
        if attempt < MAX_RETRIES:
            time.sleep(RETRY_BACKOFF ** attempt)
    return None


def _extract_zip(data: bytes, description: str) -> bytes | None:
    """Try to extract the first CSV from a ZIP.  If *data* is not a ZIP
    (or contains no CSV), return *data* unchanged (assume raw CSV)."""
    if data[:2] == b"PK":  # ZIP magic bytes
        try:
            with zipfile.ZipFile(BytesIO(data)) as zf:
                csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
                if csv_names:
                    return zf.read(csv_names[0])
        except (zipfile.BadZipFile, Exception) as exc:
            logger.warning("  %s: ZIP extraction failed: %s", description, exc)
            return None
    # Not a ZIP or no CSV inside -- return as-is (could be raw CSV)
    return data


# ======================================================================
# NSE BhavCopy downloader
# ======================================================================

def download_nse_bhavcopy(d: date) -> Path | None:
    """Download the NSE BhavCopy CSV for trading date *d*.

    Tries the UDiFF URL first (post-July 2024), falls back to the
    legacy archive URL for older dates.
    """
    parts = _url_date_parts(d)
    datestr = f"{d.year}{d.month:02d}{d.day:02d}"

    # Local filename: use the new UDiFF naming
    csv_name = f"BhavCopy_NSE_CM_0_0_0_{datestr}_F_0000.csv"
    dest = NSE_DIR / csv_name

    # Also check for old-style cached files
    legacy_name = f"cm{parts['day']}{parts['MON']}{parts['year']}bhav.csv"
    legacy_dest = NSE_DIR / legacy_name

    if dest.exists():
        logger.info("  NSE BhavCopy %s cached.", d.isoformat())
        return dest
    if legacy_dest.exists():
        logger.info("  NSE BhavCopy %s cached (legacy).", d.isoformat())
        return legacy_dest

    desc = f"NSE BhavCopy {d.isoformat()}"
    logger.info("  Downloading %s ...", desc)

    # 1. Try new UDiFF URL
    from config import NSE_BHAVCOPY_URL
    url = NSE_BHAVCOPY_URL.format(datestr=datestr)
    data = _download_bytes(url, desc)
    if data is not None:
        csv_data = _extract_zip(data, desc)
        if csv_data is not None:
            NSE_DIR.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(csv_data)
            logger.info("  Saved: %s", dest.name)
            return dest

    # 2. Fallback: legacy URL
    from config import NSE_BHAVCOPY_URL_LEGACY
    url = NSE_BHAVCOPY_URL_LEGACY.format(**parts)
    data = _download_bytes(url, desc)
    if data is not None:
        csv_data = _extract_zip(data, desc)
        if csv_data is not None:
            NSE_DIR.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(csv_data)
            logger.info("  Saved: %s (legacy format)", dest.name)
            return dest

    logger.warning("  %s: all NSE BhavCopy URL patterns failed.", desc)
    return None


# ======================================================================
# NSE MTO downloader
# ======================================================================

_NSE_MTO_URLS: list[str] = [
    "https://archives.nseindia.com/archives/equities/mto/MTO_{day}{month}{year}.DAT",
    "https://www.nseindia.com/archives/equities/mto/MTO_{day}{month}{year}.DAT",
]


def download_nse_mto(d: date) -> Path | None:
    """Download the NSE MTO delivery file for trading date *d*."""
    parts = _url_date_parts(d)
    fname = f"MTO_{parts['day']}{parts['month']}{parts['year']}.DAT"
    dest = NSE_DIR / fname

    if dest.exists():
        logger.info("  NSE MTO %s cached.", d.isoformat())
        return dest

    desc = f"NSE MTO {d.isoformat()}"
    logger.info("  Downloading %s ...", desc)

    for url_template in _NSE_MTO_URLS:
        url = url_template.format(**parts)
        data = _download_bytes(url, desc)
        if data is None:
            continue
        NSE_DIR.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        logger.info("  Saved: %s", dest.name)
        return dest

    logger.warning("  %s: all NSE MTO URL patterns failed.", desc)
    return None


# ======================================================================
# BSE downloaders
# ======================================================================

def download_bse_bhavcopy(d: date) -> Path | None:
    """Download the BSE BhavCopy CSV for trading date *d*.

    BSE UDiFF files are direct CSV downloads (not ZIP).
    """
    datestr = f"{d.year}{d.month:02d}{d.day:02d}"
    fname = f"BhavCopy_BSE_CM_0_0_0_{datestr}_F_0000.CSV"
    dest = BSE_DIR / fname
    BSE_DIR.mkdir(parents=True, exist_ok=True)

    if dest.exists():
        logger.info("  BSE BhavCopy %s cached.", d.isoformat())
        return dest

    desc = f"BSE BhavCopy {d.isoformat()}"
    logger.info("  Downloading %s ...", desc)

    from config import BSE_BHAVCOPY_URLS
    for url_template in BSE_BHAVCOPY_URLS:
        url = url_template.format(datestr=datestr)
        data = _download_bytes(url, desc)
        if data is None:
            continue
        # BSE serves direct CSV -- verify it's not an HTML error page
        stripped = data.strip()
        if stripped.startswith(b"<!DOCTYPE") or stripped.startswith(b"<html"):
            logger.warning("  %s: BSE returned HTML instead of CSV.", desc)
            continue
        dest.write_bytes(data)
        logger.info("  Saved: %s", dest.name)
        return dest

    logger.warning("  %s: all BSE BhavCopy URL patterns failed.", desc)
    return None


def download_bse_delivery(d: date) -> Path | None:
    """BSE delivery data requires browser automation (Selenium).

    The data is at:
    https://www.bseindia.com/markets/equity/eqreports/grossdeliverables.aspx

    Not directly downloadable -- returns ``None``.
    """
    logger.debug("  BSE Delivery %s: not directly downloadable.", d.isoformat())
    return None


# ======================================================================
# Batch download orchestrator
# ======================================================================

def download_all(
    start_date: date,
    end_date: date,
    progress_callback: Callable[[str, float], None] | None = None,
) -> dict:
    """Download all NSE & BSE files for every trading day in the range.

    Returns a summary dict with counts and skipped-dates lists.
    """
    delta = (end_date - start_date).days
    total_days = max(delta + 1, 1)

    downloaded: dict[str, int] = {
        "nse_bhavcopy": 0, "nse_mto": 0,
        "bse_bhavcopy": 0, "bse_delivery": 0,
    }
    skipped_weekends: list[date] = []
    skipped_no_data: list[date] = []

    day_count = 0
    current = start_date
    while current <= end_date:
        day_count += 1
        fraction = day_count / total_days
        iso = current.isoformat()

        if _is_weekend(current):
            msg = f"{iso} - Weekend, skipped."
            logger.info(msg)
            skipped_weekends.append(current)
            if progress_callback:
                progress_callback(msg, fraction)
            current += timedelta(days=1)
            continue

        if progress_callback:
            progress_callback(f"{iso} - Downloading ...", fraction)

        nse_bh = download_nse_bhavcopy(current)
        if nse_bh:
            downloaded["nse_bhavcopy"] += 1

        nse_mto = download_nse_mto(current)
        if nse_mto:
            downloaded["nse_mto"] += 1

        bse_bh = download_bse_bhavcopy(current)
        if bse_bh:
            downloaded["bse_bhavcopy"] += 1

        bse_dl = download_bse_delivery(current)
        if bse_dl:
            downloaded["bse_delivery"] += 1

        # If nothing downloaded for this day, treat as no-data / holiday
        if nse_bh is None and nse_mto is None and bse_bh is None and bse_dl is None:
            msg = f"{iso} - No data available (likely holiday or network issue)."
            logger.info(msg)
            skipped_no_data.append(current)
            if progress_callback:
                progress_callback(msg, fraction)

        current += timedelta(days=1)

    downloaded_str = ", ".join(f"{k}: {v}" for k, v in downloaded.items())
    logger.info("Download complete: %s", downloaded_str)

    return {
        "downloaded": downloaded,
        "skipped_weekends": skipped_weekends,
        "skipped_no_data": skipped_no_data,
    }
