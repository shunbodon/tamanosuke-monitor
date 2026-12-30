# たまのすけ見守りシステム v2

## 構成概要

- MediaMTX: カメラ配信の受信・中継
- detector: 見守り対象の検知処理
- FastAPI PWA: 通知・閲覧用のWebアプリ

現行 stream6 は legacy として維持する。新規開発は v2 構成で行う。

## 更新（2026-12-31 その3）

- ゾーンタグ記録: イベント中に重心が入ったゾーンを順序付き・重複なしで
  `events` の `tags` 列（JSON配列、wholeは除く）に記録する
  （既存DBは起動時に自動移行。既存イベントはタグ空）。
  代表ゾーン（`zone` 列）は従来通り維持。
- `/events` にゾーン絞り込みを追加（回し車/おうちの入り口/お水/餌場/
  トイレ/お風呂/お部屋）。代表ゾーン一致だけでなくタグに含むイベントも
  ヒットする。日付絞り込み・ページング・おすすめ順・お気に入りのみと併用可。
  一覧のカードと詳細にタグを日本語の経路表示（🗺 通ったところ: A→B）で表示。
- LINE即時通知と朝まとめに「通ったところ」を反映（タグがある場合のみ）。
- Pi反映の定型化: `~/deploy.sh` 一発で pull＋再起動（詳細は「Pi 反映手順」）。

## 更新（2026-12-31 その2）

- ゾーン配置のpull対策: `/tune` の保存先を Git管理外の
  `detector/zones.local.json` に分離。`git pull` で上書き・競合しない。
  `config.json` は既定値として維持し、ローカルがあれば上書き統合する
  （detector・Web UI 共通）。移行方法は「Pi 反映手順」を参照。
- ゾーン適用の再起動不要化: detector がゾーンファイルの mtime を
  5秒ごとに確認し、変更があれば自動で読み直す。
  `/tune` 保存後の案内も「自動で適用されます」に更新。
- ライブ映像: メイン画面の埋め込みに一本化（専用ページは作らない）。
  ヘッダのリンクは `/#live` へ。画面復帰後の真っ暗対策として
  visibilitychange/pageshow での再接続＋手動の再読み込みボタンを追加。
- お気に入り＋手動削除: events に `favorite` 列を追加
  （既存DBは起動時・更新時に自動移行）。一覧・詳細に ★ 切替と
  🗑 削除ボタン（確認ダイアログ付き）。削除はDB行＋サムネイル＋
  クリップキャッシュを消す。お気に入りはサムネイル自動削除（7日保持）
  の対象外で、クリップキャッシュも自動では消さない。
  一覧に「♥ お気に入りのみ」絞り込みあり。
- 深夜LINE通知抑制＋朝まとめ: 即時通知は深夜0:00〜朝8:00（JST）は送らない
  （`line.quiet_hours` で変更可能、昼間の条件は維持）。
  朝8:00に前日20:00〜当日8:00のスコア上位3件をまとめ送信
  （1日1回・二重送信防止、イベント無し日は `empty: skip/short` で選択）。
  まとめの視聴リンクには `.env` の `APP_BASE_URL` を使う
  （未設定なら `view_url` のみ）。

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
  画面復帰時の再接続・手動の再読み込みボタン付き。
  ヘッダの 📺 リンクもこの埋め込み（`/#live`）を指す）
- `/events` 全体一覧（新しい順 / おすすめ順＝スコア降順、サムネイル付き。
  日付・ゾーン絞り込み・ページ番号・最初/最終ボタン・
  お気に入りのみ絞り込み付き。
  各カードに ★ 切替と 🗑 削除ボタン＋タグの経路表示）
- `/events/{id}` イベント詳細（JST表示・日本語ゾーン名・通ったところ・
  スコア・お気に入り状態。お気に入り切替と削除ボタン付き）
- `/events/{id}/clip` クリップ再生・ダウンロード
  （開始-10秒〜終了+10秒を `cam/*.mp4` から ffmpeg で切り出し、
  セグメント跨ぎ対応・キャッシュあり・Range対応）
- `/tune` ゾーン調整（代表フレームにドラッグで矩形指定→
  `zones.local.json`（Git管理外）保存。
  対象: 回し車/おうちの入り口/お水/餌場/トイレ/お風呂。
  detector が自動で読み直すため再起動は不要）
- 埋め込み映像のURLは `config.json` の `view_url` で変更可能
  （デフォルト `http://shunbopi:8889/cam/`）
- お気に入りのサムネイル・クリップキャッシュは自動削除の対象外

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

定型の反映は `~/deploy.sh` 一発（pull＋app/detector再起動＋起動確認）。

```sh
# 初回だけ: リポジトリの deploy.sh を ~/deploy.sh に配置（シンボリックリンク）
ln -sf ~/tamanosuke-monitor/scripts/deploy.sh ~/deploy.sh
# 以降の更新はこれだけ
~/deploy.sh
# → http://shunbopi:8000/
```

- `~/deploy.sh` の中身は `git pull --ff-only` と
  `sudo systemctl restart tamanosuke-app tamanosuke-detector` と起動確認。
  pull が失敗したら再起動せず終了する（force pull はしない）。
- ゾーンは `zones.local.json`（Git管理外）のため pull で上書き・競合しない。
  移行済みの確認: `/tune` を開いて「現在のゾーン設定: ローカル」と出ればOK。
- `systemd/*.service` の定義を変えた更新の場合のみ、別途手動で反映する。
  今回は定義変更なしのため不要。
  ```sh
  cd ~/tamanosuke-monitor
  sudo cp systemd/tamanosuke-*.service /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl restart tamanosuke-app tamanosuke-detector
  ```
- 初回構築時（依存・サービス未導入時）のみ、別途以下が必要。
  ```sh
  cd ~/tamanosuke-monitor
  python3 -m pip install --user -r app/requirements.txt
  sudo apt install -y ffmpeg
  sudo cp systemd/tamanosuke-*.service /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable --now tamanosuke-app tamanosuke-detector
  ```
- ゾーン保存後の detector 再起動は不要（自動で読み直す）。
- 状態確認: `systemctl status tamanosuke-app tamanosuke-detector`
- ログ: `journalctl -u tamanosuke-app -f`
  （ffmpeg 失敗時は stderr 要点が `tamanosuke.clips` の warning に出る）
- 再起動: `sudo systemctl restart tamanosuke-app`
- 既存の detector / MediaMTX の動作には影響しない
  （events.db は一覧表示では読み取り専用で開く。
  書き込むのはお気に入り・削除操作と `/tune` のゾーン保存のみ）。
- `/tune` で新ゾーンの矩形を実機映像に合わせて調整する
  （初期値は仮置き）。
- 朝まとめの視聴リンクにイベント詳細URLを使う場合は `.env` に
  `APP_BASE_URL=http://shunbopi:8000` を設定する（未設定なら
  `view_url` のみ表示）。変更後は detector の再起動が必要。

### 通知まわりの設定（config.json）

- `line.quiet_hours`: 即時通知を送らない時間帯（JST）。
  既定 `{"start": 0, "end": 8}`。`start == end` で抑制なし。
  昼間の送信条件（15分以内2回以上・1時間クールダウン）は維持。
- `morning_digest`: 朝まとめの設定。
  - `enabled`（既定 true）、`send_hour`（既定 8、JSTの送信時刻）
  - `evening_hour`（既定 20、前日何時からの分を対象にするか）
  - `count`（既定 3、スコア上位から何件載せるか。1〜10）
  - `empty`（既定 "skip"。"short" で短文を送る）
  - 1日1回送信・二重送信防止（`digest_sends` テーブル）。
    極端スコアは記録時点で除外済みのため対象外。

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
