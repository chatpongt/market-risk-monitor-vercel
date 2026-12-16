"""Thai SET market holiday calendar and status helper (stdlib-only).

Shared by PowerTrend report, Layer 1 market snapshot, and automation guards
so reports never send false missing-data alarms on SET holidays.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import sys

BKK_TZ = timezone(timedelta(hours=7))

# Official & special SET holidays (YYYY-MM-DD -> Thai description).
SET_HOLIDAYS: dict[str, str] = {
    # 2026 (Q4 + special holiday)
    "2026-10-13": "วันนวมินทรมหาราช",
    "2026-10-23": "วันปิยมหาราช",
    "2026-12-07": "วันหยุดชดเชยวันพ่อแห่งชาติ",
    "2026-12-10": "วันรัฐธรรมนูญ",
    "2026-12-16": "วันหยุดพิเศษตลาดหลักทรัพย์แห่งประเทศไทย",
    "2026-12-31": "วันสิ้นปี",
    # 2027 standard SET/BOT holidays
    "2027-01-01": "วันขึ้นปีใหม่",
    "2027-02-22": "วันมาฆบูชา",
    "2027-04-06": "วันพระบาทสมเด็จพระพุทธยอดฟ้าจุฬาโลกมหาราช และวันที่ระลึกมหาจักรีบรมราชวงศ์",
    "2027-04-13": "วันสงกรานต์",
    "2027-04-14": "วันสงกรานต์",
    "2027-04-15": "วันสงกรานต์",
    "2027-05-03": "วันหยุดชดเชยวันแรงงานแห่งชาติ",
    "2027-05-04": "วันฉัตรมงคล",
    "2027-05-20": "วันวิสาขบูชา",
    "2027-06-03": "วันเฉลิมพระชนมพรรษาสมเด็จพระนางเจ้าฯ พระบรมราชินี",
    "2027-07-19": "วันอาสาฬหบูชา",
    "2027-07-28": "วันเฉลิมพระชนมพรรษาพระบาทสมเด็จพระเจ้าอยู่หัว",
    "2027-08-12": "วันแม่แห่งชาติ",
    "2027-10-13": "วันนวมินทรมหาราช",
    "2027-10-25": "วันหยุดชดเชยวันปิยมหาราช",
    "2027-12-06": "วันหยุดชดเชยวันพ่อแห่งชาติ",
    "2027-12-10": "วันรัฐธรรมนูญ",
    "2027-12-31": "วันสิ้นปี",
}


def get_set_market_status(
    target_date: date | None = None,
    set_last_bar_date: date | None = None,
    now_bkk: datetime | None = None,
) -> dict:
    """Return structured SET market open/holiday status for target_date (ICT)."""
    current_bkk = now_bkk or datetime.now(BKK_TZ)
    d = target_date or current_bkk.date()
    d_str = d.isoformat()

    if d.weekday() >= 5:
        day_label = "วันเสาร์" if d.weekday() == 5 else "วันอาทิตย์"
        return {
            "date": d_str,
            "is_open": False,
            "status": "WEEKEND",
            "reason": f"วันหยุดสุดสัปดาห์ ({day_label})",
            "live_bar_mismatch": False,
        }

    if d_str in SET_HOLIDAYS:
        return {
            "date": d_str,
            "is_open": False,
            "status": "HOLIDAY",
            "reason": SET_HOLIDAYS[d_str],
            "live_bar_mismatch": False,
        }

    # Detect unannounced ad-hoc holidays after market close (>= 17:00 ICT on target_date)
    live_mismatch = (
        set_last_bar_date is not None
        and d == current_bkk.date()
        and current_bkk.hour >= 17
        and set_last_bar_date < d
    )
    return {
        "date": d_str,
        "is_open": True,
        "status": "OPEN",
        "reason": "วันทำการปกติ" if not live_mismatch else f"ตลาดอาจปิดทำการ (แท่งล่าสุด {set_last_bar_date.isoformat()})",
        "live_bar_mismatch": live_mismatch,
    }


def main() -> None:
    target = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else None
    print(json.dumps(get_set_market_status(target), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
