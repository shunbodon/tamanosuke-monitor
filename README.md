# たまのすけ見守りシステム v2

## 構成概要

- MediaMTX: カメラ配信の受信・中継
- detector: 見守り対象の検知処理
- FastAPI PWA: 通知・閲覧用のWebアプリ

現行 stream6 は legacy として維持する。新規開発は v2 構成で行う。

## 更新（2026-12-31）

- Web UI: `/` をメイン画面化（ライブ映像の埋め込み＋直近イベント）。
  全体一覧は `/events` に分離し、日付絞り込み（カレンダー入力）・
  ページ番号表示（最初/最終へ飛ぶボタン付き）・おすすめ順切替あり。
- Web UI: クリップ再生を修正。Range 対応（スマホの部分読み込み再生可）、
  `+faststart` 付与、ダウンロードは従来通り。
- Web UI: ffmpeg 切り出し失敗を修正。原因は一時ファイルの拡張子
  `.mp4.tmp` で出力形式を判別できなかったこと
  （`Error opening output files: Invalid argument`）。
  一時ファイルも `.mp4` にし、失敗時は stderr 要点をログに残す。
- ゾーン追加: 餌場（food）・トイレ（toilet）・お風呂（bath）。
  `/tune`・`config.json`・detector のゾーン判定・LINE日本語名に対応。
  既存ゾーン（whole/wheel/house_entrance/water）は維持。
- 古いイベント削除スクリプト `scripts/prune_events.py` を追加
  （`--dry-run` で件数確認、実行時は events.db をバックアップ）。
  使い方は後述。

## 更新（2026-12-30）

- カメラ: `mediamtx.yml` の cam パスに `rpiCameraAWBGains: [1.0, 1.0]` を追加し、
  IRモードでの青⇔紫の揺れ（AWBのハンチング）を抑える。
  露出は昼夜対応のため自動のまま。
- detector: 極端スコア（`extreme_score_threshold`、デフォルト0.8）以上の検知を
  明かりの変化として除外（イベント記録・サムネイル保存・LINE通知なし。
  背景再学習は継続）。
- detector: LINE通知文を柔らかい文面にし、ゾーン名の日本語表示＋視聴リンク付きに
  （リンクは `view_url` で変更可能。送信条件は変更なし）。

## Web UI（app/）

FastAPI 製の閲覧・調整用 Web UI。Pi でも軽く動くよう依存は
`fastapi` + `uvicorn` のみ。ポート 8000。

- `/` メイン画面（ライブ映像の埋め込み＋直近10件のイベント。
  映像が出ない場合はライブ映像ページへのリンクあり）
- `/events` 全体一覧（新しい順 / おすすめ順＝スコア降順、サムネイル付き。
  日付絞り込み・ページ番号・最初/最終ボタン付き）
- `/events/{id}` イベント詳細（JST表示・日本語ゾーン名・スコア）
- `/events/{id}/clip` クリップ再生・ダウンロード
  （開始-10秒〜終了+10秒を `cam/*.mp4` から ffmpeg で切り出し、
  セグメント跨ぎ対応・キャッシュあり・Range対応）
- `/tune` ゾーン調整（代表フレームにドラッグで矩形指定→ `config.json` 保存。
  対象: 回し車/おうちの入り口/お水/餌場/トイレ/お風呂。
  保存後は detector 再起動が必要。自動再起動はしない）
- ヘッダにライブ映像リンク（`http://shunbopi:8889/cam/`、
  `config.json` の `view_url` で変更可能）

### 起動方法（開発）

```sh
cd tamanosuke-monitor
pip install -r app/requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
# → http://localhost:8000/
```

クリップ切り出しと RTSP からの代表フレーム取得には ffmpeg が必要。
無い環境では該当機能のみエラー表示になる（一覧・サムネイルは動く）。

### Pi 反映手順

```sh
cd ~/tamanosuke-monitor
# detector/config.json を /tune 等で調整済みの場合は先に退避する
# （pull 後に新ゾーン座標を手動マージ or /tune で再調整）
cp detector/config.json /tmp/config.json.bak
git pull --ff-only
python3 -m pip install --user -r app/requirements.txt
sudo apt install -y ffmpeg
sudo cp systemd/tamanosuke-app.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tamanosuke-app
# 新ゾーン (food/toilet/bath) を detector に反映するため再起動
sudo systemctl restart tamanosuke-detector
# → http://shunbopi:8000/
```

- 状態確認: `systemctl status tamanosuke-app`
- ログ: `journalctl -u tamanosuke-app -f`
  （ffmpeg 失敗時は stderr 要点が `tamanosuke.clips` の warning に出る）
- 再起動: `sudo systemctl restart tamanosuke-app`
- ゾーン保存後の detector 再起動:
  `sudo systemctl restart tamanosuke-detector`
- 既存の detector / MediaMTX の動作には影響しない
  （events.db は読み取り専用で開く。設定変更はゾーン保存時のみ）。
- `/tune` で新ゾーンの矩形を実機映像に合わせて調整する
  （初期値は仮置き）。

### 古いイベントの削除（prune）

アーム設置前の不要イベント等を指定日時でまとめて消す。
削除実行は必ずユーザーが件数確認してから行う。

```sh
cd ~/tamanosuke-monitor
# 1. 件数だけ確認（何も削除しない）
python3 scripts/prune_events.py --before "2026-12-30 21:44" --dry-run
# 2. 実行（events.db のバックアップを取ってから削除）
python3 scripts/prune_events.py --before "2026-12-30 21:44" --yes
```

- `--before` にタイムゾーンが無ければ JST とみなす。
- 削除対象: 指定日時より前の events.db 行＋対応サムネイル。
  録画セグメント（`cam/`）やクリップキャッシュ（`app/clips/`）は消さない。
- バックアップは `detector/events.db.bak-YYYYMMDD_HHMMSS` に作られる。
- detector 書き込み中の可能性があるため、実行前に detector 停止を推奨
  （`sudo systemctl stop tamanosuke-detector`。終わったら start）。

## 将来方針（PWA実装時）

- スマホ再生時はYouTubeのように部分読み込み（Range再生・HLS対応）する。
- 動画一覧は検知スコアの大きい順など、おすすめが分かる並びをデフォルトにする。
- カメラアーム固定後の画角を基準にデジタルズーム位置を較正する。

## Sprint 0

（雛形）

## Sprint 1

（雛形）

## Sprint 2

（雛形）

## Sprint 3

（雛形）

## Sprint 4

（雛形）

## Sprint 5

（雛形）
