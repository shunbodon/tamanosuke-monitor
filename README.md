# たまのすけ見守りシステム v2

## 構成概要

- MediaMTX: カメラ配信の受信・中継
- detector: 見守り対象の検知処理
- FastAPI PWA: 通知・閲覧用のWebアプリ

現行 stream6 は legacy として維持する。新規開発は v2 構成で行う。

## 更新（2027-01-01 その2）

- 朝まとめの各おすすめにイベント詳細URLを付ける。
  動画番号だけでは確認できないため文面の `#id` 表示はやめ、
  時刻・ゾーン・経路（通ったところ）とURLで案内する。
  URLは `{base}/events/{id}` 形式。`base` は `.env` の
  `APP_BASE_URL` があればそれ、無ければ `config.json` の
  `view_url`（既定 `http://shunbopi:8000/`）を使うため、
  既定では `http://shunbopi:8000/events/{id}` になる。
  `APP_BASE_URL` を使う場合は `view_url` と同じホストにすること。
- 通常通知の深夜抑制・朝まとめの重複防止・危険温度通知の
  深夜例外は維持（判定ロジックの変更なし）。
- Pi反映: `~/deploy.sh`。

## 更新（2027-01-01）

- 危険温度の低温閾値を 21.9℃以下 → 20.0℃以下へ変更
  （`config.json` の `sensor.low_temp`・コード既定値とも。
  本READMEの既定値表記も 20.0 に更新）。
  高温28.0℃以上・補正0.0・深夜0-8時でも送る例外・
  再通知抑制・復帰通知は維持（判定ロジックの変更なし）。
- `/events` に1ページあたり表示件数のプルダウンを追加。
  10件・50件・100件から選べ、初期値は10件。
  件数変更時は1ページ目へ戻り、日付・ゾーン・おすすめ順・
  お気に入り絞り込みは維持する。
  ページ番号・最初・最後のリンクにも選択件数を引き継ぐ。
  選択肢外の値（旧URLの `limit=200` 等）は10件へ戻す。
- Pi反映: `~/deploy.sh`。

## 更新（2026-12-31 その8）

- LINE通知のリンク先を映像単体からメイン画面へ変更。
  映像だけ開いても前後が分からないという指摘のため、
  `view_url` の既定値を `http://shunbopi:8889/cam/` →
  `http://shunbopi:8000/` にした（即時通知・朝まとめ・
  危険温度通知のいずれも同じリンクを使う）。
  メイン画面内の埋め込み映像は従来通り MediaMTX のまま。
  そのため埋め込み元の設定を `live_url` に分離し、
  既定 `http://shunbopi:8889/cam/` は維持した
  （戻し方: `config.json` の `view_url` を前のURLに戻す）。
- 温度補正を外し `sensor.temp_offset` を -1.5 → 0.0 に変更。
  朝の実測では補正前センサーとケージ横温度計の差がほぼ
  無くなっていたため。表示（`/`）・履歴（`/climate`）・
  危険温度判定は補正後（＝生値）で従来通り一貫する。
- 安全側の生値基準を維持するため危険温度閾値を
  低温21.9℃以下・高温28.0℃以上へ変更
  （`sensor.low_temp` / `sensor.high_temp` で変更可、
  コード既定値も同じ）。補正が 0.0 のため設定値＝生値で、
  従来の生値基準（低温21.9℃・高温28.0℃）と一致する。
  差が再び開いた場合の戻し方: 実測の
  （ケージ横温度計 − センサー生値）を `temp_offset` に設定し、
  閾値は「守りたい生値 ＋ 補正値」で設定し直す
  （例: 差が -3.0℃に戻れば `temp_offset: -3.0`、
  `low_temp: 18.9`、`high_temp: 25.0`）。
  変更前に記録済みの行は補正 -1.5 時代の値のため、
  推移グラフに段差が出る（正常）。
  深夜0-8時でも送る例外・通常通知抑制・再通知抑制
  （`resend_hours`）・復帰通知は維持（コード変更なし）。
- Pi反映: `~/deploy.sh`。

## 更新（2026-12-31 その7）

- 温度補正と危険温度閾値を安全側設定へ変更。
  実測ではセンサー生値とケージ横温度計の差が約3℃の日と約0℃の日が
  あり、補正1つでは低温・高温の両方を守れない。
  そのため `sensor.temp_offset` を -3.0 → -1.5（中間）にし、
  閾値を補正後温度で低温20.4℃以下・高温26.5℃以上へ寄せた
  （`sensor.low_temp` / `sensor.high_temp` で変更可）。
  生値では低温21.9℃・高温28.0℃で通知することになり、
  早め通知を許容して遅れを防ぐ。
  表示（`/`）・履歴（`/climate`）・危険温度判定はすべて補正後で一貫
  （変更前記録分との段差は正常）。
  深夜0-8時でも送る例外・再通知抑制（`resend_hours`）・復帰通知は維持。
- Pi反映: `~/deploy.sh`。

## 更新（2026-12-31 その6）

- 昼間色調整: `mediamtx.yml` の `rpiCameraAWBGains` を [1.0, 1.2] →
  [0.95, 1.6] に変更。MediaMTX再起動後の実測でも白い床材の
  青成分が赤の約0.8倍で黄色いため、Rを少し下げ・Bを上げる。
  ゲイン固定のままなので夜間IR映像の安定は保たれる。
  自動AWBには戻さない。戻し方: 該当行を削除すればAWB自動に、
  [1.0, 1.2] に書き換えれば前の色味に戻る
  （詳細は `mediamtx.yml` のコメント）。
- Pi反映: pull後に `sudo systemctl restart tamanosuke-mediamtx` が必要。
  `~/deploy.sh` は app/detector しか再起動しない。

## 更新（2026-12-31 その5）

- 温度補正: `sensor.temp_offset`（初期値 -3.0℃）を追加。
  実測（ケージ横21.2℃に対しセンサー24.2℃）に基づく。
  detector は補正後の温度（生値 ＋ 補正値）を `climate` テーブルに
  記録し、危険温度判定にも同じ補正後を使う。表示（`/`）・履歴
  （`/climate`）・危険温度通知はいずれも補正後で一貫する。
  湿度に補正はかけない。キー欠損の旧設定では 0.0（補正なし）扱い。
  変更前に記録済みの行は補正なしの生値のため、推移グラフに
  段差が出る（正常）。メイン画面には適用中の補正値を表示する。
- 極端スコア除外の閾値を 0.8 → 0.3 に変更
  （`extreme_score_threshold` の初期値・コード既定値とも）。
  実測（たまのすけ最高0.04・電気/人0.4前後）に基づく。
  0.3以上は従来通り、保存・LINE通知の対象外で背景再学習のみ継続。
- 危険温度通知の深夜例外を検証: `quiet_hours` の判定を通らない実装で、
  深夜0-8時でも送られることを確認済み（コード変更なし）。
- 昼間色調整: `mediamtx.yml` の `rpiCameraAWBGains` を [1.0, 1.0] →
  [1.0, 1.2] に変更。黄色みの原因のB不足をBのみ+0.2で抑える
  控えめな値。ゲイン固定のままなので夜間の安定は保たれる。
  形式 [red, blue]・デフォルト [0, 0] = AWB自動は公式リファレンス
  （mediamtx.org の Configuration file reference）で確認済み。
  戻し方: 該当行を削除すればAWB自動に、[1.0, 1.0] に書き換えれば
  前の色味に戻る（詳細は `mediamtx.yml` のコメント）。
- Pi反映: `~/deploy.sh` の後に MediaMTX の再起動が別途必要
  （`sudo systemctl restart tamanosuke-mediamtx`）。
  `deploy.sh` は app/detector しか再起動しない。

## 更新（2026-12-31 その4）

- 温湿度センサー表示: DHT11 をカーネルドライバ方式（IIO）で読み取る。
  配線は +→ピン1(3.3V) / S→ピン7(GPIO4) / -→ピン6(GND)。
  Blinka 版は Segfault の経緯があるため使わない。
  detector が60秒ごと（`sensor.interval_seconds` で変更可）に取得し、
  `events.db` の `climate` テーブルに記録する。
  センサーが読めない環境でもアプリ・detector は落ちず、案内表示になる。
- メイン画面（`/`）の上部に現在の温度・湿度と取得時刻を表示。
  読めない場合はその旨を表示し、更新が止まったらその旨も出す。
- `/climate` に直近24時間の推移ページを追加（簡易グラフ＋一覧）。
  ヘッダに 🌡 リンクあり。危険温度のしきい値を破線で重ねて表示する。
- 危険温度LINE通知: 低温18.9℃以下・高温28.0℃以上で通知
  （`sensor.low_temp` / `sensor.high_temp` で変更可）。
  深夜0:00〜8:00の抑制の対象外で、深夜でも送る。
  同じ警告は3時間（`sensor.resend_hours` で変更可）再送しない。
  正常域に戻ったら復帰通知を1回送る。文面は柔らかく、現在の温度と
  視聴リンク付き（`APP_BASE_URL` 設定時は推移ページのリンクも付く）。
- Pi反映手順に dtoverlay の確認方法を追加（後述）。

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
- Web UI: クリップのダウンロード名をイベント開始（JST）＋ゾーン入りに変更
  （例 `tamanosuke_2026-12-31_0207_wheel.mp4`）。
  再生は `inline`・ダウンロードは `attachment` で `Content-Disposition` を分け、
  Range 対応の再生は維持。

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

- `/` メイン画面（上部に現在の温湿度＋取得時刻、ライブ映像の埋め込み＋
  直近10件のイベント。画面復帰時の再接続・手動の再読み込みボタン付き。
  ヘッダの 📺 リンクもこの埋め込み（`/#live`）を指す）
- `/climate` 温湿度の直近24時間推移（簡易グラフ＋一覧。ヘッダの 🌡 からも開ける）
- `/events` 全体一覧（新しい順 / おすすめ順＝スコア降順、サムネイル付き。
  日付・ゾーン絞り込み・ページ番号・最初/最終ボタン・
  お気に入りのみ絞り込み・表示件数切替（10/50/100件、初期値10件）付き。
  各カードに ★ 切替と 🗑 削除ボタン＋タグの経路表示）
- `/events/{id}` イベント詳細（JST表示・日本語ゾーン名・通ったところ・
  スコア・お気に入り状態。お気に入り切替と削除ボタン付き）
- `/events/{id}/clip` クリップ再生・ダウンロード
  （開始-10秒〜終了+10秒を `cam/*.mp4` から ffmpeg で切り出し、
  セグメント跨ぎ対応・キャッシュあり・Range対応。
  ダウンロード名は `tamanosuke_YYYY-MM-DD_HHMM_ゾーン.mp4`
  のようにイベント開始JST＋ゾーン入り）
- `/tune` ゾーン調整（代表フレームにドラッグで矩形指定→
  `zones.local.json`（Git管理外）保存。
  対象: 回し車/おうちの入り口/お水/餌場/トイレ/お風呂。
  detector が自動で読み直すため再起動は不要）
- 埋め込み映像のURLは `config.json` の `live_url` で変更可能
  （デフォルト `http://shunbopi:8889/cam/`）。
  LINE通知の視聴リンクは `view_url`
  （デフォルト `http://shunbopi:8000/` のメイン画面）で別管理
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
- 朝まとめは各おすすめにイベント詳細URL（`{base}/events/{id}`）を付ける。
  `base` は `.env` の `APP_BASE_URL` があればそれ、無ければ
  `config.json` の `view_url`（既定 `http://shunbopi:8000/`）。
  `APP_BASE_URL` を使う場合は `view_url` と同じホストにすること。
  変更後は detector の再起動が必要。
  危険温度通知の推移ページリンクにも同じ値を使う。

### 温湿度センサー（DHT11）の確認

配線（確定済み）: +→ピン1(3.3V) / S→ピン7(GPIO4) / -→ピン6(GND)。
読み取りはカーネルドライバ方式（Blinka は使わない）。

```sh
# 1. dtoverlay の確認。無ければ追記して再起動
grep '^dtoverlay=dht11,gpiopin=4' /boot/firmware/config.txt \
  || echo 'dtoverlay=dht11,gpiopin=4' | sudo tee -a /boot/firmware/config.txt
# 追記した場合のみ再起動
sudo reboot
# 2. ドライバが出す値の確認（ミリ単位。25000 → 25.0℃ の意味）
grep -H . /sys/bus/iio/devices/iio:device*/name
cat /sys/bus/iio/devices/iio:device*/in_temp_input \
    /sys/bus/iio/devices/iio:device*/in_humidityrelative_input
# 3. アプリ表示の確認
# → http://shunbopi:8000/ の上部に温度・湿度・取得時刻が出ればOK。
#    出ない場合は detector のログを確認
journalctl -u tamanosuke-detector --since '10 min ago' | grep -i climate
```

- `name` に `dht11` が無い、値ファイルが無い場合は配線・dtoverlay・
  再起動のし忘れを疑う。センサーが読めなくてもアプリ・detector は
  落ちず、案内表示とログ（`climate sensor unreadable`）になる。
- `config.json` の `sensor` で取得間隔・しきい値・再送間隔を変えられる
  （詳細は「通知まわりの設定」）。Pi 側で `config.json` を直接編集して
  いると `~/deploy.sh` の pull が失敗することがある。その場合は差分を
  退避してから pull し、`sensor` の項目を手で足して detector を再起動する。

### 通知まわりの設定（config.json）

- `line.quiet_hours`: 即時通知を送らない時間帯（JST）。
  既定 `{"start": 0, "end": 8}`。`start == end` で抑制なし。
  昼間の送信条件（15分以内2回以上・1時間クールダウン）は維持。
  危険温度通知はこの抑制の対象外（深夜でも送る）。
- `morning_digest`: 朝まとめの設定。
  - `enabled`（既定 true）、`send_hour`（既定 8、JSTの送信時刻）
  - `evening_hour`（既定 20、前日何時からの分を対象にするか）
  - `count`（既定 3、スコア上位から何件載せるか。1〜10）
  - `empty`（既定 "skip"。"short" で短文を送る）
  - 1日1回送信・二重送信防止（`digest_sends` テーブル）。
    極端スコアは記録時点で除外済みのため対象外。
- `sensor`: 温湿度センサーと危険温度通知の設定。
  - `enabled`（既定 true）、`interval_seconds`（既定 60。10秒未満は10秒扱い）
  - `temp_offset`（初期値 0.0。補正後の温度 ＝ 生値 ＋ この値。
    記録・表示・履歴・危険温度判定はすべて補正後で一貫する。
    キー欠損時は 0.0 扱い。
    朝の実測で補正前センサーとケージ横温度計の差がほぼ無くなった
    ため補正なし。差が再び開いたら（温度計 − 生値）を設定し直す）
  - `low_temp`（既定 20.0。この温度以下で低温通知）、
    `high_temp`（既定 28.0。この温度以上で高温通知）。
    判定には補正後の温度を使う。
    補正 0.0 のため設定値＝生値。
  - `resend_hours`（既定 3。同じ警告の再送を抑える時間）
  - 復帰通知は正常域に戻ったときに1回だけ送る。
    送信記録は `climate_alerts` テーブル（二重送信防止用）。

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
