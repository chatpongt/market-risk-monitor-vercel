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
    "NDX":    "^IXIC",
    "DJI":    "^DJI",
    "VIX":    "^VIX",
    "VVIX":   "^VVIX",
    "US10Y":  "^TNX",
    "US02Y":  "^IRX",
    "DXY":    "DX-Y.NYB",
    "GOLD":   "GC=F",
    "BTC":    "BTC-USD",
    "CRUDE":  "CL=F",
    "HYG":    "HYG",
    "LQD":    "LQD",
    "COPPER": "HG=F",
    "TLT":    "TLT",
}


def _dedupe_daily(timestamps, closes):
    """Yahoo v8 API sometimes appends an intraday data point that shares
    the same calendar date as the previous daily bar.  yfinance silently
    drops this duplicate; we do the same so % change matches Streamlit."""
    if len(timestamps) < 2 or len(closes) < 2:
        return closes

    last_date = datetime.fromtimestamp(timestamps[-1], tz=timezone.utc).date()
    prev_date = datetime.fromtimestamp(timestamps[-2], tz=timezone.utc).date()

    if last_date == prev_date:
        return closes[:-1]
    return closes


def _fetch_chart_data(symbol: str) -> tuple[list, float | None]:
    """Fetch deduplicated close series and meta fallback price from Yahoo v8."""
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol, safe='')}?range=5d&interval=1d"
    )
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    })
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode())
        result = data.get("chart", {}).get("result", [None])[0]
        if not result:
            return [], None

        raw_closes = result.get("indicators", {}).get("quote", [{}])[0].get("close", [])
        timestamps = result.get("timestamp", [])
        pairs = [(ts, c) for ts, c in zip(timestamps, raw_closes) if c is not None]
        if not pairs:
            meta_price = result.get("meta", {}).get("regularMarketPrice")
            return [], meta_price

        ts_clean, closes = zip(*pairs)
        return list(_dedupe_daily(list(ts_clean), list(closes))), None
    except Exception:
        return [], None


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

        # Derive MOVE proxy from TLT vol without a duplicate network request
        if tlt_closes:
            move = _compute_move_proxy(tlt_closes)
            if move is not None:
                results["MOVE"] = {"price": move, "change": 0.0}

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
