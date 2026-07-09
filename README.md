# Stock Delivery Analyser

A professional Flask web application that analyses **delivery percentages** of
NSE and BSE stocks over any user-selected date range.

**Fully automatic** — the application downloads all required files from NSE and
BSE.  No manual file handling needed.

---

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Launch the web application
python app.py

# 3. Open your browser
#    http://127.0.0.1:5000
```

---

## How It Works

```
  Browser                           Flask Backend
 ─────────                         ──────────────
 Select dates
 Click "Generate" ──────────────>  POST /api/generate
                                  │
                                  ├─ Phase 1: Download NSE BhavCopy + MTO
                                  │            Download BSE BhavCopy + Delivery
                                  │            (skips weekends & holidays)
                                  │
                                  ├─ Phase 2: Parse all files
                                  │            Merge NSE on (Date, Symbol, Series)
                                  │
                                  ├─ Phase 3: Combine NSE + BSE
                                  │            Sum volumes & deliverable qtys
                                  │            Recalculate delivery %
                                  │
                                  ├─ Phase 4: Analyse (groupby per symbol)
                                  │
                                  └─ Phase 5: Export 3-sheet Excel
                                     │
 Poll status <────────────────────── GET /api/status/<id>
 every 1.5 s

 Click Download <────────────────── GET /api/download/<id>
                                     │
                               Delivery_Analysis.xlsx
```

---

## Key Features

| Feature | Detail |
|---|---|
| **Auto-download** | Pulls NSE BhavCopy, NSE MTO, BSE BhavCopy, BSE Delivery from official archives |
| **Weekend skip** | Automatically skips Saturday & Sunday |
| **Holiday skip** | Treats 404 / no-data responses as exchange holidays |
| **File cache** | Never re-downloads files that already exist in `input/` |
| **Combined analysis** | Sums NSE + BSE volumes and deliverable quantities per (Date, Symbol); recalculates delivery % |
| **3-sheet Excel** | Daily Master, All Stocks, Top 20 |
| **Live progress** | Real-time progress bar and status log in the browser |

---

## Excel Output

`output/Delivery_Analysis.xlsx` contains three sheets:

| Sheet | Contents |
|---|---|
| **Daily Master** | Combined daily data: Date, Symbol, Exchange, Close, Volume, Deliverable Qty, Delivery % |
| **All Stocks** | Per-symbol statistics: Rank, Avg Delivery %, Avg Volume, Avg Deliverable Qty, Avg Delivery Value, Avg Close, Trading Days |
| **Top 20** | Top 20 symbols by highest Avg Delivery % |

---

## Project Structure

```
Delivery_Project/
├── app.py              Flask application (routes, task management)
├── config.py           Constants, URL templates, paths, series filters
├── downloader.py       NSE & BSE file downloader (auto-download + cache)
├── parser.py           File parsers + NSE/BSE merge + combine logic
├── analyzer.py         Per-symbol statistics (groupby aggregation)
├── exporter.py         3-sheet formatted Excel writer
├── templates/
│   └── index.html      Bootstrap 5 UI
├── static/
│   ├── css/style.css   Custom styling
│   └── js/app.js       Client-side logic (polling, progress)
├── input/
│   ├── NSE/            Downloaded NSE files (cached)
│   └── BSE/            Downloaded BSE files (cached)
├── output/             Generated Excel reports
├── requirements.txt    Python dependencies
└── README.md
```

---

## Requirements

- Python 3.9+
- Flask 3.x
- pandas 2.x
- openpyxl 3.x
- requests 2.x

---

## Extending

- **BSE format changes?**  Edit `_BSE_BHAVCOPY_COLUMN_MAP` and
  `_BSE_DELIVERY_COLUMN_MAP` in `parser.py`.  All BSE logic is isolated in
  `parse_bse_bhavcopy()` and `parse_bse_delivery()`.
- **New NSE series filter?**  Edit `NSE_EQUITY_SERIES` in `config.py`.
- **Different output filename?**  Change `OUTPUT_FILENAME` in `config.py`.
- **URL changes?**  Update the URL templates in `config.py`.
