"""古いイベントの削除スクリプト。

指定日時より前の events.db 行と、対応するサムネイルを削除する。
アーム設置前の不要イベント整理などに使う。

使い方:
  # 件数だけ確認 (何も削除しない。まずこれを実行する)
  python3 scripts/prune_events.py --before "2026-12-30 21:44" --dry-run

  # 実際に削除 (events.db のバックアップを取ってから削除)
  python3 scripts/prune_events.py --before "2026-12-30 21:44" --yes

注意:
- --before にタイムゾーンが無ければ JST とみなす。
- 削除実行時は同じディレクトリに events.db.bak-YYYYMMDD_HHMMSS を作る。
- 削除対象は detector が書き込み中の可能性があるため、
  実行前に detector を止めることを推奨する (任意)。
- このスクリプト自体は DB 行とサムネイル以外を消さない。
  録画セグメント (cam/) やクリップキャッシュ (app/clips/) は対象外。
"""

import argparse
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9), "JST")

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO_ROOT / "detector" / "events.db"
DEFAULT_THUMBNAILS = REPO_ROOT / "detector" / "thumbnails"


def parse_before(value: str) -> datetime:
    """--before を UTC の datetime に変換する。 naive は JST とみなす。"""
    text = value.strip().replace("T", " ")
    moment = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M%z",
                "%Y-%m-%d"):
        try:
            moment = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    if moment is None:
        # fromisoformat 形式 (+09:00 付き等) も受け付ける。
        try:
            moment = datetime.fromisoformat(value.strip())
        except ValueError:
            raise ValueError(
                '日時を "YYYY-MM-DD HH:MM" 形式で指定してください: '
                + value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=JST)
    return moment.astimezone(timezone.utc)


def collect_targets(conn: sqlite3.Connection, cutoff_iso: str):
    return conn.execute(
        "SELECT id, started_at, thumbnail_path FROM events"
        " WHERE started_at < ? ORDER BY id",
        (cutoff_iso,),
    ).fetchall()


def resolve_thumbnail(thumbnail_dir: Path, thumbnail_path: str):
    """削除してよいサムネイル実体を返す。対象外・不在なら None。

    ファイル名部分だけを使い、thumbnail_dir 直下の実在ファイルに
    限定する (パストラバーサル対策)。
    """
    if not thumbnail_path:
        return None
    name = Path(thumbnail_path).name
    if not name or name in (".", ".."):
        return None
    full = (thumbnail_dir / name).resolve()
    try:
        base = thumbnail_dir.resolve()
    except OSError:
        return None
    if full.parent != base or not full.is_file():
        return None
    return full


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="指定日時より前のイベント行とサムネイルを削除する。")
    parser.add_argument("--before", required=True,
                        help='この日時より前を削除 (例 "2026-12-30 21:44"。'
                             "タイムゾーン無しはJST扱い)")
    parser.add_argument("--db", default=str(DEFAULT_DB),
                        help="events.db のパス")
    parser.add_argument("--thumbnails", default=str(DEFAULT_THUMBNAILS),
                        help="サムネイルディレクトリ")
    parser.add_argument("--dry-run", action="store_true",
                        help="件数確認のみ (削除もバックアップもしない)")
    parser.add_argument("--yes", action="store_true",
                        help="削除を実際に実行する (無ければ何もしない)")
    args = parser.parse_args(argv)

    try:
        cutoff = parse_before(args.before)
    except ValueError as exc:
        print("error: {}".format(exc))
        return 2
    cutoff_iso = cutoff.isoformat()

    db_path = Path(args.db).expanduser()
    thumbnail_dir = Path(args.thumbnails).expanduser()
    if not db_path.is_file():
        print("error: events.db が見つかりません: {}".format(db_path))
        return 2

    conn = sqlite3.connect(str(db_path))
    try:
        rows = collect_targets(conn, cutoff_iso)
    finally:
        conn.close()

    thumb_paths = []
    for _row_id, _started_at, thumbnail_path in rows:
        full = resolve_thumbnail(thumbnail_dir, thumbnail_path or "")
        if full is not None:
            thumb_paths.append(full)

    print("cutoff (UTC): {}".format(cutoff_iso))
    print("DB rows to delete: {}".format(len(rows)))
    print("thumbnails to delete: {}".format(len(thumb_paths)))

    if args.dry_run:
        print("dry-run: 何も削除しませんでした。")
        return 0
    if not args.yes:
        print("削除するには --yes を付けて再実行してください。")
        print("(先に --dry-run で件数を確認してください)")
        return 0
    if not rows:
        print("削除対象が無いため何もしませんでした。")
        return 0

    backup = db_path.with_name(
        "events.db.bak-{}".format(datetime.now().strftime("%Y%m%d_%H%M%S")))
    shutil.copy2(db_path, backup)
    print("backup: {}".format(backup))

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DELETE FROM events WHERE started_at < ?",
                     (cutoff_iso,))
        conn.commit()
    finally:
        conn.close()

    deleted_thumbs = 0
    for full in thumb_paths:
        try:
            full.unlink()
            deleted_thumbs += 1
        except OSError:
            continue
    print("deleted DB rows: {}".format(len(rows)))
    print("deleted thumbnails: {}".format(deleted_thumbs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
