"""Daily PowerTrend Alert email report (stdlib-only, deterministic).

Reimplements Webby's PowerTrend v1.0 Pine Script logic (21 EMA, 50 SMA,
10 consecutive days Low > 21 EMA, 5 consecutive days 21 EMA > 50 SMA,
rising 50 SMA, green close; ends on 21 EMA crossunder 50 SMA or
close < 50 SMA while > 10% off 252-day high) for the 1.SET-TH Core watchlist
using Yahoo Finance v8 daily OHLCV data, and sends an HTML + plain-text
Thai summary via Gmail SMTP.

Environment variables (required unless --dry-run is passed):
  GMAIL_USER         Sender Gmail address (e.g. chatpongt@gmail.com)
  GMAIL_APP_PASSWORD 16-character Google App Password
  REPORT_TO          Optional recipient email (defaults to GMAIL_USER)
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
import html
import json
import os
from pathlib import Path
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from set_holidays import get_set_market_status  # noqa: E402
WATCHLIST_PATH = Path(__file__).resolve().parent / "powertrend_watchlist.json"
BKK_TZ = timezone(timedelta(hours=7))

# PowerTrend v1.0 parameters (matching user's Pine Script)
EMA_LEN = 21
SMA_LEN = 50
LOW_EMA_DAYS = 10
EMA_SMA_DAYS = 5
HIGH_LOOKBACK = 252
CIRCUIT_PCT = 10.0

YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class Bar:
    dt: date
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class PowerTrendResult:
    ticker: str
    yahoo: str
    last_date: date
    close: float
    change_pct: float
    ema21: float | None
    sma50: float | None
    in_powertrend: bool
    pt_start: bool
    pt_end: bool
    pt_end_reason: str
    low_above_ema_days: int
    ema_above_sma_days: int
    sma50_rising: bool
    pct_off_high: float | None
    bars_count: int


def fetch_daily_bars(yahoo_symbol: str, range_str: str = "3y") -> list[Bar]:
    """Fetch split-adjusted daily OHLCV bars from Yahoo Finance v8 API."""
    encoded = urllib.parse.quote(yahoo_symbol, safe="")
    last_err: Exception | None = None

    for attempt in range(3):
        host = YAHOO_HOSTS[attempt % len(YAHOO_HOSTS)]
        url = (
            f"https://{host}/v8/finance/chart/{encoded}"
            f"?range={range_str}&interval=1d&includeAdjustedClose=true"
        )
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            chart = payload.get("chart", {})
            if chart.get("error"):
                raise RuntimeError(str(chart["error"]))
            results = chart.get("result") or []
            if not results:
                return []

            res = results[0]
            timestamps = res.get("timestamp") or []
            quote = (res.get("indicators", {}).get("quote") or [{}])[0]
            opens = quote.get("open") or []
            highs = quote.get("high") or []
            lows = quote.get("low") or []
            closes = quote.get("close") or []
            vols = quote.get("volume") or []

            # Deduplicate by Bangkok calendar date, keeping the latest record for each day
            by_date: dict[date, Bar] = {}
            for i, ts in enumerate(timestamps):
                if i >= len(closes):
                    break
                o = opens[i] if i < len(opens) else None
                h = highs[i] if i < len(highs) else None
                l = lows[i] if i < len(lows) else None
                c = closes[i] if i < len(closes) else None
                v = vols[i] if i < len(vols) else 0
                if None in (o, h, l, c) or c <= 0 or h <= 0 or l <= 0:
                    continue
                bar_date = datetime.fromtimestamp(ts, tz=BKK_TZ).date()
                by_date[bar_date] = Bar(
                    dt=bar_date,
                    open=float(o),
                    high=float(h),
                    low=float(l),
                    close=float(c),
                    volume=float(v or 0),
                )

            return [by_date[d] for d in sorted(by_date)]
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))

    raise RuntimeError(f"Failed fetching {yahoo_symbol}: {last_err}")


def compute_powertrend(ticker: str, yahoo: str, bars: list[Bar]) -> PowerTrendResult:
    """Run exact PowerTrend v1.0 state machine over daily OHLCV bars."""
    n = len(bars)
    if n < 2:
        raise ValueError(f"Insufficient bars ({n}) for {ticker}")

    closes = [b.close for b in bars]
    highs = [b.high for b in bars]

    # ta.ema(close, EMA_LEN): seeded with SMA of first EMA_LEN bars
    ema21_series: list[float | None] = [None] * n
    alpha = 2.0 / (EMA_LEN + 1)
    if n >= EMA_LEN:
        ema_val = sum(closes[:EMA_LEN]) / EMA_LEN
        ema21_series[EMA_LEN - 1] = ema_val
        for i in range(EMA_LEN, n):
            ema_val = alpha * closes[i] + (1.0 - alpha) * ema_val
            ema21_series[i] = ema_val

    # ta.sma(close, SMA_LEN)
    sma50_series: list[float | None] = [None] * n
    if n >= SMA_LEN:
        running = sum(closes[:SMA_LEN])
        sma50_series[SMA_LEN - 1] = running / SMA_LEN
        for i in range(SMA_LEN, n):
            running += closes[i] - closes[i - SMA_LEN]
            sma50_series[i] = running / SMA_LEN

    low_above_ema_count = 0
    ema_above_sma_count = 0
    in_pt = False
    prev_in_pt = False
    last_end_reason = ""
    last_pct_off_high: float | None = None
    last_sma50_rising = False

    for i, bar in enumerate(bars):
        ema21 = ema21_series[i]
        sma50 = sma50_series[i]
        prev_ema21 = ema21_series[i - 1] if i > 0 else None
        prev_sma50 = sma50_series[i - 1] if i > 0 else None

        if ema21 is not None and bar.low > ema21:
            low_above_ema_count += 1
        else:
            low_above_ema_count = 0

        if ema21 is not None and sma50 is not None and ema21 > sma50:
            ema_above_sma_count += 1
        else:
            ema_above_sma_count = 0

        cond1 = low_above_ema_count >= LOW_EMA_DAYS
        cond2 = ema_above_sma_count >= EMA_SMA_DAYS
        cond3 = sma50 is not None and prev_sma50 is not None and sma50 > prev_sma50
        cond4 = bar.close > bar.open

        end_primary = (
            ema21 is not None
            and sma50 is not None
            and prev_ema21 is not None
            and prev_sma50 is not None
            and ema21 < sma50
            and prev_ema21 >= prev_sma50
        )

        # Match Pine's ta.highest(high, 252) (or available history if newly listed < 252 bars)
        win_start = max(0, i - HIGH_LOOKBACK + 1)
        recent_high = max(highs[win_start : i + 1])
        pct_off_high = ((recent_high - bar.close) / recent_high) * 100.0 if recent_high > 0 else None

        end_circuit = (
            sma50 is not None
            and pct_off_high is not None
            and bar.close < sma50
            and pct_off_high > CIRCUIT_PCT
        )

        prev_in_pt = in_pt
        end_reason = ""
        if in_pt:
            if end_primary or end_circuit:
                in_pt = False
                if end_primary and end_circuit:
                    end_reason = "EMA cross + Circuit Breaker"
                elif end_primary:
                    end_reason = "21 EMA ตัดลง 50 SMA"
                else:
                    end_reason = "Circuit Breaker (ปิดต่ำกว่า 50 SMA และลง >10% จาก High)"
        else:
            if cond1 and cond2 and cond3 and cond4:
                in_pt = True

        if i == n - 1:
            last_end_reason = end_reason
            last_pct_off_high = pct_off_high
            last_sma50_rising = cond3

    last_bar = bars[-1]
    prev_close = bars[-2].close
    change_pct = ((last_bar.close - prev_close) / prev_close) * 100.0 if prev_close else 0.0

    return PowerTrendResult(
        ticker=ticker,
        yahoo=yahoo,
        last_date=last_bar.dt,
        close=last_bar.close,
        change_pct=change_pct,
        ema21=ema21_series[-1],
        sma50=sma50_series[-1],
        in_powertrend=in_pt,
        pt_start=(not prev_in_pt) and in_pt,
        pt_end=prev_in_pt and (not in_pt),
        pt_end_reason=last_end_reason,
        low_above_ema_days=low_above_ema_count,
        ema_above_sma_days=ema_above_sma_count,
        sma50_rising=last_sma50_rising,
        pct_off_high=last_pct_off_high,
        bars_count=n,
    )


@dataclass
class IndexQuote:
    ticker: str
    last_date: date
    close: float
    change_pct: float


def fetch_index_quote(yahoo_symbol: str) -> IndexQuote | None:
    """Fetch latest quote & 1D change for an index like ^SET.BK (Yahoo often returns only 1 bar)."""
    encoded = urllib.parse.quote(yahoo_symbol, safe="")
    for attempt in range(3):
        host = YAHOO_HOSTS[attempt % len(YAHOO_HOSTS)]
        url = f"https://{host}/v8/finance/chart/{encoded}?range=5d&interval=1d"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            results = payload.get("chart", {}).get("result") or []
            if not results:
                return None
            res = results[0]
            meta = res.get("meta") or {}
            timestamps = res.get("timestamp") or []
            closes = [
                float(c)
                for c in (res.get("indicators", {}).get("quote") or [{}])[0].get("close", [])
                if c is not None
            ]
            price = closes[-1] if closes else meta.get("regularMarketPrice")
            if price is None:
                return None
            prev = closes[-2] if len(closes) >= 2 else (meta.get("chartPreviousClose") or meta.get("previousClose"))
            change_pct = ((float(price) - float(prev)) / float(prev)) * 100.0 if prev else 0.0
            ts = timestamps[-1] if timestamps else meta.get("regularMarketTime")
            bar_date = datetime.fromtimestamp(ts, tz=BKK_TZ).date() if ts else datetime.now(BKK_TZ).date()
            return IndexQuote(ticker="SET", last_date=bar_date, close=float(price), change_pct=change_pct)
        except Exception:  # noqa: BLE001
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    return None


def load_watchlist() -> tuple[str, str | None, list[tuple[str, str]]]:
    data = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    watchlist_name = data.get("watchlist_name", "1.SET-TH Core")
    idx = data.get("index_symbol")
    index_yahoo = idx["yahoo"] if idx else None
    items: list[tuple[str, str]] = [(sym, f"{sym}.BK") for sym in data.get("symbols", [])]
    return watchlist_name, index_yahoo, items


def scan_all(items: list[tuple[str, str]]) -> tuple[list[PowerTrendResult], list[tuple[str, str]]]:
    results: list[PowerTrendResult] = []
    errors: list[tuple[str, str]] = []

    with ThreadPoolExecutor(max_workers=6) as executor:
        future_map = {
            executor.submit(fetch_daily_bars, yahoo): (ticker, yahoo)
            for ticker, yahoo in items
        }
        for future in as_completed(future_map):
            ticker, yahoo = future_map[future]
            try:
                bars = future.result()
                if len(bars) < 2:
                    errors.append((ticker, f"ข้อมูลไม่พอ ({len(bars)} แท่ง)"))
                    continue
                results.append(compute_powertrend(ticker, yahoo, bars))
            except Exception as exc:  # noqa: BLE001
                errors.append((ticker, str(exc)))

    results.sort(key=lambda r: r.ticker)
    errors.sort(key=lambda e: e[0])
    return results, errors


def is_warning(r: PowerTrendResult) -> bool:
    if not r.in_powertrend:
        return False
    below_sma50 = r.sma50 is not None and r.close < r.sma50
    below_ema21_near_cb = (
        r.ema21 is not None
        and r.close < r.ema21
        and r.pct_off_high is not None
        and r.pct_off_high >= 8.0
    )
    return below_sma50 or below_ema21_near_cb


def fmt_pct(val: float) -> str:
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.2f}%"


def fmt_price(val: float) -> str:
    return f"{val:,.2f}"


def render_report(
    watchlist_name: str,
    set_idx: IndexQuote | None,
    stocks: list[PowerTrendResult],
    errors: list[tuple[str, str]],
    now_bkk: datetime,
) -> tuple[str, str, str]:
    data_date = max((r.last_date for r in stocks), default=(set_idx.last_date if set_idx else now_bkk.date()))
    mkt_status = get_set_market_status(now_bkk.date(), set_last_bar_date=data_date, now_bkk=now_bkk)
    is_holiday_or_lag = (not mkt_status["is_open"]) or (data_date < now_bkk.date())

    active = [r for r in stocks if r.in_powertrend]
    # Sort: fresh Start first, then warning, then longest Low > EMA streak
    active.sort(key=lambda r: (not r.pt_start, not is_warning(r), -r.low_above_ema_days, r.ticker))

    ended_today = [r for r in stocks if r.pt_end]
    building = [
        r for r in stocks
        if not r.in_powertrend and not r.pt_end and r.ema_above_sma_days >= EMA_SMA_DAYS and r.low_above_ema_days > 0
    ]
    building.sort(key=lambda r: (-r.low_above_ema_days, -r.ema_above_sma_days, r.ticker))

    ema_ok_only = [
        r for r in stocks
        if not r.in_powertrend and not r.pt_end and r.ema_above_sma_days >= EMA_SMA_DAYS and r.low_above_ema_days == 0
    ]
    recovering = [
        r for r in stocks
        if not r.in_powertrend and not r.pt_end and r.ema_above_sma_days < EMA_SMA_DAYS and r.low_above_ema_days > 0
    ]
    recovering.sort(key=lambda r: (-r.low_above_ema_days, r.ticker))
    off_rest = [
        r for r in stocks
        if not r.in_powertrend and not r.pt_end and r.ema_above_sma_days < EMA_SMA_DAYS and r.low_above_ema_days == 0
    ]

    new_starts = [r.ticker for r in active if r.pt_start]
    warnings = [r.ticker for r in active if is_warning(r)]

    date_str = data_date.isoformat()
    run_str = now_bkk.strftime("%Y-%m-%d %H:%M ICT")
    holiday_tag = " [ตลาดปิด/ข้อมูลล่าสุด]" if is_holiday_or_lag else ""
    extra_tag = ""
    if new_starts:
        extra_tag += f" | 🆕 {', '.join(new_starts)}"
    if ended_today:
        extra_tag += f" | 🔴 หลุด {', '.join(r.ticker for r in ended_today)}"

    subject = f"[PowerTrend Daily] {date_str} — Active {len(active)} ตัว{extra_tag}{holiday_tag}"

    # --- Plain text version ---
    lines: list[str] = [
        f"PowerTrend Daily Alert — {watchlist_name}",
        f"วันที่แท่งเดย์ล่าสุด: {date_str} | รันเมื่อ: {run_str}",
        f"แหล่งข้อมูล: Yahoo Finance v8 (daily OHLCV) • คำนวณตามสูตร PowerTrend v1.0",
    ]
    if set_idx:
        lines.append(f"SET Index: {fmt_price(set_idx.close)} ({fmt_pct(set_idx.change_pct)})")
    if is_holiday_or_lag:
        if not mkt_status["is_open"]:
            lines.append(f"หมายเหตุ: ตลาดหลักทรัพย์ปิดทำการ ({mkt_status['reason']}) — ใช้ข้อมูลแท่งล่าสุด {date_str}")
        else:
            lines.append(f"หมายเหตุ: ข้อมูลแท่งล่าสุดคือ {date_str} (วันนี้ตลาด SET อาจปิดวันหยุดหรือข้อมูลยังไม่ปิดแท่ง)")
    lines.append(
        f"สรุป: Active {len(active)} ตัว (เพิ่งเข้า {len(new_starts)}, เฝ้าระวัง {len(warnings)}) | "
        f"หลุดวันนี้ {len(ended_today)} ตัว | กำลังก่อตัว {len(building)} ตัว | อื่นๆ {len(ema_ok_only) + len(recovering) + len(off_rest)} ตัว"
    )

    lines.append("\n1. PowerTrend Active:")
    if not active:
        lines.append("  - ไม่มีหุ้นในสถานะ PowerTrend Active")
    for r in active:
        tag = "[NEW START]" if r.pt_start else ("[WARN]" if is_warning(r) else "[ACTIVE]")
        ema_txt = f"{r.ema21:.2f}" if r.ema21 is not None else "-"
        sma_txt = f"{r.sma50:.2f}" if r.sma50 is not None else "-"
        off_txt = f"-{r.pct_off_high:.1f}%" if r.pct_off_high is not None else "-"
        lines.append(
            f"  - {r.ticker:<7} {fmt_price(r.close):>8} ({fmt_pct(r.change_pct):>7}) {tag} "
            f"Low>EMA21: {r.low_above_ema_days}d | EMA21 {ema_txt} / SMA50 {sma_txt} | OffHigh {off_txt}"
        )

    if ended_today:
        lines.append("\n2. เพิ่งจบ PowerTrend วันนี้ (PowerTrend End):")
        for r in ended_today:
            lines.append(
                f"  - {r.ticker:<7} {fmt_price(r.close):>8} ({fmt_pct(r.change_pct):>7}) — {r.pt_end_reason}"
            )

    lines.append("\n3. กำลังก่อตัว (21 EMA > 50 SMA >= 5 วัน และ Low > 21 EMA ต่อเนื่อง):")
    if not building:
        lines.append("  - ไม่มี")
    for r in building:
        lines.append(
            f"  - {r.ticker:<7} {fmt_price(r.close):>8} ({fmt_pct(r.change_pct):>7}) "
            f"Low>EMA21: {r.low_above_ema_days}/10 วัน (EMA>SMA {r.ema_above_sma_days} วัน)"
        )

    if errors:
        lines.append(f"\nดึงข้อมูลไม่สำเร็จ ({len(errors)} ตัว): " + ", ".join(f"{t} ({e})" for t, e in errors))

    plain_body = "\n".join(lines)

    # --- HTML version (inline CSS for Gmail) ---
    def chg_color(val: float) -> str:
        if val > 0:
            return "#059669"
        if val < 0:
            return "#dc2626"
        return "#4b5563"

    active_rows = []
    for r in active:
        warn = is_warning(r)
        if r.pt_start:
            row_bg = "#f0fdf4"
            status_html = "<strong>🆕 เพิ่งเข้าวันล่าสุด</strong>"
        elif warn:
            row_bg = "#fef2f2"
            status_html = "⚠️ <strong>เฝ้าระวัง!</strong>"
        else:
            row_bg = "#ffffff"
            status_html = "🟢 Active"

        notes = []
        if r.ema21 is not None and r.sma50 is not None:
            notes.append(f"EMA21 {r.ema21:.2f} / SMA50 {r.sma50:.2f}")
        if r.pct_off_high is not None:
            if warn:
                notes.append(f"<strong>ห่าง High -{r.pct_off_high:.1f}%</strong>")
            else:
                notes.append(f"ห่าง High -{r.pct_off_high:.1f}%")
        if r.sma50 is not None and r.close < r.sma50:
            notes.append("ปิดต่ำกว่า 50 SMA")

        active_rows.append(
            f'<tr style="background-color:{row_bg};">'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;"><strong>{html.escape(r.ticker)}</strong></td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">{fmt_price(r.close)}</td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;color:{chg_color(r.change_pct)};">{fmt_pct(r.change_pct)}</td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;">{status_html}</td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:center;">{r.low_above_ema_days} วัน</td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;">{" • ".join(notes)}</td>'
            f"</tr>"
        )

    ended_section = ""
    if ended_today:
        ended_rows = []
        for r in ended_today:
            ended_rows.append(
                f'<tr style="background-color:#fef2f2;">'
                f'<td style="padding:8px 10px;border:1px solid #d1d5db;"><strong>{html.escape(r.ticker)}</strong></td>'
                f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">{fmt_price(r.close)}</td>'
                f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;color:{chg_color(r.change_pct)};">{fmt_pct(r.change_pct)}</td>'
                f'<td style="padding:8px 10px;border:1px solid #d1d5db;">{html.escape(r.pt_end_reason)}</td>'
                f"</tr>"
            )
        ended_section = f"""
  <h3 style="margin:20px 0 8px 0;color:#991b1b;">🔴 เพิ่งจบ PowerTrend วันนี้ ({len(ended_today)} ตัว)</h3>
  <table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;">
    <thead>
      <tr style="background-color:#fee2e2;text-align:left;">
        <th style="padding:8px 10px;border:1px solid #d1d5db;">หุ้น</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">ปิด (บาท)</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">เปลี่ยนแปลง</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;">สาเหตุที่หลุด</th>
      </tr>
    </thead>
    <tbody>{"".join(ended_rows)}</tbody>
  </table>"""

    building_rows = []
    for r in building:
        ema_highlight = f"<strong>{r.low_above_ema_days} / 10 วัน</strong>" if r.low_above_ema_days >= 5 else f"{r.low_above_ema_days} / 10 วัน"
        building_rows.append(
            f"<tr>"
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;"><strong>{html.escape(r.ticker)}</strong></td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">{fmt_price(r.close)}</td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;color:{chg_color(r.change_pct)};">{fmt_pct(r.change_pct)}</td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:center;">{ema_highlight}</td>'
            f'<td style="padding:8px 10px;border:1px solid #d1d5db;text-align:center;">{r.ema_above_sma_days} วัน</td>'
            f"</tr>"
        )

    set_summary = ""
    if set_idx:
        set_summary = (
            f' | <strong>SET Index:</strong> {fmt_price(set_idx.close)} '
            f'(<span style="color:{chg_color(set_idx.change_pct)};">{fmt_pct(set_idx.change_pct)}</span>)'
        )

    holiday_banner = ""
    if is_holiday_or_lag:
        reason_txt = (
            f"ตลาดหลักทรัพย์ปิดทำการ (<strong>{html.escape(mkt_status['reason'])}</strong>) — ข้อมูลแท่งล่าสุดคือวันที่ <strong>{date_str}</strong>"
            if not mkt_status["is_open"]
            else f"ข้อมูลแท่งล่าสุดคือวันที่ <strong>{date_str}</strong> (วันนี้ตลาด SET อาจปิดวันหยุดหรือข้อมูลยังไม่ปิดแท่ง)"
        )
        holiday_banner = (
            f'<div style="background-color:#fffbeb;border:1px solid #f59e0b;border-radius:6px;'
            f'padding:8px 12px;margin:0 0 14px 0;font-size:13px;color:#92400e;">'
            f"ℹ️ {reason_txt}"
            f"</div>"
        )

    ema_ok_txt = ", ".join(r.ticker for r in ema_ok_only) or "—"
    rec_txt = ", ".join(f"{r.ticker} ({r.low_above_ema_days}d)" for r in recovering) or "—"
    off_txt = ", ".join(r.ticker for r in off_rest) or "—"
    err_html = ""
    if errors:
        err_html = (
            f'<p style="font-size:12px;color:#dc2626;margin-top:12px;">'
            f'⚠️ ดึงข้อมูลไม่สำเร็จ ({len(errors)} ตัว): '
            + html.escape(", ".join(f"{t} ({e})" for t, e in errors))
            + "</p>"
        )

    active_table = (
        f"""<table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;">
    <thead>
      <tr style="background-color:#ecfdf5;text-align:left;">
        <th style="padding:8px 10px;border:1px solid #d1d5db;">หุ้น</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">ปิด (บาท)</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">เปลี่ยนแปลง</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;">สถานะ</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:center;">Low &gt; EMA21</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;">หมายเหตุ</th>
      </tr>
    </thead>
    <tbody>{"".join(active_rows)}</tbody>
  </table>"""
        if active_rows
        else '<p style="font-size:13px;color:#6b7280;">ไม่มีหุ้นในสถานะ PowerTrend Active</p>'
    )

    building_table = (
        f"""<table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;">
    <thead>
      <tr style="background-color:#fffbeb;text-align:left;">
        <th style="padding:8px 10px;border:1px solid #d1d5db;">หุ้น</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">ปิด (บาท)</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:right;">เปลี่ยนแปลง</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:center;">Low &gt; 21 EMA</th>
        <th style="padding:8px 10px;border:1px solid #d1d5db;text-align:center;">EMA21 &gt; SMA50</th>
      </tr>
    </thead>
    <tbody>{"".join(building_rows)}</tbody>
  </table>"""
        if building_rows
        else '<p style="font-size:13px;color:#6b7280;">ไม่มีหุ้นในกลุ่มกำลังก่อตัว</p>'
    )

    html_body = f"""<!DOCTYPE html>
<html lang="th">
<body style="margin:0;padding:16px;background-color:#f9fafb;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1f2937;">
  <div style="max-width:740px;margin:0 auto;background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:20px 24px;line-height:1.5;">
    <h2 style="margin:0 0 8px 0;color:#111827;">📊 PowerTrend Daily Alert — {html.escape(watchlist_name)}</h2>
    <p style="margin:0 0 14px 0;color:#4b5563;font-size:13px;">
      <strong>ข้อมูลแท่งเดย์ล่าสุด:</strong> {date_str}{set_summary}<br/>
      <strong>แหล่งข้อมูล:</strong> Yahoo Finance v8 (Daily OHLCV) • คำนวณตามสูตร <code>PowerTrend</code> v1.0 (TF 1D)<br/>
      <strong>สรุป ({len(stocks)} หุ้น):</strong> 🟢 Active <strong>{len(active)} ตัว</strong> | 🔴 หลุดวันนี้ <strong>{len(ended_today)} ตัว</strong> | 🟡 กำลังก่อตัว <strong>{len(building)} ตัว</strong>
    </p>
    {holiday_banner}
    <h3 style="margin:18px 0 8px 0;color:#065f46;">🟢 PowerTrend Active ({len(active)} ตัว)</h3>
    {active_table}
    {ended_section}
    <h3 style="margin:18px 0 8px 0;color:#92400e;">🟡 กำลังก่อตัว — รอลุ้นเข้า PowerTrend ({len(building)} ตัว)</h3>
    {building_table}
    <div style="background:#f9fafb;border:1px solid #e5e7eb;border-radius:6px;padding:10px 14px;font-size:12px;color:#4b5563;margin-top:12px;">
      <strong>⚪ ยังไม่เข้าสัญญาณ:</strong><br/>
      • 21 EMA &gt; 50 SMA ≥ 5 วัน แต่ Low หลุด 21 EMA ({len(ema_ok_only)}): {html.escape(ema_ok_txt)}<br/>
      • เริ่มยืนเหนือ 21 EMA แต่ EMA ยังไม่ยืนเหนือ SMA ครบ 5 วัน ({len(recovering)}): {html.escape(rec_txt)}<br/>
      • Off ({len(off_rest)}): {html.escape(off_txt)}
    </div>
    {err_html}
    <p style="font-size:11px;color:#9ca3af;margin-top:16px;">
      ส่งอัตโนมัติจาก Cloud Server (GitHub Actions) • รันเมื่อ {run_str} • เพื่อการติดตามสัญญาณเทคนิค ไม่ใช่คำแนะนำการลงทุน
    </p>
  </div>
</body>
</html>"""

    return subject, plain_body, html_body


def send_gmail_smtp(subject: str, plain_body: str, html_body: str) -> None:
    gmail_user = os.environ.get("GMAIL_USER", "").strip()
    gmail_pass = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    report_to = os.environ.get("REPORT_TO", "").strip() or gmail_user

    if not gmail_user or not gmail_pass:
        raise RuntimeError("Missing GMAIL_USER or GMAIL_APP_PASSWORD environment variables.")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = gmail_user
    msg["To"] = report_to
    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
        smtp.login(gmail_user, gmail_pass)
        smtp.send_message(msg)


def main() -> None:
    parser = argparse.ArgumentParser(description="Send daily PowerTrend Alert email report.")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and print report without sending email.")
    parser.add_argument("--save-html", type=str, default="", help="Optional path to save rendered HTML.")
    parser.add_argument("--save-md", type=str, default="", help="Optional path to save plain-text/Markdown summary.")
    args = parser.parse_args()

    now_bkk = datetime.now(BKK_TZ)
    watchlist_name, index_yahoo, items = load_watchlist()
    set_idx = fetch_index_quote(index_yahoo) if index_yahoo else None
    stocks, errors = scan_all(items)
    subject, plain_body, html_body = render_report(watchlist_name, set_idx, stocks, errors, now_bkk)

    if args.save_html:
        out_path = Path(args.save_html)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html_body, encoding="utf-8")
        print(f"Saved HTML to {out_path}")

    if args.save_md:
        data_date = max((r.last_date for r in stocks), default=now_bkk.date())
        active_cnt = sum(1 for r in stocks if r.in_powertrend)
        ended_cnt = sum(1 for r in stocks if r.pt_end)
        err_txt = ", ".join(t for t, _ in errors) if errors else "None"
        md_header = "\n".join([
            f"DATE: {now_bkk.strftime('%Y-%m-%d')}",
            "SOURCE_AI: GitHubActions",
            "PRIORITY: P2-MONITOR",
            "DECISION_REQUIRED: None",
            f"KEY_DELTA: PowerTrend {data_date.isoformat()} — Active {active_cnt} ตัว | หลุด {ended_cnt} ตัว",
            f"NEEDS_UPDATE: {err_txt}",
            "",
        ])
        out_md = Path(args.save_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md_header + plain_body + "\n", encoding="utf-8")
        print(f"Saved Markdown to {out_md}")

    if args.dry_run:
        print(f"SUBJECT: {subject}\n")
        print(plain_body)
        return

    send_gmail_smtp(subject, plain_body, html_body)
    print(f"Sent PowerTrend report: {subject}")


if __name__ == "__main__":
    main()
