"""
Vercel Serverless Function — fetches real market data server-side.
No CORS issues because it runs on Vercel's backend.
Endpoint: /api/market
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler
import json
import math
import urllib.request
import urllib.error
import urllib.parse
from datetime import datetime, timezone


TICKERS = {
    "SPX":    "^GSPC",
    "NDX":    "^NDX",
    "DJI":    "^DJI",
    "VIX":    "^VIX",
    "VVIX":   "^VVIX",
    "MOVE":   "^MOVE",
    "US10Y":  "^TNX",
    "US02Y":  "2YY=F",
    "DXY":    "DX-Y.NYB",
    "GOLD":   "GC=F",
    "BTC":    "BTC-USD",
    "CRUDE":  "CL=F",
    "HYG":    "HYG",
    "LQD":    "LQD",
    "COPPER": "HG=F",
    "TLT":    "TLT",
}

YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")


def _dedupe_daily_pairs(pairs: list[tuple[int, float]]) -> list[tuple[int, float]]:
    """Keep the latest timestamped close per UTC calendar date.

    Yahoo v8 sometimes includes both an intraday bar and the closing bar (or
    regularMarketPrice) on the same UTC date. Keeping the latest point per date
    preserves the true closing price while preventing duplicate-day % errors.
    """
    by_date: dict[object, tuple[int, float]] = {}
    for ts, close in pairs:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).date()
        prev = by_date.get(dt)
        if prev is None or ts >= prev[0]:
            by_date[dt] = (ts, close)
    return [by_date[d] for d in sorted(by_date)]


def _dedupe_daily(timestamps, closes):
    """Backward-compatible wrapper returning deduplicated close values."""
    pairs = [(ts, float(c)) for ts, c in zip(timestamps, closes) if c is not None]
    return [c for _, c in _dedupe_daily_pairs(pairs)]


def _fetch_chart_pairs(symbol: str) -> tuple[list[tuple[int, float]], float | None, int | None]:
    """Fetch deduplicated (timestamp, close) pairs and meta fallback from Yahoo v8."""
    encoded = urllib.parse.quote(symbol, safe="")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    for idx, host in enumerate(YAHOO_HOSTS):
        url = f"https://{host}/v8/finance/chart/{encoded}?range=5d&interval=1d"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode())
            result = data.get("chart", {}).get("result", [None])[0]
            if not result:
                continue

            meta = result.get("meta") or {}
            reg_price = meta.get("regularMarketPrice")
            reg_time = meta.get("regularMarketTime")
            raw_closes = (result.get("indicators", {}).get("quote") or [{}])[0].get("close", [])
            timestamps = result.get("timestamp", [])

            pairs: list[tuple[int, float]] = []
            last_idx = len(timestamps) - 1
            for i, ts in enumerate(timestamps):
                c = raw_closes[i] if i < len(raw_closes) else None
                if c is not None:
                    pairs.append((int(ts), float(c)))
                elif i == last_idx and reg_price is not None:
                    # Yahoo v8 sometimes sets close[-1] = None right after US close while
                    # meta.regularMarketPrice already holds the official closing price.
                    use_ts = int(reg_time) if reg_time is not None else int(ts)
                    pairs.append((use_ts, float(reg_price)))

            if reg_price is not None and reg_time is not None:
                reg_ts = int(reg_time)
                reg_date = datetime.fromtimestamp(reg_ts, tz=timezone.utc).date()
                if not pairs:
                    pairs.append((reg_ts, float(reg_price)))
                else:
                    last_pair_date = datetime.fromtimestamp(pairs[-1][0], tz=timezone.utc).date()
                    if reg_date > last_pair_date:
                        pairs.append((reg_ts, float(reg_price)))

            deduped = _dedupe_daily_pairs(pairs)
            if not deduped and reg_price is not None:
                return [], float(reg_price), int(reg_time) if reg_time is not None else None
            return deduped, (float(reg_price) if reg_price is not None else None), (int(reg_time) if reg_time is not None else None)
        except Exception:
            if idx == len(YAHOO_HOSTS) - 1:
                return [], None, None
    return [], None, None


def _fetch_chart_data(symbol: str) -> tuple[list, float | None]:
    """Fetch deduplicated close series and meta fallback price from Yahoo v8."""
    pairs, fallback_price, _ = _fetch_chart_pairs(symbol)
    if not pairs:
        return [], fallback_price
    return [c for _, c in pairs], None


def _quote_from_closes(closes: list, fallback_price: float | None = None) -> dict | None:
    """Build quote dict from deduplicated close series (matches yfinance % change)."""
    if len(closes) >= 2:
        price = closes[-1]
        prev = closes[-2]
        change = ((price - prev) / prev) * 100 if prev else 0.0
        return {"price": round(price, 4), "change": round(change, 4)}
    if closes:
        return {"price": round(closes[0], 4), "change": 0.0}
    if fallback_price is not None:
        return {"price": round(fallback_price, 4), "change": 0.0}
    return None


def _compute_move_proxy(tlt_closes: list) -> float | None:
    """Derive MOVE Index proxy from TLT historical vol (same as Streamlit)."""
    if len(tlt_closes) < 3:
        return None
    returns = [(tlt_closes[i] - tlt_closes[i - 1]) / tlt_closes[i - 1]
               for i in range(1, len(tlt_closes)) if tlt_closes[i - 1]]
    if len(returns) < 2:
        return None
    mean_r = sum(returns) / len(returns)
    variance = sum((r - mean_r) ** 2 for r in returns) / (len(returns) - 1)
    std_r = math.sqrt(variance)
    return round(std_r * math.sqrt(252) * 100 * 10, 1)


def fetch_quote(symbol: str) -> dict | None:
    """Fetch a single quote from Yahoo Finance v8 chart API."""
    closes, fallback_price = _fetch_chart_data(symbol)
    return _quote_from_closes(closes, fallback_price)


def fetch_quote_with_meta(symbol: str) -> dict | None:
    """Fetch quote with last bar timestamp and previous close for snapshot builders."""
    pairs, fallback_price, reg_time = _fetch_chart_pairs(symbol)
    if len(pairs) >= 2:
        last_ts, price = pairs[-1]
        _, prev = pairs[-2]
        change = ((price - prev) / prev) * 100 if prev else 0.0
        return {
            "price": round(price, 4),
            "change": round(change, 4),
            "prev_close": round(prev, 4),
            "as_of_ts": last_ts,
        }
    if pairs:
        last_ts, price = pairs[0]
        return {
            "price": round(price, 4),
            "change": 0.0,
            "prev_close": None,
            "as_of_ts": last_ts,
        }
    if fallback_price is not None:
        return {
            "price": round(fallback_price, 4),
            "change": 0.0,
            "prev_close": None,
            "as_of_ts": reg_time,
        }
    return None


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        results = {}
        errors = []
        tlt_closes = []

        with ThreadPoolExecutor(max_workers=8) as executor:
            future_map = {
                executor.submit(_fetch_chart_data, yahoo): display
                for display, yahoo in TICKERS.items()
            }
            for future in as_completed(future_map):
                display = future_map[future]
                try:
                    closes, fallback_price = future.result()
                except Exception:
                    closes, fallback_price = [], None

                quote = _quote_from_closes(closes, fallback_price)
                if quote:
                    results[display] = quote
                    if display == "TLT":
                        tlt_closes = closes
                else:
                    errors.append(display)

        # Fallback: derive MOVE proxy from TLT vol only if ^MOVE failed
        if "MOVE" not in results and tlt_closes:
            move = _compute_move_proxy(tlt_closes)
            if move is not None:
                results["MOVE"] = {"price": move, "change": 0.0, "proxy": True}
                if "MOVE" in errors:
                    errors.remove("MOVE")

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "s-maxage=900, stale-while-revalidate=1800")
        self.end_headers()
        payload = {
            "data": results,
            "live": len(results) > 0,
            "fetched": len(results),
            "failed": errors,
            "source": "Yahoo Finance v8",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
        self.wfile.write(json.dumps(payload).encode())

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.end_headers()
