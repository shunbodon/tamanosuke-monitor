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
    text = "たまのすけ検知: ゾーン={} 時刻={}".format(
        event["zone"], event["started_at"]
    )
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


def open_capture(rtsp_url):
    cap = cv2.VideoCapture(rtsp_url)
    if not cap.isOpened():
        print("error: cannot open RTSP stream: {}".format(rtsp_url), file=sys.stderr)
        sys.exit(1)
    return cap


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
    return True, score, centroid, None


def save_thumbnail(frame, thumbnail_dir, started_at):
    os.makedirs(thumbnail_dir, exist_ok=True)
    stamp = started_at.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(thumbnail_dir, "event_{}.jpg".format(stamp))
    cv2.imwrite(path, frame)
    return path


def run(config):
    conn = init_db(config["db_path"])
    cap = open_capture(config["rtsp_url"])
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
    prev_gray = None
    prev_centroid = None

    def finish_event(end_time):
        thumbnail_path = save_thumbnail(
            event_frame, config["thumbnail_dir"], event_start
        )
        event = {
            "started_at": event_start.isoformat(),
            "ended_at": end_time.isoformat(),
            "zone": event_zone,
            "score": event_score,
            "centroid": event_centroid,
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

    try:
        while True:
            loop_start = time.monotonic()
            ok, frame = cap.read()
            if not ok:
                print("warning: frame read failed", file=sys.stderr)
                break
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

            if detected:
                zone = zone_of_point(zones, centroid[0], centroid[1])
                if consecutive == 0:
                    event_start = now
                    event_zone = zone
                    event_score = score
                    event_centroid = centroid
                    event_frame = frame.copy()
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
                    finish_event(now)
                consecutive = 0
                prev_centroid = None

            elapsed = time.monotonic() - loop_start
            time.sleep(max(0.0, interval - elapsed))
    except KeyboardInterrupt:
        pass
    finally:
        if consecutive >= confirm_needed:
            finish_event(datetime.now(timezone.utc))
        cap.release()
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="tamanosuke detector prototype")
    parser.add_argument(
        "--config",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"),
    )
    args = parser.parse_args(argv)
    config = load_config(args.config)
    run(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
