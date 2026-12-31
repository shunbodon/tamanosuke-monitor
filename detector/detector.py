"""Sprint 2 検知エンジン試作.

MediaMTX の RTSP ストリームから MOG2 背景差分で動きを検知し、
イベントを SQLite に記録・サムネイル保存・LINE 通知する。

実行: python detector.py [--config detector/config.json]
"""

import argparse
import glob
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

LINE_BROADCAST_URL = "https://api.line.me/v2/bot/message/broadcast"

JST = timezone(timedelta(hours=9), "JST")

# ゾーン配置のローカル設定ファイル名。Git管理外で config.json と同じ
# ディレクトリに置く (pullで上書き・競合しない)。形式は
# {"zones": {name: [x, y, w, h], ...}} で config.json の zones に上書き統合する。
LOCAL_ZONES_FILENAME = "zones.local.json"

# 極端スコア除外のデフォルト閾値。スコアがこの値以上の検知は
# 明かりの変化(照明・IR-CUT・AWBの揺れ)とみなし、イベント記録・
# サムネイル保存・LINE通知の対象外にする。背景モデルの再学習は行う。
# config の extreme_score_threshold で変更可能。
# 実測(たまのすけ最高0.04・電気/人0.4前後)に基づき 0.3 とする。
DEFAULT_EXTREME_SCORE_THRESHOLD = 0.3
# LINE通知文に載せる視聴リンクのデフォルト。config の view_url で変更可能。
# 映像単体ではなくメイン画面を開く (埋め込み映像自体は live_url のまま)。
DEFAULT_VIEW_URL = "http://shunbopi:8000/"
# ゾーン名の日本語表示(通知文用)。未知のゾーンは英語名のまま表示する。
ZONE_DISPLAY_NAMES = {
    "whole": "お部屋",
    "wheel": "回し車",
    "house_entrance": "おうちの入り口",
    "water": "お水",
    "food": "餌場",
    "toilet": "トイレ",
    "bath": "お風呂",
}

# RTSP参加直後はキーフレーム前の不完全フレームでデコードエラーが起きるのが
# 通常のため、読み取り失敗は即終了せず一定回数まで読み飛ばす。
MAX_CONSECUTIVE_READ_FAILURES = 50
READ_FAILURE_WARN_INTERVAL = 10
READ_FAILURE_RETRY_SLEEP = 0.1
RECONNECT_DELAY_SECONDS = 5
MAX_RECONNECT_ATTEMPTS = 5
# 生存確認ログの出力間隔(秒)。処理フレーム数を定期出力する。
STATS_INTERVAL_SECONDS = 30
# サムネイル保持期間切れの掃除間隔(秒)。起動時と1日1回掃除する。
THUMBNAIL_CLEANUP_INTERVAL_SECONDS = 24 * 60 * 60
# ゾーンファイルの変更確認間隔(秒)。mtimeポーリングで自動再読込する。
ZONE_RELOAD_CHECK_SECONDS = 5
# 朝まとめ送信の確認間隔(秒)。
DIGEST_CHECK_SECONDS = 60

# 深夜の即時通知抑制の既定値(JST)。config の line.quiet_hours で変更可能。
DEFAULT_QUIET_START_HOUR = 0
DEFAULT_QUIET_END_HOUR = 8
# 朝まとめの既定値。config の morning_digest で変更可能。
DEFAULT_DIGEST_SEND_HOUR = 8
DEFAULT_DIGEST_EVENING_HOUR = 20
DEFAULT_DIGEST_COUNT = 3
# 温湿度センサー (DHT11) の既定値。config の sensor で変更可能。
# 危険温度の通知基準: 低温は 20.0℃以下・高温は 28.0℃以上で通知。
# temp_offset はセンサー生値への補正 (補正後 = 生値 + offset)。
# config.json の初期値は 0.0。朝の実測で補正前センサーとケージ横温度計の
# 差がほぼ無くなったため補正を外し、閾値は生値基準のまま据え置いた
# (補正後 = 生値なので判定も表示も同じ値で一貫する)。
# 差が再び開いたら temp_offset に (温度計 - センサー生値) を設定し直す。
# キーが無い旧設定では 0.0 (補正なし=従来通り) として動く。
DEFAULT_SENSOR_INTERVAL_SECONDS = 60
DEFAULT_SENSOR_LOW_TEMP = 20.0
DEFAULT_SENSOR_HIGH_TEMP = 28.0
DEFAULT_SENSOR_RESEND_HOURS = 3
DEFAULT_SENSOR_TEMP_OFFSET = 0.0
# DHT11 保護・負荷軽減のための取得間隔の下限 (秒)。
SENSOR_MIN_INTERVAL_SECONDS = 10
# 読み値の妥当性チェック用。DHT11 の公称 (0〜50℃/20〜90%) より広めに取り、
# 明らかなゴミ値だけ捨てる。
SENSOR_TEMP_RANGE = (-40.0, 80.0)
SENSOR_HUMIDITY_RANGE = (0.0, 100.0)


def _local_zones_path(config_path):
    return os.path.join(os.path.dirname(os.path.abspath(config_path)),
                        LOCAL_ZONES_FILENAME)


def load_local_zones(config_path):
    """zones.local.json の zones を返す。無効・不在なら空 dict。"""
    try:
        with open(_local_zones_path(config_path), encoding="utf-8") as f:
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


def zone_files_mtime(config_path):
    """config.json と zones.local.json の mtime を返す。変更検知用。"""
    mtimes = []
    for path in (os.path.abspath(config_path),
                 _local_zones_path(config_path)):
        try:
            mtimes.append(os.path.getmtime(path))
        except OSError:
            mtimes.append(None)
    return tuple(mtimes)


def load_config(path):
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    local = load_local_zones(path)
    if local:
        merged = dict(config.get("zones", {}))
        merged.update(local)
        config["zones"] = merged
        config["_zones_source"] = "local"
    else:
        config["_zones_source"] = "default"
    config["_config_path"] = os.path.abspath(path)
    return config


def reload_zones(config):
    """ゾーン設定をファイルから読み直して config["zones"] を更新する。

    config.json(既定値)に zones.local.json を上書き統合する。
    読み直せたら True、ファイルが読めなければ False を返す。
    """
    path = config.get("_config_path")
    if not path:
        return False
    try:
        with open(path, encoding="utf-8") as f:
            fresh = json.load(f)
    except (OSError, ValueError):
        return False
    merged = dict(fresh.get("zones", {}))
    local = load_local_zones(path)
    if local:
        merged.update(local)
        config["_zones_source"] = "local"
    else:
        config["_zones_source"] = "default"
    config["zones"] = merged
    return True


def init_db(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL,
            zone TEXT NOT NULL,
            score REAL NOT NULL,
            centroid_x REAL NOT NULL,
            centroid_y REAL NOT NULL,
            thumbnail_path TEXT NOT NULL,
            favorite INTEGER NOT NULL DEFAULT 0,
            tags TEXT NOT NULL DEFAULT '[]'
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sent_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS digest_sends (
            sent_date TEXT PRIMARY KEY,
            sent_at TEXT NOT NULL
        )"""
    )
    # 温湿度センサー (DHT11) の履歴。detector が定期取得して記録する。
    # measured_at はUTCのISO文字列。humidity は読めたときだけ入る。
    conn.execute(
        """CREATE TABLE IF NOT EXISTS climate (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            measured_at TEXT NOT NULL,
            temperature REAL NOT NULL,
            humidity REAL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_climate_measured_at"
        " ON climate (measured_at)"
    )
    # 危険温度通知の送信記録。kind は low / high / recover。
    # 同じ警告の再送抑制と復帰通知の1回判定に使う。
    conn.execute(
        """CREATE TABLE IF NOT EXISTS climate_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sent_at TEXT NOT NULL,
            kind TEXT NOT NULL
        )"""
    )
    # 既存DBへの安全な移行: favorite 列が無ければ追加する。
    columns = [row[1] for row in
               conn.execute("PRAGMA table_info(events)").fetchall()]
    if "favorite" not in columns:
        conn.execute("ALTER TABLE events ADD COLUMN"
                     " favorite INTEGER NOT NULL DEFAULT 0")
    if "tags" not in columns:
        conn.execute("ALTER TABLE events ADD COLUMN"
                     " tags TEXT NOT NULL DEFAULT '[]'")
    conn.commit()
    return conn


def favorite_thumbnail_names(conn):
    """お気に入りイベントのサムネイルのファイル名集合を返す。

    サムネイル自動削除の除外用。favorite 列が無ければ空集合。
    """
    try:
        rows = conn.execute(
            "SELECT thumbnail_path FROM events WHERE favorite = 1").fetchall()
    except sqlite3.Error:
        return set()
    names = set()
    for (thumbnail_path,) in rows:
        if thumbnail_path:
            names.add(os.path.basename(thumbnail_path))
    return names


def record_event(conn, started_at, ended_at, zone, score, centroid,
                 thumbnail_path, tags=None):
    cur = conn.execute(
        "INSERT INTO events (started_at, ended_at, zone, score,"
        " centroid_x, centroid_y, thumbnail_path, tags)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (started_at, ended_at, zone, score,
         centroid[0], centroid[1], thumbnail_path,
         json.dumps(list(tags or []), ensure_ascii=False)),
    )
    conn.commit()
    return cur.lastrowid


def zone_of_point(zones, x, y):
    """重心(x, y)が属するゾーン名を返す。複数に属したら全体以外を優先する。"""
    matched = []
    for name, (zx, zy, zw, zh) in zones.items():
        if zx <= x < zx + zw and zy <= y < zy + zh:
            matched.append(name)
    if not matched:
        return "whole"
    for name in matched:
        if name != "whole":
            return name
    return matched[0]


def zones_of_point(zones, x, y):
    """重心(x, y)が属するゾーン名をすべて返す (設定順)。"""
    return [name for name, (zx, zy, zw, zh) in zones.items()
            if zx <= x < zx + zw and zy <= y < zy + zh]


def parse_tags(value):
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


def format_zone_route(tags):
    """タグを日本語の経路表示 (A→B→C) にする。空なら空文字。"""
    names = [ZONE_DISPLAY_NAMES.get(name, name) for name in parse_tags(tags)]
    return "→".join(names)


def should_notify(conn, line_cfg, now):
    """旧stream6踏襲: 15分以内2回以上検知かつ前回通知から1時間以上。"""
    window_start = (now - timedelta(minutes=line_cfg["window_minutes"])).isoformat()
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM events WHERE started_at >= ?", (window_start,)
    ).fetchone()
    if count < line_cfg["min_detections"]:
        return False
    row = conn.execute(
        "SELECT sent_at FROM notifications ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return True
    last = datetime.fromisoformat(row[0])
    return now - last >= timedelta(minutes=line_cfg["cooldown_minutes"])


def get_extreme_threshold(config):
    return config.get(
        "extreme_score_threshold", DEFAULT_EXTREME_SCORE_THRESHOLD
    )


def get_view_url(config):
    return config.get("view_url", DEFAULT_VIEW_URL)


def is_extreme_score(config, score):
    """スコアが極端(明かりの変化扱い)ならTrue。"""
    return score >= get_extreme_threshold(config)


def format_line_message(event, view_url):
    """たまのすけの活動を柔らかい文面で知らせる通知文を作る。"""
    zone_ja = ZONE_DISPLAY_NAMES.get(event["zone"], event["zone"])
    lines = ["🐹 たまのすけが{}でもぞもぞしてるよ✨".format(zone_ja)]
    route = format_zone_route(event.get("tags"))
    if route:
        lines.append("🗺 通ったところ: {}".format(route))
    lines.append("📺 今の様子はこちら")
    lines.append(view_url)
    lines.append("（{}ごろ）".format(event["started_at"]))
    return "\n".join(lines)


def send_line_broadcast(token, text):
    body = json.dumps({"messages": [{"type": "text", "text": text}]}).encode("utf-8")
    req = urllib.request.Request(
        LINE_BROADCAST_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
        },
    )
    with urllib.request.urlopen(req, timeout=10) as res:
        return res.status


def get_quiet_hours(config):
    """深夜の即時通知抑制時間帯 (JSTの開始時・終了時) を返す。"""
    line_cfg = config.get("line", {})
    quiet = line_cfg.get("quiet_hours", {})
    if not isinstance(quiet, dict):
        quiet = {}
    try:
        start = int(quiet.get("start", DEFAULT_QUIET_START_HOUR))
        end = int(quiet.get("end", DEFAULT_QUIET_END_HOUR))
    except (TypeError, ValueError):
        return DEFAULT_QUIET_START_HOUR, DEFAULT_QUIET_END_HOUR
    if not (0 <= start <= 24 and 0 <= end <= 24):
        return DEFAULT_QUIET_START_HOUR, DEFAULT_QUIET_END_HOUR
    return start, end


def in_quiet_hours(now, start, end):
    """now(UTC想定)が抑制時間帯(JST)なら True。start==end は抑制なし。"""
    if start == end:
        return False
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    hour = now.astimezone(JST).hour + now.astimezone(JST).minute / 60.0
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def maybe_notify(conn, config, event, now):
    """LINE_CHANNEL_ACCESS_TOKEN がある場合のみ条件付きで通知する。

    深夜の抑制時間帯(JST、既定0:00〜8:00)は送らない。昼間の送信条件
    (15分以内2回以上・1時間クールダウン)はそのまま維持する。
    """
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if not token:
        return False
    quiet_start, quiet_end = get_quiet_hours(config)
    if in_quiet_hours(now, quiet_start, quiet_end):
        return False
    if not should_notify(conn, config["line"], now):
        return False
    text = format_line_message(event, get_view_url(config))
    send_line_broadcast(token, text)
    conn.execute("INSERT INTO notifications (sent_at) VALUES (?)", (now.isoformat(),))
    conn.commit()
    return True


def get_digest_config(config):
    """朝まとめの設定を正規化して返す。"""
    raw = config.get("morning_digest", {})
    if not isinstance(raw, dict):
        raw = {}
    try:
        send_hour = int(raw.get("send_hour", DEFAULT_DIGEST_SEND_HOUR))
    except (TypeError, ValueError):
        send_hour = DEFAULT_DIGEST_SEND_HOUR
    try:
        evening_hour = int(raw.get("evening_hour", DEFAULT_DIGEST_EVENING_HOUR))
    except (TypeError, ValueError):
        evening_hour = DEFAULT_DIGEST_EVENING_HOUR
    try:
        count = int(raw.get("count", DEFAULT_DIGEST_COUNT))
    except (TypeError, ValueError):
        count = DEFAULT_DIGEST_COUNT
    empty = raw.get("empty", "skip")
    if empty not in ("skip", "short"):
        empty = "skip"
    return {
        "enabled": bool(raw.get("enabled", True)),
        "send_hour": min(23, max(0, send_hour)),
        "evening_hour": min(23, max(0, evening_hour)),
        "count": min(10, max(1, count)),
        "empty": empty,
    }


def digest_window_utc(now_jst_date, send_hour, evening_hour):
    """まとめ対象期間 (前日evening_hour〜当日send_hour、JST) をUTCのISOで返す。"""
    morning = datetime(now_jst_date.year, now_jst_date.month, now_jst_date.day,
                       tzinfo=JST)
    end_jst = morning + timedelta(hours=send_hour)
    start_jst = morning - timedelta(days=1) + timedelta(hours=evening_hour)
    start_utc = start_jst.astimezone(timezone.utc).isoformat()
    end_utc = end_jst.astimezone(timezone.utc).isoformat()
    return start_utc, end_utc


def pick_digest_events(conn, start_iso, end_iso, count):
    """対象期間のイベントをスコア上位から count 件返す。

    極端スコアの検知は記録時点で除外済みのため、ここでは除外しない。
    tags 列があれば経路表示用に一緒に返す。
    """
    try:
        columns = [row[1] for row in
                   conn.execute("PRAGMA table_info(events)").fetchall()]
    except sqlite3.Error:
        return []
    select = "id, started_at, zone, score"
    if "tags" in columns:
        select += ", tags"
    try:
        return conn.execute(
            "SELECT {} FROM events"
            " WHERE started_at >= ? AND started_at < ?"
            " ORDER BY score DESC, id DESC LIMIT ?".format(select),
            (start_iso, end_iso, count),
        ).fetchall()
    except sqlite3.Error:
        return []


def get_digest_base_url(config):
    """朝まとめのイベントURLの台座を返す。

    APP_BASE_URL があればそれを使い、無ければ view_url を使う。
    どちらも末尾の / を除く。view_url には既定値があるため、
    戻り値が空になることはない。
    """
    base = os.environ.get("APP_BASE_URL", "").strip().rstrip("/")
    if base:
        return base
    view_url = get_view_url(config) or DEFAULT_VIEW_URL
    return view_url.rstrip("/") or DEFAULT_VIEW_URL.rstrip("/")


def format_digest_message(rows, view_url, app_base_url, date_label):
    """朝まとめの通知文を作る。rows は (id, started_at, zone, score[, tags])。

    各おすすめにイベント詳細URL (/events/{id}) を付ける。
    動画番号だけでは確認できないため文面の #id 表示はやめ、
    時刻・ゾーン・経路とURLで案内する。
    app_base_url が空でも view_url を台座にしてURLを付ける。
    """
    base = ((app_base_url or "").strip().rstrip("/")
            or (view_url or "").rstrip("/")
            or DEFAULT_VIEW_URL.rstrip("/"))
    lines = ["☀️ 昨晩のたまのすけまとめ ({})".format(date_label)]
    for row in rows:
        event_id, started_at, zone = row[0], row[1], row[2]
        tags = row[4] if len(row) > 4 else []
        try:
            moment = datetime.fromisoformat(started_at)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            time_text = moment.astimezone(JST).strftime("%H:%M")
        except ValueError:
            time_text = "??:??"
        zone_ja = ZONE_DISPLAY_NAMES.get(zone, zone)
        extra = [name for name in parse_tags(tags) if name != zone]
        suffix = ""
        if extra:
            suffix = "（→{}）".format("→".join(
                ZONE_DISPLAY_NAMES.get(name, name) for name in extra))
        lines.append("・{} {}{}".format(time_text, zone_ja, suffix))
        lines.append("  {}/events/{}".format(base, event_id))
    return "\n".join(lines)


def format_digest_empty_message():
    return ("☀️ おはようございます。\n"
            "昨晩のもぞもぞは見つかりませんでした💤")


def digest_already_sent(conn, date_str):
    try:
        row = conn.execute(
            "SELECT sent_at FROM digest_sends WHERE sent_date = ?",
            (date_str,)).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def record_digest_sent(conn, date_str, now_iso):
    """まとめ送信済みを記録する。二重送信防止用。既存なら False。"""
    try:
        conn.execute(
            "INSERT INTO digest_sends (sent_date, sent_at) VALUES (?, ?)",
            (date_str, now_iso))
        conn.commit()
    except sqlite3.IntegrityError:
        return False
    except sqlite3.Error:
        return False
    return True


def maybe_send_digest(conn, config, now):
    """朝まとめを1日1回だけ送る。送信したら True。

    now はUTC想定。送信時刻(JSTのsend_hour)前・送信済み・無効時は
    何もしない。イベントが無い日は empty 設定で skip/short を選べる。
    """
    digest_cfg = get_digest_config(config)
    if not digest_cfg["enabled"]:
        return False
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_jst = now.astimezone(JST)
    if now_jst.hour < digest_cfg["send_hour"]:
        return False
    date_str = now_jst.date().isoformat()
    if digest_already_sent(conn, date_str):
        return False
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if not token:
        return False
    start_iso, end_iso = digest_window_utc(
        now_jst.date(), digest_cfg["send_hour"], digest_cfg["evening_hour"])
    rows = pick_digest_events(conn, start_iso, end_iso, digest_cfg["count"])
    if not rows and digest_cfg["empty"] == "skip":
        record_digest_sent(conn, date_str, now.isoformat())
        print("info: morning digest skipped (no events on {})".format(
            date_str))
        return False
    if rows:
        app_base_url = get_digest_base_url(config)
        text = format_digest_message(
            rows, get_view_url(config), app_base_url,
            (now_jst.date() - timedelta(days=1)).strftime("%m/%d"))
    else:
        text = format_digest_empty_message()
    try:
        send_line_broadcast(token, text)
    except Exception as exc:
        print("warning: morning digest send failed: {}".format(exc),
              file=sys.stderr)
        return False
    record_digest_sent(conn, date_str, now.isoformat())
    print("info: morning digest sent for {} ({} events)".format(
        date_str, len(rows)))
    return True


def get_sensor_config(config):
    """温湿度センサーの設定を正規化して返す。"""
    raw = config.get("sensor", {})
    if not isinstance(raw, dict):
        raw = {}
    try:
        interval = int(raw.get("interval_seconds",
                               DEFAULT_SENSOR_INTERVAL_SECONDS))
    except (TypeError, ValueError):
        interval = DEFAULT_SENSOR_INTERVAL_SECONDS
    try:
        low_temp = float(raw.get("low_temp", DEFAULT_SENSOR_LOW_TEMP))
    except (TypeError, ValueError):
        low_temp = DEFAULT_SENSOR_LOW_TEMP
    try:
        high_temp = float(raw.get("high_temp", DEFAULT_SENSOR_HIGH_TEMP))
    except (TypeError, ValueError):
        high_temp = DEFAULT_SENSOR_HIGH_TEMP
    try:
        resend_hours = float(raw.get("resend_hours",
                                     DEFAULT_SENSOR_RESEND_HOURS))
    except (TypeError, ValueError):
        resend_hours = DEFAULT_SENSOR_RESEND_HOURS
    if resend_hours <= 0:
        resend_hours = DEFAULT_SENSOR_RESEND_HOURS
    try:
        temp_offset = float(raw.get("temp_offset",
                                    DEFAULT_SENSOR_TEMP_OFFSET))
    except (TypeError, ValueError):
        temp_offset = DEFAULT_SENSOR_TEMP_OFFSET
    return {
        "enabled": bool(raw.get("enabled", True)),
        "interval_seconds": max(SENSOR_MIN_INTERVAL_SECONDS, interval),
        "low_temp": low_temp,
        "high_temp": high_temp,
        "resend_hours": resend_hours,
        "temp_offset": temp_offset,
    }


def _read_dht11_device(device_dir):
    """1つのIIOデバイスから (温度, 湿度) を読む。だめなら None。"""
    try:
        with open(os.path.join(device_dir, "in_temp_input"),
                  encoding="utf-8") as f:
            temp_raw = f.read().strip()
        with open(os.path.join(device_dir, "in_humidityrelative_input"),
                  encoding="utf-8") as f:
            hum_raw = f.read().strip()
        temp = float(temp_raw) / 1000.0
        humidity = float(hum_raw) / 1000.0
    except (OSError, ValueError):
        return None
    temp_min, temp_max = SENSOR_TEMP_RANGE
    hum_min, hum_max = SENSOR_HUMIDITY_RANGE
    if not (temp_min <= temp <= temp_max
            and hum_min <= humidity <= hum_max):
        return None
    return temp, humidity


def _is_dht11_device(device_dir):
    """IIOデバイス名に dht11 が含まれれば True。読めなければ False。"""
    try:
        with open(os.path.join(device_dir, "name"),
                  encoding="utf-8") as f:
            return "dht11" in f.read().lower()
    except OSError:
        return False


def read_dht11_iio():
    """カーネルの DHT11 IIO ドライバから (温度℃, 湿度%) を読む。

    /boot/firmware/config.txt に dtoverlay=dht11,gpiopin=4 を書いた場合、
    /sys/bus/iio/devices/iio:device*/in_temp_input と
    in_humidityrelative_input にミリ単位で出る。値は1000で割る。
    読めない環境 (配線なし・dtoverlay未設定・開発機) では None を返し、
    呼び出し側は記録も通知もせず次の周期を待つ。
    Blinka 版は Segfault の経緯があるため使わない。
    """
    try:
        devices = sorted(glob.glob("/sys/bus/iio/devices/iio:device*"))
    except OSError:
        return None
    # dht11 ドライバのデバイスを優先し、それ以外も候補にする。
    devices.sort(key=lambda d: (not _is_dht11_device(d), d))
    for device_dir in devices:
        reading = _read_dht11_device(device_dir)
        if reading is not None:
            return reading
    return None


def record_climate(conn, measured_at, temperature, humidity=None):
    conn.execute(
        "INSERT INTO climate (measured_at, temperature, humidity)"
        " VALUES (?, ?, ?)",
        (measured_at, temperature, humidity),
    )
    conn.commit()


def latest_climate_alert(conn, kind=None):
    """最新の危険温度通知 (sent_at, kind) を返す。無ければ None。

    kind を指定したらその種類の最新だけを見る。テーブル欠損などの
    DBエラー時も None を返す (detector を落とさない)。
    """
    try:
        if kind is None:
            row = conn.execute(
                "SELECT sent_at, kind FROM climate_alerts"
                " ORDER BY id DESC LIMIT 1"
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT sent_at, kind FROM climate_alerts WHERE kind = ?"
                " ORDER BY id DESC LIMIT 1",
                (kind,),
            ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    return row[0], row[1]


def record_climate_alert(conn, sent_at, kind):
    conn.execute(
        "INSERT INTO climate_alerts (sent_at, kind) VALUES (?, ?)",
        (sent_at, kind),
    )
    conn.commit()


def _parse_alert_time(value):
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def format_climate_alert_message(condition, temperature, humidity,
                                 view_url, app_base_url=""):
    """危険温度の通知文を作る。condition は low / high。"""
    temp_text = "{:.1f}℃".format(temperature)
    hum_text = ""
    if humidity is not None:
        try:
            hum_text = " (湿度 {:.0f}%)".format(float(humidity))
        except (TypeError, ValueError):
            hum_text = ""
    if condition == "high":
        lines = ["🥵 たまのすけのお部屋がちょっと暑いかも…",
                 "今 {}{}だよ。涼しくしてあげてね🎐".format(
                     temp_text, hum_text)]
    else:
        lines = ["🥶 たまのすけのお部屋がちょっと寒いかも…",
                 "今 {}{}だよ。暖かくしてあげてね🍀".format(
                     temp_text, hum_text)]
    lines.append("📺 今の様子はこちら")
    lines.append(view_url)
    if app_base_url:
        lines.append("🌡 温度の推移はこちら")
        lines.append("{}/climate".format(app_base_url))
    return "\n".join(lines)


def format_climate_recover_message(temperature, humidity, view_url,
                                   app_base_url=""):
    """温度が正常域に戻ったときの通知文を作る。"""
    temp_text = "{:.1f}℃".format(temperature)
    hum_text = ""
    if humidity is not None:
        try:
            hum_text = " (湿度 {:.0f}%)".format(float(humidity))
        except (TypeError, ValueError):
            hum_text = ""
    lines = ["😊 たまのすけのお部屋の温度がもどったよ",
             "今 {}{}だよ。ひと安心だね🍀".format(temp_text, hum_text),
             "📺 今の様子はこちら",
             view_url]
    if app_base_url:
        lines.append("🌡 温度の推移はこちら")
        lines.append("{}/climate".format(app_base_url))
    return "\n".join(lines)


def maybe_send_climate_alert(conn, config, temperature, humidity, now):
    """危険温度なら LINE 通知する。送信したら True。

    temperature は補正後の温度 (生値 + sensor.temp_offset) を渡す。
    低温 (low_temp 以下)・高温 (high_temp 以上) を判定する。
    活動検知の深夜抑制 (quiet_hours) の対象外で、深夜0-8時でも送る。
    同じ警告は resend_hours の間は再送しない。正常域に戻ったら
    復帰通知を1回だけ送る。トークン未設定・送信失敗時は False。
    """
    sensor_cfg = get_sensor_config(config)
    low_temp = sensor_cfg["low_temp"]
    high_temp = sensor_cfg["high_temp"]
    if low_temp >= high_temp:
        return False
    if temperature <= low_temp:
        condition = "low"
    elif temperature >= high_temp:
        condition = "high"
    else:
        condition = "normal"
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if condition == "normal":
        last = latest_climate_alert(conn)
        if last is None or last[1] not in ("low", "high"):
            return False
        if not token:
            return False
        text = format_climate_recover_message(
            temperature, humidity, get_view_url(config),
            os.environ.get("APP_BASE_URL", "").rstrip("/"))
        try:
            send_line_broadcast(token, text)
        except Exception as exc:
            print("warning: climate recover notification failed: {}".format(
                exc), file=sys.stderr)
            return False
        record_climate_alert(conn, now.isoformat(), "recover")
        print("info: climate alert recovered"
              " (temp={:.1f})".format(temperature))
        return True
    previous = latest_climate_alert(conn, condition)
    if previous is not None:
        try:
            elapsed = now - _parse_alert_time(previous[0])
        except ValueError:
            elapsed = None
        if (elapsed is not None
                and elapsed < timedelta(hours=sensor_cfg["resend_hours"])):
            return False
    if not token:
        return False
    text = format_climate_alert_message(
        condition, temperature, humidity, get_view_url(config),
        os.environ.get("APP_BASE_URL", "").rstrip("/"))
    try:
        send_line_broadcast(token, text)
    except Exception as exc:
        print("warning: climate alert notification failed: {}".format(
            exc), file=sys.stderr)
        return False
    record_climate_alert(conn, now.isoformat(), condition)
    print("info: climate alert sent"
          " (condition={} temp={:.1f})".format(condition, temperature))
    return True


def poll_climate_sensor(conn, config, now):
    """温湿度を1回取得して記録・通知する。(補正後温度, 湿度) か None を返す。

    センサー無効・読み取り失敗時は記録も通知もしない。
    読み取り失敗は warning を1行出すだけに留め、例外は出さない。
    記録・危険温度判定・表示はすべて補正後の温度
    (生値 + sensor.temp_offset) で一貫して行う。climate テーブルに
    入るのも補正後の値。湿度に補正はかけない。
    """
    sensor_cfg = get_sensor_config(config)
    if not sensor_cfg["enabled"]:
        return None
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    try:
        reading = read_dht11_iio()
    except Exception as exc:
        print("warning: climate sensor read failed: {}".format(exc),
              file=sys.stderr)
        return None
    if reading is None:
        print("warning: climate sensor unreadable"
              " (wiring/dtoverlay/dht11 driver を確認してください)",
              file=sys.stderr)
        return None
    raw_temp, humidity = reading
    temperature = raw_temp + sensor_cfg["temp_offset"]
    record_climate(conn, now.isoformat(), temperature, humidity)
    maybe_send_climate_alert(conn, config, temperature, humidity, now)
    return temperature, humidity


def extract_clip(record_dir, start, end, output_path, pre_seconds=10, post_seconds=10):
    """検知10秒前〜終了10秒後を常時録画セグメントからffmpegで切り出す。

    インターフェース定義が主目的。セグメント走査・結合の本実装は次段階。
    成功したら出力パス、対象セグメントがなければ None を返す。
    """
    if not os.path.isdir(os.path.expanduser(record_dir)):
        return None
    clip_start = start - timedelta(seconds=pre_seconds)
    clip_end = end + timedelta(seconds=post_seconds)
    duration = (clip_end - clip_start).total_seconds()
    cmd = [
        "ffmpeg", "-y",
        "-ss", clip_start.isoformat(),
        "-i", os.path.expanduser(record_dir),
        "-t", str(duration),
        "-c", "copy",
        output_path,
    ]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0:
        return None
    return output_path


def open_capture(rtsp_url, fatal=True):
    # RTSPはTCP転送を優先する(UDPだとパケットロスで破損マクロブロックが出やすい)。
    # OpenCV/FFmpegの作法に沿い、既に設定されていればそちらを尊重する。
    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
    cap = cv2.VideoCapture(rtsp_url)
    if not cap.isOpened():
        # URLには認証情報が含まれる場合があるため出力しない。
        print("error: cannot open RTSP stream", file=sys.stderr)
        cap.release()
        if fatal:
            sys.exit(1)
        return None
    # 受信バッファに古いフレームを溜めない(30fps配信を5fps処理すると
    # 遅延・破損が累積するため)。未対応バックエンドでは無視される。
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


def reconnect_capture(rtsp_url):
    """キャプチャの再接続を試みる。成功したらVideoCapture、失敗したらNone。"""
    for attempt in range(1, MAX_RECONNECT_ATTEMPTS + 1):
        print("warning: reconnecting RTSP... (attempt {}/{})".format(
            attempt, MAX_RECONNECT_ATTEMPTS), file=sys.stderr)
        time.sleep(RECONNECT_DELAY_SECONDS)
        cap = open_capture(rtsp_url, fatal=False)
        if cap is not None:
            print("info: reconnected to RTSP stream")
            return cap
    return None


def process_frame(frame, back_sub, prev_gray, prev_centroid, config, width, height):
    """1フレームを処理し、(検知あり, スコア, 重心, 棄却理由)を返す。"""
    th = config["thresholds"]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    if prev_gray is not None:
        brightness_shift = abs(float(np.mean(gray)) - float(np.mean(prev_gray)))
        if brightness_shift >= th["brightness_change"]:
            back_sub.apply(frame, learningRate=1.0)
            return False, 0.0, None, "brightness"

    mask = back_sub.apply(frame)
    _, mask = cv2.threshold(mask, 200, 255, cv2.THRESH_BINARY)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    best = None
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < th["min_area"] or area > th["max_area"]:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        aspect = w / h if h else 0
        if aspect < th["aspect_min"] or aspect > th["aspect_max"]:
            continue
        moments = cv2.moments(contour)
        if moments["m00"] == 0:
            continue
        cx = moments["m10"] / moments["m00"] / width
        cy = moments["m01"] / moments["m00"] / height
        if prev_centroid is not None:
            movement = abs(cx - prev_centroid[0]) + abs(cy - prev_centroid[1])
            if movement * width < th["min_movement"]:
                continue
        if best is None or area > best[0]:
            best = (area, (cx, cy))

    if best is None:
        return False, 0.0, None, None
    area, centroid = best
    score = min(1.0, area / th["max_area"])
    if is_extreme_score(config, score):
        # 極端な変化は明かりの変化とみなして検知を棄却する。
        # 背景モデルは再学習する(IR-CUT切替の棄却と同様)。
        back_sub.apply(frame, learningRate=1.0)
        return False, 0.0, None, "extreme_score"
    return True, score, centroid, None


def save_thumbnail(frame, thumbnail_dir, started_at):
    os.makedirs(thumbnail_dir, exist_ok=True)
    stamp = started_at.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(thumbnail_dir, "event_{}.jpg".format(stamp))
    cv2.imwrite(path, frame)
    return path


def cleanup_old_thumbnails(thumbnail_dir, retention_days, now_timestamp=None,
                           keep_names=None):
    """保持期間より古いサムネイルを削除する。events.db の行は残す。

    keep_names に含まれるファイル名 (お気に入りのサムネイル) は消さない。
    削除したファイル数を返す。ディレクトリがなければ何もしない。
    """
    if retention_days is None or retention_days < 0:
        return 0
    if not os.path.isdir(thumbnail_dir):
        return 0
    if now_timestamp is None:
        now_timestamp = time.time()
    keep = keep_names or set()
    cutoff = now_timestamp - retention_days * 24 * 60 * 60
    deleted = 0
    for name in os.listdir(thumbnail_dir):
        if name in keep:
            continue
        path = os.path.join(thumbnail_dir, name)
        try:
            if not os.path.isfile(path):
                continue
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
                deleted += 1
        except OSError:
            continue
    if deleted:
        print("info: cleaned up {} old thumbnails".format(deleted))
    return deleted


def run(config):
    conn = init_db(config["db_path"])
    retention_days = config.get("thumbnail_retention_days", 7)
    cleanup_old_thumbnails(config["thumbnail_dir"], retention_days,
                           keep_names=favorite_thumbnail_names(conn))
    config_path = config.get("_config_path")
    last_zone_mtime = zone_files_mtime(config_path) if config_path else None
    if config.get("_zones_source") == "local":
        print("info: using local zone overrides ({})".format(
            LOCAL_ZONES_FILENAME))
    merge_gap = timedelta(seconds=config.get("merge_gap_seconds", 60))
    cap = open_capture(config["rtsp_url"])
    print("info: connected to RTSP stream, starting detection")
    back_sub = cv2.createBackgroundSubtractorMOG2()
    zones = {name: tuple(rect) for name, rect in config["zones"].items()}
    confirm_needed = config["thresholds"]["confirm_frames"]
    interval = 1.0 / config["sample_fps"]

    consecutive = 0
    event_start = None
    event_zone = None
    event_score = 0.0
    event_centroid = (0.0, 0.0)
    event_frame = None
    event_tags = []
    # 統合待ちイベント(検知が途切れたが merge_gap 以内は確定しない)。
    pending_start = None
    pending_end = None
    pending_zone = None
    pending_score = 0.0
    pending_centroid = (0.0, 0.0)
    pending_frame = None
    pending_tags = []
    prev_gray = None
    prev_centroid = None
    read_failures = 0

    def write_event(start, end_time, zone, score, centroid, frame, tags):
        if is_extreme_score(config, score):
            # 極端スコアのイベントは明かりの変化として記録・保存・通知しない。
            # (通常はprocess_frameで棄却済み。ここは念のための最終関門)
            print("info: skipped extreme-score event"
                  " (light change): zone={} score={:.2f} {}".format(
                      zone, score, start.isoformat()))
            return
        thumbnail_path = save_thumbnail(
            frame, config["thumbnail_dir"], start
        )
        event = {
            "started_at": start.isoformat(),
            "ended_at": end_time.isoformat(),
            "zone": zone,
            "score": score,
            "centroid": centroid,
            "tags": list(tags or []),
        }
        record_event(
            conn,
            event["started_at"],
            event["ended_at"],
            event["zone"],
            event["score"],
            event["centroid"],
            thumbnail_path,
            event["tags"],
        )
        maybe_notify(conn, config, event, end_time)
        print("event: zone={} score={:.2f} tags=[{}] {}".format(
            event["zone"], event["score"], ",".join(event["tags"]),
            event["started_at"]))

    def finalize_pending():
        nonlocal pending_start, pending_end, pending_zone
        nonlocal pending_score, pending_centroid, pending_frame
        nonlocal pending_tags
        if pending_start is None:
            return
        write_event(
            pending_start, pending_end, pending_zone,
            pending_score, pending_centroid, pending_frame,
            pending_tags,
        )
        pending_start = None
        pending_end = None
        pending_zone = None
        pending_score = 0.0
        pending_centroid = (0.0, 0.0)
        pending_frame = None
        pending_tags = []

    def expire_pending_if_needed(now):
        if pending_start is not None and now - pending_end > merge_gap:
            finalize_pending()

    try:
        # 読み取りと処理の分離: フレームは常時読み捨てて最新だけ保持し、
        # 処理間隔(1/sample_fps)が来たときの最新フレームだけ処理する。
        # 以前の「処理→sleep」方式は受信バッファに古いフレームを溜めて
        # 破損・遅延を累積させるため、成功時はsleepを挟まず読み続ける。
        next_process_time = 0.0
        last_stats_time = time.monotonic()
        last_cleanup_mono = time.monotonic()
        last_zone_check_mono = 0.0
        last_digest_check_mono = 0.0
        last_sensor_check_mono = 0.0
        processed_frames = 0
        stats_window_frames = 0
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                read_failures += 1
                if (read_failures == 1
                        or read_failures % READ_FAILURE_WARN_INTERVAL == 0):
                    print("warning: frame read failed (consecutive={})".format(
                        read_failures), file=sys.stderr)
                if read_failures > MAX_CONSECUTIVE_READ_FAILURES:
                    print("warning: consecutive frame read failures exceeded"
                          " limit ({}), reconnecting...".format(
                              MAX_CONSECUTIVE_READ_FAILURES), file=sys.stderr)
                    cap.release()
                    cap = reconnect_capture(config["rtsp_url"])
                    if cap is None:
                        print("error: RTSP reconnect failed, giving up",
                              file=sys.stderr)
                        return 1
                    read_failures = 0
                    prev_gray = None
                    prev_centroid = None
                    next_process_time = 0.0
                    continue
                time.sleep(READ_FAILURE_RETRY_SLEEP)
                continue
            read_failures = 0
            now_mono = time.monotonic()
            if now_mono < next_process_time:
                continue  # 処理間隔前は読み捨て
            next_process_time = now_mono + interval
            frame = cv2.resize(
                frame, (config["processing_width"],
                        int(frame.shape[0] * config["processing_width"]
                            / frame.shape[1])),
            )
            height, width = frame.shape[:2]
            detected, score, centroid, _ = process_frame(
                frame, back_sub, prev_gray, prev_centroid, config, width, height
            )
            prev_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            now = datetime.now(timezone.utc)
            expire_pending_if_needed(now)

            if detected:
                zone = zone_of_point(zones, centroid[0], centroid[1])
                if consecutive == 0:
                    if pending_start is not None:
                        # merge_gap 以内の再検知は同一イベントとして継続する。
                        # 既に確定済みの継続なので confirm 不要で継続扱いにする。
                        event_start = pending_start
                        event_zone = pending_zone
                        event_score = pending_score
                        event_centroid = pending_centroid
                        event_frame = pending_frame
                        event_tags = list(pending_tags)
                        pending_start = None
                        pending_end = None
                        pending_zone = None
                        pending_score = 0.0
                        pending_centroid = (0.0, 0.0)
                        pending_frame = None
                        pending_tags = []
                        if score > event_score:
                            event_score = score
                            event_frame = frame.copy()
                        event_centroid = centroid
                        consecutive = confirm_needed
                    else:
                        event_start = now
                        event_zone = zone
                        event_score = score
                        event_centroid = centroid
                        event_frame = frame.copy()
                        event_tags = []
                        consecutive = 1
                else:
                    event_score = max(event_score, score)
                    event_centroid = centroid
                    if score >= event_score:
                        event_frame = frame.copy()
                    consecutive += 1
                # イベント中に重心が入ったゾーンを順序付き・重複なしで
                # タグに記録する (whole は除く)。代表ゾーンは維持する。
                for entered in zones_of_point(
                        zones, centroid[0], centroid[1]):
                    if entered != "whole" and entered not in event_tags:
                        event_tags.append(entered)
                prev_centroid = centroid
                if consecutive == confirm_needed:
                    pass  # 確定: イベント継続中として終了待ち
            else:
                if consecutive >= confirm_needed:
                    # すぐ確定せず統合待ちにする。DB記録は確定時に1件だけ。
                    pending_start = event_start
                    pending_end = now
                    pending_zone = event_zone
                    pending_score = event_score
                    pending_centroid = event_centroid
                    pending_frame = event_frame
                    pending_tags = list(event_tags)
                consecutive = 0
                prev_centroid = None

            processed_frames += 1
            stats_window_frames += 1
            stats_elapsed = now_mono - last_stats_time
            if stats_elapsed >= STATS_INTERVAL_SECONDS:
                print("info: alive, processed {} frames in {:.1f}s"
                      " ({:.2f} fps, total {})".format(
                          stats_window_frames, stats_elapsed,
                          stats_window_frames / stats_elapsed,
                          processed_frames))
                last_stats_time = now_mono
                stats_window_frames = 0
            if now_mono - last_cleanup_mono >= THUMBNAIL_CLEANUP_INTERVAL_SECONDS:
                cleanup_old_thumbnails(
                    config["thumbnail_dir"], retention_days,
                    keep_names=favorite_thumbnail_names(conn))
                last_cleanup_mono = now_mono
            if (config_path is not None
                    and now_mono - last_zone_check_mono
                    >= ZONE_RELOAD_CHECK_SECONDS):
                last_zone_check_mono = now_mono
                current_mtime = zone_files_mtime(config_path)
                if current_mtime != last_zone_mtime:
                    last_zone_mtime = current_mtime
                    if reload_zones(config):
                        zones = {name: tuple(rect)
                                 for name, rect in config["zones"].items()}
                        print("info: reloaded zones from file"
                              " (source={})".format(
                                  config.get("_zones_source", "default")))
                    else:
                        print("warning: zone reload failed,"
                              " keeping previous zones", file=sys.stderr)
            if now_mono - last_digest_check_mono >= DIGEST_CHECK_SECONDS:
                last_digest_check_mono = now_mono
                try:
                    maybe_send_digest(
                        conn, config, datetime.now(timezone.utc))
                except Exception as exc:
                    print("warning: morning digest check failed: {}".format(
                        exc), file=sys.stderr)
            sensor_interval = get_sensor_config(config)["interval_seconds"]
            if now_mono - last_sensor_check_mono >= sensor_interval:
                last_sensor_check_mono = now_mono
                try:
                    poll_climate_sensor(
                        conn, config, datetime.now(timezone.utc))
                except Exception as exc:
                    print("warning: climate sensor check failed: {}".format(
                        exc), file=sys.stderr)
    except KeyboardInterrupt:
        pass
    finally:
        end_now = datetime.now(timezone.utc)
        if consecutive >= confirm_needed:
            write_event(
                event_start, end_now, event_zone,
                event_score, event_centroid, event_frame,
                event_tags,
            )
        elif pending_start is not None:
            finalize_pending()
        if cap is not None:
            cap.release()
        conn.close()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="tamanosuke detector prototype")
    parser.add_argument(
        "--config",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"),
    )
    args = parser.parse_args(argv)
    config = load_config(args.config)
    return run(config)


if __name__ == "__main__":
    sys.exit(main())
