"""Layer 1 Deterministic Market Data Snapshot (stdlib-only).

Fetches core cross-AI global/Thai market tickers from Yahoo Finance v8 using the
repaired api/market.py helper, computes derived spreads/ratios, attaches Thai SET
holiday status, and optionally outputs JSON and Protocol v1.2 Markdown tables
to serve as a Single Source of Truth for downstream AI briefs.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import market  # noqa: E402
from set_holidays import get_set_market_status  # noqa: E402

BKK_TZ = timezone(timedelta(hours=7))

SNAPSHOT_TICKERS: list[tuple[str, str, str, str]] = [
    # (Group, Key, Yahoo Symbol, Label)
    ("US Equities", "SPX", "^GSPC", "S&P 500"),
    ("US Equities", "NDX", "^NDX", "Nasdaq-100"),
    ("US Equities", "IXIC", "^IXIC", "Nasdaq Composite"),
    ("US Equities", "DJI", "^DJI", "Dow Jones Industrial"),
    ("US Equities", "SOX", "^SOX", "PHLX Semiconductor"),
    ("US Equities", "NVDA", "NVDA", "NVIDIA Corp"),
    ("Credit & Banks", "KRE", "KRE", "SPDR Regional Banking ETF"),
    ("Credit & Banks", "HYG", "HYG", "iShares High Yield Corp ETF"),
    ("Credit & Banks", "LQD", "LQD", "iShares IG Corp ETF"),
    ("Volatility", "VIX", "^VIX", "CBOE Volatility Index"),
    ("Volatility", "VIX3M", "^VIX3M", "CBOE 3-Month Volatility"),
    ("Volatility", "VVIX", "^VVIX", "Volatility of VIX"),
    ("Volatility", "MOVE", "^MOVE", "ICE BofA MOVE Index"),
    ("Rates", "US10Y", "^TNX", "US 10Y Treasury Yield"),
    ("Rates", "US02Y", "2YY=F", "US 2Y Treasury Yield (Futures)"),
    ("Rates", "US3M", "^IRX", "US 13-Week T-Bill Yield"),
    ("Rates", "TLT", "TLT", "iShares 20+ Yr Treasury ETF"),
    ("FX", "DXY", "DX-Y.NYB", "US Dollar Index"),
    ("FX", "USDJPY", "JPY=X", "USD/JPY"),
    ("FX", "USDTHB", "THB=X", "USD/THB"),
    ("FX", "EURUSD", "EURUSD=X", "EUR/USD"),
    ("FX", "AUDJPY", "AUDJPY=X", "AUD/JPY"),
    ("Commodities & Crypto", "GOLD", "GC=F", "Gold Futures ($/oz)"),
    ("Commodities & Crypto", "BRENT", "BZ=F", "Brent Crude ($/bbl)"),
    ("Commodities & Crypto", "WTI", "CL=F", "WTI Crude ($/bbl)"),
    ("Commodities & Crypto", "COPPER", "HG=F", "Copper Futures ($/lb)"),
    ("Commodities & Crypto", "BTC", "BTC-USD", "Bitcoin (USD)"),
    ("Asia & SET", "NI225", "^N225", "Nikkei 225"),
    ("Asia & SET", "KOSPI", "^KS11", "KOSPI"),
    ("Asia & SET", "HSI", "^HSI", "Hang Seng Index"),
    ("Asia & SET", "SET", "^SET.BK", "SET Index"),
]


def fmt_val(key: str, val: float) -> str:
    if key in ("US10Y", "US02Y", "US3M"):
        return f"{val:.2f}%"
    if key in ("EURUSD", "COPPER"):
        return f"{val:.4f}"
    if key == "BTC":
        return f"${round(val):,}"
    return f"{val:,.2f}"


def fmt_chg(chg: float) -> str:
    sign = "+" if chg > 0 else ""
    return f"{sign}{chg:.2f}%"


def build_snapshot(now_bkk: datetime) -> dict:
    quotes: dict[str, dict] = {}
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=10) as executor:
        future_map = {
            executor.submit(market.fetch_quote_with_meta, yahoo): (grp, key, yahoo, label)
            for grp, key, yahoo, label in SNAPSHOT_TICKERS
        }
        for future in as_completed(future_map):
            grp, key, yahoo, label = future_map[future]
            try:
                q = future.result()
            except Exception:
                q = None
            if q:
                ts = q.get("as_of_ts")
                bar_bkk = datetime.fromtimestamp(ts, tz=BKK_TZ).strftime("%Y-%m-%d %H:%M ICT") if ts else "N/A"
                bar_date = datetime.fromtimestamp(ts, tz=BKK_TZ).date() if ts else None
                quotes[key] = {
                    "group": grp,
                    "symbol": yahoo,
                    "label": label,
                    "price": q["price"],
                    "change_pct": q["change"],
                    "prev_close": q.get("prev_close"),
                    "as_of_ict": bar_bkk,
                    "bar_date": bar_date.isoformat() if bar_date else None,
                    "source": "Yahoo Finance v8",
                }
            else:
                errors.append(key)

    def p(k: str) -> float | None:
        return quotes[k]["price"] if k in quotes else None

    derived: dict[str, float | None] = {}
    if p("VIX") is not None and p("VIX3M"):
        derived["VIX_VIX3M_RATIO"] = round(p("VIX") / p("VIX3M"), 4)
    else:
        derived["VIX_VIX3M_RATIO"] = None

    if p("US10Y") is not None and p("US02Y") is not None:
        derived["US10Y_MINUS_US02Y"] = round(p("US10Y") - p("US02Y"), 4)
    else:
        derived["US10Y_MINUS_US02Y"] = None

    if p("US10Y") is not None and p("US3M") is not None:
        derived["US10Y_MINUS_US3M"] = round(p("US10Y") - p("US3M"), 4)
    else:
        derived["US10Y_MINUS_US3M"] = None

    set_bar_date = None
    if "SET" in quotes and quotes["SET"]["bar_date"]:
        set_bar_date = datetime.fromisoformat(quotes["SET"]["bar_date"]).date()
    set_status = get_set_market_status(now_bkk.date(), set_last_bar_date=set_bar_date, now_bkk=now_bkk)

    return {
        "generated_at_ict": now_bkk.strftime("%Y-%m-%d %H:%M:%S ICT"),
        "date": now_bkk.strftime("%Y-%m-%d"),
        "source": "Yahoo Finance v8",
        "coverage": f"{len(quotes)}/{len(SNAPSHOT_TICKERS)}",
        "errors": sorted(errors),
        "set_market_status": set_status,
        "derived": derived,
        "quotes": quotes,
    }


def render_markdown(snap: dict) -> str:
    q = snap["quotes"]
    d = snap["derived"]
    st = snap["set_market_status"]
    missing_txt = ", ".join(snap["errors"]) if snap["errors"] else "None"

    kre_s = f"{q['KRE']['price']:.2f}" if "KRE" in q else "N/A"
    vix_s = f"{q['VIX']['price']:.2f}" if "VIX" in q else "N/A"
    spx_s = fmt_chg(q["SPX"]["change_pct"]) if "SPX" in q else "N/A"
    nvda_s = f"{q['NVDA']['price']:.2f}" if "NVDA" in q else "N/A"

    lines = [
        f"DATE: {snap['date']}",
        "SOURCE_AI: GitHubActions",
        "PRIORITY: P2-MONITOR",
        "DECISION_REQUIRED: None",
        f"KEY_DELTA: Layer-1 Snapshot {snap['coverage']} | SET {st['status']} | SPX {spx_s} | VIX {vix_s} | KRE {kre_s} | NVDA {nvda_s}",
        f"NEEDS_UPDATE: {missing_txt}",
        "",
        f"# Layer 1 Market Data Snapshot — {snap['generated_at_ict']}",
        "",
        f"- **SET Market Status:** `{st['status']}` (`is_open={st['is_open']}`) — {st['reason']}",
        f"- **Coverage:** {snap['coverage']} จาก `{snap['source']}` (ไม่มีค่าสุ่ม / ใช้ `meta.regularMarketPrice` เมื่อแท่งล่าสุดเป็น null)",
        f"- **Derived [CALC]:** `VIX/VIX3M = {d['VIX_VIX3M_RATIO']}` | `US10Y-US02Y = {d['US10Y_MINUS_US02Y']}` | `US10Y-US3M = {d['US10Y_MINUS_US3M']}`",
        "",
        "| Group | Key | Symbol | Price | 1D % | Bar Time (ICT) | Source |",
        "|---|---|---|---:|---:|---|---|",
    ]
    for grp, key, yahoo, _ in SNAPSHOT_TICKERS:
        if key in q:
            item = q[key]
            lines.append(
                f"| {grp} | {key} | `{yahoo}` | {fmt_val(key, item['price'])} | "
                f"{fmt_chg(item['change_pct'])} | {item['as_of_ict']} | {item['source']} |"
            )
        else:
            lines.append(f"| {grp} | {key} | `{yahoo}` | MISSING | — | — | {snap['source']} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Layer 1 deterministic market data snapshot.")
    parser.add_argument("--dry-run", action="store_true", help="Print Markdown snapshot summary to stdout.")
    parser.add_argument("--out-json", type=str, default="", help="Optional path to write JSON snapshot.")
    parser.add_argument("--out-md", type=str, default="", help="Optional path to write Markdown snapshot.")
    args = parser.parse_args()

    now_bkk = datetime.now(BKK_TZ)
    snap = build_snapshot(now_bkk)

    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved JSON snapshot to {p}")

    md_text = render_markdown(snap)
    if args.out_md:
        p = Path(args.out_md)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md_text, encoding="utf-8")
        print(f"Saved Markdown snapshot to {p}")

    if args.dry_run or (not args.out_json and not args.out_md):
        print(md_text)


if __name__ == "__main__":
    main()
