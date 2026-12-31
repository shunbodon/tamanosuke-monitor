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

# /events のゾーン絞り込みの選択肢 (表示順)。
ZONE_FILTER_ORDER = ["wheel", "house_entrance", "water", "food", "toilet",
                     "bath", "whole"]

# ゾーン配置のローカル設定ファイル名。Git管理外 (pullで上書き・競合しない)。
# 形式は {"zones": {name: [x, y, w, h], ...}} で、config.json の zones に上書き統合する。
LOCAL_ZONES_FILENAME = "zones.local.json"

DEFAULT_VIEW_URL = "http://shunbopi:8000/"
DEFAULT_LIVE_URL = "http://shunbopi:8889/cam/"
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


def local_zones_path() -> Path:
    """ローカルゾーン設定のパス。config.json と同じディレクトリに置く。"""
    return config_path().parent / LOCAL_ZONES_FILENAME


def has_local_zones() -> bool:
    try:
        return local_zones_path().is_file()
    except OSError:
        return False


def load_local_zones() -> dict:
    """zones.local.json の zones を返す。無効・不在なら空 dict。"""
    try:
        with open(local_zones_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    zones = data.get("zones") if isinstance(data, dict) else None
    if not isinstance(zones, dict):
        return {}
    cleaned = {}
    for name, rect in zones.items():
        if (isinstance(rect, (list, tuple)) and len(rect) == 4
                and all(isinstance(v, (int, float)) for v in rect)):
            cleaned[name] = [float(v) for v in rect]
    return cleaned


def load_config() -> dict:
    """config.json を既定値として読み、ローカルゾーンがあれば上書き統合する。"""
    with open(config_path(), encoding="utf-8") as f:
        config = json.load(f)
    local = load_local_zones()
    if local:
        merged = dict(config.get("zones", {}))
        merged.update(local)
        config["zones"] = merged
    return config


def save_zones(zones: dict) -> dict:
    """調整対象ゾーンを zones.local.json (Git管理外) に保存し、統合後全文を返す。

    config.json は既定値として変更しない。whole や未知のゾーンは保存しない
    (既定値のまま使う)。detector はファイル変更を検知して自動で読み直す。
    """
    cleaned = {}
    for name in TUNEABLE_ZONES:
        if name in zones:
            rect = zones[name]
            cleaned[name] = [float(v) for v in rect]
    path = local_zones_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"zones": cleaned}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    return load_config()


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


def live_url(config: dict) -> str:
    """メイン画面に埋め込むライブ映像のURL。config の live_url で変更可能。"""
    return config.get("live_url", DEFAULT_LIVE_URL)


def clip_margins(config: dict) -> tuple:
    clip_cfg = config.get("clip", {})
    return (
        clip_cfg.get("pre_seconds", 10),
        clip_cfg.get("post_seconds", 10),
    )


# 温湿度センサー設定の既定値 (detector/detector.py と同じ)。
DEFAULT_SENSOR_INTERVAL_SECONDS = 60
DEFAULT_SENSOR_LOW_TEMP = 21.9
DEFAULT_SENSOR_HIGH_TEMP = 28.0
DEFAULT_SENSOR_TEMP_OFFSET = 0.0

# 履歴ページが1回に読む上限。60秒間隔の24時間分 (1440件) に余裕を持たせた。
CLIMATE_HISTORY_LIMIT = 2000


def sensor_interval_seconds(config: dict) -> int:
    """温湿度の取得間隔 (秒)。不正なら既定の60秒。"""
    raw = config.get("sensor", {})
    if not isinstance(raw, dict):
        return DEFAULT_SENSOR_INTERVAL_SECONDS
    try:
        interval = int(raw.get("interval_seconds",
                               DEFAULT_SENSOR_INTERVAL_SECONDS))
    except (TypeError, ValueError):
        return DEFAULT_SENSOR_INTERVAL_SECONDS
    return max(10, interval)


def sensor_thresholds(config: dict) -> tuple:
    """危険温度の (低温, 高温) しきい値。不正なら既定値。"""
    raw = config.get("sensor", {})
    if not isinstance(raw, dict):
        raw = {}
    try:
        low = float(raw.get("low_temp", DEFAULT_SENSOR_LOW_TEMP))
    except (TypeError, ValueError):
        low = DEFAULT_SENSOR_LOW_TEMP
    try:
        high = float(raw.get("high_temp", DEFAULT_SENSOR_HIGH_TEMP))
    except (TypeError, ValueError):
        high = DEFAULT_SENSOR_HIGH_TEMP
    return low, high


def sensor_temp_offset(config: dict) -> float:
    """温度の補正値 (℃)。表示値は detector が記録済みの補正後温度。

    detector は生値 + この値 (config.json の sensor.temp_offset、
    初期値 0.0) を climate テーブルに記録する。Web UI は記録値を
    そのまま表示し、ここでは適用済み補正値の表示用にだけ読む。
    キー欠損・不正なら 0.0 (補正なし扱い)。
    """
    raw = config.get("sensor", {})
    if not isinstance(raw, dict):
        return DEFAULT_SENSOR_TEMP_OFFSET
    try:
        return float(raw.get("temp_offset", DEFAULT_SENSOR_TEMP_OFFSET))
    except (TypeError, ValueError):
        return DEFAULT_SENSOR_TEMP_OFFSET


def latest_climate(conn: sqlite3.Connection):
    """最新の温湿度行を dict で返す。無ければ None。

    detector がまだ新テーブルを作っていないDBでも落ちないよう、
    テーブル欠損などのDBエラー時は None を返す。
    """
    try:
        row = conn.execute(
            "SELECT measured_at, temperature, humidity FROM climate"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row is not None else None


def climate_history(conn: sqlite3.Connection, since_iso: str,
                    limit: int = CLIMATE_HISTORY_LIMIT) -> list:
    """since_iso 以降の温湿度行を古い順に dict のリストで返す。

    テーブル欠損などのDBエラー時は空リストを返す。
    """
    try:
        limit = max(1, min(int(limit), CLIMATE_HISTORY_LIMIT))
    except (TypeError, ValueError):
        limit = CLIMATE_HISTORY_LIMIT
    try:
        rows = conn.execute(
            "SELECT measured_at, temperature, humidity FROM climate"
            " WHERE measured_at >= ? ORDER BY measured_at ASC, id ASC"
            " LIMIT ?",
            (since_iso, limit),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def zone_display_name(zone: str) -> str:
    return ZONE_DISPLAY_NAMES.get(zone, zone)


def normalize_zone_filter(zone) -> str:
    """ゾーン絞り込み値を正規化する。不正・空なら空文字 (絞り込みなし)。"""
    if isinstance(zone, str) and zone in ZONE_DISPLAY_NAMES:
        return zone
    return ""


def parse_tags(value) -> list:
    """tags列の値をゾーン名リストで返す。JSON配列・リスト以外は空リスト。"""
    if isinstance(value, (list, tuple)):
        return [str(name) for name in value]
    if not value:
        return []
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(name) for name in data]


def format_tags_ja(tags) -> str:
    """タグを日本語の経路表示 (A→B→C) にする。空なら空文字。"""
    return "→".join(zone_display_name(name) for name in parse_tags(tags))


def row_tags(row) -> list:
    """イベント行からタグのリストを返す。tags 列が無くても動く。"""
    try:
        value = row["tags"]
    except (KeyError, IndexError):
        return []
    return parse_tags(value)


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


CLIP_DOWNLOAD_PREFIX = "tamanosuke"
_CLIP_ZONE_SAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def clip_download_filename(started_at: str, zone: str, event_id: int) -> str:
    """ダウンロード用ファイル名。イベント開始(JST)とゾーンが分かる形式。

    例: tamanosuke_2026-12-31_0207_wheel.mp4
    開始時刻が読めない場合はイベントID入りの予備名を返す。
    ゾーン名の安全でない文字は _ に置換する。
    """
    safe_zone = _CLIP_ZONE_SAFE_RE.sub("_", str(zone or "")).strip("._-")
    if not safe_zone:
        safe_zone = "event"
    try:
        stamp = parse_time(started_at).astimezone(JST).strftime(
            "%Y-%m-%d_%H%M")
    except (TypeError, ValueError):
        return "{}_event_{}.mp4".format(CLIP_DOWNLOAD_PREFIX, int(event_id))
    return "{}_{}_{}.mp4".format(CLIP_DOWNLOAD_PREFIX, stamp, safe_zone)


def open_db(config: dict) -> sqlite3.Connection:
    # detector が書き込み中のため読み取り専用で開く。
    conn = sqlite3.connect(
        "file:{}?mode=ro".format(db_path(config)), uri=True, timeout=5
    )
    conn.row_factory = sqlite3.Row
    return conn


def open_db_writable(config: dict, timeout: float = 10.0) -> sqlite3.Connection:
    """お気に入り・削除など書き込み用に開く。detector と競合しうるため待つ。"""
    conn = sqlite3.connect(str(db_path(config)), timeout=timeout)
    conn.row_factory = sqlite3.Row
    return conn


def has_favorite_column(conn: sqlite3.Connection) -> bool:
    try:
        columns = conn.execute("PRAGMA table_info(events)").fetchall()
    except sqlite3.Error:
        return False
    return any(column["name"] == "favorite" for column in columns)


def has_tags_column(conn: sqlite3.Connection) -> bool:
    try:
        columns = conn.execute("PRAGMA table_info(events)").fetchall()
    except sqlite3.Error:
        return False
    return any(column["name"] == "tags" for column in columns)


def ensure_favorite_column(conn: sqlite3.Connection) -> None:
    """events に favorite 列が無ければ追加する (既存DBへの安全な移行)。"""
    if has_favorite_column(conn):
        return
    conn.execute(
        "ALTER TABLE events ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")
    conn.commit()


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


EVENT_COLUMNS = ("id", "started_at", "ended_at", "zone", "score",
                   "centroid_x", "centroid_y", "thumbnail_path")


def _event_select_columns(conn: sqlite3.Connection) -> str:
    """favorite/tags 列の有無に応じた SELECT 句。無いDBでも動く。"""
    columns = list(EVENT_COLUMNS)
    if has_favorite_column(conn):
        columns.append("favorite")
    if has_tags_column(conn):
        columns.append("tags")
    return "SELECT " + ", ".join(columns)


def _row_with_defaults(row: sqlite3.Row) -> dict:
    data = dict(row)
    data.setdefault("favorite", 0)
    data.setdefault("tags", "[]")
    return data


def _like_escape(value: str) -> str:
    """LIKE パターンの特殊文字を ESCAPE '\' 用に逃がす。"""
    return (value.replace("\\", "\\\\")
                 .replace("%", "\\%")
                 .replace("_", "\\_"))


def _event_filter(since: str | None, until: str | None, favorites_only: bool,
                  favorite_available: bool, zone: str = "",
                  tags_available: bool = False):
    conditions: list = []
    params: list = []
    if since is not None:
        conditions.append("started_at >= ?")
        params.append(since)
    if until is not None:
        conditions.append("started_at < ?")
        params.append(until)
    if favorites_only and favorite_available:
        conditions.append("favorite = 1")
    if zone:
        if tags_available:
            # 代表ゾーン一致に加え、タグに含むイベントもヒットさせる。
            # tags は JSON 配列 ("[\"wheel\", ...]") のため引用符付きで探す。
            conditions.append("(zone = ? OR tags LIKE ? ESCAPE '\\')")
            params.append(zone)
            params.append('%"{}"%'.format(_like_escape(zone)))
        else:
            conditions.append("zone = ?")
            params.append(zone)
    clause = " WHERE " + " AND ".join(conditions) if conditions else ""
    return clause, params


def count_events(conn: sqlite3.Connection, since=None, until=None,
                 favorites_only: bool = False, zone: str = "") -> int:
    favorite_available = has_favorite_column(conn)
    if favorites_only and not favorite_available:
        return 0
    zone = normalize_zone_filter(zone)
    tags_available = has_tags_column(conn) if zone else False
    clause, params = _event_filter(since, until, favorites_only,
                                   favorite_available, zone, tags_available)
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM events" + clause, params
    ).fetchone()
    return count


def list_events(conn: sqlite3.Connection, sort="new", limit=50, offset=0,
               since=None, until=None, favorites_only: bool = False,
               zone: str = ""):
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    favorite_available = has_favorite_column(conn)
    if favorites_only and not favorite_available:
        return []
    zone = normalize_zone_filter(zone)
    tags_available = has_tags_column(conn) if zone else False
    if sort == SORT_SCORE:
        order = "ORDER BY score DESC, id DESC"
    else:
        order = "ORDER BY id DESC"
    clause, params = _event_filter(since, until, favorites_only,
                                   favorite_available, zone, tags_available)
    return conn.execute(
        _event_select_columns(conn)
        + " FROM events{} {} LIMIT ? OFFSET ?".format(clause, order),
        (*params, limit, offset),
    ).fetchall()


def get_event(conn: sqlite3.Connection, event_id: int):
    return conn.execute(
        _event_select_columns(conn) + " FROM events WHERE id = ?",
        (event_id,),
    ).fetchone()


def set_favorite(conn: sqlite3.Connection, event_id: int,
                 favorite: bool) -> dict | None:
    """お気に入りを切り替えて更新後の行を返す。無ければ None。"""
    ensure_favorite_column(conn)
    conn.execute("UPDATE events SET favorite = ? WHERE id = ?",
                 (1 if favorite else 0, int(event_id)))
    conn.commit()
    row = get_event(conn, int(event_id))
    return _row_with_defaults(row) if row is not None else None


def delete_event_row(conn: sqlite3.Connection, event_id: int) -> dict | None:
    """イベント行を削除し、削除した行を返す。無ければ None。

    サムネイル・クリップキャッシュの実体削除は呼び出し側で行う。
    """
    row = get_event(conn, int(event_id))
    if row is None:
        return None
    data = _row_with_defaults(row)
    conn.execute("DELETE FROM events WHERE id = ?", (int(event_id),))
    conn.commit()
    return data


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
