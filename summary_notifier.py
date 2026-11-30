"""
summary_notifier.py
Menghasilkan dan mengirim rekap otomatis (Harian, Mingguan, Bulanan) ke Telegram
berdasarkan histori pertandingan di SQLite / data/matches.json dengan zona waktu WIB.
- Harian: dikirim sekali per hari pada/setelah cut-off pukul 12:00 WIB (untuk trading_day kemarin).
- Mingguan: dikirim setiap hari Senin pada/setelah pukul 12:00 WIB (untuk 7 trading_day terakhir).
- Bulanan: dikirim pada tanggal 1 setiap bulan pada/setelah pukul 12:00 WIB (untuk bulan sebelumnya).
Menggunakan state file (data/summary_state.json) agar idempotent (tidak mengirim duplikat).
"""

import html
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

try:
    from config import (
        CURRENCY,
        DATA_DIR,
        DEFAULT_STAKE,
        MATCHES_JSON_PATH,
        SIMULATED_ODDS,
        SQLITE_DB_PATH,
        TIMEZONE_NAME,
        TRADING_DAY_CUTOFF_HOUR,
    )
except Exception:
    CURRENCY = "IDR"
    DATA_DIR = Path("data")
    DEFAULT_STAKE = 50_000
    SIMULATED_ODDS = 1.80
    SQLITE_DB_PATH = Path("data/trading.db")
    MATCHES_JSON_PATH = Path("data/matches.json")
    TIMEZONE_NAME = "Asia/Jakarta"
    TRADING_DAY_CUTOFF_HOUR = 12

try:
    from database import TradingDatabase
except Exception:
    TradingDatabase = None

try:
    from telegram_notifier import send_telegram_message
except Exception:
    def send_telegram_message(text: str, parse_mode: str = "HTML") -> bool:
        print(text)
        return False

WIB_TZ = ZoneInfo(TIMEZONE_NAME)
SUMMARY_STATE_PATH: Path = DATA_DIR / "summary_state.json"


def _format_idr(amount: int) -> str:
    sign = "-" if amount < 0 else ""
    formatted = f"{abs(int(amount)):,}".replace(",", ".")
    return f"{sign}Rp{formatted}"


def _load_records() -> List[Dict[str, Any]]:
    if TradingDatabase is not None:
        try:
            db = TradingDatabase()
            recs = db.get_all_matches()
            if isinstance(recs, list) and recs:
                return recs
        except Exception as e:
            print(f"[summary] gagal baca SQLite: {e}")

    if MATCHES_JSON_PATH.exists():
        try:
            payload = json.loads(MATCHES_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("matches"), list):
                return payload["matches"]
            if isinstance(payload, list):
                return payload
        except Exception as e:
            print(f"[summary] gagal baca matches.json: {e}")

    return []


def _load_state() -> Dict[str, Any]:
    if SUMMARY_STATE_PATH.exists():
        try:
            data = json.loads(SUMMARY_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "last_daily_period": "",
        "last_weekly_period": "",
        "last_monthly_period": "",
    }


def _save_state(state: Dict[str, Any]) -> None:
    SUMMARY_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    SUMMARY_STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def _record_trading_day(rec: Dict[str, Any]) -> Optional[str]:
    td = rec.get("trading_day")
    if td:
        return str(td).strip()
    raw_dt = rec.get("detected_at_wita") or rec.get("detected_at_utc")
    if not raw_dt:
        return None
    try:
        s = str(raw_dt).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_wib = dt.astimezone(WIB_TZ)
        if dt_wib.hour < TRADING_DAY_CUTOFF_HOUR:
            return (dt_wib - timedelta(days=1)).date().isoformat()
        return dt_wib.date().isoformat()
    except Exception:
        return None


def _summarize_records(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(records)
    win = 0
    lose = 0
    void = 0
    pending = 0
    review = 0

    sim_profit = 0
    act_profit = 0
    has_actual = False

    for r in records:
        res = str(r.get("result") or "PENDING").upper()
        s_status = str(r.get("settlement_status") or "PENDING").upper()
        stake = int(r.get("stake") or DEFAULT_STAKE)

        if res == "WIN":
            win += 1
            sim_profit += int(
                r.get("simulated_profit")
                if r.get("simulated_profit") is not None
                else round(stake * (SIMULATED_ODDS - 1.0))
            )
        elif res == "LOSE":
            lose += 1
            sim_profit += int(
                r.get("simulated_profit")
                if r.get("simulated_profit") is not None
                else -stake
            )
        elif res == "VOID":
            void += 1
        elif s_status == "REVIEW" or res == "DATA UNVERIFIED":
            review += 1
        else:
            pending += 1

        if r.get("odds_entry") is not None and res in ("WIN", "LOSE", "VOID"):
            has_actual = True
            act_profit += int(r.get("actual_profit") or 0)

    settled = win + lose
    modal_keluar = settled * DEFAULT_STAKE
    win_rate = (win / settled * 100.0) if settled > 0 else 0.0
    sim_roi = (sim_profit / modal_keluar * 100.0) if modal_keluar > 0 else 0.0
    act_roi = (act_profit / modal_keluar * 100.0) if (has_actual and modal_keluar > 0) else None

    return {
        "total": total,
        "settled": settled,
        "win": win,
        "lose": lose,
        "void": void,
        "pending": pending,
        "review": review,
        "modal_keluar": modal_keluar,
        "win_rate": win_rate,
        "sim_profit": sim_profit,
        "sim_roi": sim_roi,
        "has_actual": has_actual,
        "act_profit": act_profit,
        "act_roi": act_roi,
    }


def _build_summary_message(
    title: str,
    periode_label: str,
    s: Dict[str, Any],
    now_wib_str: str,
) -> str:
    if s["has_actual"] and s["act_roi"] is not None:
        act_line = f"💵 <b>Profit (Est/Act):</b> {_format_idr(s['act_profit'])} (ROI {s['act_roi']:.2f}%)"
    else:
        act_line = "💵 <b>Profit (Est/Act):</b> Belum ada data odds"

    lines = [
        f"📊 <b>{html.escape(title)}</b>",
        f"🗓 <b>Periode:</b> {html.escape(periode_label)}",
        "",
        f"⚽ <b>Total Match:</b> {s['total']} (Settled: {s['settled']} | Pending: {s['pending']} | Void: {s['void']})",
        f"🏆 <b>Rekor (W-L):</b> <b>{s['win']}W - {s['lose']}L</b> (WR: <b>{s['win_rate']:.2f}%</b>)",
        f"📤 <b>Modal Keluar:</b> {_format_idr(s['modal_keluar'])}",
        f"📈 <b>Profit (Sim {SIMULATED_ODDS:.2f}):</b> <b>{_format_idr(s['sim_profit'])}</b> (ROI {s['sim_roi']:.2f}%)",
        act_line,
        f"🕒 <b>Dicetak (WIB):</b> {html.escape(now_wib_str)}",
    ]
    return "\n".join(lines)


def _get_due_periods(now_wib: datetime, force_all: bool = False) -> List[Tuple[str, str, str, List[str]]]:
    """
    Mengembalikan daftar periode rekap yang jatuh tempo dikirim saat ini:
    [(jenis, period_key, label_periode, target_trading_days)]
    """
    cutoff_passed = now_wib.hour >= TRADING_DAY_CUTOFF_HOUR
    today_date = now_wib.date()
    closed_trading_day = (today_date - timedelta(days=1)).isoformat()

    due: List[Tuple[str, str, str, List[str]]] = []

    if force_all or cutoff_passed:
        daily_key = closed_trading_day
        due.append(("daily", daily_key, f"Trading Day {closed_trading_day} (Cut-off 12:00 WIB)", [closed_trading_day]))

    if force_all or (cutoff_passed and now_wib.weekday() == 0):
        week_days = [(today_date - timedelta(days=i)).isoformat() for i in range(7, 0, -1)]
        weekly_key = f"{week_days[0]}..{week_days[-1]}"
        due.append(("weekly", weekly_key, f"7 Hari ({week_days[0]} s.d. {week_days[-1]})", week_days))

    if force_all or (cutoff_passed and now_wib.day == 1):
        first_this_month = today_date.replace(day=1)
        last_prev_month = first_this_month - timedelta(days=1)
        prev_prefix = last_prev_month.strftime("%Y-%m")
        monthly_key = prev_prefix
        due.append(("monthly", monthly_key, f"Bulan {prev_prefix}", [prev_prefix]))

    return due


def process_scheduled_summaries(
    now_utc: Optional[datetime] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """
    Mengecek dan mengirim rekap Harian, Mingguan, dan Bulanan sesuai jadwal WIB.
    """
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(WIB_TZ)
    now_wib_str = now_dt.strftime("%Y-%m-%d %H:%M:%S WIB")

    state = _load_state()
    records = _load_records()
    due_items = _get_due_periods(now_dt, force_all=force)

    sent: List[str] = []
    skipped: List[str] = []

    for kind, period_key, label_periode, day_filter in due_items:
        state_field = f"last_{kind}_period"
        if not force and state.get(state_field) == period_key:
            skipped.append(f"{kind}:{period_key}")
            continue

        if kind == "monthly":
            prefix = day_filter[0]
            matched = [r for r in records if str(_record_trading_day(r) or "").startswith(prefix)]
        else:
            day_set = set(day_filter)
            matched = [r for r in records if _record_trading_day(r) in day_set]

        summary_data = _summarize_records(matched)
        title_map = {
            "daily": "RINGKASAN HARIAN TRADING BOLA MENIT 60",
            "weekly": "RINGKASAN MINGGUAN TRADING BOLA MENIT 60",
            "monthly": "RINGKASAN BULANAN TRADING BOLA MENIT 60",
        }
        msg = _build_summary_message(
            title=title_map[kind],
            periode_label=label_periode,
            s=summary_data,
            now_wib_str=now_wib_str,
        )

        ok = send_telegram_message(msg, parse_mode="HTML")
        if ok:
            state[state_field] = period_key
            _save_state(state)
            sent.append(f"{kind}:{period_key}")
        else:
            skipped.append(f"{kind}:{period_key} (send_failed)")

    return {
        "checked_at_wib": now_wib_str,
        "sent": sent,
        "skipped": skipped,
    }
