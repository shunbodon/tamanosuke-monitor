"""Web UI 用の共通ヘルパー: パス解決・設定・DB・時刻・サムネイル。"""

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9), "JST")

ZONE_DISPLAY_NAMES = {
    "whole": "お部屋",
    "wheel": "回し車",
    "house_entrance": "おうちの入り口",
    "water": "お水",
    "food": "餌場",
    "toilet": "トイレ",
    "bath": "お風呂",
}

# /tune で編集できるゾーン。whole は全画面固定で変更しない。
TUNEABLE_ZONES = ["wheel", "house_entrance", "water", "food", "toilet", "bath"]

DEFAULT_VIEW_URL = "http://shunbopi:8889/cam/"
DEFAULT_RTSP_URL = "rtsp://localhost:8554/cam"

THUMBNAIL_SUFFIXES = {".jpg", ".jpeg", ".png"}
THUMBNAIL_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*")

SORT_NEW = "new"
SORT_SCORE = "score"


def repo_root() -> Path:
    override = os.environ.get("TAMANOSUKE_ROOT")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent


def detector_dir() -> Path:
    return repo_root() / "detector"


def config_path() -> Path:
    override = os.environ.get("TAMANOSUKE_CONFIG")
    if override:
        return Path(override)
    return detector_dir() / "config.json"


def load_config() -> dict:
    with open(config_path(), encoding="utf-8") as f:
        return json.load(f)


def save_zones(zones: dict) -> dict:
    """config.json の zones のうち調整対象だけ更新して全文を返す。

    whole や未知のゾーン、その他の設定値はそのまま残す。
    detector への自動反映はしない (再起動は手動)。
    """
    path = config_path()
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    current = dict(config.get("zones", {}))
    for name in TUNEABLE_ZONES:
        if name in zones:
            current[name] = zones[name]
    config["zones"] = current
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    return config


def _resolve_under(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path


def db_path(config: dict) -> Path:
    return _resolve_under(detector_dir(), config.get("db_path", "events.db"))


def thumbnail_dir(config: dict) -> Path:
    return _resolve_under(detector_dir(), config.get("thumbnail_dir", "thumbnails"))


def record_dir(config: dict) -> Path:
    value = config.get("record_dir") or "cam"
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = repo_root() / path
    return path


def clips_dir() -> Path:
    override = os.environ.get("TAMANOSUKE_CLIPS")
    if override:
        return Path(override)
    return repo_root() / "app" / "clips"


def view_url(config: dict) -> str:
    return config.get("view_url", DEFAULT_VIEW_URL)


def clip_margins(config: dict) -> tuple:
    clip_cfg = config.get("clip", {})
    return (
        clip_cfg.get("pre_seconds", 10),
        clip_cfg.get("post_seconds", 10),
    )


def zone_display_name(zone: str) -> str:
    return ZONE_DISPLAY_NAMES.get(zone, zone)


def parse_time(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def format_jst(value: str) -> str:
    try:
        return parse_time(value).astimezone(JST).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value


def open_db(config: dict) -> sqlite3.Connection:
    # detector が書き込み中のため読み取り専用で開く。
    conn = sqlite3.connect(
        "file:{}?mode=ro".format(db_path(config)), uri=True, timeout=5
    )
    conn.row_factory = sqlite3.Row
    return conn


def jst_day_utc_range(day: str):
    """JSTの日付 (YYYY-MM-DD) を events 検索用のUTC範囲に変換する。

    成功したら (since, until) のISO文字列タプル、形式が不正なら None。
    detector は started_at をUTCのISO文字列で記録しているため、
    JSTの1日 = UTCの前日15:00〜当日15:00 で文字列比較できる。
    """
    try:
        morning = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=JST)
    except (TypeError, ValueError):
        return None
    since = morning.astimezone(timezone.utc).isoformat()
    until = (morning + timedelta(days=1)).astimezone(timezone.utc).isoformat()
    return since, until


def _time_filter(since: str | None, until: str | None):
    clause = ""
    params: list = []
    if since is not None:
        clause += " WHERE started_at >= ?"
        params.append(since)
    if until is not None:
        clause += " AND" if clause else " WHERE"
        clause += " started_at < ?"
        params.append(until)
    return clause, params


def count_events(conn: sqlite3.Connection, since=None, until=None) -> int:
    clause, params = _time_filter(since, until)
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM events" + clause, params
    ).fetchone()
    return count


def list_events(conn: sqlite3.Connection, sort="new", limit=50, offset=0,
               since=None, until=None):
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    if sort == SORT_SCORE:
        order = "ORDER BY score DESC, id DESC"
    else:
        order = "ORDER BY id DESC"
    clause, params = _time_filter(since, until)
    return conn.execute(
        "SELECT id, started_at, ended_at, zone, score,"
        " centroid_x, centroid_y, thumbnail_path"
        " FROM events{} {} LIMIT ? OFFSET ?".format(clause, order),
        (*params, limit, offset),
    ).fetchall()


def get_event(conn: sqlite3.Connection, event_id: int):
    return conn.execute(
        "SELECT id, started_at, ended_at, zone, score,"
        " centroid_x, centroid_y, thumbnail_path"
        " FROM events WHERE id = ?",
        (event_id,),
    ).fetchone()


def thumbnail_filename(thumbnail_path: str) -> str:
    return Path(thumbnail_path).name


def resolve_thumbnail(config: dict, name: str):
    """パストラバーサル対策つきでサムネイル実体を解決する。

    成功したら Path、だめなら None を返す。
    """
    if not name or not THUMBNAIL_NAME_RE.fullmatch(name):
        return None
    if Path(name).suffix.lower() not in THUMBNAIL_SUFFIXES:
        return None
    base = thumbnail_dir(config).resolve()
    full = (thumbnail_dir(config) / name).resolve()
    if full.parent != base or not full.is_file():
        return None
    return full


def event_thumbnail(config: dict, thumbnail_path: str):
    """イベント行の thumbnail_path から配信可能な実体を探す。"""
    return resolve_thumbnail(config, thumbnail_filename(thumbnail_path))


def latest_thumbnail(config: dict):
    """代表フレームの代替用に最新のサムネイルを返す。なければ None。"""
    directory = thumbnail_dir(config)
    if not directory.is_dir():
        return None
    best = None
    best_mtime = -1.0
    for path in directory.iterdir():
        if not path.is_file():
            continue
        if path.suffix.lower() not in THUMBNAIL_SUFFIXES:
            continue
        mtime = path.stat().st_mtime
        if mtime > best_mtime:
            best = path
            best_mtime = mtime
    return best


def thumbnail_media_type(path: Path) -> str:
    if path.suffix.lower() == ".png":
        return "image/png"
    return "image/jpeg"
