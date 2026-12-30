"""録画セグメント (cam/*.mp4) からのクリップ切り出し。

イベント開始の pre_seconds 秒前〜終了の post_seconds 秒後を
ffmpeg で切り出す。セグメントをまたぐ場合は部分ごとに切り出して
concat でつなげる。結果は app/clips/ にキャッシュする。
"""

import logging
import os
import re
import shutil
import subprocess
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .store import clips_dir, clip_margins, parse_time, record_dir

logger = logging.getLogger("tamanosuke.clips")

# MediaMTX の recordPath 由来: cam/2026-12-30_12-00-00.mp4
SEGMENT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.(mp4|m4s|mkv)$")
SEGMENT_TIMESTAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"
# 最終セグメントの長さが分からないときの仮定値 (recordSegmentDuration 10m)。
DEFAULT_SEGMENT_SECONDS = 600.0
FFMPEG_TIMEOUT_SECONDS = 300
FFPROBE_TIMEOUT_SECONDS = 30


class ClipError(Exception):
    """利用者にそのまま見せられるクリップ作成失敗。"""

    def __init__(self, message: str, status_code: int = 500):
        super().__init__(message)
        self.status_code = status_code


_locks = {}
_locks_guard = threading.Lock()


def _lock_for(event_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(int(event_id), threading.Lock())


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def local_tz():
    return datetime.now().astimezone().tzinfo


def list_segments(directory: Path):
    """(開始時刻, パス) の一覧を開始時刻順で返す。ファイル名は現地時刻扱い。"""
    segments = []
    if not directory.is_dir():
        return segments
    tz = local_tz()
    for path in sorted(directory.iterdir()):
        match = SEGMENT_RE.match(path.name)
        if not match or not path.is_file():
            continue
        try:
            start = datetime.strptime(
                match.group(1), SEGMENT_TIMESTAMP_FORMAT
            ).replace(tzinfo=tz)
        except ValueError:
            continue
        segments.append((start, path))
    segments.sort(key=lambda item: item[0])
    return segments


def probe_duration(path: Path):
    """ffprobe でセグメント長(秒)を調べる。分からなければ None。"""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe, "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=FFPROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def clip_range(config: dict, started_at: str, ended_at: str):
    pre_seconds, post_seconds = clip_margins(config)
    start = parse_time(started_at) - timedelta(seconds=pre_seconds)
    end = parse_time(ended_at) + timedelta(seconds=post_seconds)
    if end <= start:
        end = start + timedelta(seconds=1)
    return start, end


def _resolve_ends(segments):
    """各セグメントの終了時刻を埋めて [(開始, 終了, パス)] を返す。"""
    resolved = []
    for index, (start, path) in enumerate(segments):
        if index + 1 < len(segments):
            end = segments[index + 1][0]
        else:
            duration = probe_duration(path)
            if duration is None:
                duration = DEFAULT_SEGMENT_SECONDS
            end = start + timedelta(seconds=duration)
        resolved.append((start, end, path))
    return resolved


def plan_parts(resolved, clip_start: datetime, clip_end: datetime):
    """重なる範囲を [(パス, 開始オフセット秒, 長さ秒)] で返す。"""
    parts = []
    for seg_start, seg_end, path in resolved:
        if seg_end <= clip_start or seg_start >= clip_end:
            continue
        offset = max(0.0, (clip_start - seg_start).total_seconds())
        part_end = (min(seg_end, clip_end) - seg_start).total_seconds()
        if part_end > offset:
            parts.append((path, offset, part_end - offset))
    return parts


def _stderr_tail(stderr: str, max_lines: int = 5, max_chars: int = 500) -> str:
    """ログ用の stderr 要点。パス類のみで秘密情報は含まない。"""
    lines = [line.strip() for line in (stderr or "").strip().splitlines()
             if line.strip()]
    tail = "\n".join(lines[-max_lines:])
    if len(tail) > max_chars:
        tail = tail[-max_chars:]
    return tail


def _run_ffmpeg(args, label: str = "clip"):
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        logger.warning("ffmpeg timeout (%s)", label)
        raise ClipError("ffmpeg の処理が時間切れになりました。")
    except OSError:
        logger.warning("ffmpeg exec failed (%s)", label)
        raise ClipError("ffmpeg を実行できませんでした。")
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        hint = detail[-1].strip() if detail else ""
        if hint and len(hint) > 200:
            hint = hint[:200] + "…"
        logger.warning("ffmpeg failed (%s): %s",
                       label, _stderr_tail(proc.stderr or ""))
        message = "ffmpeg での切り出しに失敗しました。"
        if hint:
            message += " ({})".format(hint)
        raise ClipError(message)
    return proc


def _cut_single(path: Path, offset: float, duration: float, output: Path,
                label: str = "clip"):
    _run_ffmpeg([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", "{:.3f}".format(offset),
        "-i", str(path),
        "-t", "{:.3f}".format(duration),
        "-c", "copy",
        "-movflags", "+faststart",
        "-avoid_negative_ts", "make_zero",
        str(output),
    ], label=label)


def _cut_multi(parts, output: Path, work_dir: Path, label: str = "clip"):
    part_files = []
    try:
        for index, (path, offset, duration) in enumerate(parts):
            part_file = work_dir / "part_{:02d}.mp4".format(index)
            _cut_single(path, offset, duration, part_file,
                        label="{} part{}".format(label, index))
            part_files.append(part_file)
        list_file = work_dir / "concat.txt"
        with open(list_file, "w", encoding="utf-8") as f:
            for part_file in part_files:
                # concat demuxer 用にシングルクォートをエスケープする。
                f.write("file '{}'\n".format(
                    str(part_file).replace("'", "'\\''")))
        _run_ffmpeg([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c", "copy",
            "-movflags", "+faststart",
            str(output),
        ], label=label + " concat")
    finally:
        for part_file in part_files:
            try:
                part_file.unlink()
            except OSError:
                pass
        try:
            (work_dir / "concat.txt").unlink()
        except OSError:
            pass


def cached_clip_path(event_id: int) -> Path:
    return clips_dir() / "event_{}.mp4".format(int(event_id))


def build_clip(config: dict, event_id: int, started_at: str, ended_at: str) -> Path:
    """クリップを作ってパスを返す。キャッシュがあれば再生成しない。"""
    output = cached_clip_path(event_id)
    if output.is_file() and output.stat().st_size > 0:
        return output
    if not ffmpeg_available():
        raise ClipError(
            "この環境には ffmpeg がありません。"
            "Pi にインストールしてから再試行してください"
            " (sudo apt install -y ffmpeg)。",
            status_code=503,
        )
    clip_start, clip_end = clip_range(config, started_at, ended_at)
    segments = list_segments(record_dir(config))
    if not segments:
        raise ClipError("録画セグメントが見つかりません。", status_code=404)
    parts = plan_parts(_resolve_ends(segments), clip_start, clip_end)
    if not parts:
        raise ClipError(
            "この時間帯の録画セグメントが見つかりません"
            " (保持期間切れの可能性があります)。",
            status_code=404,
        )
    with _lock_for(event_id):
        if output.is_file() and output.stat().st_size > 0:
            return output
        output.parent.mkdir(parents=True, exist_ok=True)
        # 一時ファイルも .mp4 にする。拡張子 .tmp では ffmpeg が
        # 出力形式を判別できず "Error opening output files:
        # Invalid argument" で失敗するため。
        tmp_output = output.with_name(output.stem + ".tmp.mp4")
        # 旧形式の一時ファイルが残っていれば掃除する (無ければ何もしない)。
        try:
            output.with_suffix(".mp4.tmp").unlink()
        except OSError:
            pass
        label = "event {}".format(int(event_id))
        try:
            if len(parts) == 1:
                path, offset, duration = parts[0]
                _cut_single(path, offset, duration, tmp_output, label=label)
            else:
                _cut_multi(parts, tmp_output, output.parent, label=label)
        except ClipError:
            try:
                tmp_output.unlink()
            except OSError:
                pass
            raise
        if not tmp_output.is_file() or tmp_output.stat().st_size == 0:
            try:
                tmp_output.unlink()
            except OSError:
                pass
            raise ClipError("クリップの作成に失敗しました (出力が空です)。")
        os.replace(tmp_output, output)
    return output
