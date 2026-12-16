"""Daily Market Risk Monitor email report (stdlib-only, deterministic).

Reuses the Yahoo Finance v8 fetcher from api/market.py and sends an HTML +
plain-text morning summary via Gmail SMTP.

Environment variables (required unless --dry-run is passed):
  GMAIL_USER         Sender Gmail address (e.g. chatpongt@gmail.com)
  GMAIL_APP_PASSWORD 16-character Google App Password
  REPORT_TO          Optional recipient email (defaults to GMAIL_USER)
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import os
import smtplib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))
import market  # noqa: E402

BKK_TZ = timezone(timedelta(hours=7))

TICKER_ORDER = [
    ("SPX",    "^GSPC",     "S&P 500 Index"),
    ("NDX",    "^NDX",      "Nasdaq-100 Index"),
    ("DJI",    "^DJI",      "Dow Jones Industrial"),
    ("VIX",    "^VIX",      "CBOE Volatility Index"),
    ("VVIX",   "^VVIX",     "Volatility of VIX"),
    ("MOVE",   "^MOVE",     "ICE BofA MOVE Index"),
    ("US10Y",  "^TNX",      "US 10Y Treasury Yield"),
    ("US02Y",  "2YY=F",     "US 2Y Treasury Yield (Futures)"),
    ("TLT",    "TLT",       "20+ Yr Treasury ETF"),
    ("HYG",    "HYG",       "High Yield Corporate ETF"),
    ("LQD",    "LQD",       "Investment Grade Corp ETF"),
    ("DXY",    "DX-Y.NYB",  "US Dollar Index"),
    ("GOLD",   "GC=F",      "Gold Futures ($/oz)"),
    ("CRUDE",  "CL=F",      "WTI Crude Oil ($/bbl)"),
    ("COPPER", "HG=F",      "Copper Futures ($/lb)"),
    ("BTC",    "BTC-USD",   "Bitcoin (USD)"),
]


def fetch_all_quotes() -> tuple[dict, list[str]]:
    results: dict[str, dict] = {}
    errors: list[str] = []
    tlt_closes: list[float] = []

    with ThreadPoolExecutor(max_workers=8) as executor:
        future_map = {
            executor.submit(market._fetch_chart_data, yahoo): display
            for display, yahoo in market.TICKERS.items()
        }
        for future in as_completed(future_map):
            display = future_map[future]
            try:
                closes, fallback_price = future.result()
            except Exception:
                closes, fallback_price = [], None

            quote = market._quote_from_closes(closes, fallback_price)
            if quote:
                results[display] = quote
                if display == "TLT":
                    tlt_closes = closes
            else:
                errors.append(display)

    if "MOVE" not in results and tlt_closes:
        move = market._compute_move_proxy(tlt_closes)
        if move is not None:
            results["MOVE"] = {"price": move, "change": 0.0, "proxy": True}
            if "MOVE" in errors:
                errors.remove("MOVE")

    return results, errors


def score_range(val: float | None, good: float, bad: float) -> int | None:
    if val is None:
        return None
    if good < bad:
        raw = ((bad - val) / (bad - good)) * 100.0
    else:
        raw = ((val - bad) / (good - bad)) * 100.0
    return round(max(0.0, min(100.0, raw)))


def avg_scores(scores: list[int | None]) -> int | None:
    valid = [s for s in scores if s is not None]
    if not valid:
        return None
    return round(sum(valid) / len(valid))


def regime_info(score: int | None) -> tuple[str, str, str]:
    if score is None:
        return "UNAVAILABLE", "#94a3b8", "ไม่สามารถดึงข้อมูลจาก Yahoo Finance ได้"
    if score >= 68:
        return "RISK-ON", "#10b981", "ความผันผวนต่ำและสัญญาณตลาดโดยรวมเอื้อต่อสินทรัพย์เสี่ยง"
    if score >= 45:
        return "NEUTRAL", "#f59e0b", "สัญญาณผสมผสาน บางเสาหลักยังแข็งแกร่งแต่บางจุดเริ่มตึงตัว"
    if score >= 30:
        return "CAUTIOUS", "#f59e0b", "ความผันผวนหรือแรงกดดันมหภาคเริ่มสูงขึ้น ควรลดความเสี่ยงส่วนเกิน"
    return "HIGH ALERT", "#ef4444", "สัญญาณความเสี่ยงตึงตัวหลายเสาหลัก ควรระมัดระวังและบริหารสภาพคล่อง"


def fmt_price(sym: str, price: float) -> str:
    if sym in ("US10Y", "US02Y"):
        return f"{price:.2f}%"
    if sym == "MOVE":
        return f"{price:.1f}"
    if sym == "BTC":
        return f"${round(price):,}"
    if sym in ("TLT", "HYG", "LQD", "CRUDE", "COPPER"):
        return f"${price:,.2f}"
    if sym == "GOLD":
        return f"${price:,.2f}"
    return f"{price:,.2f}"


def fmt_chg(chg: float) -> str:
    sign = "+" if chg > 0 else ""
    return f"{sign}{chg:.2f}%"


def compute_report(data: dict) -> dict:
    def p(sym: str) -> float | None:
        return data[sym]["price"] if sym in data else None

    def c(sym: str) -> float | None:
        return data[sym]["change"] if sym in data else None

    spread_10_2y = (p("US10Y") - p("US02Y")) if (p("US10Y") is not None and p("US02Y") is not None) else None
    hyg_vs_lqd = (c("HYG") - c("LQD")) if (c("HYG") is not None and c("LQD") is not None) else None
    copper_vs_gold = (c("COPPER") - c("GOLD")) if (c("COPPER") is not None and c("GOLD") is not None) else None

    pillars = [
        ("Volatility", avg_scores([
            score_range(p("VIX"), 13, 35),
            score_range(p("VVIX"), 80, 130),
            score_range(p("MOVE"), 70, 160),
        ])),
        ("Credit & Rates", avg_scores([
            score_range(spread_10_2y, 1.0, -1.0),
            score_range(hyg_vs_lqd, 0.5, -0.8),
            score_range(p("US10Y"), 3.5, 5.2),
        ])),
        ("Equities & Risk", avg_scores([
            score_range(c("SPX"), 1.2, -2.0),
            score_range(c("NDX"), 1.5, -2.5),
            score_range(c("BTC"), 3.0, -5.0),
        ])),
        ("Macro & Commodities", avg_scores([
            score_range(p("DXY"), 98, 110),
            score_range(copper_vs_gold, 1.5, -1.5),
            score_range(p("CRUDE"), 65, 110),
        ])),
    ]
    composite = avg_scores([score for _, score in pillars])
    regime, color, desc = regime_info(composite)
    return {
        "composite": composite,
        "regime": regime,
        "color": color,
        "desc": desc,
        "pillars": pillars,
        "spread_10_2y": spread_10_2y,
        "hyg_vs_lqd": hyg_vs_lqd,
        "copper_vs_gold": copper_vs_gold,
    }


def render_email(data: dict, errors: list[str], report: dict, now_bkk: datetime) -> tuple[str, str, str]:
    date_str = now_bkk.strftime("%Y-%m-%d")
    ts_str = now_bkk.strftime("%d %b %Y %H:%M ICT (UTC+7)")
    score_txt = f"{report['composite']}/100" if report["composite"] is not None else "N/A"
    subject = f"[Market Risk Monitor] {report['regime']} ({score_txt}) — {date_str}"

    # Plain-text version
    text_lines = [
        f"Market Regime & Fragility Monitor — {ts_str}",
        f"Composite Regime: {report['regime']} ({score_txt})",
        report["desc"],
        "",
        "4 Pillars:",
    ]
    for name, sc in report["pillars"]:
        text_lines.append(f"  - {name}: {sc if sc is not None else 'N/A'}/100")
    text_lines.append("")
    text_lines.append(f"Market Quotes ({len(data)}/{len(TICKER_ORDER)} from Yahoo Finance v8):")
    for sym, yahoo, label in TICKER_ORDER:
        if sym in data:
            q = data[sym]
            disp_label = f"{label} [TLT Proxy]" if q.get("proxy") else label
            text_lines.append(f"  - {sym:6s} ({disp_label}): {fmt_price(sym, q['price'])} ({fmt_chg(q['change'])})")
        else:
            text_lines.append(f"  - {sym:6s} ({label}): N/A")
    if errors:
        text_lines.append(f"\nFailed tickers: {', '.join(errors)}")
    text_lines.append("\nSource: Yahoo Finance v8 (delayed ~15m) • Deterministic calculation (no random values).")
    plain_body = "\n".join(text_lines)

    # HTML version (inline CSS for Gmail compatibility)
    pillar_cells = []
    for name, sc in report["pillars"]:
        sc_color = "#10b981" if (sc is not None and sc >= 68) else "#f59e0b" if (sc is not None and sc >= 45) else "#ef4444"
        sc_disp = str(sc) if sc is not None else "N/A"
        pillar_cells.append(
            f'<td style="width:25%;padding:12px;background:#121722;border:1px solid #1e293b;border-radius:10px;text-align:center;">'
            f'<div style="font-size:11px;color:#94a3b8;text-transform:uppercase;letter-spacing:0.05em;">{name}</div>'
            f'<div style="font-size:22px;font-weight:700;color:{sc_color};margin-top:4px;font-family:monospace;">{sc_disp}</div>'
            f'</td>'
        )

    quote_rows = []
    for sym, yahoo, label in TICKER_ORDER:
        disp_label = label
        if sym in data:
            q = data[sym]
            if q.get("proxy"):
                disp_label = f"{label} [TLT Proxy]"
            price_s = fmt_price(sym, q["price"])
            chg_s = fmt_chg(q["change"])
            chg_color = "#34d399" if q["change"] > 0 else "#f87171" if q["change"] < 0 else "#94a3b8"
        else:
            price_s, chg_s, chg_color = "N/A", "—", "#94a3b8"
        quote_rows.append(
            f'<tr>'
            f'<td style="padding:8px 12px;border-bottom:1px solid #1e293b;font-family:monospace;font-weight:700;color:#f8fafc;">{sym}</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid #1e293b;color:#cbd5e1;">{disp_label}</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid #1e293b;text-align:right;font-family:monospace;color:#f8fafc;">{price_s}</td>'
            f'<td style="padding:8px 12px;border-bottom:1px solid #1e293b;text-align:right;font-family:monospace;color:{chg_color};">{chg_s}</td>'
            f'</tr>'
        )

    html_body = f"""<!DOCTYPE html>
<html lang="th">
<body style="margin:0;padding:24px;background:#0b0e14;color:#e2e8f0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
  <div style="max-width:680px;margin:0 auto;background:#0f141e;border:1px solid #1e293b;border-radius:16px;padding:24px;">
    <div style="font-size:12px;color:#94a3b8;font-family:monospace;">MARKET REGIME &amp; FRAGILITY MONITOR • {ts_str}</div>
    <h1 style="margin:8px 0 4px;font-size:24px;color:{report['color']};font-family:monospace;">{report['regime']} ({score_txt})</h1>
    <p style="margin:0 0 20px;font-size:14px;color:#cbd5e1;">{report['desc']}</p>

    <table role="presentation" style="width:100%;border-collapse:separate;border-spacing:8px 0;margin:0 -8px 20px;">
      <tr>{"".join(pillar_cells)}</tr>
    </table>

    <h2 style="margin:0 0 10px;font-size:15px;color:#f8fafc;">Raw Market Quotes ({len(data)}/{len(TICKER_ORDER)})</h2>
    <table style="width:100%;border-collapse:collapse;background:#121722;border:1px solid #1e293b;border-radius:10px;font-size:13px;">
      <thead>
        <tr style="background:#0b0e14;color:#94a3b8;font-size:11px;text-transform:uppercase;">
          <th style="padding:10px 12px;text-align:left;border-bottom:1px solid #1e293b;">Ticker</th>
          <th style="padding:10px 12px;text-align:left;border-bottom:1px solid #1e293b;">Asset</th>
          <th style="padding:10px 12px;text-align:right;border-bottom:1px solid #1e293b;">Price</th>
          <th style="padding:10px 12px;text-align:right;border-bottom:1px solid #1e293b;">1D Change</th>
        </tr>
      </thead>
      <tbody>{"".join(quote_rows)}</tbody>
    </table>

    <p style="margin:18px 0 0;font-size:12px;color:#94a3b8;">
      Source: Yahoo Finance v8 (delayed ~15m) • Deterministic calculation (no random values).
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


def render_markdown(data: dict, errors: list[str], report: dict, now_bkk: datetime) -> str:
    date_str = now_bkk.strftime("%Y-%m-%d")
    ts_str = now_bkk.strftime("%Y-%m-%d %H:%M ICT")
    score_txt = f"{report['composite']}/100" if report["composite"] is not None else "N/A"
    priority = "P0-DECIDE" if (report["composite"] is not None and report["composite"] < 30) else "P1-READ-FIRST"
    decision = (
        f"Composite Regime อยู่ที่ {report['regime']} ({score_txt}) — ทบทวนความเสี่ยงพอร์ต"
        if priority == "P0-DECIDE"
        else "None"
    )
    needs_update = f"Missing tickers: {', '.join(errors)}" if errors else "None"
    lines = [
        f"DATE: {date_str}",
        "SOURCE_AI: GitHubActions",
        f"PRIORITY: {priority}",
        f"DECISION_REQUIRED: {decision}",
        f"KEY_DELTA: Regime {report['regime']} ({score_txt}) | SPX {fmt_chg(data['SPX']['change']) if 'SPX' in data else 'N/A'} | VIX {fmt_price('VIX', data['VIX']['price']) if 'VIX' in data else 'N/A'} | MOVE {fmt_price('MOVE', data['MOVE']['price']) if 'MOVE' in data else 'N/A'}",
        f"NEEDS_UPDATE: {needs_update}",
        "",
        f"# Market Regime & Fragility Monitor — {ts_str}",
        "",
        f"**Composite Regime:** `{report['regime']} ({score_txt})` — {report['desc']}",
        "",
        "## 4 Pillars",
        "",
        "| เสาหลัก | คะแนน (0-100) |",
        "|---|---:|",
    ]
    for name, sc in report["pillars"]:
        lines.append(f"| {name} | {sc if sc is not None else 'N/A'} |")
    lines.extend([
        "",
        f"## Market Quotes ({len(data)}/{len(TICKER_ORDER)} จาก Yahoo Finance v8 ณ {ts_str})",
        "",
        "| Ticker | Asset | Price | 1D Change |",
        "|---|---|---:|---:|",
    ])
    for sym, _, label in TICKER_ORDER:
        if sym in data:
            q = data[sym]
            disp = f"{label} [TLT Proxy]" if q.get("proxy") else label
            lines.append(f"| {sym} | {disp} | {fmt_price(sym, q['price'])} | {fmt_chg(q['change'])} |")
        else:
            lines.append(f"| {sym} | {label} | N/A | — |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Send daily Market Risk Monitor email report.")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and render report without sending email.")
    parser.add_argument("--save-md", type=str, default="", help="Optional path to save Protocol v1.2 Markdown summary.")
    args = parser.parse_args()

    now_bkk = datetime.now(BKK_TZ)
    data, errors = fetch_all_quotes()
    report = compute_report(data)
    subject, plain_body, html_body = render_email(data, errors, report, now_bkk)

    if args.save_md:
        out_path = Path(args.save_md)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(render_markdown(data, errors, report, now_bkk), encoding="utf-8")
        print(f"Saved Markdown to {out_path}")

    if args.dry_run:
        print(f"SUBJECT: {subject}\n")
        print(plain_body)
        return

    send_gmail_smtp(subject, plain_body, html_body)
    print(f"Sent daily report: {subject}")


if __name__ == "__main__":
    main()
