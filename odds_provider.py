"""
odds_provider.py - V7 (DINAMIS PER LIGA + POTONGAN MARGIN BANDAR 6%)
Menghitung estimasi odds market Over 0.5 After Entry (menit 60'-66') secara otomatis:
1. Membaca histori SETTLED (WIN/LOSE) dari 1 sumber utama (data/matches.json) + dedup match_id.
2. Menghitung lambda sisa waktu (lam_remaining) per liga secara langsung (tanpa double-scaling).
3. Menerapkan potongan margin/vig bandar 6% (overround 1.06):
   - P_fair = 1 - exp(-lam_remaining)
   - Odds_market = 1 / (P_fair * 1.06)
4. Fallback Global: lam_full = 2.45 gol/90m -> lam_sisa = 0.87 -> Fair 1.72 -> Market (vig 6%) = 1.62.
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

BOOKMAKER_MARGIN: float = 0.06  # Potongan margin/vig bandar 6%


def _lambda_remaining_to_odds_over05(
    lam_remaining: float,
    margin: float = BOOKMAKER_MARGIN,
) -> float:
    """
    Mengonversi ekspektasi gol sisa waktu (menit 60 -> 90+) menjadi estimasi odds market
    Over 0.5 setelah dipotong margin bandar (default 6%).
    """
    try:
        lam_rem = float(lam_remaining)
        if lam_rem <= 0:
            lam_rem = 2.45 * 0.355
        p_over = 1.0 - math.exp(-lam_rem)
        p_over = max(0.10, min(0.90, p_over))

        # Terapkan margin bandar (overround = 1 + margin)
        implied_p = min(0.95, p_over * (1.0 + max(0.0, float(margin))))
        odds = 1.0 / implied_p

        # Batas wajar market Over 0.5 menit 60'-66' (setelah vig): 1.25 - 2.15
        odds = max(1.25, min(2.15, odds))
        return round(odds, 2)
    except Exception:
        return 1.62


def _get_lambda_to_odds_over05(
    lam_full_90: float,
    margin: float = BOOKMAKER_MARGIN,
) -> float:
    """
    Konversi rata-rata gol 90 menit (lam_full_90) menjadi estimasi odds market
    Over 0.5 untuk sisa ~32 menit (60' -> 90+) dengan margin bandar 6%.
    """
    try:
        lam_full = float(lam_full_90)
        if lam_full <= 0:
            lam_full = 2.45
        return _lambda_remaining_to_odds_over05(lam_full * 0.355, margin=margin)
    except Exception:
        return 1.62


def _estimate_remaining_lambda_from_league_history(league_name: str) -> Tuple[Optional[float], int]:
    """
    Menghitung rata-rata gol sisa waktu (setelah menit 60) dari data/matches.json saja
    dengan deduplikasi match_id agar tidak terjadi double-counting.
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
            return max(0.30, min(1.80, lam_remaining)), total_matches

        return None, total_matches
    except Exception as e:
        print(f"[odds] gagal baca history liga: {e}")
        return None, 0


def get_odds_with_fallback(
    home_team: str,
    away_team: str,
    league_name: str,
    margin: float = BOOKMAKER_MARGIN,
) -> Dict[str, object]:
    """
    FUNGSI UTAMA — Dipakai oleh check_once.py saat kandidat baru terdeteksi.
    Urutan:
    1. Est dari History Liga (minimal 5 match SETTLED WIN/LOSE) + potongan margin bandar 6%.
    2. Est Global (lam_full = 2.45 -> lam_sisa = 0.87 -> odds 1.62 setelah vig 6%).
    """
    vig_pct = int(round(margin * 100))
    lam_rem, count = _estimate_remaining_lambda_from_league_history(league_name)
    if lam_rem is not None and count >= 5:
        odds = _lambda_remaining_to_odds_over05(lam_rem, margin=margin)
        return {
            "odds": odds,
            "source": f"Est - Liga {league_name} ({count} match, lam={lam_rem:.2f}, vig {vig_pct}%)",
            "type": "Est",
        }

    odds_global = _get_lambda_to_odds_over05(2.45, margin=margin)
    return {
        "odds": odds_global,
        "source": f"Est - Global (vig {vig_pct}%)",
        "type": "Est",
    }
