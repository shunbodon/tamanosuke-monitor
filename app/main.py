"""たまのすけ見守り Web UI (前半)。

- / : イベント一覧 (新しい順 / おすすめ順)
- /events/{id} : イベント詳細 + クリップ再生・ダウンロード
- /events/{id}/clip : クリップ配信 (なければ生成してキャッシュ)
- /thumbnails/{name} : サムネイル配信
- /tune : ゾーン調整 (ドラッグで矩形指定・config.json 保存)

起動: python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

import html
import shutil
import sqlite3
import subprocess
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from . import clips
from .clips import ClipError
from .store import (
    DEFAULT_RTSP_URL,
    SORT_SCORE,
    TUNEABLE_ZONES,
    clip_margins,
    count_events,
    event_thumbnail,
    format_jst,
    get_event,
    latest_thumbnail,
    list_events,
    load_config,
    open_db,
    parse_time,
    record_dir,
    resolve_thumbnail,
    save_zones,
    thumbnail_media_type,
    view_url,
    zone_display_name,
)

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
@media (max-width: 520px) {
  .card img, .no-thumb { width: 120px; height: 68px; }
  nav a { margin-left: 8px; }
}
"""


def layout(title: str, body: str, live_url: str) -> str:
    return (
        "<!DOCTYPE html>\n<html lang=\"ja\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>" + html.escape(title) + " - たまのすけ見守り</title>\n"
        "<style>\n" + APP_CSS + "\n</style>\n</head>\n<body>\n"
        "<header class=\"top\"><div class=\"top-inner\">"
        "<a class=\"brand\" href=\"/\">🐹 たまのすけ見守り</a>"
        "<nav><a href=\"/\">一覧</a><a href=\"/tune\">ゾーン調整</a>"
        "<a class=\"live\" href=\"" + html.escape(live_url, quote=True) + "\">"
        "📺 ライブ映像</a></nav>"
        "</div></header>\n<main>\n" + body + "\n</main>\n"
        "<footer><p>録画・検知とは独立に動作します。"
        "ゾーン保存後は detector の再起動が必要です (自動再起動はしません)。</p></footer>\n"
        "</body>\n</html>"
    )


def error_page(title: str, message: str, live_url: str) -> str:
    body = (
        "<h1>" + html.escape(title) + "</h1>\n"
        "<div class=\"notice error\">" + html.escape(message) + "</div>\n"
        "<p><a class=\"back\" href=\"/\">← 一覧に戻る</a></p>"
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


def index_html(config: dict, rows, total: int, sort: str, limit: int, offset: int) -> str:
    live = view_url(config)
    new_cls = "" if sort == SORT_SCORE else " class=\"current\""
    score_cls = " class=\"current\"" if sort == SORT_SCORE else ""
    parts = [
        "<div class=\"toolbar\">",
        "<div class=\"sort\">",
        "<a href=\"/?sort=new\"{}>🕒 新しい順</a>".format(new_cls),
        "<a href=\"/?sort=score\"{}>⭐ おすすめ順</a>".format(score_cls),
        "</div>",
        "<div class=\"count\">全 {} 件</div>".format(total),
        "</div>",
    ]
    if not rows and total == 0:
        parts.append(
            "<div class=\"notice\">まだイベントがありません。"
            "detector が稼働しているか確認してください。</div>"
        )
    for row in rows:
        thumb = event_thumbnail(config, row["thumbnail_path"])
        if thumb is not None:
            img = "<img src=\"/thumbnails/{}\" alt=\"サムネイル\" loading=\"lazy\">".format(
                quote(thumb.name))
        else:
            img = "<div class=\"no-thumb\">サムネイルなし<br>(保持期間切れ等)</div>"
        parts.append(
            "<a class=\"card\" href=\"/events/{}\">".format(int(row["id"]))
            + img
            + "<div><div class=\"time\">{}</div>".format(
                html.escape(format_jst(row["started_at"])))
            + "<div class=\"meta\">{} ({})</div>".format(
                html.escape(zone_display_name(row["zone"])),
                html.escape(str(row["zone"])))
            + "<div class=\"score\">スコア {:.2f}</div>".format(float(row["score"]))
            + "</div></a>"
        )
    prev_link = ""
    if offset > 0:
        prev_offset = max(0, offset - limit)
        prev_link = "<a href=\"/?sort={}&limit={}&offset={}\">← 前へ</a>".format(
            sort, limit, prev_offset)
    next_link = ""
    if offset + len(rows) < total:
        next_link = "<a href=\"/?sort={}&limit={}&offset={}\">次へ →</a>".format(
            sort, limit, offset + len(rows))
    if prev_link or next_link:
        parts.append("<div class=\"pager\"><span>{}</span><span>{}</span></div>".format(
            prev_link, next_link))
    title = "イベント一覧"
    return layout(title, "\n".join(parts), live)


@app.get("/", response_class=HTMLResponse)
def index(
    sort: str = Query("new"),
    limit: int = Query(50),
    offset: int = Query(0),
):
    if sort not in ("new", SORT_SCORE):
        sort = "new"
    config, err = _load_config_for_page()
    if err is not None:
        return HTMLResponse(
            layout("イベント一覧",
                   "<div class=\"notice error\">" + html.escape(err) + "</div>",
                   "http://shunbopi:8889/cam/"),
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
        total = count_events(conn)
        rows = [dict(row) for row in list_events(conn, sort, limit, offset)]
    except (sqlite3.Error, ValueError):
        return HTMLResponse(
            error_page("イベント一覧", "イベントの読み込みに失敗しました。",
                       view_url(config)),
            status_code=500,
        )
    finally:
        conn.close()
    return index_html(config, rows, total, sort,
                      max(1, min(limit, 200)), max(0, offset))


def detail_html(config: dict, row: dict) -> str:
    live = view_url(config)
    event_id = int(row["id"])
    parts = ["<p><a class=\"back\" href=\"/\">← 一覧に戻る</a></p>"]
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
    parts.append(
        "<dl class=\"facts\">"
        "<dt>開始 (JST)</dt><dd>{}</dd>"
        "<dt>終了 (JST)</dt><dd>{}</dd>"
        "<dt>継続</dt><dd>{}</dd>"
        "<dt>ゾーン</dt><dd>{} ({})</dd>"
        "<dt>スコア</dt><dd>{:.2f}</dd>"
        "</dl>".format(
            html.escape(format_jst(row["started_at"])),
            html.escape(format_jst(row["ended_at"])),
            html.escape(duration_text),
            html.escape(zone_display_name(row["zone"])),
            html.escape(str(row["zone"])),
            float(row["score"]),
        )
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
        parts.append(
            "<video controls preload=\"none\" src=\"/events/{}/clip\"></video>".format(
                event_id)
            + "<p><a class=\"btn\" href=\"/events/{}/clip?download=1\">"
            "⬇ ダウンロード</a></p>".format(event_id))
    parts.append("</section>")
    return layout("イベント #{}".format(event_id), "\n".join(parts), live)


@app.get("/events/{event_id}", response_class=HTMLResponse)
def event_detail(event_id: int):
    config, err = _load_config_for_page()
    if err is not None:
        return HTMLResponse(
            layout("イベント詳細",
                   "<div class=\"notice error\">" + html.escape(err) + "</div>",
                   "http://shunbopi:8889/cam/"),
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


@app.get("/events/{event_id}/clip")
def event_clip(event_id: int, download: int = Query(0)):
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
    headers = None
    if download:
        headers = {
            "Content-Disposition":
                "attachment; filename=\"event_{}.mp4\"".format(event_id)
        }
    return FileResponse(str(path), media_type="video/mp4", headers=headers)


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
  {id: "water", label: "お水", color: "#2980db"}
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
    ):
        tabs.append(
            "<button type=\"button\" data-zone=\"{}\" style=\"color: {}\">"
            "{}</button>".format(zone_id, color, label))
    body = (
        "<h1>ゾーン調整</h1>\n"
        "<p class=\"hint\">画像の上でドラッグ (スマホはなぞる) すると、"
        "選択中のゾーンの矩形になります。お部屋 (whole) は全画面固定です。</p>\n"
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
        "💾 保存 (config.json)</button></p>\n"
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
                   "http://shunbopi:8889/cam/"),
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
    return {"zones": config.get("zones", {}), "tuneable": list(TUNEABLE_ZONES)}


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
        raise HTTPException(500, "config.json の保存に失敗しました。")
    return {
        "status": "ok",
        "zones": config.get("zones", {}),
        "message": "保存しました。反映には detector の再起動が必要です"
                   " (sudo systemctl restart tamanosuke-detector)。"
                   "自動再起動はしていません。",
    }


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


def main():
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
