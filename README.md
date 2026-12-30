# たまのすけ見守りシステム v2

## 構成概要

- MediaMTX: カメラ配信の受信・中継
- detector: 見守り対象の検知処理
- FastAPI PWA: 通知・閲覧用のWebアプリ

現行 stream6 は legacy として維持する。新規開発は v2 構成で行う。

## 更新（2026-12-30）

- カメラ: `mediamtx.yml` の cam パスに `rpiCameraAWBGains: [1.0, 1.0]` を追加し、
  IRモードでの青⇔紫の揺れ（AWBのハンチング）を抑える。
  露出は昼夜対応のため自動のまま。
- detector: 極端スコア（`extreme_score_threshold`、デフォルト0.8）以上の検知を
  明かりの変化として除外（イベント記録・サムネイル保存・LINE通知なし。
  背景再学習は継続）。
- detector: LINE通知文を柔らかい文面にし、ゾーン名の日本語表示＋視聴リンク付きに
  （リンクは `view_url` で変更可能。送信条件は変更なし）。

## Web UI（app/・前半）

FastAPI 製の閲覧・調整用 Web UI。Pi でも軽く動くよう依存は
`fastapi` + `uvicorn` のみ。ポート 8000。

- `/` イベント一覧（新しい順 / おすすめ順＝スコア降順、サムネイル付き）
- `/events/{id}` イベント詳細（JST表示・日本語ゾーン名・スコア）
- `/events/{id}/clip` クリップ再生・ダウンロード
  （開始-10秒〜終了+10秒を `cam/*.mp4` から ffmpeg で切り出し、
  セグメント跨ぎ対応・キャッシュあり）
- `/tune` ゾーン調整（代表フレームにドラッグで矩形指定→ `config.json` 保存。
  保存後は detector 再起動が必要。自動再起動はしない）
- トップにライブ映像リンク（`http://shunbopi:8889/cam/`、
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
git pull --ff-only
python3 -m pip install --user -r app/requirements.txt
sudo apt install -y ffmpeg
sudo cp systemd/tamanosuke-app.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tamanosuke-app
# → http://shunbopi:8000/
```

- 状態確認: `systemctl status tamanosuke-app`
- ログ: `journalctl -u tamanosuke-app -f`
- 再起動: `sudo systemctl restart tamanosuke-app`
- ゾーン保存後の detector 再起動:
  `sudo systemctl restart tamanosuke-detector`
- 既存の detector / MediaMTX の動作には影響しない
  （events.db は読み取り専用で開く。設定変更はゾーン保存時のみ）。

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
