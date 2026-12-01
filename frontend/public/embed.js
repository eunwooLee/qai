/*!
 * WAVE 위젯 — 다른 사내 사이트에 WAVE 를 띄운다. (양산품질그룹 SystemQR)
 *
 * 넣는 법(상대 사이트, 한 줄):
 *   <script src="https://WAVE주소/embed.js" data-site="spc" data-name="SPC 모니터링" defer></script>
 *   (data-site: 구분용 영문 이름, data-name: 사이트 이름(지금은 화면에 안 보임) — 둘 다 선택)
 *
 * 상대 사이트가 같은 사내 SSO 를 쓰면 로그인 화면 없이 바로 쓸 수 있다(선택):
 *   window.WAVE_SSO = { token, loginid, username, sabun, deptname };   // 스크립트보다 먼저
 *   또는 나중에  WAVE.login({ token, loginid, username, sabun, deptname });
 *
 * 하는 일
 *   · 오른쪽 아래 [WAVE] 버튼 → 팝업(iframe: WAVE/embed)
 *   · 화면 캡처 — 팝업 안 [화면 캡처]·[영역 선택] 을 누를 때만 이 페이지를 그림으로 떠서 넘긴다
 *     (html2canvas 를 WAVE 서버에서 받아 쓴다 — embed-capture.js. 처음 캡처할 때만 내려받는다)
 *   · 화면 내용 — 위젯의 [화면 동기화] 가 켜져 있으면 보낼 때마다 지금 보이는 부분의 글자(표·본문)를 뽑아 넘긴다(HTML 은 안 보낸다)
 *   · 상대 페이지의 배치는 건드리지 않는다(떠 있는 창). 스타일은 Shadow DOM 안에 가둔다.
 *
 * WAVE 쪽 허용 목록(.env QAI_EMBED_ORIGINS)에 이 사이트 주소가 있어야 팝업이 열린다.
 */
(function () {
  "use strict";
  if (window.__WAVE_EMBED__) return;
  window.__WAVE_EMBED__ = true;

  var script = document.currentScript || (function () {
    var all = document.getElementsByTagName("script");
    for (var i = all.length - 1; i >= 0; i--) if (/\/embed\.js(\?|#|$)/.test(all[i].src)) return all[i];
    return null;
  })();
  if (!script) return;
  var ORIGIN = new URL(script.src, location.href).origin;
  var SITE = script.getAttribute("data-site") || "";
  var NAME = script.getAttribute("data-name") || "";
  var Z = 2147483000;
  var MAX_SIDE = 2000;                    // 캡처 긴 변 — 이미지 모델이 읽기에 충분
  var MAX_BYTES = 4.5 * 1024 * 1024;      // WAVE 첨부 한도(장당 5MB) 아래로
  var MARK = "<svg viewBox='0 0 24 24' aria-hidden='true'><g fill='currentColor' transform='translate(0.3 0)'><rect x='1.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='1.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='1.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='4.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='4.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='4.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='4.50' y='10.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='4.50' y='7.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='7.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='10.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='7.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='4.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='10.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='10.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='10.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='10.50' y='10.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='13.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='13.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='16.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='16.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='16.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='19.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='19.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='19.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='19.50' y='10.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='19.50' y='7.50' width='2.4' height='2.4' rx='.55' opacity='1'/></g></svg>";

  var sso = window.WAVE_SSO || null;
  // 창 크기(기본 440×720 ↔ 크게) — 이 사이트에서 고른 것을 기억한다
  var size = "normal";
  try { if (localStorage.getItem("wave-embed-size") === "large") size = "large"; } catch (e) { /* 저장소 막힘 */ }
  var frame = null, frameReady = false, open = false;

  // ── 화면 요소(Shadow DOM — 상대 사이트 CSS 와 섞이지 않게) ──────────────────
  var host = document.createElement("div");
  host.id = "wave-embed";
  host.style.cssText = "all:initial;position:fixed;right:24px;bottom:24px;z-index:" + Z + ";";
  var root = host.attachShadow ? host.attachShadow({ mode: "open" }) : host;
  root.innerHTML =
    "<style>" +
    ":host{all:initial}" +
    ".launch{display:inline-flex;align-items:center;gap:8px;height:44px;padding:0 16px 0 12px;border:none;border-radius:22px;cursor:pointer;" +
    "background:#1e40af;color:#fff;font:600 14px 'Fira Sans','Noto Sans KR','Malgun Gothic',sans-serif;" +
    "box-shadow:0 8px 20px rgba(30,64,175,.32),0 2px 4px rgba(15,23,42,.12)}" +
    ".launch:hover{background:#1d3a9e}.launch:focus-visible{outline:2px solid #93c5fd;outline-offset:2px}" +
    ".launch svg{width:22px;height:22px}.launch small{font-weight:500;opacity:.78;font-size:12px}" +
    ".panel{position:absolute;right:0;bottom:0;width:440px;height:720px;max-width:calc(100vw - 32px);max-height:calc(100vh - 48px);" +
    "border-radius:16px;overflow:hidden;background:#fff;box-shadow:0 18px 48px rgba(15,23,42,.18),0 2px 6px rgba(15,23,42,.06)}" +
    ".panel iframe{width:100%;height:100%;border:0;display:block}" +
    ".panel.large{width:min(760px,calc(100vw - 32px));height:calc(100vh - 48px)}" +
    ".veil{position:fixed;inset:0;cursor:crosshair;background:rgba(15,23,42,.35)}" +
    ".box{position:fixed;border:2px solid #2563eb;box-shadow:0 0 0 9999px rgba(15,23,42,.35)}" +
    ".tip{position:fixed;top:18px;left:50%;transform:translateX(-50%);padding:8px 14px;border-radius:999px;background:#0f172a;color:#fff;" +
    "font:500 13px 'Fira Sans','Noto Sans KR','Malgun Gothic',sans-serif;display:flex;gap:12px;pointer-events:none}" +
    ".tip b{color:#93c5fd}[hidden]{display:none!important}" +
    "</style>" +
    "<button class='launch' type='button' aria-label='WAVE 열기'>" + MARK + "WAVE</button>" +
    "<div class='panel' hidden></div>";
  var launch = root.querySelector(".launch");
  var panel = root.querySelector(".panel");
  function applySize() {
    panel.classList.toggle("large", size === "large");
    toFrame({ type: "wave:size-state", size: size });
  }

  function mount() { if (!host.isConnected) (document.body || document.documentElement).appendChild(host); }
  if (document.body) mount(); else document.addEventListener("DOMContentLoaded", mount);

  function ensureFrame() {
    if (frame) return;
    frame = document.createElement("iframe");
    frame.title = "WAVE";
    frame.allow = "clipboard-write";
    frame.src = ORIGIN + "/embed?site=" + encodeURIComponent(SITE) + "&name=" + encodeURIComponent(NAME) +
      "&host=" + encodeURIComponent(location.origin);
    panel.appendChild(frame);
  }
  function setOpen(v) {
    open = !!v;
    if (open) { ensureFrame(); panel.classList.toggle("large", size === "large"); }
    panel.hidden = !open;
    launch.hidden = open;
    if (open) focusFrame();
  }
  // 열면 바로 입력창에 쓸 수 있게 — iframe 에 초점을 넘기고 위젯에 입력창 초점을 부탁한다.
  // 처음 열 때는 아직 로드 전이라 wave:ready 를 받은 뒤에 한다.
  function focusFrame() {
    if (!frame) return;
    // 누른 그 순간(사용자 동작 안)에 iframe 에 초점을 줘야 브라우저가 막지 않는다 — 로드 전이어도 준다.
    try { frame.focus(); } catch (e) { /* 무시 */ }
    if (frameReady) toFrame({ type: "wave:focus" });
  }
  launch.addEventListener("click", function () { setOpen(true); });

  function toFrame(msg) { if (frame && frame.contentWindow) frame.contentWindow.postMessage(msg, ORIGIN); }
  function sendSso() {
    if (!frameReady) return;
    if (sso && sso.token) {
      toFrame({ type: "wave:sso", payload: sso });
      if (window.console) console.info("[WAVE] 사이트 로그인 정보(WAVE_SSO)를 위젯에 넘겼습니다. loginid=" + (sso.loginid || "(없음)"));
    } else {
      toFrame({ type: "wave:sso-none" });
      if (window.console) console.info("[WAVE] 사이트 로그인 정보(WAVE_SSO)가 없어 위젯에서 SSO 로그인이 필요합니다.");
    }
  }

  // ── 캡처 ──────────────────────────────────────────────────────────────────
  var capLib = null;
  function loadCapture() {
    if (window.__WAVE_H2C) return Promise.resolve(window.__WAVE_H2C);
    if (capLib) return capLib;
    capLib = new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = ORIGIN + "/embed-capture.js";
      s.async = true;
      s.onload = function () { window.__WAVE_H2C ? resolve(window.__WAVE_H2C) : reject(new Error("캡처 도구를 불러오지 못했습니다.")); };
      s.onerror = function () { capLib = null; reject(new Error("캡처 도구를 불러오지 못했습니다(이 사이트의 보안 설정이 막았을 수 있습니다).")); };
      document.head.appendChild(s);
    });
    return capLib;
  }

  function viewportCanvas() {
    return loadCapture().then(function (h2c) {
      return h2c(document.body, {
        x: window.scrollX, y: window.scrollY, width: window.innerWidth, height: window.innerHeight,
        scale: Math.min(window.devicePixelRatio || 1, 2), useCORS: true, logging: false, backgroundColor: "#ffffff",
        ignoreElements: function (el) { return el === host; }
      });
    });
  }

  function shrink(src, crop) {
    // crop: 화면 좌표(CSS px) 사각형 — 캔버스 배율로 바꿔 자른다. 긴 변 MAX_SIDE 로 줄인다.
    var k = src.width / window.innerWidth;
    var sx = crop ? crop.x * k : 0, sy = crop ? crop.y * k : 0;
    var sw = crop ? crop.w * k : src.width, sh = crop ? crop.h * k : src.height;
    var r = Math.min(1, MAX_SIDE / Math.max(sw, sh));
    var out = document.createElement("canvas");
    out.width = Math.max(1, Math.round(sw * r));
    out.height = Math.max(1, Math.round(sh * r));
    var g = out.getContext("2d");
    g.fillStyle = "#fff"; g.fillRect(0, 0, out.width, out.height);
    g.drawImage(src, sx, sy, sw, sh, 0, 0, out.width, out.height);
    var url = out.toDataURL("image/png"), name = "png";
    if (url.length * 0.75 > MAX_BYTES) { url = out.toDataURL("image/jpeg", 0.85); name = "jpg"; }
    if (url.length * 0.75 > MAX_BYTES) { url = out.toDataURL("image/jpeg", 0.7); }
    return { data_url: url, ext: name };
  }

  function stamp() {
    var d = new Date(), p = function (n) { return (n < 10 ? "0" : "") + n; };
    return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + "_" + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
  }

  function hideSelf(v) { host.style.visibility = v ? "hidden" : ""; }

  function captureFull(id) {
    hideSelf(true);
    // 위젯을 숨긴 화면이 그려진 다음 찍는다
    requestAnimationFrame(function () {
      viewportCanvas().then(function (c) {
        var r = shrink(c, null);
        hideSelf(false);
        toFrame({ type: "wave:captured", id: id, name: "screen_" + stamp() + "." + r.ext, data_url: r.data_url });
      }).catch(function (e) {
        hideSelf(false);
        toFrame({ type: "wave:capture-error", id: id, message: (e && e.message) || "화면을 캡처하지 못했습니다." });
      });
    });
  }

  var cancelArea = null;                  // 영역 고르는 중이면 취소 함수(위젯 쪽 Esc 도 이걸 부른다)
  function captureArea(id) {
    // 팝업은 잠시 숨긴다 — 팝업 아래 부분도 고를 수 있게
    panel.hidden = true;
    var veil = document.createElement("div"); veil.className = "veil";
    var tip = document.createElement("div"); tip.className = "tip";
    tip.innerHTML = "<span>끌어서 물어볼 영역을 고르세요</span><b>Esc 취소</b>";
    var box = null, start = null;
    root.appendChild(veil); root.appendChild(tip);
    // 버튼을 누른 순간 키보드 초점은 (숨긴) 위젯 iframe 안에 있다 — 이 페이지로 가져와야 Esc 가 들어온다
    veil.tabIndex = -1;
    try { window.focus(); veil.focus({ preventScroll: true }); } catch (e) { /* 초점 못 옮김 — 위젯 쪽 Esc 로도 취소된다 */ }
    loadCapture().catch(function () {});        // 고르는 동안 미리 받아 둔다

    function cleanup() {
      cancelArea = null;
      window.removeEventListener("keydown", onKey, true);
      veil.remove(); tip.remove(); if (box) box.remove();
      panel.hidden = !open;
    }
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); cleanup(); toFrame({ type: "wave:capture-error", id: id, cancelled: true }); }
    }
    window.addEventListener("keydown", onKey, true);
    cancelArea = function () { cleanup(); toFrame({ type: "wave:capture-error", id: id, cancelled: true }); };
    veil.addEventListener("pointerdown", function (e) {
      start = { x: e.clientX, y: e.clientY };
      box = document.createElement("div"); box.className = "box";
      root.appendChild(box);
      veil.style.background = "transparent";
      veil.setPointerCapture && veil.setPointerCapture(e.pointerId);
    });
    veil.addEventListener("pointermove", function (e) {
      if (!start || !box) return;
      var x = Math.min(start.x, e.clientX), y = Math.min(start.y, e.clientY);
      box.style.left = x + "px"; box.style.top = y + "px";
      box.style.width = Math.abs(e.clientX - start.x) + "px"; box.style.height = Math.abs(e.clientY - start.y) + "px";
    });
    veil.addEventListener("pointerup", function (e) {
      if (!start) return;
      var rect = { x: Math.min(start.x, e.clientX), y: Math.min(start.y, e.clientY),
                   w: Math.abs(e.clientX - start.x), h: Math.abs(e.clientY - start.y) };
      start = null;
      cleanup();
      if (rect.w < 12 || rect.h < 12) { toFrame({ type: "wave:capture-error", id: id, cancelled: true }); return; }
      hideSelf(true);
      requestAnimationFrame(function () {
        viewportCanvas().then(function (c) {
          var r = shrink(c, rect);
          hideSelf(false);
          toFrame({ type: "wave:captured", id: id, name: "area_" + stamp() + "." + r.ext, data_url: r.data_url });
        }).catch(function (err) {
          hideSelf(false);
          toFrame({ type: "wave:capture-error", id: id, message: (err && err.message) || "화면을 캡처하지 못했습니다." });
        });
      });
    });
  }

  // ── 화면 내용(글자) ───────────────────────────────────────────────────────
  // 위젯이 부탁할 때만(화면 동기화를 켜고 보낼 때) 지금 보이는 부분의 글자를 뽑아 넘긴다. HTML 은 보내지 않는다.
  //   · 버튼·입력칸·숨김 요소·위젯 자신은 뺀다. 입력칸 값은 보내지 않는다(select 는 고른 값만).
  //     머리말·꼬리말·옆 영역(header·footer·aside)은 그대로 읽는다(화면 이름·조회 조건·기준 정보).
  //     메뉴(nav)는 전체 목록 대신 지금 고른 메뉴만 "현재 메뉴: A" 한 줄로(빵부스러기는 "현재 위치: A > B > C").
  //   · 이름·값 짝(dt/dd, th+td 두 칸 행, label)은 "이름: 값" 한 줄, 표는 짧은 Markdown 표(보이는 행만)
  //   · 같은 줄 반복은 한 번만. 사이트가 data-wave-ignore 를 붙인 곳은 빼고,
  //     data-wave-area 를 붙인 곳이 있으면 그 안만 읽는다(스크롤 밖도 포함).
  //   · 차트(canvas·svg)·다른 출처 iframe 은 글자로 못 읽는다 — 개수만 알려 캡처를 권한다.
  var MAX_PAGE_CHARS = 20000;             // 서버(qai_utils/page_context.MAX_CHARS)와 같은 값
  var SKIP_TAGS = { SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEMPLATE: 1, 
                    BUTTON: 1, INPUT: 1, TEXTAREA: 1, OPTION: 1, DATALIST: 1, OBJECT: 1, EMBED: 1, VIDEO: 1, AUDIO: 1, IMG: 1 };
  var SKIP_ROLES = { menu: 1, menubar: 1, toolbar: 1, dialog: 1, tablist: 1 };

  function oneLine(t) { return String(t || "").replace(/\s+/g, " ").trim(); }
  function cellText(c) { return oneLine(c.innerText || c.textContent).replace(/\|/g, "/"); }

  // full = 위젯의 [전체 텍스트] — 스크롤 밖까지 페이지 전체(이미 그려진 것만. 가상 스크롤 표는 그려진 행만)
  function readPage(full) {
    var areas = Array.prototype.slice.call(document.querySelectorAll("[data-wave-area]"));
    var whole = areas.length > 0 || !!full; // 지정 영역이거나 [전체 텍스트]이면 스크롤 밖도 읽는다
    var W = window.innerWidth, H = window.innerHeight;
    var lines = [], seen = {}, size = 0, cut = false, stat = { tables: 0, charts: 0, frames: 0 };
    var inline = "";

    function push(line) {
      line = String(line || "").replace(/[ \t]+$/g, "");
      if (!line.trim() || cut) return;
      var key = line.trim();
      if (seen[key] && !/^\|/.test(key)) return;  // 같은 글 반복은 한 번만(표 행은 그대로)
      seen[key] = 1;
      if (size + line.length + 1 > MAX_PAGE_CHARS) { cut = true; return; }
      lines.push(line); size += line.length + 1;
    }
    function flush() { var t = oneLine(inline); if (t && !/^[-:]$/.test(t)) push(t); inline = ""; }
    function onScreen(el) {
      if (whole) return true;
      var r = el.getBoundingClientRect();
      return !(r.bottom < 0 || r.top > H || r.right < 0 || r.left > W);
    }
    function hidden(el, cs) {
      return el.hidden || el.getAttribute("aria-hidden") === "true" || cs.display === "none" ||
             cs.visibility === "hidden" || cs.opacity === "0";
    }

    function table(t) {
      var rows = Array.prototype.slice.call(t.rows || []);
      if (!rows.length) return;
      var head = t.tHead && t.tHead.rows.length ? t.tHead.rows[t.tHead.rows.length - 1] : null;
      var body = rows.filter(function (r) { return r !== head && (!t.tHead || r.parentNode !== t.tHead); });
      // 머리줄 없이 두 칸짜리(이름 | 값) 표는 "이름: 값" 으로
      if (!head && body.every(function (r) { return r.cells.length === 2 && r.cells[0].tagName === "TH"; })) {
        body.forEach(function (r) { if (onScreen(r)) push(cellText(r.cells[0]) + ": " + cellText(r.cells[1])); });
        return;
      }
      if (!head && body.length && body[0].querySelector("th")) head = body.shift();
      var vis = body.filter(onScreen);
      if (!vis.length && !head) return;
      stat.tables++;
      var cap = t.caption ? oneLine(t.caption.textContent) : "";
      if (cap) push("표: " + cap);
      var n = 0;
      [head].concat(vis).forEach(function (r) { if (r) n = Math.max(n, r.cells.length); });
      if (head) {
        push("|" + Array.prototype.map.call(head.cells, cellText).join("|") + "|");
        push("|" + new Array(n + 1).join("-|"));
      }
      vis.forEach(function (r) { push("|" + Array.prototype.map.call(r.cells, cellText).join("|") + "|"); });
      if (vis.length < body.length) push("(표 " + body.length + "행 중 화면에 보이는 " + vis.length + "행)");
    }

    // 메뉴(nav) — 고른 항목만. 빵부스러기(breadcrumb)는 전체를 " > " 로 잇는다. 고른 게 없으면 뺀다.
    function nav(el) {
      var label = ((el.getAttribute("aria-label") || "") + " " + (el.className || "")).toLowerCase();
      var items, crumb = /breadcrumb|경로|위치/.test(label);
      if (crumb) {
        items = Array.prototype.slice.call(el.querySelectorAll("li, a")).filter(function (x) { return !x.querySelector("li, a"); });
      } else {
        items = Array.prototype.slice.call(el.querySelectorAll(
          "[aria-current]:not([aria-current='false']), [aria-selected='true'], .active, .selected, .current, .on"));
      }
      var names = [];
      items.forEach(function (x) {
        var t = oneLine(x.innerText || x.textContent);
        if (t && t.length <= 40 && names.indexOf(t) < 0) names.push(t);
      });
      if (names.length) { flush(); push((crumb ? "현재 위치: " : "현재 메뉴: ") + names.slice(0, 6).join(" > ")); }
    }

    function walk(node, noText) {
      for (var c = node.firstChild; c && !cut; c = c.nextSibling) {
        if (c.nodeType === 3) { if (!noText) inline += " " + c.nodeValue; continue; }
        if (c.nodeType !== 1 || c === host) continue;
        var tag = c.tagName;
        if (tag === "CANVAS" || tag === "svg" || tag === "SVG") { if (onScreen(c)) stat.charts++; continue; }
        if (tag === "IFRAME" || tag === "FRAME") { if (onScreen(c)) stat.frames++; continue; }
        if (SKIP_TAGS[tag] || c.hasAttribute("data-wave-ignore") || SKIP_ROLES[c.getAttribute("role")]) continue;
        if (tag === "NAV" || c.getAttribute("role") === "navigation") { if (onScreen(c)) nav(c); continue; }   // 다른 곳처럼 보일 때만
        if (tag === "SELECT") {
          var o = c.options && c.options[c.selectedIndex];
          if (o && onScreen(c)) inline += " [" + oneLine(o.text) + "]";
          continue;
        }
        // 화면 밖이면 건너뛴다(높이 0 인 감싸개는 자식이 밖으로 넘칠 수 있어 들어가 본다)
        if (!onScreen(c) && c.getBoundingClientRect().height > 0) continue;
        var cs = window.getComputedStyle(c);
        if (hidden(c, cs)) continue;
        if (tag === "TABLE") { flush(); table(c); continue; }
        if (tag === "BR") { flush(); continue; }
        var block = !/^inline/.test(cs.display) || tag === "LI" || tag === "TR";
        if (/^H[1-4]$/.test(tag)) { flush(); var h = oneLine(c.innerText); if (h) push("## " + h); continue; }
        if (tag === "DT") { flush(); inline = oneLine(c.innerText) + ":"; continue; }
        if (tag === "LABEL") {
          // 라벨 글자만 "이름:" 으로, 안의 목록 상자 등은 따로 읽는다. 값이 없으면(입력칸뿐) 라벨도 뺀다
          var own = "", before = inline;
          for (var k = c.firstChild; k; k = k.nextSibling) if (k.nodeType === 3) own += k.nodeValue;
          own = oneLine(own);
          if (own) inline += " " + own + ":";
          var mark = inline.length;
          walk(c, true);
          if (!oneLine(inline.slice(mark))) inline = before;
          continue;
        }
        if (block && tag !== "DD") flush();
        if (tag === "LI") inline = "- ";
        walk(c);
        if (block) flush();
      }
    }

    if (areas.length) areas.forEach(function (a) { if (!a.hasAttribute("data-wave-ignore")) { walk(a); flush(); } });
    else walk(document.body);
    flush();
    var url = location.origin + location.pathname;  // 검색어(?…)는 토큰이 섞일 수 있어 뺀다
    return { title: oneLine(document.title), url: url, text: lines.join("\n"), truncated: cut,
             tables: stat.tables, charts: stat.charts, frames: stat.frames, area: areas.length > 0, full: !!full };
  }

  function sendPage(id, full) {
    try {
      var p = readPage(full);
      if (!p.text) { toFrame({ type: "wave:page-error", id: id, message: "읽을 글자가 없어 화면 내용 없이 보냈습니다." }); return; }
      p.type = "wave:page"; p.id = id;
      toFrame(p);
    } catch (e) {
      toFrame({ type: "wave:page-error", id: id, message: "화면 내용 없이 보냈습니다." });
    }
  }

  // ── 팝업(WAVE)과 주고받기 — WAVE 주소에서 온 것만 받는다 ─────────────────────
  window.addEventListener("message", function (e) {
    if (!frame || e.source !== frame.contentWindow || e.origin !== ORIGIN) return;
    var d = e.data || {};
    if (d.type === "wave:ready") { frameReady = true; sendSso(); applySize(); if (open) focusFrame(); }
    else if (d.type === "wave:size") {
      size = d.size === "large" ? "large" : "normal";
      try { localStorage.setItem("wave-embed-size", size); } catch (err) { /* 저장소 막힘 */ }
      applySize();
    }
    else if (d.type === "wave:close") setOpen(false);
    else if (d.type === "wave:capture") (d.mode === "area" ? captureArea : captureFull)(d.id);
    else if (d.type === "wave:read-page") sendPage(d.id, !!d.full);
    else if (d.type === "wave:capture-cancel") { if (cancelArea) cancelArea(); }
  });

  // ── 상대 사이트가 쓰는 함수 ───────────────────────────────────────────────
  window.WAVE = {
    open: function () { setOpen(true); },
    close: function () { setOpen(false); },
    login: function (payload) { sso = payload || null; sendSso(); }
  };
})();
