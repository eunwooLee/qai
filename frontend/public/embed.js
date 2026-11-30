/*!
 * WAVE 위젯 — 다른 사내 사이트에 WAVE 를 띄운다. (양산품질그룹 SystemQR)
 *
 * 넣는 법(상대 사이트, 한 줄):
 *   <script src="https://WAVE주소/embed.js" data-site="spc" data-name="SPC 모니터링" defer></script>
 *   (data-site: 구분용 영문 이름, data-name: WAVE 창 머리줄에 "○○에서 열림" 으로 보일 이름 — 둘 다 선택)
 *
 * 상대 사이트가 같은 사내 SSO 를 쓰면 로그인 화면 없이 바로 쓸 수 있다(선택):
 *   window.WAVE_SSO = { token, loginid, username, sabun, deptname };   // 스크립트보다 먼저
 *   또는 나중에  WAVE.login({ token, loginid, username, sabun, deptname });
 *
 * 하는 일
 *   · 오른쪽 아래 [WAVE 에게 묻기] 버튼 → 팝업(iframe: WAVE/embed)
 *   · 화면 캡처 — 팝업 안 [화면 캡처]·[영역 선택] 을 누를 때만 이 페이지를 그림으로 떠서 넘긴다
 *     (html2canvas 를 WAVE 서버에서 받아 쓴다 — embed-capture.js. 처음 캡처할 때만 내려받는다)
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
    "<button class='launch' type='button' aria-label='WAVE 에게 묻기'>" + MARK + "WAVE<small>에게 묻기</small></button>" +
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

  function captureArea(id) {
    // 팝업은 잠시 숨긴다 — 팝업 아래 부분도 고를 수 있게
    panel.hidden = true;
    var veil = document.createElement("div"); veil.className = "veil";
    var tip = document.createElement("div"); tip.className = "tip";
    tip.innerHTML = "<span>끌어서 물어볼 영역을 고르세요</span><b>Esc 취소</b>";
    var box = null, start = null;
    root.appendChild(veil); root.appendChild(tip);
    loadCapture().catch(function () {});        // 고르는 동안 미리 받아 둔다

    function cleanup() {
      window.removeEventListener("keydown", onKey, true);
      veil.remove(); tip.remove(); if (box) box.remove();
      panel.hidden = !open;
    }
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); cleanup(); toFrame({ type: "wave:capture-error", id: id, cancelled: true }); }
    }
    window.addEventListener("keydown", onKey, true);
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

  // ── 팝업(WAVE)과 주고받기 — WAVE 주소에서 온 것만 받는다 ─────────────────────
  window.addEventListener("message", function (e) {
    if (!frame || e.source !== frame.contentWindow || e.origin !== ORIGIN) return;
    var d = e.data || {};
    if (d.type === "wave:ready") { frameReady = true; sendSso(); applySize(); }
    else if (d.type === "wave:size") {
      size = d.size === "large" ? "large" : "normal";
      try { localStorage.setItem("wave-embed-size", size); } catch (err) { /* 저장소 막힘 */ }
      applySize();
    }
    else if (d.type === "wave:close") setOpen(false);
    else if (d.type === "wave:capture") (d.mode === "area" ? captureArea : captureFull)(d.id);
  });

  // ── 상대 사이트가 쓰는 함수 ───────────────────────────────────────────────
  window.WAVE = {
    open: function () { setOpen(true); },
    close: function () { setOpen(false); },
    login: function (payload) { sso = payload || null; sendSso(); }
  };
})();
