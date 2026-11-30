"""
odds_provider.py - V6 FIXED
Perbaikan:
1. Anti double-counting: hanya membaca 1 sumber utama (data/matches.json) + dedup match_id.
2. Perbaikan rumus Poisson:
   - Data historis skor60 semuanya entry di menit 60 saat skor 0-0, sehingga rata-rata gol
     final_score di database SUDAH merupakan lambda sisa 30 menit (lam_remaining),
     TIDAK boleh dikalikan 0.355 lagi.
   - Perkalian 0.355 hanya dipakai untuk fallback global (lam_full = 2.45 gol/90 menit).
"""

import json
import math
from pathlib import Path
from typing import Dict, Optional, Tuple

try:
    from config import ALL_TIME_JSON_PATH, MATCHES_JSON_PATH
except Exception:
    MATCHES_JSON_PATH = Path("data/matches.json")
    ALL_TIME_JSON_PATH = Path("data/archive/all_time.json")


def _lambda_remaining_to_odds_over05(lam_remaining: float) -> float:
    """
    Mengonversi ekspektasi gol sisa waktu (menit 60 -> 90+) menjadi fair odds Over 0.5.
    P(Over 0.5) = 1 - exp(-lam_remaining)
    """
    try:
        lam_rem = float(lam_remaining)
        if lam_rem <= 0:
            lam_rem = 2.45 * 0.355
        p_over = 1.0 - math.exp(-lam_rem)
        p_over = max(0.10, min(0.90, p_over))
        odds = 1.0 / p_over
        odds = max(1.35, min(2.20, odds))
        return round(odds, 2)
    except Exception:
        return 1.71


def _get_lambda_to_odds_over05(lam_full_90: float) -> float:
    """
    Wrapper kompatibilitas untuk konversi rata-rata gol 90 menit (lam_full_90)
    menjadi odds Over 0.5 sisa ~32 menit (60' -> 90+).
    """
    try:
        lam_full = float(lam_full_90)
        if lam_full <= 0:
            lam_full = 2.45
        return _lambda_remaining_to_odds_over05(lam_full * 0.355)
    except Exception:
        return 1.71


def _estimate_remaining_lambda_from_league_history(league_name: str) -> Tuple[Optional[float], int]:
    """
    Menghitung rata-rata gol sisa waktu (setelah menit 60) dari database matches.json saja
    (tanpa globbing arsip ganda) dengan deduplikasi match_id.
    """
    try:
        league_key = str(league_name or "").lower().strip()
        if league_key in ("", "unknown league", "unknown", "none"):
            return None, 0

        source_path = MATCHES_JSON_PATH if MATCHES_JSON_PATH.exists() else ALL_TIME_JSON_PATH
        if not source_path.exists():
            return None, 0

        with open(source_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        if isinstance(data, list):
            records = data
        elif isinstance(data, dict):
            records = data.get("matches") or data.get("records") or data.get("data") or []
        else:
            return None, 0

        seen_ids = set()
        total_goals = 0
        total_matches = 0

        for rec in records:
            if not isinstance(rec, dict):
                continue
            mid = str(rec.get("match_id") or "")
            if mid and mid in seen_ids:
                continue

            status = str(rec.get("settlement_status", "")).upper()
            result = str(rec.get("result", "")).upper()
            if status != "SETTLED" or result not in ("WIN", "LOSE"):
                continue

            rec_league = str(rec.get("league", "")).lower().strip()
            if rec_league != league_key:
                continue

            score_str = str(rec.get("final_score", "") or "")
            if "-" not in score_str:
                continue

            try:
                clean = score_str.replace(" ", "").split("|")[0].strip()
                a, b = clean.split("-")[:2]
                total_goals += int(a) + int(b)
                total_matches += 1
                if mid:
                    seen_ids.add(mid)
            except Exception:
                continue

        if total_matches >= 5:
            lam_remaining = total_goals / total_matches
            # Batas wajar gol sisa 30 menit: 0.30 s.d. 1.80
            return max(0.30, min(1.80, lam_remaining)), total_matches

        return None, total_matches
    except Exception as e:
        print(f"[odds] gagal baca history liga: {e}")
        return None, 0


def get_odds_with_fallback(home_team: str, away_team: str, league_name: str) -> Dict[str, object]:
    """
    Menghitung estimasi odds Over 0.5 menit 60 secara deterministik:
    1. Dari histori liga (minimal 5 match SETTLED WIN/LOSE) menggunakan lam_remaining langsung.
    2. Fallback Global (lam_full = 2.45 -> lam_remaining = 0.87 -> odds 1.72).
    """
    lam_rem, count = _estimate_remaining_lambda_from_league_history(league_name)
    if lam_rem is not None and count >= 5:
        odds = _lambda_remaining_to_odds_over05(lam_rem)
        return {
            "odds": odds,
            "source": f"Est - Liga {league_name} ({count} match, lam_sisa={lam_rem:.2f})",
            "type": "Est",
        }

    odds_global = _get_lambda_to_odds_over05(2.45)
    return {
        "odds": odds_global,
        "source": "Est - Global",
        "type": "Est",
    }
