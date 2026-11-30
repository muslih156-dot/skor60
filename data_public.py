import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import streamlit as st

SAMPLE_DATA_PATH = Path("data/public_matches.sample.json")
PUBLIC_DATA_PATH = Path("data/public_matches.json")

DEFAULT_SOURCE_REPO = "muslih156-dot/skor60"
DEFAULT_SOURCE_BRANCH = "main"
WIB_TZ = ZoneInfo("Asia/Jakarta")


def _default_meta() -> Dict[str, Any]:
    return {
        "updated_at_wib": "-",
        "cutoff_hour_wib": 12,
        "vig_pct": 6.0,
        "min_reliable_sample": 30,
        "default_stake_idr": 50000,
        "reference_odds": 1.80,
        "data_source": "sample",
    }


def _get_source_config() -> Tuple[str, str]:
    repo = DEFAULT_SOURCE_REPO
    branch = DEFAULT_SOURCE_BRANCH
    try:
        if "SKOR60_SOURCE_REPO" in st.secrets:
            repo = str(st.secrets["SKOR60_SOURCE_REPO"]).strip()
        if "SKOR60_SOURCE_BRANCH" in st.secrets:
            branch = str(st.secrets["SKOR60_SOURCE_BRANCH"]).strip()
    except Exception:
        pass

    repo = str(os.getenv("SKOR60_SOURCE_REPO") or repo).strip()
    branch = str(os.getenv("SKOR60_SOURCE_BRANCH") or branch).strip()
    return repo, branch


def _candidate_raw_urls(repo: str, branch: str) -> List[str]:
    base = f"https://raw.githubusercontent.com/{repo}/{branch}"
    return [
        f"{base}/data/public_matches.json",
        f"{base}/data/matches.json",
        f"{base}/data/scan_meta.json",
    ]


def _fetch_json_url(url: str, timeout: int = 8) -> Optional[Any]:
    req = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; Skor60PublicAnalytics/1.0)",
            "Accept": "application/json,text/plain,*/*",
        },
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw_text = resp.read().decode("utf-8")
            return json.loads(raw_text)
    except (URLError, TimeoutError, ValueError, OSError):
        return None


def _format_wib_clock(rec: Dict[str, Any]) -> str:
    raw_dt = (
        rec.get("entry_time_wib")
        or rec.get("detected_at_wita")
        or rec.get("detected_at_utc")
        or rec.get("kickoff_wita")
    )
    if not raw_dt:
        return "-"
    s = str(raw_dt).strip()
    m_dot = re.fullmatch(r"(\d{2})\.(\d{2})", s)
    if m_dot:
        return f"{m_dot.group(1)}.{m_dot.group(2)}"
    try:
        iso_s = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso_s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(WIB_TZ).strftime("%H.%M")
    except Exception:
        m = re.search(r"(\d{2})[:.](\d{2})", s)
        if m:
            return f"{m.group(1)}.{m.group(2)}"
        return "-"


def _infer_trading_day(rec: Dict[str, Any], cutoff_hour: int = 12) -> str:
    td = rec.get("trading_day")
    if td:
        return str(td).strip()
    raw_dt = rec.get("detected_at_wita") or rec.get("detected_at_utc")
    if raw_dt:
        try:
            iso_s = str(raw_dt).strip()
            if iso_s.endswith("Z"):
                iso_s = iso_s[:-1] + "+00:00"
            dt = datetime.fromisoformat(iso_s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_wib = dt.astimezone(WIB_TZ)
            if dt_wib.hour < cutoff_hour:
                return (dt_wib - timedelta(days=1)).date().isoformat()
            return dt_wib.date().isoformat()
        except Exception:
            pass
    return "-"


def _normalize_tier(rec: Dict[str, Any]) -> str:
    explicit = str(rec.get("tier") or rec.get("league_category") or "").strip().upper()
    if explicit in ("MAJOR", "MINOR"):
        return explicit
    if bool(rec.get("is_major")):
        return "MAJOR"
    return "MINOR"


def _normalize_result(rec: Dict[str, Any]) -> str:
    res = str(rec.get("result") or "").strip().upper()
    if res in ("WIN", "LOSE", "PENDING", "VOID"):
        return res
    s_status = str(rec.get("settlement_status") or "").strip().upper()
    if s_status == "VOID":
        return "VOID"
    return "PENDING"


def _normalize_profit(rec: Dict[str, Any], result: str, stake: int, ref_odds: float) -> int:
    if "profit_idr" in rec and rec.get("profit_idr") is not None:
        return int(rec["profit_idr"])
    if rec.get("odds_entry") is not None and rec.get("actual_profit") is not None:
        return int(rec["actual_profit"])
    if rec.get("simulated_profit") is not None:
        return int(rec["simulated_profit"])
    if result == "WIN":
        odds_val = float(rec.get("odds") or rec.get("odds_entry") or ref_odds)
        return int(round(stake * (odds_val - 1.0)))
    if result == "LOSE":
        return -int(stake)
    return 0


def _map_match_record(rec: Dict[str, Any], stake: int, ref_odds: float, cutoff_hour: int) -> Dict[str, Any]:
    result = _normalize_result(rec)
    odds_raw = rec.get("odds")
    if odds_raw is None:
        odds_raw = rec.get("odds_entry")
    odds_val = float(odds_raw) if odds_raw is not None else ref_odds

    minute_raw = rec.get("minute_entry")
    if minute_raw is None:
        minute_raw = rec.get("minute_detected")

    return {
        "match_id": str(rec.get("match_id") or ""),
        "home_team": str(rec.get("home_team") or "Home"),
        "away_team": str(rec.get("away_team") or "Away"),
        "league": str(rec.get("league") or "Unknown League"),
        "tier": _normalize_tier(rec),
        "tempo": str(rec.get("tempo") or rec.get("activity_label") or "NORMAL").upper(),
        "minute_entry": minute_raw if minute_raw is not None else "-",
        "entry_time_wib": _format_wib_clock(rec),
        "score_entry": str(rec.get("score_entry") or rec.get("score_at_entry") or "0-0"),
        "final_score": str(rec.get("final_score") or rec.get("current_score") or "-"),
        "result": result,
        "odds": odds_val,
        "profit_idr": _normalize_profit(rec, result, stake, ref_odds),
        "trading_day": _infer_trading_day(rec, cutoff_hour=cutoff_hour),
    }


def _extract_matches_from_payload(payload: Any) -> List[Dict[str, Any]]:
    if isinstance(payload, dict):
        if isinstance(payload.get("matches"), list):
            return [x for x in payload["matches"] if isinstance(x, dict)]
        if isinstance(payload.get("records"), list):
            return [x for x in payload["records"] if isinstance(x, dict)]
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    return []


def _format_updated_wib(raw_ts: Any) -> str:
    if not raw_ts:
        return datetime.now(WIB_TZ).strftime("%Y-%m-%d %H:%M:%S WIB")
    s = str(raw_ts).strip()
    try:
        iso_s = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso_s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(WIB_TZ).strftime("%Y-%m-%d %H:%M:%S WIB")
    except Exception:
        return s


def _load_remote_skor60() -> Optional[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
    repo, branch = _get_source_config()
    urls = _candidate_raw_urls(repo, branch)

    meta_payload: Optional[Dict[str, Any]] = None
    matches_raw: List[Dict[str, Any]] = []

    for url in urls:
        data = _fetch_json_url(url)
        if data is None:
            continue
        if url.endswith("/scan_meta.json") and isinstance(data, dict):
            meta_payload = data
            continue
        extracted = _extract_matches_from_payload(data)
        if extracted:
            matches_raw = extracted
            if isinstance(data, dict) and isinstance(data.get("meta"), dict):
                meta_payload = {**(meta_payload or {}), **data["meta"]}
            break

    if not matches_raw and not meta_payload:
        return None

    base_meta = _default_meta()
    stake = int(base_meta["default_stake_idr"])
    ref_odds = float(base_meta["reference_odds"])
    cutoff_hour = int(base_meta["cutoff_hour_wib"])

    raw_updated = None
    if isinstance(meta_payload, dict):
        raw_updated = (
            meta_payload.get("updated_at_wib")
            or meta_payload.get("scan_timestamp_wita")
            or meta_payload.get("scan_timestamp_utc")
        )

    meta = {
        **base_meta,
        "updated_at_wib": _format_updated_wib(raw_updated),
        "data_source": f"github:{repo}@{branch}",
    }
    mapped_matches = [_map_match_record(r, stake=stake, ref_odds=ref_odds, cutoff_hour=cutoff_hour) for r in matches_raw]
    return meta, mapped_matches


def _load_local_fallback() -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    target = PUBLIC_DATA_PATH if PUBLIC_DATA_PATH.exists() else SAMPLE_DATA_PATH
    if not target.exists():
        return _default_meta(), []
    payload = json.loads(target.read_text(encoding="utf-8"))
    meta = {**_default_meta(), **(payload.get("meta") or {})}
    meta["data_source"] = f"local:{target.name}"
    raw_matches = _extract_matches_from_payload(payload)
    stake = int(meta.get("default_stake_idr") or 50000)
    ref_odds = float(meta.get("reference_odds") or 1.80)
    cutoff_hour = int(meta.get("cutoff_hour_wib") or 12)
    mapped = [_map_match_record(r, stake=stake, ref_odds=ref_odds, cutoff_hour=cutoff_hour) for r in raw_matches]
    return meta, mapped


@st.cache_data(ttl=180)
def load_public_dataset() -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    Menarik dan memetakan data secara otomatis dari repositori muslih156-dot/skor60
    (dengan caching 180 detik dan fallback ke file lokal jika sumber jauh tidak terjangkau).
    """
    remote = _load_remote_skor60()
    if remote is not None:
        return remote
    return _load_local_fallback()
