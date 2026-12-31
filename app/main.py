"""たまのすけ見守り Web UI。

- / : メイン画面 (温湿度 + ライブ映像 + 直近イベント)
- /climate : 温湿度の24時間推移 (グラフ + 一覧)
- /events : 全体一覧 (日付・ゾーン・お気に入り絞り込み、
  新しい順 / おすすめ順・ページング・表示件数切替)
- /events/{id} : イベント詳細 + クリップ再生・ダウンロード
- /events/{id}/clip : クリップ配信 (なければ生成してキャッシュ、Range対応、
  ダウンロードは開始JST+ゾーン入りのファイル名)
- /thumbnails/{name} : サムネイル配信
- /events/{id}/favorite : お気に入り切替 (POST)
- /events/{id}/delete : イベント削除 (POST、DB・サムネイル・クリップ)
- /tune : ゾーン調整 (ドラッグで矩形指定・zones.local.json 保存、自動適用)

起動: python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

import html
import logging
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from . import clips
from .clips import ClipError
from .store import (
    DEFAULT_RTSP_URL,
    JST,
    SORT_SCORE,
    TUNEABLE_ZONES,
    ZONE_FILTER_ORDER,
    climate_history,
    clip_download_filename,
    clip_margins,
    count_events,
    delete_event_row,
    event_thumbnail,
    format_jst,
    format_tags_ja,
    get_event,
    has_local_zones,
    jst_day_utc_range,
    latest_climate,
    latest_thumbnail,
    list_events,
    live_url,
    load_config,
    normalize_zone_filter,
    open_db,
    open_db_writable,
    parse_time,
    record_dir,
    resolve_thumbnail,
    row_tags,
    save_zones,
    sensor_interval_seconds,
    sensor_temp_offset,
    sensor_thresholds,
    set_favorite,
    thumbnail_media_type,
    view_url,
    zone_display_name,
)

logger = logging.getLogger("tamanosuke.app")

# メイン画面に並べる直近イベントの件数。
RECENT_EVENT_COUNT = 10
# /events の1ページあたり表示件数の選択肢と初期値。不正値は初期値へ戻す。
EVENTS_LIMIT_OPTIONS = (10, 50, 100)
DEFAULT_EVENTS_LIMIT = 10
# 日付入力のプレースホルダー用。実値はクエリから受ける。
DATE_QUERY_PARAM = "day"

app = FastAPI(title="tamanosuke-monitor", docs_url=None, redoc_url=None)

APP_CSS = """
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, sans-serif; background: #f4f1ea;
  color: #333; line-height: 1.6; }
.top { background: #4a3728; color: #fff; }
.top-inner { max-width: 760px; margin: 0 auto; padding: 10px 12px;
  display: flex; align-items: center; justify-content: space-between;
  flex-wrap: wrap; gap: 8px; }
.brand { color: #fff; text-decoration: none; font-weight: bold; font-size: 18px; }
nav a { color: #ffe9c9; text-decoration: none; margin-left: 12px; font-size: 14px; }
nav a.live { background: #c0392b; color: #fff; padding: 4px 10px;
  border-radius: 12px; font-weight: bold; }
main { max-width: 760px; margin: 0 auto; padding: 12px; }
footer { max-width: 760px; margin: 0 auto; padding: 0 12px 24px;
  color: #888; font-size: 12px; }
.toolbar { display: flex; justify-content: space-between; align-items: center;
  flex-wrap: wrap; gap: 8px; margin: 8px 0 12px; }
.sort a { display: inline-block; padding: 6px 12px; margin-right: 6px;
  border: 1px solid #c9bda9; border-radius: 16px; text-decoration: none;
  color: #4a3728; background: #fff; font-size: 14px; }
.sort a.current { background: #4a3728; color: #fff; }
.count { color: #888; font-size: 13px; }
.card { display: flex; gap: 12px; background: #fff; border-radius: 8px;
  padding: 10px; margin-bottom: 10px; text-decoration: none; color: inherit;
  border: 1px solid #e3dccf; align-items: center; }
.card-main { display: flex; gap: 12px; align-items: center; flex: 1;
  min-width: 0; text-decoration: none; color: inherit; }
.card-actions { display: flex; flex-direction: column; gap: 6px;
  flex-shrink: 0; }
.icon-btn { border: 1px solid #c9bda9; background: #fff; border-radius: 8px;
  font-size: 18px; padding: 4px 10px; cursor: pointer; line-height: 1.4; }
.icon-btn.fav-on { color: #e6a817; border-color: #e6a817; background: #fff8e6; }
.icon-btn.danger { color: #c0392b; }
.detail-actions { display: flex; gap: 8px; margin: 12px 0; flex-wrap: wrap; }
.live-head { display: flex; justify-content: space-between; align-items: center;
  flex-wrap: wrap; gap: 8px; }
.live-head h1 { margin: 8px 0; }
.card img { width: 160px; height: 90px; object-fit: cover; border-radius: 6px;
  background: #222; flex-shrink: 0; }
.no-thumb { width: 160px; height: 90px; border-radius: 6px; background: #ddd;
  color: #888; font-size: 12px; display: flex; align-items: center;
  justify-content: center; flex-shrink: 0; text-align: center; }
.card .time { font-weight: bold; }
.card .meta { font-size: 14px; color: #666; }
.card .score { font-size: 13px; color: #a06a2c; }
.pager { display: flex; justify-content: space-between; margin: 16px 0; }
.pager a { padding: 8px 16px; background: #fff; border: 1px solid #c9bda9;
  border-radius: 8px; text-decoration: none; color: #4a3728; }
.pages { display: flex; gap: 6px; flex-wrap: wrap; align-items: center;
  justify-content: center; margin: 12px 0; }
.pages a, .pages span.cur { padding: 6px 12px; border-radius: 8px;
  text-decoration: none; font-size: 14px; }
.pages a { background: #fff; border: 1px solid #c9bda9; color: #4a3728; }
.pages span.cur { background: #4a3728; color: #fff; font-weight: bold; }
.pages span.gap { color: #888; }
.live-frame { background: #000; border-radius: 8px; overflow: hidden; }
.live-frame iframe { display: block; width: 100%; height: 420px; border: 0;
  background: #000; }
.live-fallback { font-size: 14px; margin: 8px 0 0; }
.section-head { display: flex; justify-content: space-between;
  align-items: baseline; flex-wrap: wrap; gap: 8px; margin-top: 20px; }
.section-head a.more { font-size: 14px; color: #4a3728; }
.filter { display: flex; gap: 8px; align-items: center; flex-wrap: wrap;
  background: #fff; border: 1px solid #e3dccf; border-radius: 8px;
  padding: 8px 12px; margin: 8px 0 12px; font-size: 14px; }
.filter input[type="date"] { font-size: 15px; padding: 6px 8px;
  border: 1px solid #c9bda9; border-radius: 8px; }
.filter select { font-size: 15px; padding: 6px 8px;
  border: 1px solid #c9bda9; border-radius: 8px; background: #fff; }
.filter .btn { padding: 6px 14px; font-size: 14px; }
.filter a.clear { color: #4a3728; }
.per-page { display: flex; gap: 6px; align-items: center; font-size: 14px;
  color: #555; margin: 0; }
.per-page select { font-size: 15px; padding: 6px 8px;
  border: 1px solid #c9bda9; border-radius: 8px; background: #fff; }
img.hero { width: 100%; border-radius: 8px; background: #222; }
dl.facts { background: #fff; border: 1px solid #e3dccf; border-radius: 8px;
  padding: 10px 14px; }
dl.facts dt { font-size: 12px; color: #888; }
dl.facts dd { margin: 0 0 8px; font-size: 16px; }
.clip video { width: 100%; border-radius: 8px; background: #000; }
.btn { display: inline-block; padding: 10px 18px; background: #4a3728;
  color: #fff; border: none; border-radius: 8px; font-size: 15px;
  text-decoration: none; cursor: pointer; }
.btn.secondary { background: #fff; color: #4a3728; border: 1px solid #c9bda9; }
.notice { background: #fff8e6; border: 1px solid #e0c97a; border-radius: 8px;
  padding: 10px 14px; margin: 12px 0; }
.notice.error { background: #fdecea; border-color: #d98c8c; }
.notice.ok { background: #e9f7ee; border-color: #8cc79b; }
.back { display: inline-block; margin: 8px 0; color: #4a3728; }
.frame-box { position: relative; max-width: 640px; background: #111;
  border-radius: 8px; overflow: hidden; }
.frame-box img { display: block; width: 100%; height: auto; }
.overlay { position: absolute; inset: 0; touch-action: none; cursor: crosshair; }
.zone-box { position: absolute; border: 2px solid; box-sizing: border-box;
  pointer-events: none; }
.zone-box.active { border-width: 3px; }
.zone-box span { position: absolute; top: -22px; left: 0; font-size: 12px;
  background: rgba(0,0,0,.65); color: #fff; padding: 1px 6px;
  border-radius: 4px; white-space: nowrap; }
.zone-box.fixed { border-style: dashed; opacity: .7; }
.zone-tabs { display: flex; gap: 8px; margin: 12px 0; flex-wrap: wrap; }
.zone-tabs button { padding: 10px 14px; border-radius: 8px; font-size: 15px;
  border: 2px solid #c9bda9; background: #fff; cursor: pointer; }
.zone-tabs button.active { border-color: currentColor; font-weight: bold; }
.zone-values { font-size: 13px; color: #555; padding-left: 20px; }
.hint { font-size: 14px; color: #555; }
.frame-placeholder { padding: 40px 16px; text-align: center; color: #ccc; }
.climate { background: #fff; border: 1px solid #e3dccf; border-radius: 8px;
  padding: 10px 14px; margin: 8px 0 12px; font-size: 15px; }
.climate strong { font-size: 22px; }
.climate-badge { font-size: 14px; }
.climate-when { font-size: 13px; color: #888; }
.climate a { color: #4a3728; }
.climate-graph { width: 100%; height: auto; background: #fff;
  border: 1px solid #e3dccf; border-radius: 8px; }
table.climate-log { width: 100%; border-collapse: collapse; font-size: 14px;
  background: #fff; margin-top: 12px; }
table.climate-log th, table.climate-log td {
  border: 1px solid #e3dccf; padding: 4px 8px; text-align: right; }
table.climate-log th:first-child, table.climate-log td:first-child {
  text-align: left; }
@media (max-width: 520px) {
  .card img, .no-thumb { width: 120px; height: 68px; }
  nav a { margin-left: 8px; }
  .live-frame iframe { height: 260px; }
}
"""


def layout(title: str, body: str, live_url: str) -> str:
    # ライブ映像はメイン画面の埋め込みに一本化。ヘッダのリンクは /#live へ。
    # live_url 引数は互換のため残している (埋め込み元URLは各画面で使う)。
    return (
        "<!DOCTYPE html>\n<html lang=\"ja\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>" + html.escape(title) + " - たまのすけ見守り</title>\n"
        "<style>\n" + APP_CSS + "\n</style>\n</head>\n<body>\n"
        "<header class=\"top\"><div class=\"top-inner\">"
        "<a class=\"brand\" href=\"/\">🐹 たまのすけ見守り</a>"
        "<nav><a href=\"/events\">一覧</a><a href=\"/climate\">🌡 温度</a>"
        "<a href=\"/tune\">ゾーン調整</a>"
        "<a class=\"live\" href=\"/#live\">"
        "📺 ライブ映像</a></nav>"
        "</div></header>\n<main>\n" + body + "\n</main>\n"
        "<footer><p>録画・検知とは独立に動作します。"
        "ゾーン保存は detector が自動で読み直します (再起動は不要です)。</p></footer>\n"
        "</body>\n</html>"
    )


def error_page(title: str, message: str, live_url: str) -> str:
    body = (
        "<h1>" + html.escape(title) + "</h1>\n"
        "<div class=\"notice error\">" + html.escape(message) + "</div>\n"
        "<p><a class=\"back\" href=\"/events\">← 一覧に戻る</a></p>"
    )
    return layout(title, body, live_url)


def _load_config_for_page():
    """(config, None) か (None, エラーメッセージ) を返す。"""
    try:
        return load_config(), None
    except FileNotFoundError:
        return None, "config.json が見つかりません。detector の設定を確認してください。"
    except (OSError, ValueError):
        return None, "config.json を読めませんでした。"


def favorite_action_html(event_id: int, is_favorite: bool, next_url: str,
                           big: bool = False) -> str:
    """お気に入り切替フォーム。big=True は詳細画面用の大きなボタン。"""
    if big:
        label = "⭐ お気に入り解除" if is_favorite else "☆ お気に入りに追加"
        cls = "btn secondary" if is_favorite else "btn"
        return (
            "<form method=\"post\" action=\"/events/{}/favorite\">"
            "<input type=\"hidden\" name=\"value\" value=\"{}\">"
            "<input type=\"hidden\" name=\"next\" value=\"{}\">"
            "<button class=\"{}\" type=\"submit\">{}</button>"
            "</form>"
        ).format(event_id, 0 if is_favorite else 1,
                 html.escape(next_url, quote=True), cls, label)
    star = "★" if is_favorite else "☆"
    cls = "icon-btn fav-on" if is_favorite else "icon-btn"
    title = "お気に入り解除" if is_favorite else "お気に入りに追加"
    return (
        "<form method=\"post\" action=\"/events/{}/favorite\">"
        "<input type=\"hidden\" name=\"value\" value=\"{}\">"
        "<input type=\"hidden\" name=\"next\" value=\"{}\">"
        "<button class=\"{}\" type=\"submit\" title=\"{}\">{}</button>"
        "</form>"
    ).format(event_id, 0 if is_favorite else 1,
             html.escape(next_url, quote=True), cls, title, star)


def delete_action_html(event_id: int, next_url: str, big: bool = False) -> str:
    """削除フォーム。確認ダイアログ付き。big=True は詳細画面用。"""
    confirm = ("このイベントを削除しますか？"
               " (DB・サムネイル・クリップを削除)")
    if big:
        return (
            "<form method=\"post\" action=\"/events/{}/delete\" "
            "onsubmit=\"return confirm('{}');\">"
            "<input type=\"hidden\" name=\"next\" value=\"{}\">"
            "<button class=\"btn secondary\" type=\"submit\">"
            "🗑 削除</button>"
            "</form>"
        ).format(event_id, confirm, html.escape(next_url, quote=True))
    return (
        "<form method=\"post\" action=\"/events/{}/delete\" "
        "onsubmit=\"return confirm('{}');\">"
        "<input type=\"hidden\" name=\"next\" value=\"{}\">"
        "<button class=\"icon-btn danger\" type=\"submit\" "
        "title=\"削除\">🗑</button>"
        "</form>"
    ).format(event_id, confirm, html.escape(next_url, quote=True))


def event_card_html(config: dict, row: dict, next_url: str) -> str:
    thumb = event_thumbnail(config, row["thumbnail_path"])
    if thumb is not None:
        img = "<img src=\"/thumbnails/{}\" alt=\"サムネイル\" loading=\"lazy\">".format(
            quote(thumb.name))
    else:
        img = "<div class=\"no-thumb\">サムネイルなし<br>(保持期間切れ等)</div>"
    event_id = int(row["id"])
    is_favorite = bool(row.get("favorite", 0))
    star = " ★" if is_favorite else ""
    tags = row_tags(row)
    route_html = ""
    if tags:
        route_html = ("<div class=\"meta\">🗺 通ったところ: {}</div>".format(
            html.escape(format_tags_ja(tags))))
    return (
        "<div class=\"card\">"
        "<a class=\"card-main\" href=\"/events/{}\">".format(event_id)
        + img
        + "<div><div class=\"time\">{}{}</div>".format(
            html.escape(format_jst(row["started_at"])), star)
        + "<div class=\"meta\">{} ({})</div>".format(
            html.escape(zone_display_name(row["zone"])),
            html.escape(str(row["zone"])))
        + route_html
        + "<div class=\"score\">スコア {:.2f}</div>".format(float(row["score"]))
        + "</div></a>"
        + "<div class=\"card-actions\">"
        + favorite_action_html(event_id, is_favorite, next_url)
        + delete_action_html(event_id, next_url)
        + "</div></div>"
    )


LIVE_JS = """
(function() {
  var frame = document.getElementById("liveFrame");
  if (!frame) return;
  var src = frame.getAttribute("data-src") || frame.src;
  var hiddenAt = 0;
  function reconnect() {
    // 画面復帰後の真っ暗対策: iframe を張り直して再初期化する。
    frame.src = "about:blank";
    window.setTimeout(function() { frame.src = src; }, 150);
  }
  var reloadBtn = document.getElementById("liveReload");
  if (reloadBtn) reloadBtn.addEventListener("click", reconnect);
  document.addEventListener("visibilitychange", function() {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    // 短い切り替えでのちらつきを避け、5秒以上離れたら再接続する。
    if (Date.now() - hiddenAt > 5000) reconnect();
  });
  window.addEventListener("pageshow", function(e) {
    if (e.persisted) reconnect();
  });
})();
"""


def climate_panel_html(config: dict, climate) -> str:
    """メイン画面上部の温湿度パネル。読めない場合はその旨を表示する。"""
    if not climate:
        return (
            "<div class=\"notice\">🌡 温湿度センサーのデータがありません。"
            "detector が取得できていない可能性があります"
            " (配線・dtoverlay の設定を確認してください)。</div>"
        )
    try:
        temp = float(climate["temperature"])
    except (TypeError, ValueError, KeyError):
        return (
            "<div class=\"notice\">🌡 温湿度センサーの値を"
            "読めませんでした。</div>"
        )
    hum_text = ""
    if climate.get("humidity") is not None:
        try:
            hum_text = "・湿度 {:.0f}%".format(float(climate["humidity"]))
        except (TypeError, ValueError):
            hum_text = ""
    low, high = sensor_thresholds(config)
    if temp <= low:
        badge = "🥶 寒いかも"
    elif temp >= high:
        badge = "🥵 暑いかも"
    else:
        badge = "😊 快適"
    try:
        age = (datetime.now(timezone.utc)
               - parse_time(climate["measured_at"])).total_seconds()
        when = format_jst(climate["measured_at"])
    except (TypeError, ValueError, KeyError):
        age = None
        when = "時刻不明"
    stale_note = ""
    stale_after = max(180, sensor_interval_seconds(config) * 3)
    if age is not None and age > stale_after:
        stale_note = "（更新が止まっています）"
    offset_note = ""
    offset = sensor_temp_offset(config)
    if offset != 0:
        offset_note = "（センサー補正 {:+.1f}℃適用済み）".format(offset)
    return (
        "<div class=\"climate\">🌡 お部屋の温度 "
        "<strong>{:.1f}℃</strong>{} "
        "<span class=\"climate-badge\">{}</span><br>".format(
            temp, html.escape(hum_text), badge)
        + "<span class=\"climate-when\">{} 現在{}{}</span> ".format(
            html.escape(when), html.escape(stale_note),
            html.escape(offset_note))
        + "<a href=\"/climate\">24時間の推移 →</a></div>"
    )


def home_html(config: dict, rows, total: int, climate=None) -> str:
    live = live_url(config)
    live_escaped = html.escape(live, quote=True)
    parts = [
        climate_panel_html(config, climate),
        "<div class=\"live-head\"><h1 id=\"live\">📺 ライブ映像</h1>"
        "<button id=\"liveReload\" class=\"btn secondary\" type=\"button\">"
        "↻ 再読み込み</button></div>",
        "<div class=\"live-frame\">"
        "<iframe id=\"liveFrame\" src=\"" + live_escaped + "\" "
        "data-src=\"" + live_escaped + "\" title=\"ライブ映像\" "
        "allow=\"autoplay; fullscreen\"></iframe></div>",
        "<p class=\"live-fallback\">映像が出ない場合は「再読み込み」を押すか、"
        "<a href=\"" + live_escaped + "\">直接開く</a>。</p>",
        "<script>\n" + LIVE_JS + "\n</script>",
        "<div class=\"section-head\"><h2>🕒 直近のイベント</h2>"
        "<a class=\"more\" href=\"/events\">全体一覧 → (全 {} 件)</a></div>".format(total),
    ]
    if not rows and total == 0:
        parts.append(
            "<div class=\"notice\">まだイベントがありません。"
            "detector が稼働しているか確認してください。</div>"
        )
    for row in rows:
        parts.append(event_card_html(config, row, "/"))
    return layout("メイン", "\n".join(parts), live)


@app.get("/", response_class=HTMLResponse)
def index():
    config, err = _load_config_for_page()
    if err is not None:
        return HTMLResponse(
            layout("メイン",
                   "<div class=\"notice error\">" + html.escape(err) + "</div>",
                   "http://shunbopi:8000/"),
            status_code=500,
        )
    try:
        conn = open_db(config)
    except sqlite3.Error:
        return HTMLResponse(
            error_page("メイン",
                       "events.db を開けませんでした。"
                       "detector が稼働しているか確認してください。",
                       view_url(config)),
            status_code=500,
        )
    try:
        total = count_events(conn)
        rows = [dict(row) for row in list_events(
            conn, "new", RECENT_EVENT_COUNT, 0)]
        # 温湿度は読めなくてもメイン画面を落とさない (パネル側で案内表示)。
        climate = latest_climate(conn)
    except (sqlite3.Error, ValueError):
        return HTMLResponse(
            error_page("メイン", "イベントの読み込みに失敗しました。",
                       view_url(config)),
            status_code=500,
        )
    finally:
        conn.close()
    return home_html(config, rows, total, climate)


# 推移グラフに描く最大点数と一覧に載せる最新件数。
CLIMATE_GRAPH_POINTS = 160
CLIMATE_TABLE_ROWS = 48
CLIMATE_WINDOW_HOURS = 24


def climate_graph_svg(rows, low: float, high: float) -> str:
    """直近24時間の温度推移を簡易SVGグラフにする。rows は古い順。

    点が多いときは等間隔に間引く。描ける点が無ければ空文字。
    値はすべて数値整形して埋めるためエスケープ不要。
    """
    samples = []
    for row in rows:
        try:
            samples.append((parse_time(row["measured_at"]),
                            float(row["temperature"])))
        except (TypeError, ValueError, KeyError):
            continue
    if len(samples) > CLIMATE_GRAPH_POINTS:
        stride = len(samples) / CLIMATE_GRAPH_POINTS
        samples = [samples[int(index * stride)]
                   for index in range(CLIMATE_GRAPH_POINTS)]
    if not samples:
        return ""
    temps = [temp for _, temp in samples]
    floor = min(min(temps), low)
    ceil = max(max(temps), high)
    if ceil - floor < 1.0:
        middle = (ceil + floor) / 2
        floor, ceil = middle - 0.5, middle + 0.5
    width, height = 700, 220
    pad_left, pad_right, pad_top, pad_bottom = 48, 12, 14, 26
    plot_width = width - pad_left - pad_right
    plot_height = height - pad_top - pad_bottom

    def x_pos(index: int) -> float:
        if len(samples) == 1:
            return pad_left + plot_width / 2
        return pad_left + plot_width * index / (len(samples) - 1)

    def y_pos(temp: float) -> float:
        return pad_top + plot_height * (1 - (temp - floor) / (ceil - floor))

    out = ["<svg class=\"climate-graph\" viewBox=\"0 0 {} {}\""
           " role=\"img\" aria-label=\"温度の推移グラフ\">".format(
               width, height)]
    for value in (floor, (floor + ceil) / 2, ceil):
        y = y_pos(value)
        out.append("<line x1=\"{}\" y1=\"{:.1f}\" x2=\"{}\" y2=\"{:.1f}\""
                   " stroke=\"#e3dccf\"/>".format(
                       pad_left, y, width - pad_right, y))
        out.append("<text x=\"{}\" y=\"{:.1f}\" font-size=\"11\" fill=\"#888\""
                   " text-anchor=\"end\">{:.1f}℃</text>".format(
                       pad_left - 4, y + 4, value))
    for value, color, label in ((low, "#2980db", "低温"),
                                (high, "#c0392b", "高温")):
        y = y_pos(value)
        out.append("<line x1=\"{}\" y1=\"{:.1f}\" x2=\"{}\" y2=\"{:.1f}\""
                   " stroke=\"{}\" stroke-dasharray=\"4 3\"/>".format(
                       pad_left, y, width - pad_right, y, color))
        out.append("<text x=\"{}\" y=\"{:.1f}\" font-size=\"11\" fill=\"{}\">"
                   "{} {:.1f}</text>".format(
                       pad_left + 4, y - 4, color, label, value))
    points = " ".join("{:.1f},{:.1f}".format(x_pos(index), y_pos(temp))
                      for index, (_, temp) in enumerate(samples))
    out.append("<polyline points=\"{}\" fill=\"none\" stroke=\"#e67e22\""
               " stroke-width=\"2\"/>".format(points))
    label_indexes = sorted({0, len(samples) // 2, len(samples) - 1})
    for index in label_indexes:
        moment = samples[index][0].astimezone(JST).strftime("%H:%M")
        out.append("<text x=\"{:.1f}\" y=\"{}\" font-size=\"11\" fill=\"#888\""
                   " text-anchor=\"middle\">{}</text>".format(
                       x_pos(index), height - 8, moment))
    out.append("</svg>")
    return "".join(out)


def climate_html(config: dict, climate, rows) -> str:
    live = view_url(config)
    low, high = sensor_thresholds(config)
    parts = [
        "<h1>🌡 お部屋の温度</h1>",
        climate_panel_html(config, climate),
        "<h2>直近{}時間の推移 ({}件)</h2>".format(
            CLIMATE_WINDOW_HOURS, len(rows)),
    ]
    graph = climate_graph_svg(rows, low, high)
    if graph:
        parts.append(graph)
    else:
        parts.append(
            "<div class=\"notice\">直近{}時間の記録がありません。"
            "detector が温湿度を取得できているか確認してください。</div>".format(
                CLIMATE_WINDOW_HOURS))
    if rows:
        body = []
        for row in list(reversed(rows))[:CLIMATE_TABLE_ROWS]:
            try:
                temp_text = "{:.1f}℃".format(float(row["temperature"]))
            except (TypeError, ValueError, KeyError):
                temp_text = "-"
            hum_text = "-"
            if row.get("humidity") is not None:
                try:
                    hum_text = "{:.0f}%".format(float(row["humidity"]))
                except (TypeError, ValueError):
                    hum_text = "-"
            try:
                when = format_jst(row["measured_at"])
            except (TypeError, ValueError, KeyError):
                when = "-"
            body.append("<tr><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                html.escape(when), html.escape(temp_text),
                html.escape(hum_text)))
        parts.append(
            "<table class=\"climate-log\">"
            "<tr><th>時刻 (JST)</th><th>温度</th><th>湿度</th></tr>"
            + "".join(body) + "</table>")
    return layout("お部屋の温度", "\n".join(parts), live)


@app.get("/climate", response_class=HTMLResponse)
def climate():
    config, err = _load_config_for_page()
    if err is not None:
        return HTMLResponse(
            layout("お部屋の温度",
                   "<div class=\"notice error\">" + html.escape(err) + "</div>",
                   "http://shunbopi:8000/"),
            status_code=500,
        )
    try:
        conn = open_db(config)
    except sqlite3.Error:
        return HTMLResponse(
            error_page("お部屋の温度",
                       "events.db を開けませんでした。"
                       "detector が稼働しているか確認してください。",
                       view_url(config)),
            status_code=500,
        )
    try:
        since = (datetime.now(timezone.utc)
                 - timedelta(hours=CLIMATE_WINDOW_HOURS)).isoformat()
        # テーブル欠損時は空リスト・None が返り、案内表示になる。
        rows = climate_history(conn, since)
        current = latest_climate(conn)
    finally:
        conn.close()
    return climate_html(config, current, rows)


def _events_url(sort: str, limit: int, page: int, day: str,
                favorites_only: bool = False, zone: str = "") -> str:
    url = "/events?sort={}&limit={}&page={}".format(
        quote(sort, safe=""), limit, page)
    if day:
        url += "&day=" + quote(day, safe="")
    if favorites_only:
        url += "&fav=1"
    if zone:
        url += "&zone=" + quote(zone, safe="")
    return url


def _zone_options_html(current: str) -> str:
    """ゾーン絞り込みの <option> 群。current を選択状態にする。"""
    options = ["<option value=\"\">すべて</option>"]
    for zone_id in ZONE_FILTER_ORDER:
        selected = " selected" if zone_id == current else ""
        options.append(
            "<option value=\"{}\"{}>{}</option>".format(
                html.escape(zone_id, quote=True), selected,
                html.escape(zone_display_name(zone_id))))
    return "".join(options)


def _limit_options_html(current: int) -> str:
    """表示件数プルダウンの <option> 群。current を選択状態にする。"""
    options = []
    for value in EVENTS_LIMIT_OPTIONS:
        selected = " selected" if value == current else ""
        options.append(
            "<option value=\"{}\"{}>{}件</option>".format(
                value, selected, value))
    return "".join(options)


def _page_numbers(page: int, total_pages: int):
    """ページ番号表示用の番号リスト。間引き箇所は None (…表示)。"""
    if total_pages <= 9:
        return list(range(1, total_pages + 1))
    numbers = [1]
    start = max(2, page - 2)
    end = min(total_pages - 1, page + 2)
    if start > 2:
        numbers.append(None)
    numbers.extend(range(start, end + 1))
    if end < total_pages - 1:
        numbers.append(None)
    numbers.append(total_pages)
    return numbers


def events_html(config: dict, rows, total: int, sort: str, limit: int,
                page: int, day: str, favorites_only: bool = False,
                zone: str = "") -> str:
    live = view_url(config)
    total_pages = max(1, (total + limit - 1) // limit)
    page = max(1, min(page, total_pages))
    new_cls = "" if sort == SORT_SCORE else " class=\"current\""
    score_cls = " class=\"current\"" if sort == SORT_SCORE else ""
    fav_cls = " class=\"current\"" if favorites_only else ""
    per_page_fav = ""
    if favorites_only:
        per_page_fav = "<input type=\"hidden\" name=\"fav\" value=\"1\">"
    parts = [
        "<h1>イベント一覧</h1>",
        "<div class=\"toolbar\">",
        "<div class=\"sort\">",
        "<a href=\"{}\"{}>🕒 新しい順</a>".format(
            _events_url("new", limit, 1, day, favorites_only, zone), new_cls),
        "<a href=\"{}\"{}>⭐ おすすめ順</a>".format(
            _events_url(SORT_SCORE, limit, 1, day, favorites_only, zone),
            score_cls),
        "<a href=\"{}\"{}>♥ お気に入りのみ</a>".format(
            _events_url(sort, limit, 1, day, not favorites_only, zone),
            fav_cls),
        "</div>",
        "<div class=\"count\">全 {} 件 ({} / {} ページ)</div>".format(
            total, page, total_pages),
        # 件数変更時は page を付けず1ページ目へ。絞り込みは hidden で維持する。
        "<form class=\"per-page\" method=\"get\" action=\"/events\">",
        "<label for=\"limit\">表示件数:</label>",
        "<select id=\"limit\" name=\"limit\" onchange=\"this.form.submit()\">"
        + _limit_options_html(limit) + "</select>",
        "<input type=\"hidden\" name=\"sort\" value=\"{}\">".format(
            html.escape(sort, quote=True)),
        "<input type=\"hidden\" name=\"day\" value=\"{}\">".format(
            html.escape(day, quote=True)),
        "<input type=\"hidden\" name=\"zone\" value=\"{}\">".format(
            html.escape(zone, quote=True)),
        per_page_fav,
        "<noscript><button class=\"btn\" type=\"submit\">変更</button></noscript>",
        "</form>",
        "</div>",
        "<form class=\"filter\" method=\"get\" action=\"/events\">",
        "<label for=\"day\">📅 日付:</label>",
        "<input type=\"date\" id=\"day\" name=\"day\" value=\"{}\">".format(
            html.escape(day, quote=True)),
        "<label for=\"zone\">🗺 ゾーン:</label>",
        "<select id=\"zone\" name=\"zone\">"
        + _zone_options_html(zone) + "</select>",
        "<input type=\"hidden\" name=\"sort\" value=\"{}\">".format(
            html.escape(sort, quote=True)),
        "<input type=\"hidden\" name=\"limit\" value=\"{}\">".format(limit),
    ]
    if favorites_only:
        parts.append("<input type=\"hidden\" name=\"fav\" value=\"1\">")
    parts.append("<button class=\"btn\" type=\"submit\">絞り込む</button>")
    if day or zone:
        parts.append(
            "<a class=\"clear\" href=\"{}\">クリア</a>".format(
                _events_url(sort, limit, 1, "", favorites_only, "")))
    parts.append("</form>")
    if not rows and total == 0:
        if favorites_only and not day and not zone:
            parts.append(
                "<div class=\"notice\">お気に入りはまだありません。"
                "カードの ☆ から追加できます。</div>"
            )
        elif day or zone:
            parts.append(
                "<div class=\"notice\">この条件のイベントはありません。</div>"
            )
        else:
            parts.append(
                "<div class=\"notice\">まだイベントがありません。"
                "detector が稼働しているか確認してください。</div>"
            )
    self_url = _events_url(sort, limit, page, day, favorites_only, zone)
    for row in rows:
        parts.append(event_card_html(config, row, self_url))
    prev_link = ""
    if page > 1:
        prev_link = "<a href=\"{}\">← 前へ</a>".format(
            _events_url(sort, limit, page - 1, day, favorites_only, zone))
    next_link = ""
    if page < total_pages:
        next_link = "<a href=\"{}\">次へ →</a>".format(
            _events_url(sort, limit, page + 1, day, favorites_only, zone))
    if total_pages > 1:
        nums = []
        for number in _page_numbers(page, total_pages):
            if number is None:
                nums.append("<span class=\"gap\">…</span>")
            elif number == page:
                nums.append("<span class=\"cur\">{}</span>".format(number))
            else:
                nums.append("<a href=\"{}\">{}</a>".format(
                    _events_url(sort, limit, number, day, favorites_only,
                                zone),
                    number))
        parts.append("<div class=\"pages\">"
                     "<a href=\"{}\" title=\"最初のページ\">⏮ 最初</a>".format(
                         _events_url(sort, limit, 1, day, favorites_only,
                                     zone))
                     + "".join(nums)
                     + "<a href=\"{}\" title=\"最終ページ\">最終 ⏭</a>"
                     "</div>".format(
                         _events_url(sort, limit, total_pages, day,
                                     favorites_only, zone)))
    if prev_link or next_link:
        parts.append("<div class=\"pager\"><span>{}</span><span>{}</span></div>".format(
            prev_link, next_link))
    return layout("イベント一覧", "\n".join(parts), live)


@app.get("/events", response_class=HTMLResponse)
def events(
    sort: str = Query("new"),
    limit: int = Query(DEFAULT_EVENTS_LIMIT),
    page: int = Query(1),
    day: str = Query(""),
    fav: int = Query(0),
    zone: str = Query(""),
    # 旧 /?offset= 互換: offset 指定時は対応ページを開く。
    offset: int = Query(0),
):
    if sort not in ("new", SORT_SCORE):
        sort = "new"
    if limit not in EVENTS_LIMIT_OPTIONS:
        limit = DEFAULT_EVENTS_LIMIT
    if offset > 0 and page <= 1:
        page = offset // limit + 1
    page = max(1, page)
    favorites_only = (fav == 1)
    zone = normalize_zone_filter((zone or "").strip())
    day = (day or "").strip()
    since = until = None
    if day:
        day_range = jst_day_utc_range(day)
        if day_range is None:
            day = ""
        else:
            since, until = day_range
    config, err = _load_config_for_page()
    if err is not None:
        return HTMLResponse(
            layout("イベント一覧",
                   "<div class=\"notice error\">" + html.escape(err) + "</div>",
                   "http://shunbopi:8000/"),
            status_code=500,
        )
    try:
        conn = open_db(config)
    except sqlite3.Error:
        return HTMLResponse(
            error_page("イベント一覧",
                       "events.db を開けませんでした。"
                       "detector が稼働しているか確認してください。",
                       view_url(config)),
            status_code=500,
        )
    try:
        total = count_events(conn, since, until,
                             favorites_only=favorites_only, zone=zone)
        total_pages = max(1, (total + limit - 1) // limit)
        page = min(page, total_pages)
        rows = [dict(row) for row in list_events(
            conn, sort, limit, (page - 1) * limit, since, until,
            favorites_only=favorites_only, zone=zone)]
    except (sqlite3.Error, ValueError):
        return HTMLResponse(
            error_page("イベント一覧", "イベントの読み込みに失敗しました。",
                       view_url(config)),
            status_code=500,
        )
    finally:
        conn.close()
    return events_html(config, rows, total, sort, limit, page, day,
                       favorites_only, zone)


def detail_html(config: dict, row: dict) -> str:
    live = view_url(config)
    event_id = int(row["id"])
    is_favorite = bool(row.get("favorite", 0))
    self_url = "/events/{}".format(event_id)
    parts = ["<p><a class=\"back\" href=\"/events\">← 一覧に戻る</a></p>"]
    thumb = event_thumbnail(config, row["thumbnail_path"])
    if thumb is not None:
        parts.append(
            "<img class=\"hero\" src=\"/thumbnails/{}\" alt=\"サムネイル\">".format(
                quote(thumb.name)))
    else:
        parts.append(
            "<div class=\"notice\">サムネイルはありません"
            " (保持期間切れ等で削除済み)。</div>")
    try:
        duration = parse_time(row["ended_at"]) - parse_time(row["started_at"])
        duration_text = "約 {} 秒".format(int(duration.total_seconds()))
    except ValueError:
        duration_text = "-"
    route = format_tags_ja(row_tags(row)) or "-"
    parts.append(
        "<dl class=\"facts\">"
        "<dt>開始 (JST)</dt><dd>{}</dd>"
        "<dt>終了 (JST)</dt><dd>{}</dd>"
        "<dt>継続</dt><dd>{}</dd>"
        "<dt>ゾーン</dt><dd>{} ({})</dd>"
        "<dt>通ったところ</dt><dd>{}</dd>"
        "<dt>スコア</dt><dd>{:.2f}</dd>"
        "<dt>お気に入り</dt><dd>{}</dd>"
        "</dl>".format(
            html.escape(format_jst(row["started_at"])),
            html.escape(format_jst(row["ended_at"])),
            html.escape(duration_text),
            html.escape(zone_display_name(row["zone"])),
            html.escape(str(row["zone"])),
            html.escape(route),
            float(row["score"]),
            "⭐ 登録済み (自動削除の対象外)" if is_favorite else "未登録",
        )
    )
    parts.append(
        "<div class=\"detail-actions\">"
        + favorite_action_html(event_id, is_favorite, self_url, big=True)
        + delete_action_html(event_id, "/events", big=True)
        + "</div>"
    )
    parts.append("<section class=\"clip\"><h2>🎬 クリップ</h2>")
    pre_seconds, post_seconds = clip_margins(config)
    try:
        clip_start, clip_end = clips.clip_range(
            config, row["started_at"], row["ended_at"])
        range_text = "{} 〜 {} (前 {} 秒・後 {} 秒)".format(
            format_jst(clip_start.isoformat()),
            format_jst(clip_end.isoformat()),
            pre_seconds, post_seconds,
        )
    except ValueError:
        range_text = "-"
    parts.append("<p class=\"hint\">範囲: {}</p>".format(html.escape(range_text)))
    if not clips.ffmpeg_available():
        parts.append(
            "<div class=\"notice error\">この環境には ffmpeg がないため"
            "クリップを作れません。"
            "Pi では <code>sudo apt install -y ffmpeg</code> で導入できます。</div>")
    elif not clips.list_segments(record_dir(config)):
        parts.append(
            "<div class=\"notice\">録画セグメント (cam/*.mp4) が見つかりません。"
            "MediaMTX の録画設定を確認してください。</div>")
    else:
        clip_name = clip_download_filename(
            row["started_at"], row["zone"], event_id)
        parts.append(
            "<video controls playsinline preload=\"metadata\" "
            "src=\"/events/{}/clip\"></video>".format(event_id)
            + "<p><a class=\"btn\" href=\"/events/{}/clip?download=1\" "
            "download=\"{}\">⬇ ダウンロード</a></p>".format(
                event_id, html.escape(clip_name, quote=True)))
    parts.append("</section>")
    return layout("イベント #{}".format(event_id), "\n".join(parts), live)


@app.get("/events/{event_id}", response_class=HTMLResponse)
def event_detail(event_id: int):
    config, err = _load_config_for_page()
    if err is not None:
        return HTMLResponse(
            layout("イベント詳細",
                   "<div class=\"notice error\">" + html.escape(err) + "</div>",
                   "http://shunbopi:8000/"),
            status_code=500,
        )
    try:
        conn = open_db(config)
    except sqlite3.Error:
        return HTMLResponse(
            error_page("イベント詳細", "events.db を開けませんでした。",
                       view_url(config)),
            status_code=500,
        )
    try:
        row = get_event(conn, event_id)
    except sqlite3.Error:
        row = None
    finally:
        conn.close()
    if row is None:
        return HTMLResponse(
            error_page("イベント詳細",
                       "イベント #{} が見つかりません。".format(event_id),
                       view_url(config)),
            status_code=404,
        )
    return detail_html(config, dict(row))


async def _form_fields(request: Request) -> dict:
    """URLエンコードのフォームボディを dict で返す (依存追加なしで読む)。"""
    try:
        body = (await request.body()).decode("utf-8", "replace")
    except (OSError, ValueError, UnicodeError):
        return {}
    return {key: values[-1]
            for key, values in parse_qs(body, keep_blank_values=True).items()}


def _safe_next(value: str, default: str) -> str:
    """開リダイレクト対策: アプリ内の相対パスのみ通す。"""
    if (isinstance(value, str) and value.startswith("/")
            and not value.startswith("//") and "\\" not in value
            and "\n" not in value and "\r" not in value):
        return value
    return default


def _delete_event_files(config: dict, row: dict, event_id: int) -> None:
    """削除したイベントのサムネイル・クリップキャッシュ実体を消す。"""
    try:
        thumb = event_thumbnail(config, row.get("thumbnail_path") or "")
    except (OSError, ValueError):
        thumb = None
    if thumb is not None:
        try:
            thumb.unlink()
        except OSError:
            pass
    clip = clips.cached_clip_path(event_id)
    for path in (clip, clip.with_name(clip.stem + ".tmp.mp4")):
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass
    logger.info("deleted event #%d files", event_id)


@app.post("/events/{event_id}/favorite")
async def event_favorite(event_id: int, request: Request):
    form = await _form_fields(request)
    want = form.get("value", "1") == "1"
    default_next = "/events/{}".format(int(event_id))
    try:
        config = load_config()
    except (OSError, ValueError):
        raise HTTPException(500, "config.json を読めませんでした。")
    try:
        conn = open_db_writable(config)
        try:
            updated = set_favorite(conn, event_id, want)
        finally:
            conn.close()
    except sqlite3.Error:
        raise HTTPException(500, "お気に入りの更新に失敗しました"
                                 " (detector 書き込み中の可能性があります)。")
    if updated is None:
        raise HTTPException(404, "イベントが見つかりません。")
    return RedirectResponse(_safe_next(form.get("next", ""), default_next),
                            status_code=303)


@app.post("/events/{event_id}/delete")
async def event_delete(event_id: int, request: Request):
    form = await _form_fields(request)
    try:
        config = load_config()
    except (OSError, ValueError):
        raise HTTPException(500, "config.json を読めませんでした。")
    try:
        conn = open_db_writable(config)
        try:
            deleted = delete_event_row(conn, event_id)
        finally:
            conn.close()
    except sqlite3.Error:
        raise HTTPException(500, "削除に失敗しました"
                                 " (detector 書き込み中の可能性があります)。")
    if deleted is None:
        raise HTTPException(404, "イベントが見つかりません。")
    _delete_event_files(config, deleted, int(event_id))
    fallback = "/events"
    # 削除済み詳細への next は一覧に逃がす。
    chosen = _safe_next(form.get("next", ""), fallback)
    if chosen.rstrip("/") == "/events/{}".format(int(event_id)):
        chosen = fallback
    return RedirectResponse(chosen, status_code=303)


def _parse_range(range_header: str, size: int):
    """Range要求を (start, end) の閉区間に変換する。

    形式が不正なら None、範囲外なら "oob" を返す。
    単一範囲のみ対応 (複数範囲は先頭だけ使う)。
    """
    if not range_header.startswith("bytes="):
        return None
    spec = range_header[len("bytes="):].split(",")[0].strip()
    if "-" not in spec:
        return None
    first, _, last = spec.partition("-")
    first = first.strip()
    last = last.strip()
    try:
        if not first:
            # bytes=-N : 末尾Nバイト。
            suffix = int(last)
            if suffix <= 0:
                return None
            start = max(0, size - suffix)
            end = size - 1
        else:
            start = int(first)
            end = int(last) if last else size - 1
    except ValueError:
        return None
    if start >= size:
        return "oob"
    end = min(end, size - 1)
    if end < start:
        return None
    return start, end


def _clip_range_response(path, size: int, start: int, end: int) -> Response:
    length = end - start + 1
    with open(path, "rb") as f:
        f.seek(start)
        body = f.read(length)
    return Response(
        content=body,
        status_code=206,
        media_type="video/mp4",
        headers={
            "Content-Range": "bytes {}-{}/{}".format(start, end, size),
            "Content-Length": str(len(body)),
            "Accept-Ranges": "bytes",
            # 再生用の部分応答。ダウンロードは attachment で別経路。
            "Content-Disposition": "inline",
        },
    )


@app.get("/events/{event_id}/clip")
def event_clip(request: Request, event_id: int, download: int = Query(0)):
    try:
        config = load_config()
    except (OSError, ValueError):
        raise HTTPException(500, "config.json を読めませんでした。")
    try:
        conn = open_db(config)
        try:
            row = get_event(conn, event_id)
        finally:
            conn.close()
    except sqlite3.Error:
        raise HTTPException(500, "events.db を読めませんでした。")
    if row is None:
        raise HTTPException(404, "イベントが見つかりません。")
    try:
        path = clips.build_clip(
            config, event_id, row["started_at"], row["ended_at"])
    except ClipError as exc:
        raise HTTPException(exc.status_code, str(exc))
    if download:
        # ダウンロードはイベント開始(JST)+ゾーン入りの名前で保存させる。
        filename = clip_download_filename(
            row["started_at"], row["zone"], event_id)
        return FileResponse(
            str(path),
            media_type="video/mp4",
            headers={
                "Content-Disposition":
                    "attachment; filename=\"{}\"".format(filename),
                "Accept-Ranges": "bytes",
            },
        )
    # スマホブラウザの部分読み込み (シーク・先読み) 用に Range 対応する。
    # 古い Starlette の FileResponse は Range 未対応のため自前で処理する。
    try:
        size = path.stat().st_size
    except OSError:
        raise HTTPException(500, "クリップを読めませんでした。")
    range_header = request.headers.get("range")
    if range_header:
        parsed = _parse_range(range_header.strip(), size)
        if parsed == "oob":
            return Response(
                status_code=416,
                media_type="video/mp4",
                headers={
                    "Content-Range": "bytes */{}".format(size),
                    "Accept-Ranges": "bytes",
                },
            )
        if parsed is not None:
            start, end = parsed
            try:
                return _clip_range_response(path, size, start, end)
            except OSError:
                raise HTTPException(500, "クリップを読めませんでした。")
    return FileResponse(
        str(path),
        media_type="video/mp4",
        # 再生はブラウザ表示 (inline)。ダウンロード側は attachment で分ける。
        headers={"Accept-Ranges": "bytes", "Content-Disposition": "inline"},
    )


@app.get("/thumbnails/{name}")
def thumbnail(name: str):
    try:
        config = load_config()
    except (OSError, ValueError):
        raise HTTPException(500, "config.json を読めませんでした。")
    full = resolve_thumbnail(config, name)
    if full is None:
        raise HTTPException(404, "サムネイルが見つかりません。")
    return FileResponse(
        str(full),
        media_type=thumbnail_media_type(full),
        headers={"Cache-Control": "public, max-age=3600"},
    )


TUNE_JS = """
var ZONE_META = [
  {id: "wheel", label: "回し車", color: "#e74c3c"},
  {id: "house_entrance", label: "おうちの入り口", color: "#27ae60"},
  {id: "water", label: "お水", color: "#2980db"},
  {id: "food", label: "餌場", color: "#e67e22"},
  {id: "toilet", label: "トイレ", color: "#8e44ad"},
  {id: "bath", label: "お風呂", color: "#16a085"}
];
var zones = {};
var activeZone = "wheel";
var drawing = null;

function $(id) { return document.getElementById(id); }

function clamp01(v) { return Math.min(1, Math.max(0, v)); }

function render() {
  var overlay = $("overlay");
  overlay.innerHTML = "";
  var whole = document.createElement("div");
  whole.className = "zone-box fixed";
  whole.style.left = "0%"; whole.style.top = "0%";
  whole.style.width = "100%"; whole.style.height = "100%";
  whole.style.borderColor = "#95a5a6";
  whole.innerHTML = "<span>お部屋 (固定)</span>";
  overlay.appendChild(whole);
  ZONE_META.forEach(function(meta) {
    var rect = zones[meta.id];
    if (!rect) return;
    var box = document.createElement("div");
    box.className = "zone-box" + (meta.id === activeZone ? " active" : "");
    box.style.left = (rect[0] * 100) + "%";
    box.style.top = (rect[1] * 100) + "%";
    box.style.width = (rect[2] * 100) + "%";
    box.style.height = (rect[3] * 100) + "%";
    box.style.borderColor = meta.color;
    box.innerHTML = "<span>" + meta.label + "</span>";
    overlay.appendChild(box);
  });
  var list = $("zoneValues");
  list.innerHTML = "";
  ZONE_META.forEach(function(meta) {
    var rect = zones[meta.id];
    var text = meta.label + ": ";
    if (rect) {
      text += "[" + rect.map(function(v) {
        return Number(v).toFixed(3);
      }).join(", ") + "]";
    } else {
      text += "(未設定: 画面上でドラッグして指定)";
    }
    var li = document.createElement("li");
    li.textContent = text;
    list.appendChild(li);
  });
}

function setActive(zone) {
  activeZone = zone;
  var buttons = document.querySelectorAll(".zone-tabs button");
  buttons.forEach(function(btn) {
    btn.classList.toggle("active", btn.getAttribute("data-zone") === zone);
  });
  render();
}

function posFromEvent(e) {
  var overlay = $("overlay");
  var box = overlay.getBoundingClientRect();
  return [
    clamp01((e.clientX - box.left) / box.width),
    clamp01((e.clientY - box.top) / box.height)
  ];
}

function initOverlay() {
  var overlay = $("overlay");
  overlay.addEventListener("pointerdown", function(e) {
    e.preventDefault();
    try { overlay.setPointerCapture(e.pointerId); } catch (err) {}
    var p = posFromEvent(e);
    drawing = {x0: p[0], y0: p[1]};
    zones[activeZone] = [p[0], p[1], 0.001, 0.001];
    render();
  });
  overlay.addEventListener("pointermove", function(e) {
    if (!drawing) return;
    e.preventDefault();
    var p = posFromEvent(e);
    var x = Math.min(drawing.x0, p[0]);
    var y = Math.min(drawing.y0, p[1]);
    var w = Math.abs(p[0] - drawing.x0);
    var h = Math.abs(p[1] - drawing.y0);
    zones[activeZone] = [x, y, Math.max(w, 0.001), Math.max(h, 0.001)];
    render();
  });
  function finish(e) {
    if (!drawing) return;
    if (e) e.preventDefault();
    drawing = null;
    var rect = zones[activeZone];
    if (rect && (rect[2] < 0.01 || rect[3] < 0.01)) {
      delete zones[activeZone];
    }
    render();
  }
  overlay.addEventListener("pointerup", finish);
  overlay.addEventListener("pointercancel", finish);
}

function initFrame() {
  var img = $("frameImg");
  var placeholder = $("framePlaceholder");
  img.addEventListener("error", function() {
    img.style.display = "none";
    placeholder.hidden = false;
  });
  img.addEventListener("load", function() {
    img.style.display = "";
    placeholder.hidden = true;
  });
  $("retryBtn").addEventListener("click", function() {
    placeholder.hidden = true;
    img.style.display = "";
    img.src = "/tune/frame?ts=" + Date.now();
  });
}

function initSave() {
  $("saveBtn").addEventListener("click", function() {
    var msg = $("saveMsg");
    msg.className = "notice";
    msg.textContent = "保存中…";
    var payload = {zones: {}};
    ZONE_META.forEach(function(meta) {
      if (zones[meta.id]) payload.zones[meta.id] = zones[meta.id];
    });
    fetch("/api/zones", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    }).then(function(res) {
      return res.json().then(function(data) {
        return {ok: res.ok, data: data};
      });
    }).then(function(result) {
      if (result.ok) {
        zones = result.data.zones;
        render();
        msg.className = "notice ok";
        msg.textContent = result.data.message;
      } else {
        msg.className = "notice error";
        msg.textContent = "保存に失敗しました: "
          + (result.data.detail || "不明なエラー");
      }
    }).catch(function(err) {
      msg.className = "notice error";
      msg.textContent = "保存に失敗しました: " + err;
    });
  });
}

document.addEventListener("DOMContentLoaded", function() {
  initOverlay();
  initFrame();
  initSave();
  document.querySelectorAll(".zone-tabs button").forEach(function(btn) {
    btn.addEventListener("click", function() {
      setActive(btn.getAttribute("data-zone"));
    });
  });
  fetch("/api/zones").then(function(res) {
    return res.json();
  }).then(function(data) {
    zones = data.zones || {};
    delete zones.whole;
    render();
  }).catch(function() {
    $("saveMsg").className = "notice error";
    $("saveMsg").textContent =
      "現在のゾーンを読めませんでした。ページを開き直してください。";
  });
  setActive("wheel");
});
"""


def tune_html(config: dict) -> str:
    live = view_url(config)
    tabs = []
    for zone_id, label, color in (
        ("wheel", "回し車", "#e74c3c"),
        ("house_entrance", "おうちの入り口", "#27ae60"),
        ("water", "お水", "#2980db"),
        ("food", "餌場", "#e67e22"),
        ("toilet", "トイレ", "#8e44ad"),
        ("bath", "お風呂", "#16a085"),
    ):
        tabs.append(
            "<button type=\"button\" data-zone=\"{}\" style=\"color: {}\">"
            "{}</button>".format(zone_id, color, label))
    try:
        local_active = has_local_zones()
    except OSError:
        local_active = False
    if local_active:
        source_text = ("現在のゾーン設定: ローカル (zones.local.json)。"
                       "保存すると detector が自動で読み直します。")
    else:
        source_text = ("現在のゾーン設定: 既定値 (config.json)。初回保存で "
                       "zones.local.json (Git管理外) が作られます。")
    body = (
        "<h1>ゾーン調整</h1>\n"
        "<p class=\"hint\">画像の上でドラッグ (スマホはなぞる) すると、"
        "選択中のゾーンの矩形になります。お部屋 (whole) は全画面固定です。</p>\n"
        "<div class=\"notice\">" + html.escape(source_text) + "</div>\n"
        "<div class=\"zone-tabs\">" + "".join(tabs) + "</div>\n"
        "<div class=\"frame-box\">"
        "<img id=\"frameImg\" src=\"/tune/frame\" alt=\"代表フレーム\">"
        "<div id=\"overlay\" class=\"overlay\"></div>"
        "<div id=\"framePlaceholder\" class=\"frame-placeholder\" hidden>"
        "<p>代表フレームを取得できませんでした。</p>"
        "<p><button id=\"retryBtn\" class=\"btn secondary\" type=\"button\">"
        "再試行</button></p></div>"
        "</div>\n"
        "<ul id=\"zoneValues\" class=\"zone-values\"></ul>\n"
        "<p><button id=\"saveBtn\" class=\"btn\" type=\"button\">"
        "💾 保存 (zones.local.json)</button></p>\n"
        "<p class=\"hint\">保存先は zones.local.json (Git管理外・"
        "git pull で上書きされません)。detector が自動で読み直すため"
        "再起動は不要です。</p>\n"
        "<div id=\"saveMsg\"></div>\n"
        "<noscript><div class=\"notice error\">ゾーン調整には JavaScript が必要です。"
        "</div></noscript>\n"
        "<script>\n" + TUNE_JS + "\n</script>"
    )
    return layout("ゾーン調整", body, live)


@app.get("/tune", response_class=HTMLResponse)
def tune():
    config, err = _load_config_for_page()
    if err is not None:
        return HTMLResponse(
            layout("ゾーン調整",
                   "<div class=\"notice error\">" + html.escape(err) + "</div>",
                   "http://shunbopi:8000/"),
            status_code=500,
        )
    return tune_html(config)


def snapshot_from_rtsp(rtsp_url: str, timeout: int = 20):
    """RTSP から1フレームを JPEG バイト列で取得する。だめなら None。

    URL はログ・応答のいずれにも出さない (認証情報を含みうるため)。
    """
    if not shutil.which("ffmpeg"):
        return None
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-i", rtsp_url,
        "-frames:v", "1", "-q:v", "5",
        "-f", "image2", "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or len(proc.stdout) < 100:
        return None
    if not proc.stdout.startswith(b"\xff\xd8"):
        return None
    return proc.stdout


@app.get("/tune/frame")
def tune_frame():
    try:
        config = load_config()
    except (OSError, ValueError):
        raise HTTPException(500, "config.json を読めませんでした。")
    shot = snapshot_from_rtsp(config.get("rtsp_url", DEFAULT_RTSP_URL))
    if shot is not None:
        return Response(
            content=shot, media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )
    fallback = latest_thumbnail(config)
    if fallback is not None:
        return FileResponse(
            str(fallback), media_type=thumbnail_media_type(fallback),
            headers={"Cache-Control": "no-store"},
        )
    raise HTTPException(
        404,
        "代表フレームを取得できませんでした"
        " (RTSP・サムネイルとも利用不可)。再試行してください。",
    )


@app.get("/api/zones")
def api_get_zones():
    try:
        config = load_config()
    except (OSError, ValueError):
        raise HTTPException(500, "config.json を読めませんでした。")
    try:
        source = "local" if has_local_zones() else "default"
    except OSError:
        source = "default"
    return {"zones": config.get("zones", {}),
            "tuneable": list(TUNEABLE_ZONES),
            "source": source}


def _validate_rect(name: str, rect) -> list:
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        raise HTTPException(
            400, "{}: [x, y, w, h] の4数値で送ってください。".format(name))
    try:
        x, y, w, h = (float(value) for value in rect)
    except (TypeError, ValueError):
        raise HTTPException(
            400, "{}: [x, y, w, h] は数値で送ってください。".format(name))
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and w > 0.0 and h > 0.0
            and x + w <= 1.0 + 1e-6 and y + h <= 1.0 + 1e-6):
        raise HTTPException(
            400,
            "{}: 範囲外です (0〜1 の相対座標で x+w<=1, y+h<=1)。".format(name))
    return [x, y, w, h]


@app.post("/api/zones")
async def api_update_zones(request: Request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON ボディではありません。")
    zones = body.get("zones") if isinstance(body, dict) else None
    if not isinstance(zones, dict) or not zones:
        raise HTTPException(400, "zones を送ってください。")
    cleaned = {}
    for name in TUNEABLE_ZONES:
        if name in zones:
            cleaned[name] = _validate_rect(name, zones[name])
    if not cleaned:
        raise HTTPException(400, "更新対象のゾーンがありません。")
    try:
        config = save_zones(cleaned)
    except FileNotFoundError:
        raise HTTPException(500, "config.json が見つかりません。")
    except (OSError, ValueError):
        raise HTTPException(500, "zones.local.json の保存に失敗しました。")
    return {
        "status": "ok",
        "zones": config.get("zones", {}),
        "source": "local",
        "message": "保存しました (zones.local.json)。"
                   "detector が自動で読み直して適用します"
                   " (再起動は不要です)。",
    }


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


def main():
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
