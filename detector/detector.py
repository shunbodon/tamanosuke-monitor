"""Sprint 2 検知エンジン試作.

MediaMTX の RTSP ストリームから MOG2 背景差分で動きを検知し、
イベントを SQLite に記録・サムネイル保存・LINE 通知する。

実行: python detector.py [--config detector/config.json]
"""

import argparse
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

# 極端スコア除外のデフォルト閾値。スコアがこの値以上の検知は
# 明かりの変化(照明・IR-CUT・AWBの揺れ)とみなし、イベント記録・
# サムネイル保存・LINE通知の対象外にする。背景モデルの再学習は行う。
# config の extreme_score_threshold で変更可能。
DEFAULT_EXTREME_SCORE_THRESHOLD = 0.8
# LINE通知文に載せる視聴リンクのデフォルト。config の view_url で変更可能。
DEFAULT_VIEW_URL = "http://shunbopi:8889/cam/"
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


def load_config(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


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
            thumbnail_path TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sent_at TEXT NOT NULL
        )"""
    )
    conn.commit()
    return conn


def record_event(conn, started_at, ended_at, zone, score, centroid, thumbnail_path):
    cur = conn.execute(
        "INSERT INTO events (started_at, ended_at, zone, score,"
        " centroid_x, centroid_y, thumbnail_path)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (started_at, ended_at, zone, score,
         centroid[0], centroid[1], thumbnail_path),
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
    return (
        "🐹 たまのすけが{}でもぞもぞしてるよ✨\n"
        "📺 今の様子はこちら\n"
        "{}\n"
        "（{}ごろ）"
    ).format(zone_ja, view_url, event["started_at"])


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


def maybe_notify(conn, config, event, now):
    """LINE_CHANNEL_ACCESS_TOKEN がある場合のみ条件付きで通知する。"""
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if not token:
        return False
    if not should_notify(conn, config["line"], now):
        return False
    text = format_line_message(event, get_view_url(config))
    send_line_broadcast(token, text)
    conn.execute("INSERT INTO notifications (sent_at) VALUES (?)", (now.isoformat(),))
    conn.commit()
    return True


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


def cleanup_old_thumbnails(thumbnail_dir, retention_days, now_timestamp=None):
    """保持期間より古いサムネイルを削除する。events.db の行は残す。

    削除したファイル数を返す。ディレクトリがなければ何もしない。
    """
    if retention_days is None or retention_days < 0:
        return 0
    if not os.path.isdir(thumbnail_dir):
        return 0
    if now_timestamp is None:
        now_timestamp = time.time()
    cutoff = now_timestamp - retention_days * 24 * 60 * 60
    deleted = 0
    for name in os.listdir(thumbnail_dir):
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
    cleanup_old_thumbnails(config["thumbnail_dir"], retention_days)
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
    # 統合待ちイベント(検知が途切れたが merge_gap 以内は確定しない)。
    pending_start = None
    pending_end = None
    pending_zone = None
    pending_score = 0.0
    pending_centroid = (0.0, 0.0)
    pending_frame = None
    prev_gray = None
    prev_centroid = None
    read_failures = 0

    def write_event(start, end_time, zone, score, centroid, frame):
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
        }
        record_event(
            conn,
            event["started_at"],
            event["ended_at"],
            event["zone"],
            event["score"],
            event["centroid"],
            thumbnail_path,
        )
        maybe_notify(conn, config, event, end_time)
        print("event: zone={} score={:.2f} {}".format(
            event["zone"], event["score"], event["started_at"]))

    def finalize_pending():
        nonlocal pending_start, pending_end, pending_zone
        nonlocal pending_score, pending_centroid, pending_frame
        if pending_start is None:
            return
        write_event(
            pending_start, pending_end, pending_zone,
            pending_score, pending_centroid, pending_frame,
        )
        pending_start = None
        pending_end = None
        pending_zone = None
        pending_score = 0.0
        pending_centroid = (0.0, 0.0)
        pending_frame = None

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
                        pending_start = None
                        pending_end = None
                        pending_zone = None
                        pending_score = 0.0
                        pending_centroid = (0.0, 0.0)
                        pending_frame = None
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
                        consecutive = 1
                else:
                    event_score = max(event_score, score)
                    event_centroid = centroid
                    if score >= event_score:
                        event_frame = frame.copy()
                    consecutive += 1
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
                    config["thumbnail_dir"], retention_days)
                last_cleanup_mono = now_mono
    except KeyboardInterrupt:
        pass
    finally:
        end_now = datetime.now(timezone.utc)
        if consecutive >= confirm_needed:
            write_event(
                event_start, end_now, event_zone,
                event_score, event_centroid, event_frame,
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
