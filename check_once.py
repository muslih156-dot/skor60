"""
check_once.py
Skrip eksekusi siklus tunggal untuk TRADING BOLA MENIT 60 – LAST GOAL SYSTEM.
Dijalankan oleh GitHub Actions setiap 5 menit atau melalui pemicu manual.
Tugas:
1. Memindai pertandingan live dari ESPN ALL dan ESPN MULTI LEAGUE.
2. Mendeteksi kandidat baru pada menit 60–66 dengan skor 0-0 (secara idempotent).
3. Memantau dan memperbarui status pertandingan yang masih PENDING / LIVE.
4. Melakukan validasi settlement akhir (WIN/LOSE/VOID/REVIEW) menggunakan scoreboard + summary detail.
5. Menyinkronkan arsip JSON 1x per siklus, melakukan WAL checkpoint, menyimpan metadata,
   serta mengirim notifikasi HTML aman ke Telegram jika ada kandidat baru.
"""

import argparse
import html
import json
import sys
from datetime import datetime, timezone
from typing import Any, Dict

import requests

from config import DEFAULT_STAKE
from database import TradingDatabase, save_scan_metadata
from espn_client import fetch_live_match, fetch_match_detail, fetch_match_events
from odds_provider import get_odds_with_fallback
from parser import detect_candidate, format_iso_utc_and_wita
from settlement import audit_result, validate_final_result
from summary_notifier import process_scheduled_summaries
from telegram_notifier import send_telegram_message


def run_scan_cycle() -> Dict[str, Any]:
    """Menjalankan satu siklus penuh pemindaian, deteksi kandidat, settlement, dan notifikasi."""
    db = TradingDatabase()
    session = requests.Session()
    cycle_start = datetime.now(timezone.utc)
    cycle_utc_str, cycle_wita_str = format_iso_utc_and_wita(cycle_start)

    # 1. Ambil data scoreboard dari ESPN
    scan_res = fetch_live_match(session=session)
    scoreboard_map: Dict[str, Dict[str, Any]] = {}
    for parsed_match in scan_res["matches"]:
        m_id = parsed_match["score"]["match_id"]
        scoreboard_map[m_id] = parsed_match

    new_candidates_count = 0
    existing_candidates_skipped = 0
    live_matches_seen = 0

    # 2. Evaluasi setiap pertandingan yang berhasil diparsing untuk deteksi kandidat
    for parsed_match in scan_res["matches"]:
        if parsed_match["status"].get("is_live", False):
            live_matches_seen += 1

        cand_eval = detect_candidate(parsed_match)
        if cand_eval["is_candidate"]:
            # Jika ESPN tidak menyediakan odds aktual, hitung otomatis via Poisson + margin bandar 6%
            score_dict = parsed_match.get("score") or {}
            if score_dict.get("odds_entry") is None:
                est_odds = get_odds_with_fallback(
                    home_team=str(score_dict.get("home_team") or ""),
                    away_team=str(score_dict.get("away_team") or ""),
                    league_name=str(score_dict.get("league") or "Unknown League"),
                )
                score_dict["odds_entry"] = est_odds["odds"]
                score_dict["odds_source"] = est_odds["source"]

            record, created = db.insert_candidate_idempotent(
                parsed_match=parsed_match,
                detected_dt_utc=cycle_start,
                stake=DEFAULT_STAKE,
                sync_archives=False,  # Sync dilakukan 1x di akhir siklus
            )
            if created:
                new_candidates_count += 1

                home_team = html.escape(str(record.get("home_team", "Home")))
                away_team = html.escape(str(record.get("away_team", "Away")))
                league = html.escape(str(record.get("league", "Unknown League")))
                minute = html.escape(str(record.get("minute_detected", "60-66")))
                score = html.escape(str(record.get("score_at_entry", "0-0")))
                activity = html.escape(str(record.get("activity_label", "NORMAL")))
                odds_val = record.get("odds_entry")
                odds_src = html.escape(str(record.get("odds_source", "Est")))
                odds_str = f"{float(odds_val):.2f} ({odds_src})" if odds_val is not None else "1.80 (Sim)"
                wita_time = html.escape(str(record.get("detected_at_wita", cycle_wita_str)))

                telegram_msg = (
                    f"🚨 <b>KANDIDAT TRADING BARU TERDETEKSI</b> 🚨\n\n"
                    f"⚽ <b>Match:</b> {home_team} vs {away_team}\n"
                    f"🏆 <b>League:</b> {league}\n"
                    f"⏱ <b>Menit:</b> {minute}' (Babak 2)\n"
                    f"📊 <b>Skor Entry:</b> {score} | <b>Tempo:</b> {activity}\n"
                    f"📈 <b>Est. Odds:</b> {odds_str}\n"
                    f"💰 <b>Market:</b> Over 0.5 Goal After Entry\n"
                    f"🕒 <b>Waktu (WIB):</b> {wita_time}"
                )
                send_telegram_message(telegram_msg, parse_mode="HTML")
            else:
                existing_candidates_skipped += 1

    # 3. Pembaruan & Settlement untuk seluruh pertandingan yang masih PENDING / REVIEW
    pending_records = db.get_pending_matches()
    updated_count = 0
    settled_this_cycle = 0
    review_flagged_count = 0

    for rec in pending_records:
        match_id = rec["match_id"]
        league_slug = rec.get("league_slug") or "all"
        sb_match = scoreboard_map.get(match_id)

        detail_match = None
        events_list = None
        need_detail = (
            sb_match is None
            or sb_match["status"].get("is_final", False)
            or sb_match["status"].get("is_void_candidate", False)
            or sb_match["score"].get("formatted_score") != rec.get("current_score")
        )

        if need_detail and not str(match_id).startswith("PROVISIONAL_"):
            detail_res = fetch_match_detail(match_id, league_slug=league_slug, session=session)
            if detail_res["ok"] and detail_res["parsed"]:
                detail_match = detail_res["parsed"]
                events_list = fetch_match_events(
                    match_id=match_id,
                    league_slug=league_slug,
                    summary_payload=detail_res["raw_summary"],
                    session=session,
                )

        updated_rec = validate_final_result(
            existing_record=rec,
            scoreboard_match=sb_match,
            detail_match=detail_match,
            events_list=events_list,
            now_utc=datetime.now(timezone.utc),
        )

        audit_info = audit_result(updated_rec)
        updated_rec["audit_explanation"] = audit_info["explanation"]
        updated_rec["audit_passed"] = audit_info["audit_passed"]

        db.update_existing_record(updated_rec, sync_archives=False)
        updated_count += 1

        if updated_rec["settlement_status"] in ("SETTLED", "VOID"):
            settled_this_cycle += 1
        elif updated_rec["settlement_status"] == "REVIEW":
            review_flagged_count += 1

    # 4. Sinkronisasi arsip JSON 1x saja jika ada perubahan + WAL checkpoint
    if new_candidates_count > 0 or updated_count > 0:
        db.sync_archives()
    db.checkpoint_wal()

    # 4b. Cek pengiriman rekap otomatis (Harian cut-off 12:00 WIB, Mingguan, Bulanan)
    summary_status = process_scheduled_summaries(now_utc=datetime.now(timezone.utc))

    # 5. Simpan metadata scan terakhir
    meta_summary = {
        "scan_timestamp_utc": cycle_utc_str,
        "scan_timestamp_wita": cycle_wita_str,
        "source_status": scan_res["source_status"],
        "endpoints_queried": scan_res["endpoints_queried"],
        "endpoints_succeeded": scan_res["endpoints_succeeded"],
        "endpoints_failed": scan_res["endpoints_failed"],
        "raw_events_received": scan_res["raw_events_received"],
        "unique_events_count": scan_res["unique_events_count"],
        "matches_processed": scan_res["matches_processed"],
        "matches_failed_parsing": scan_res["matches_failed_parsing"],
        "live_matches_seen": live_matches_seen,
        "new_candidates_detected": new_candidates_count,
        "existing_candidates_skipped": existing_candidates_skipped,
        "pending_matches_checked": len(pending_records),
        "matches_settled_this_cycle": settled_this_cycle,
        "matches_flagged_review": review_flagged_count,
        "summary_notifications": summary_status,
        "endpoint_logs": scan_res["endpoint_logs"],
    }
    save_scan_metadata(meta_summary)
    return meta_summary


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run single scan & settlement cycle for TRADING BOLA MENIT 60."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print cycle summary in JSON format.",
    )
    args = parser.parse_args()

    summary = run_scan_cycle()
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(
            f"[{summary['scan_timestamp_wita']}] Status={summary['source_status']} | "
            f"Processed={summary['matches_processed']} | Live={summary['live_matches_seen']} | "
            f"NewCandidates={summary['new_candidates_detected']} | "
            f"Settled={summary['matches_settled_this_cycle']}"
        )

    if summary["source_status"] == "CRITICAL_ALL_ENDPOINTS_FAILED":
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
