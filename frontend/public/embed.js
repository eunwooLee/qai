/*!
 * WAVE 위젯 — 다른 사내 사이트에 WAVE 를 띄운다. (양산품질그룹 SystemQR)
 *
 * 넣는 법(상대 사이트, 한 줄):
 *   <script src="https://WAVE주소/embed.js" defer></script>
 *   사이트 이름은 여기 적지 않는다 — WAVE 의 embed_sites.yaml 이 이 페이지 주소로 찾는다.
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
 * WAVE 쪽 목록(embed_sites.yaml 또는 .env QAI_EMBED_ORIGINS)에 이 사이트 주소가 있어야 팝업이 열린다.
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
  var Z = 2147483000;
  var MAX_SIDE = 2000;                    // 캡처 긴 변 — 이미지 모델이 읽기에 충분
  var MAX_BYTES = 4.5 * 1024 * 1024;      // WAVE 첨부 한도(장당 5MB) 아래로
  var MARK = "<svg viewBox='0 0 24 24' aria-hidden='true'><g fill='currentColor' transform='translate(0.3 0)'><rect x='1.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='1.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='1.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='4.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='4.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='4.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='4.50' y='10.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='4.50' y='7.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='7.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='10.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='7.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='7.50' y='4.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='10.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='10.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='10.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='10.50' y='10.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='13.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='13.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='16.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='16.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='16.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='1'/><rect x='19.50' y='19.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='19.50' y='16.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='19.50' y='13.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='19.50' y='10.50' width='2.4' height='2.4' rx='.55' opacity='0.55'/><rect x='19.50' y='7.50' width='2.4' height='2.4' rx='.55' opacity='1'/></g></svg>";

  var sso = window.WAVE_SSO || null;
  // 사이트 토큰 — WAVE 의 embed_sites.yaml 에 이 사이트의 token_key(사이트가 SSO 토큰을 넣어 두는 저장소 키 이름)가
  // 적혀 있으면, 위젯이 그 이름을 알려 준다(wave:token-key). 그 키 **하나만** 읽어 WAVE_SSO 처럼 넘긴다.
  // 이름은 이 사이트에 기억해 두고 다음부터는 버튼을 누르는 순간 읽는다(그래야 작은 창을 안 연다).
  // 사이트가 WAVE_SSO 를 직접 넘기면 그쪽이 먼저다. 만료된 토큰은 넘기지 않는다(작은 창 로그인으로).
  var siteSso = !sso, tokenKey = "";
  try { tokenKey = localStorage.getItem("wave-embed-token-key") || ""; } catch (e) { /* 저장소 막힘 */ }
  function jwtClaims(t) {
    try {
      var p = t.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
      return JSON.parse(decodeURIComponent(escape(atob(p + "===".slice((p.length + 3) % 4)))));
    } catch (e) { return null; }
  }
  function readSiteToken() {
    if (!siteSso || !tokenKey) return false;
    var t = "";
    try { t = localStorage.getItem(tokenKey) || sessionStorage.getItem(tokenKey) || ""; } catch (e) { t = ""; }
    t = String(t).replace(/^\s*"|"\s*$/g, "").trim();
    var c = t ? jwtClaims(t) : null;
    if (t && c && c.exp && c.exp * 1000 < Date.now() + 30000) t = "";      // 만료(30초 안 포함)
    var before = sso && sso.token;
    sso = t ? { token: t, loginid: (c && (c.loginid || c.userid)) || "", username: (c && c.username) || "",
                deptname: (c && c.deptname) || "", sabun: (c && c.sabun) || "", site_token: true } : null;
    return (sso && sso.token) !== before;
  }
  readSiteToken();
  // 페이지가 뜰 때 이 사이트의 키 이름을 미리 받아 둔다 — 처음 방문해도 버튼을 누르는 순간 토큰이 있게(작은 창을 안 열게).
  // 위젯 화면 전체가 아니라 짧은 JSON 하나다. WAVE_SSO 를 직접 넘기는 사이트는 받지 않는다.
  if (siteSso && window.fetch) {
    fetch(ORIGIN + "/api/embed/site?origin=" + encodeURIComponent(location.origin), { credentials: "omit" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (c) {
        if (!c) return;
        var k = typeof c.token_key === "string" && /^[A-Za-z0-9_.:-]{1,100}$/.test(c.token_key) ? c.token_key : "";
        tokenKey = k;
        try { k ? localStorage.setItem("wave-embed-token-key", k) : localStorage.removeItem("wave-embed-token-key"); } catch (e) { /* 저장소 막힘 */ }
        if (readSiteToken()) sendSso();
      })
      .catch(function () { /* 못 받으면 위젯이 열린 뒤 알려 준다(wave:token-key) */ });
  }
  // 창 크기(기본 440×720 ↔ 크게) — 이 사이트에서 고른 것을 기억한다
  var size = "normal";
  try { if (localStorage.getItem("wave-embed-size") === "large") size = "large"; } catch (e) { /* 저장소 막힘 */ }
  var frame = null, frameReady = false, open = false;
  // 자동 로그인 — 브라우저는 누른 순간에 연 창만 허용한다. 그래서 WAVE 버튼을 누를 때 로그인이 안 된
  // 사이트면(위젯이 알려 준 마지막 상태, 처음이면 안 된 것으로 본다) 작은 창을 같이 열어 두고,
  // 위젯이 로그인 주소를 주면(wave:login-url) 그 창을 그리로 보낸다. 로그인되면 창은 알아서 닫힌다.
  var authed = false, loginWin = null, loginCode = "";
  try { authed = localStorage.getItem("wave-embed-authed") === "1"; } catch (e) { /* 저장소 막힘 */ }
  function openLoginWin() {
    if (authed || (sso && sso.token) || (loginWin && !loginWin.closed)) return;
    var sc = window.screen, W = 100, H = 100, x0 = sc.availLeft || 0, y0 = sc.availTop || 0;
    try {
      loginWin = window.open("about:blank", "wave-login", "popup=yes,width=" + W + ",height=" + H +
        ",left=" + (x0 + sc.availWidth - W) + ",top=" + (y0 + sc.availHeight - H));
    } catch (e) { loginWin = null; }
    if (loginWin && frameReady) toFrame({ type: "wave:login-window" });
  }
  function closeLoginWin() { try { if (loginWin && !loginWin.closed) loginWin.close(); } catch (e) { /* 무시 */ } loginWin = null; }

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
    place();
    toFrame({ type: "wave:size-state", size: size });
  }

  // 창 옮기기 — 위젯 머리줄을 끌면(EmbedApp → wave:move) 창의 오른쪽·아래 여백을 바꾼다.
  // 화면 밖으로는 못 나가고, 놓은 자리는 이 사이트에 기억해 다음에 열 때 그 자리에 연다.
  // 머리줄을 두 번 누르면(wave:move-reset) 원래 오른쪽 아래로. 닫힌 띄우기 버튼은 늘 오른쪽 아래.
  var GAP = 24, pos = null, dragFrom = null;
  try { pos = JSON.parse(localStorage.getItem("wave-embed-pos") || "null"); } catch (e) { pos = null; }
  if (!pos || !isFinite(pos.r) || !isFinite(pos.b)) pos = null;
  function place() {
    var r = GAP, b = GAP;
    if (open && pos) {
      r = Math.min(Math.max(pos.r, 0), Math.max(0, window.innerWidth - panel.offsetWidth));
      b = Math.min(Math.max(pos.b, 0), Math.max(0, window.innerHeight - panel.offsetHeight));
    }
    host.style.right = r + "px"; host.style.bottom = b + "px";
    return { r: r, b: b };
  }
  function moveBy(dx, dy) {
    if (!open || !isFinite(dx) || !isFinite(dy)) return;
    if (!dragFrom) dragFrom = place();
    pos = { r: dragFrom.r - dx, b: dragFrom.b - dy };
    pos = place();
  }
  function moveEnd() {
    dragFrom = null;
    try { if (pos) localStorage.setItem("wave-embed-pos", JSON.stringify(pos)); } catch (e) { /* 저장소 막힘 */ }
  }
  function moveReset() {
    pos = null; dragFrom = null;
    try { localStorage.removeItem("wave-embed-pos"); } catch (e) { /* 저장소 막힘 */ }
    place();
  }
  window.addEventListener("resize", function () { if (open) place(); });

  function mount() { if (!host.isConnected) (document.body || document.documentElement).appendChild(host); }
  if (document.body) mount(); else document.addEventListener("DOMContentLoaded", mount);

  function ensureFrame() {
    if (frame) return;
    frame = document.createElement("iframe");
    frame.title = "WAVE";
    frame.allow = "clipboard-write";
    frame.src = ORIGIN + "/embed?host=" + encodeURIComponent(location.origin);
    panel.appendChild(frame);
  }
  function setOpen(v) {
    open = !!v;
    if (open) { ensureFrame(); panel.classList.toggle("large", size === "large"); }
    panel.hidden = !open;
    launch.hidden = open;
    place();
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
  launch.addEventListener("click", function () {
    if (readSiteToken()) sendSso();     // 사이트에서 사용자가 바뀌었거나 토큰이 새로 났다
    openLoginWin(); setOpen(true);
  });

  function toFrame(msg) { if (frame && frame.contentWindow) frame.contentWindow.postMessage(msg, ORIGIN); }
  function sendSso() {
    if (!frameReady) return;
    if (sso && sso.token) {
      toFrame({ type: "wave:sso", payload: sso });
      if (window.console) console.info("[WAVE] 사이트 로그인 정보(" + (sso.site_token ? tokenKey : "WAVE_SSO") + ")를 위젯에 넘겼습니다. loginid=" + (sso.loginid || "(없음)"));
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

  // 같은 주소 iframe 의 문서(본문을 iframe 에 띄우는 사이트). 다른 주소면 null
  function frameDoc(f) {
    try { var d = f.contentDocument; return d && d.body ? d : null; } catch (e) { return null; }
  }
  function visibleFrames() {
    return Array.prototype.filter.call(document.querySelectorAll("iframe"), function (f) {
      var b = f.getBoundingClientRect();
      return b.width > 40 && b.height > 40 && b.bottom > 0 && b.right > 0 && b.top < window.innerHeight && b.left < window.innerWidth;
    });
  }
  function viewportCanvas() {
    var scale = Math.min(window.devicePixelRatio || 1, 2);
    return loadCapture().then(function (h2c) {
      return h2c(document.body, {
        x: window.scrollX, y: window.scrollY, width: window.innerWidth, height: window.innerHeight,
        scale: scale, useCORS: true, logging: false, backgroundColor: "#ffffff",
        ignoreElements: function (el) { return el === host; }
      }).then(function (top) {
        // 같은 주소 iframe 은 그 안을 따로 찍어 제자리에 겹친다(캡처 도구는 iframe 안을 그리지 않는다)
        var frames = visibleFrames().filter(frameDoc);
        return frames.reduce(function (p, f) {
          return p.then(function () {
            var d = frameDoc(f), w = d.defaultView, b = f.getBoundingClientRect();
            return h2c(d.body, { x: w.scrollX, y: w.scrollY, width: w.innerWidth, height: w.innerHeight,
                                 scale: scale, useCORS: true, logging: false, backgroundColor: "#ffffff" })
              .then(function (c) {
                var k = top.width / window.innerWidth;
                top.getContext("2d").drawImage(c, (b.left + f.clientLeft) * k, (b.top + f.clientTop) * k, w.innerWidth * k, w.innerHeight * k);
              }, function () { /* 이 iframe 만 못 찍음 — 나머지는 그대로 */ });
          });
        }, Promise.resolve()).then(function () { return top; });
      });
    });
  }

  // 캡처 도구(html2canvas)가 못 찍는 곳 — WebGL 차트(그린 뒤 버퍼를 비워 흰색이 된다), 다른 출처 그림이 섞인 캔버스,
  // iframe. 고른 영역(없으면 화면)에 이런 게 보이면 브라우저 화면 공유(이 탭)로 실제 화면을 한 장 찍는다.
  function blankCanvas(c) {
    try {
      var t = document.createElement("canvas"); t.width = 48; t.height = 48;
      var g = t.getContext("2d"); g.drawImage(c, 0, 0, 48, 48);
      var d = g.getImageData(0, 0, 48, 48).data;
      for (var i = 3; i < d.length; i += 4) if (d[i]) return false;
      return true;                         // 전부 투명 — 버퍼가 비었다(WebGL) 또는 아직 안 그렸다
    } catch (e) { return true; }           // 다른 출처 그림으로 오염 — 읽을 수 없다
  }
  function needsTab(rect) {
    var R = rect || { x: 0, y: 0, w: window.innerWidth, h: window.innerHeight };
    var els = Array.prototype.slice.call(document.querySelectorAll("canvas, iframe"));
    for (var i = 0; i < els.length; i++) {
      var b = els[i].getBoundingClientRect(), fr = els[i].ownerDocument.defaultView.frameElement;
      if (fr && els[i].ownerDocument !== document) {   // 같은 주소 iframe 안의 캔버스 — 바깥 화면 좌표로
        var fb = fr.getBoundingClientRect();
        b = { left: b.left + fb.left, right: b.right + fb.left, top: b.top + fb.top, bottom: b.bottom + fb.top };
      }
      var w = Math.min(b.right, R.x + R.w) - Math.max(b.left, R.x), h = Math.min(b.bottom, R.y + R.h) - Math.max(b.top, R.y);
      if (w < 40 || h < 40) continue;      // 고른 곳에 거의 안 걸친다
      if (els[i].tagName === "IFRAME") {
        var d = frameDoc(els[i]);
        if (!d) return true;               // 다른 주소 iframe — 캡처 도구로는 못 찍는다
        els = els.concat(Array.prototype.slice.call(d.querySelectorAll("canvas, iframe")));   // 같은 주소면 안의 캔버스를 본다
        continue;
      }
      if (blankCanvas(els[i])) return true;
    }
    return false;
  }
  function tabCanvas() {
    var md = navigator.mediaDevices;
    if (!md || !md.getDisplayMedia) return Promise.reject(new Error("화면 공유를 쓸 수 없는 브라우저입니다."));
    return md.getDisplayMedia({ video: { displaySurface: "browser" }, audio: false,
                                preferCurrentTab: true, selfBrowserSurface: "include" }).then(function (stream) {
      return new Promise(function (resolve, reject) {
        var v = document.createElement("video");
        var stop = function () { stream.getTracks().forEach(function (t) { t.stop(); }); };
        v.muted = true; v.playsInline = true; v.srcObject = stream;
        v.onloadedmetadata = function () {
          v.play().catch(function () {});
          // 공유 확인 창이 사라진 뒤의 화면을 찍는다
          setTimeout(function () {
            try {
              var c = document.createElement("canvas"); c.width = v.videoWidth; c.height = v.videoHeight;
              c.getContext("2d").drawImage(v, 0, 0);
              stop(); resolve(c);
            } catch (e) { stop(); reject(e); }
          }, 500);
        };
      });
    });
  }
  // 화면 공유를 거절·취소하면 원래 캡처로(차트 자리는 비어도 나머지는 간다)
  function whiteRatio(c, crop) {
    try {
      var k = c.width / window.innerWidth, t = document.createElement("canvas"); t.width = 160; t.height = 100;
      var g = t.getContext("2d");
      if (crop) g.drawImage(c, crop.x * k, crop.y * k, crop.w * k, crop.h * k, 0, 0, 160, 100); else g.drawImage(c, 0, 0, 160, 100);
      var d = g.getImageData(0, 0, 160, 100).data, n = 0;
      for (var i = 0; i < d.length; i += 4) if (d[i] > 250 && d[i + 1] > 250 && d[i + 2] > 250) n++;
      return n / (d.length / 4);
    } catch (e) { return 0; }
  }
  // 캡처가 통째로 하얗게 나오면(캡처 도구가 이 화면을 못 그린 것) 화면 공유로 다시 찍고, 그것도 안 되면 하얀 그림을 보내지 않는다
  function snap(rect) {
    var first = needsTab(rect) ? tabCanvas().catch(function () { return viewportCanvas(); }) : viewportCanvas();
    return first.then(function (c) {
      if (whiteRatio(c, rect) < 0.999) return c;
      return tabCanvas().then(function (t) { return t; }, function () {
        throw new Error("이 화면은 캡처 도구가 그리지 못해 하얗게 나왔습니다. 윈도우 캡처(Win+Shift+S) 후 Ctrl+V 로 붙여 넣어 주세요.");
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
      snap(null).then(function (c) {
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
        snap(rect).then(function (c) {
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
  var MAX_PAGE_CHARS = 20000;             // 화면 동기화 — 서버(qai_utils/page_context.MAX_CHARS)와 같은 값
  // [전체 텍스트]는 자르지 않고 통째로 읽는다. 줄이는 건 서버 필터(page_context.squeeze)가 한다.
  // 이 값은 전송이 멈추지 않게 막는 마지막 울타리일 뿐이다.
  var FULL_PAGE_CHARS = 1000000;
  var SKIP_TAGS = { SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEMPLATE: 1, 
                    BUTTON: 1, INPUT: 1, TEXTAREA: 1, OPTION: 1, DATALIST: 1, OBJECT: 1, EMBED: 1, VIDEO: 1, AUDIO: 1, IMG: 1 };
  // 모달(dialog)은 뺐었지만, 열려 보이는 모달은 사용자가 지금 보는 것이라 읽는다(닫힌 건 숨김 판정으로 빠진다)
  var SKIP_ROLES = { menu: 1, menubar: 1, toolbar: 1, tablist: 1 };

  // 차트 데이터 — 그림(canvas·svg)은 글자가 없지만, 사이트가 쓰는 차트 라이브러리가 페이지에 보이면
  // 그 차트의 원래 값(가로축 이름·계열 값)을 꺼내 표로 옮긴다. 못 꺼내면 null(그때는 캡처로).
  //   Chart.js(window.Chart) · ECharts(window.echarts) · Highcharts(window.Highcharts) · Plotly(그래프 div 의 .data)
  var chartDone = [];
  function chartSeries(el) {
    var W = (el.ownerDocument && el.ownerDocument.defaultView) || window, k, a, i;   // iframe 안 차트는 그 창의 전역에서 찾는다
    try {
      if (el.tagName === "CANVAS" && W.Chart && W.Chart.getChart) {
        var cj = W.Chart.getChart(el);
        if (cj && cj.data) return { key: cj, title: (cj.options && cj.options.plugins && cj.options.plugins.title && cj.options.plugins.title.text) || "",
          labels: cj.data.labels || [], series: (cj.data.datasets || []).map(function (d) { return { name: d.label || "", data: d.data || [] }; }) };
      }
      if (W.echarts && W.echarts.getInstanceByDom) {
        for (a = el, i = 0; a && i < 4; a = a.parentElement, i++) {
          var ec = W.echarts.getInstanceByDom(a);
          if (!ec) continue;
          var o = ec.getOption() || {}, x = (o.xAxis && o.xAxis[0]) || {}, y = (o.yAxis && o.yAxis[0]) || {};
          var cat = x.data || y.data || [];
          return { key: ec, title: (o.title && o.title[0] && o.title[0].text) || "", labels: cat,
            series: (o.series || []).map(function (sr) { return { name: sr.name || "", data: sr.data || [] }; }) };
        }
      }
      if (W.Highcharts && W.Highcharts.charts) {
        var hc = W.Highcharts.charts.filter(function (c) { return c && c.container && c.container.contains(el); })[0];
        if (hc) return { key: hc, title: (hc.title && hc.title.textStr) || "", labels: (hc.xAxis && hc.xAxis[0] && hc.xAxis[0].categories) || [],
          series: hc.series.map(function (sr) { return { name: sr.name || "", data: sr.points.map(function (pt) { return [pt.category != null ? pt.category : pt.x, pt.y]; }) }; }) };
      }
      // 번들 안에 숨은 차트(전역 없음) — React 화면이면 차트 컴포넌트에 넘긴 값(props)을 찾아본다
      //   react-chartjs-2 <Bar data={{labels, datasets}}> · echarts-for-react <ReactECharts option={...}>
      var fk = Object.keys(el).filter(function (n) { return n.indexOf("__reactFiber$") === 0 || n.indexOf("__reactInternalInstance$") === 0; })[0];
      for (var fb = fk ? el[fk] : null, d = 0; fb && d < 15; fb = fb["return"], d++) {
        var pr = fb.memoizedProps;
        if (!pr || typeof pr !== "object") continue;
        if (pr.data && Array.isArray(pr.data.datasets)) return { key: pr.data, title: "", labels: pr.data.labels || [],
          series: pr.data.datasets.map(function (ds) { return { name: ds.label || "", data: ds.data || [] }; }) };
        if (pr.option && Array.isArray(pr.option.series)) {
          var po = pr.option, px = [].concat(po.xAxis || [])[0] || {}, py = [].concat(po.yAxis || [])[0] || {};
          return { key: po, title: ([].concat(po.title || [])[0] || {}).text || "", labels: px.data || py.data || [],
            series: po.series.map(function (sr) { return { name: sr.name || "", data: sr.data || [] }; }) };
        }
      }
      for (a = el, i = 0; a && i < 6; a = a.parentElement, i++) {
        if (a.classList && a.classList.contains("js-plotly-plot") && Array.isArray(a.data)) {
          return { key: a, title: (a.layout && a.layout.title && (a.layout.title.text || a.layout.title)) || "", labels: [],
            series: a.data.map(function (t) { return { name: t.name || "", data: (t.y || []).map(function (v, j) { return t.x ? [t.x[j], v] : v; }) }; }) };
        }
      }
    } catch (e) { /* 라이브러리 버전이 달라 모양이 다르다 — 못 읽은 것으로 */ }
    return null;
  }
  function chartRows(el) {
    var c = chartSeries(el);
    if (!c || !c.series.length) return null;
    if (chartDone.indexOf(c.key) >= 0) return [];        // 같은 차트의 다른 층(canvas 여러 장)
    chartDone.push(c.key);
    var val = function (v) { return v && typeof v === "object" ? (Array.isArray(v) ? v[v.length - 1] : (v.y != null ? v.y : v.value)) : v; };
    var lab = function (v, j) { return v && typeof v === "object" ? (Array.isArray(v) ? v[0] : (v.x != null ? v.x : v.name)) : c.labels[j]; };
    var n = 0; c.series.forEach(function (sr) { n = Math.max(n, sr.data.length); });
    n = Math.min(n, 500);
    var out = ["차트" + (c.title ? ": " + oneLine(c.title) : "") + " (차트 라이브러리에서 읽은 값)",
               "|항목|" + c.series.map(function (sr, j) { return oneLine(sr.name) || "계열" + (j + 1); }).join("|") + "|",
               "|" + new Array(c.series.length + 2).join("-|")];
    for (var j = 0; j < n; j++) {
      var first = c.series[0].data[j];
      var name = lab(first, j);
      out.push("|" + oneLine(name == null ? j + 1 : name) + "|" + c.series.map(function (sr) {
        var v = val(sr.data[j]); return v == null ? "" : oneLine(v);
      }).join("|") + "|");
    }
    return out;
  }

  // 인라인 스크립트 속 JSON 데이터 — `= {...}` / `= [...]` 꼴의 덩어리와 type=application/json 스크립트.
  // JSON 으로 그대로 읽히는 것만(따옴표 없는 키·함수가 섞인 설정은 건너뛴다), 100자 이상.
  function matchEnd(t, i) {
    var depth = 0, q = "", n = t.length;
    for (var j = i; j < n; j++) {
      var ch = t[j];
      if (q) { if (ch === "\\") j++; else if (ch === q) q = ""; continue; }
      if (ch === '"' || ch === "'" || ch === "`") q = ch;
      else if (ch === "{" || ch === "[") depth++;
      else if (ch === "}" || ch === "]") { depth--; if (!depth) return j; }
    }
    return -1;
  }
  function scriptData(docs, budget) {
    var found = [];
    docs.forEach(function (d) {
      Array.prototype.forEach.call(d.querySelectorAll("script:not([src])"), function (sc) {
        var t = sc.textContent || "", type = (sc.type || "").toLowerCase();
        if (t.length < 200 || t.length > 5000000) return;
        if (/json/.test(type)) { try { found.push(JSON.stringify(JSON.parse(t))); } catch (e) { /* JSON 아님 */ } return; }
        var re = /[=:(]\s*([\[{])/g, m, tries = 0;
        while ((m = re.exec(t)) && tries++ < 300) {
          var st = m.index + m[0].length - 1, en = matchEnd(t, st);
          if (en < 0) break;
          if (en - st >= 100) {
            try { found.push(JSON.stringify(JSON.parse(t.slice(st, en + 1)))); re.lastIndex = en + 1; continue; } catch (e) { /* 안쪽에서 다시 찾는다 */ }
          }
        }
      });
    });
    // 다른 덩어리 안에 든 조각은 빼고, 작은 것(요약값)부터 상한까지. 남는 몫이 있으면 못 넣은 큰 덩어리를 잘라서라도
    found.sort(function (a, b) { return b.length - a.length; });
    var uniq = [];
    found.forEach(function (j) { if (!uniq.some(function (o) { return o.indexOf(j) >= 0; })) uniq.push(j); });
    uniq.reverse();
    var out = [], used = 0, left = [];
    uniq.forEach(function (j) { if (used + j.length <= budget) { out.push(j); used += j.length; } else left.push(j); });
    if (left.length && budget - used > 1000) out.push(left[0].slice(0, budget - used) + " …(잘림)");
    return out;
  }

  function oneLine(t) { return String(t || "").replace(/\s+/g, " ").trim(); }
  function cellText(c) { return oneLine(c.innerText || c.textContent).replace(/\|/g, "/"); }

  // full = 위젯의 [전체 텍스트] — 스크롤 밖까지 페이지 전체(이미 그려진 것만. 가상 스크롤 표는 그려진 행만)
  function readPage(full) {
    var areas = Array.prototype.slice.call(document.querySelectorAll("[data-wave-area]"));
    var whole = areas.length > 0 || !!full; // 지정 영역이거나 [전체 텍스트]이면 스크롤 밖도 읽는다
    var W = window.innerWidth, H = window.innerHeight;
    var lines = [], seen = {}, size = 0, cut = false, stat = { tables: 0, charts: 0, frames: 0 };
    var inline = "";
    var docs = [document];
    chartDone = [];
    // [전체 텍스트]·지정 영역은 길어서 뒤가 잘리기 쉽다. 꼬리말·옆 영역(footer·aside)은 본문 뒤로 미뤄
    // 몫을 남겨 두고 읽는다 — 본문이 길어도 화면 동기화처럼 같이 간다.
    var CAP = full ? FULL_PAGE_CHARS : MAX_PAGE_CHARS;
    var limit = CAP, later = [], deferring = false;
    function edge(el) {
      var tag = el.tagName, role = el.getAttribute("role"), up = el.parentElement;
      if (role === "contentinfo" || role === "complementary") return true;
      if (tag === "FOOTER") return !(up && up.closest("article,aside,main,nav,section"));
      if (tag === "ASIDE") return !(up && up.closest("article,aside"));
      return false;
    }
    if (whole) {
      // 미룰 곳은 먼저 모아 둔다(본문이 잘리면 그 뒤 형제는 걸어 들어가지 않으므로)
      var EDGE = "footer,aside,[role=contentinfo],[role=complementary]", reserve = 0;
      Array.prototype.forEach.call(document.querySelectorAll(EDGE), function (el) {
        if (!edge(el) || (el.parentElement && el.parentElement.closest(EDGE)) || el.closest("[data-wave-ignore]")) return;
        if (areas.length && !areas.some(function (a) { return a.contains(el); })) return;
        later.push(el);
        reserve += oneLine(el.innerText).length + 40;
      });
      limit = CAP - Math.min(4000, reserve);
    }

    function push(line) {
      line = String(line || "").replace(/[ \t]+$/g, "");
      if (!line.trim() || cut) return;
      var key = line.trim();
      // 반복은 긴 줄(머리말·안내문·저작권 같은 군더더기)만 한 번으로. 짧은 이름(항목명 등)은 블록마다 나오는 게 정상이라 남긴다
      if (seen[key] && key.length >= 30 && !/^\|/.test(key)) return;
      seen[key] = 1;
      if (size + line.length + 1 > limit) {
        // 한 줄이 남은 몫보다 길면(인라인으로 이어진 큰 덩어리 등) 버리지 말고 들어가는 만큼 넣는다
        var room = limit - size - 1;
        if (room > 200) { lines.push(line.slice(0, room)); size += room + 1; }
        cut = true; return;
      }
      lines.push(line); size += line.length + 1;
    }
    function flush() { var t = oneLine(inline); if (t && !/^[-:]$/.test(t)) push(t); inline = ""; }
    function onScreen(el) {
      if (whole) return true;
      var r = el.getBoundingClientRect(), v = el.ownerDocument.defaultView || window;   // iframe 안이면 그 창 기준
      return !(r.bottom < 0 || r.top > v.innerHeight || r.right < 0 || r.left > v.innerWidth);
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
        if (tag === "CANVAS" || tag === "svg" || tag === "SVG") {
          if (!onScreen(c)) continue;
          var sb = c.getBoundingClientRect();
          if (tag !== "CANVAS" && sb.width < 60 && sb.height < 60 && !c.querySelector("text")) continue;   // 아이콘 — 차트로 세지 않는다
          var rows = chartRows(c);
          if (rows) { flush(); rows.forEach(push); if (rows.length) stat.tables++; continue; }
          stat.charts++;
          // 직접 그린 차트 — 캔버스는 찍힌 글자, SVG 는 안의 <text>(항목명·값 라벨). 같은 높이끼리 한 줄로 묶어 이름과 값의 짝을 지킨다
          var drawn = tag === "CANVAS" ? canvasLines(c) : svgLines(c);
          if (drawn && drawn.length === 1) {   // 한 줄짜리(행마다 따로 그린 작은 막대) — 그 자리 글줄에 끼워 넣는다
            inline += " " + drawn[0].slice(1, -1).split("|").join(" ") + " ";
            stat.drawn = (stat.drawn || 0) + 1;
          } else if (drawn && drawn.length) {
            flush(); push("차트 그림 속 글자(위→아래, 줄마다 왼→오른):");
            drawn.forEach(push);
            stat.drawn = (stat.drawn || 0) + 1;
          }
          continue;
        }
        if (tag === "IFRAME" || tag === "FRAME") {
          if (!onScreen(c)) continue;
          // 같은 주소의 iframe(본문을 iframe 에 띄우는 사이트)은 안으로 들어가 읽는다. 다른 주소는 막혀 있어 개수만
          var fd = null;
          try { fd = c.contentDocument; } catch (e) { fd = null; }
          if (fd && fd.body) { docs.push(fd); flush(); walk(fd.body); flush(); } else stat.frames++;
          continue;
        }
        if (SKIP_TAGS[tag] || c.hasAttribute("data-wave-ignore") || SKIP_ROLES[c.getAttribute("role")]) continue;
        if (!deferring && later.indexOf(c) >= 0) continue;   // 꼬리말·옆 영역은 맨 뒤에서 읽는다
        if (tag === "NAV" || c.getAttribute("role") === "navigation") { if (onScreen(c)) nav(c); continue; }   // 다른 곳처럼 보일 때만
        if (tag === "SELECT") {
          var o = c.options && c.options[c.selectedIndex];
          if (o && onScreen(c)) inline += " [" + oneLine(o.text) + "]";
          continue;
        }
        // 화면 밖이면 건너뛴다(높이 0 인 감싸개는 자식이 밖으로 넘칠 수 있어 들어가 본다)
        if (!onScreen(c) && c.getBoundingClientRect().height > 0) continue;
        var cs = (c.ownerDocument.defaultView || window).getComputedStyle(c);
        if (hidden(c, cs)) continue;
        // div 로 그린 누적 막대 — 색 칠한 자식 칸이 맞닿아 늘어서 있으면 SVG·canvas 처럼 조각 하나=한 칸으로 묶는다
        var hs = htmlStack(c);
        if (hs) { inline += " " + hs + " "; continue; }
        // 글자 없는 작은 색 칸(범례 표시)·색 막대(div) — "■빨강" 으로 그 자리에 넣는다
        if (!c.firstElementChild && !oneLine(c.textContent)) {
          var bn = colorName(cs.backgroundColor);
          if (bn) {
            var bb = c.getBoundingClientRect();
            if (bb.width >= 4 && bb.height >= 4 && bb.height <= 60 && bb.width <= W * 0.9) { inline += " " + colorToken(bn, bb.width, bb.height) + " "; continue; }
          }
        }
        // 표 안에 표가 있으면 배치용 표로 보고 칸을 한 줄로 뭉개지 않고 안으로 들어가 읽는다
        if (tag === "TABLE" && !c.querySelector("table")) { flush(); table(c); continue; }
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
        if (block || inline.length > 1500) flush();   // inline-block 칸이 줄줄이 이어진 곳은 한 줄이 끝없이 길어지지 않게 끊는다
      }
    }

    if (areas.length) areas.forEach(function (a) { if (!a.hasAttribute("data-wave-ignore")) { walk(a); flush(); } });
    else walk(document.body);
    flush();
    // 글자로 못 읽은 차트가 있으면 — 차트를 직접 그리는 페이지는 값이 인라인 <script> 안에 JSON 으로 들어 있곤 하다.
    // 그 데이터 블록을 찾아 그대로(공백만 줄여) 붙인다. 상한: 화면 동기화 8천 자, 전체 텍스트 10만 자.
    if (stat.charts) {
      var data = scriptData(docs, full ? 100000 : Math.max(0, Math.min(8000, CAP - size - 500)));
      if (data.length) {
        lines.push("페이지 스크립트에 들어 있는 데이터(차트 값일 수 있음, JSON):");
        data.forEach(function (d) { lines.push(d); size += d.length + 1; });
        stat.data = data.length;
      }
    }
    if (later.length) {
      var mainCut = cut;
      cut = false; limit = CAP; deferring = true;
      if (mainCut) push("(본문이 길어 여기까지 — 아래는 꼬리말·옆 영역)");
      later.forEach(function (el) { if (!cut && !hidden(el, window.getComputedStyle(el))) { walk(el); flush(); } });
      cut = cut || mainCut;
    }
    var url = location.origin + location.pathname;  // 검색어(?…)는 토큰이 섞일 수 있어 뺀다
    return { title: oneLine(document.title), url: url, text: lines.join("\n"), truncated: cut,
             tables: stat.tables, charts: stat.charts, frames: stat.frames, data: stat.data || 0, area: areas.length > 0, full: !!full,
             html_chars: full ? document.documentElement.outerHTML.length : 0 };   // 정리 전 크기(태그 포함) — 얼마나 줄었는지 보여 주려고
  }

  // 캔버스에 찍힌 글자 — 차트를 직접 그리는 페이지는 축·항목명·값 라벨을 fillText 로 찍는다.
  // 그 창의 fillText 를 감싸 캔버스마다 찍힌 글자를 기억해 둔다(그리기는 그대로). 화면을 통째로 지우면 새로 모은다.
  var canvasText = typeof WeakMap === "function" ? new WeakMap() : null;
  function hookCanvasText(win) {
    try {
      var P = win.CanvasRenderingContext2D && win.CanvasRenderingContext2D.prototype;
      if (!P || !canvasText || P.__waveText) return;
      P.__waveText = true;
      var fill = P.fillText, clear = P.clearRect;
      P.fillText = function (t, x, y) {
        try {
          var c = this.canvas, list = canvasText.get(c);
          if (!list) { list = []; canvasText.set(c, list); }
          if (list.length < 600) {
            var m = this.getTransform ? this.getTransform() : null;   // 화면 배율(dpr) 변환을 풀어 자리를 맞춘다
            var X = m ? m.a * x + m.c * y + m.e : x, Y = m ? m.b * x + m.d * y + m.f : y, ka = m ? m.a : 1, kd = m ? m.d : 1;
            // 글자 상자 가운데 — 막대 조각 안에 찍힌 값 라벨을 그 조각과 짝짓는 데 쓴다
            var tw = 0; try { tw = this.measureText(String(t)).width * ka; } catch (e) { tw = 0; }
            var fs = (parseFloat((/(\d+(?:\.\d+)?)px/.exec(this.font) || [0, 10])[1]) || 10) * kd;
            var al = this.textAlign, bl = this.textBaseline;
            var left = al === "center" ? X - tw / 2 : al === "right" || al === "end" ? X - tw : X;
            var cy = bl === "middle" ? Y : bl === "top" || bl === "hanging" ? Y + fs / 2 : Y - fs / 2.6;
            list.push({ t: String(t), x: left, y: cy, cx: left + tw / 2 });
          }
        } catch (e) { /* 기록만 못 함 */ }
        return fill.apply(this, arguments);
      };
      var rect = P.fillRect;
      P.fillRect = function (x, y, w, h) {
        try {
          var c = this.canvas, name = colorName(this.fillStyle), list;
          if (name && Math.abs(w) >= 3 && Math.abs(h) >= 3) {
            var m = this.getTransform ? this.getTransform() : null, k = m ? m.a : 1, kd = m ? m.d : 1;
            var X = m ? m.a * x + m.c * y + m.e : x, Y = m ? m.b * x + m.d * y + m.f : y;
            var dpr = c.width / (c.clientWidth || c.width);              // 글자와 같은 화면 px 로
            var W = Math.abs(w * k) / dpr, H = Math.abs(h * kd) / dpr;
            if (W * H < c.clientWidth * c.clientHeight * 0.5) {           // 배경 칠하기는 뺀다
              list = canvasText.get(c); if (!list) { list = []; canvasText.set(c, list); }
              var L = Math.min(X, X + w * k), T = Math.min(Y, Y + h * kd);
              if (list.length < 900) list.push({ seg: name, l: L, t: T, r: L + Math.abs(w * k), b: T + Math.abs(h * kd), cw: W, ch: H });
            }
          }
        } catch (e) { /* 기록만 못 함 */ }
        return rect.apply(this, arguments);
      };
      P.clearRect = function (x, y, w, h) {
        try { var c = this.canvas; if (x <= 0 && y <= 0 && w * h >= c.clientWidth * c.clientHeight * 0.9) canvasText.set(c, []); } catch (e) { /* 무시 */ }
        return clear.apply(this, arguments);
      };
    } catch (e) { /* 이 창은 못 감쌈 */ }
  }
  function canvasLines(c) {
    var list = canvasText && canvasText.get(c);
    return list && list.length ? rowsOf(stacks(list)) : null;
  }

  // 막대 조각 → 한 칸씩. 맞닿아 이어진 조각들(누적 막대)은 한 묶음으로 보고 조각마다 전체 길이 대비 비율(≈%)을 붙이고,
  // 조각 안에 찍힌 값 라벨이 있으면 같은 칸에 넣는다. 라벨이 없는 짧은 조각도 칸이 비지 않아 값이 한 칸씩 밀리지 않는다.
  //   items: 글자 {t, x(왼쪽), y(가운데), cx?} 와 조각 {seg:색이름, l, t, r, b, cw, ch(화면 px)} 섞인 목록
  function stacks(items) {
    var segs = items.filter(function (i) { return i.seg; }), texts = items.filter(function (i) { return !i.seg; });
    if (!segs.length) return texts;
    var near = function (a, b) { return Math.abs(a - b) <= 2.5; };
    var par = segs.map(function (_, i) { return i; });
    var find = function (i) { while (par[i] !== i) i = par[i] = par[par[i]]; return i; };
    for (var i = 0; i < segs.length; i++) for (var j = i + 1; j < segs.length; j++) {
      var A = segs[i], B = segs[j];
      var horiz = near(A.t, B.t) && near(A.b, B.b) && (near(A.r, B.l) || near(B.r, A.l));
      var vert = near(A.l, B.l) && near(A.r, B.r) && (near(A.b, B.t) || near(B.b, A.t));
      if (horiz || vert) par[find(i)] = find(j);
    }
    var groups = {};
    segs.forEach(function (sg, i) { (groups[find(i)] = groups[find(i)] || []).push(sg); });
    var used = [], out = [];
    Object.keys(groups).forEach(function (g) {
      var gs = groups[g];
      var vertical = gs.length > 1 ? near(gs[0].l, gs[1].l) && near(gs[0].r, gs[1].r) : gs[0].ch > gs[0].cw * 1.5;
      gs.sort(function (a, b) { return vertical ? a.t - b.t : a.l - b.l; });
      var total = 0; gs.forEach(function (sg) { total += vertical ? sg.b - sg.t : sg.r - sg.l; });
      // 라벨 짝짓기 — ① 글자 왼쪽 끝과 가운데가 모두 그 조각 안 ② 남은 라벨은 왼쪽 끝이 든 조각, 그래도 비면 가운데가 든 조각(빈 조각에만)
      var inSeg = function (sg, x, y) { return x >= sg.l - 1 && x <= sg.r + 1 && y >= sg.t - 1 && y <= sg.b + 1; };
      var labs = gs.map(function () { return []; });
      var free = texts.filter(function (tx) { return used.indexOf(tx) < 0; });
      free.forEach(function (tx) {
        var cx = tx.cx != null ? tx.cx : tx.x;
        gs.forEach(function (sg, k) { if (used.indexOf(tx) < 0 && inSeg(sg, tx.x, tx.y) && inSeg(sg, cx, tx.y)) { labs[k].push(tx); used.push(tx); } });
      });
      free.forEach(function (tx) {
        if (used.indexOf(tx) >= 0) return;
        var cx = tx.cx != null ? tx.cx : tx.x;
        for (var pass = 0; pass < 2; pass++) {
          for (var k = 0; k < gs.length; k++) {
            if (!labs[k].length && inSeg(gs[k], pass ? cx : tx.x, tx.y)) { labs[k].push(tx); used.push(tx); return; }
          }
        }
      });
      var cells = gs.map(function (sg, k) {
        var lab = labs[k];
        var len = vertical ? sg.b - sg.t : sg.r - sg.l;
        var share = gs.length > 1 ? " ≈" + (Math.round(len / total * 1000) / 10) + "%" : " " + Math.round(vertical ? sg.ch : sg.cw) + "px";
        return "■" + sg.seg + share + (lab.length ? " = " + lab.map(function (tx) { return oneLine(tx.t); }).join(" ") : gs.length > 1 ? " (라벨 없음)" : "");
      });
      var head = gs.length > 1 ? (vertical ? "[세로 막대 위→아래: " : "[막대 왼→오른: ") + cells.join(" / ") + "]" : cells[0];
      out.push({ t: head, x: gs[0].l, y: (gs[0].t + gs[gs.length - 1].b) / 2 });
    });
    return texts.filter(function (tx) { return used.indexOf(tx) < 0; }).concat(out);
  }
  // 색 → 사람이 읽는 이름(빨강·주황·노랑…). 흰색·투명·그라데이션은 null. 범례 색과 막대 색을 짝지으려고 쓴다
  var colorCtx = null;
  function colorName(v) {
    if (!v || typeof v !== "string" || v === "none" || v === "transparent" || /^url\(/.test(v)) return null;
    try {
      if (!colorCtx) colorCtx = document.createElement("canvas").getContext("2d");
      colorCtx.fillStyle = "#010203"; colorCtx.fillStyle = v;
      var n = colorCtx.fillStyle, r, g, b, a = 1, m;
      if (n === "#010203" && !/^#010203$/i.test(v)) return null;        // 못 읽는 값
      if (n[0] === "#") { r = parseInt(n.slice(1, 3), 16); g = parseInt(n.slice(3, 5), 16); b = parseInt(n.slice(5, 7), 16); }
      else if ((m = /rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?/.exec(n))) { r = +m[1]; g = +m[2]; b = +m[3]; a = m[4] == null ? 1 : +m[4]; }
      else return null;
      if (a < 0.15) return null;
      var mx = Math.max(r, g, b) / 255, mn = Math.min(r, g, b) / 255, l = (mx + mn) / 2, d = mx - mn;
      var sat = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1));
      if (l > 0.93 || (sat < 0.12 && l > 0.85)) return null;          // 흰색·배경
      if (sat < 0.15) return l < 0.25 ? "검정" : "회색";
      var h = 0;
      if (d) { var R = r / 255, G = g / 255, B = b / 255;
        h = mx === R ? ((G - B) / d) % 6 : mx === G ? (B - R) / d + 2 : (R - G) / d + 4; h = (h * 60 + 360) % 360; }
      return h < 15 || h >= 345 ? "빨강" : h < 38 ? "주황" : h < 65 ? "노랑" : h < 90 ? "연두" : h < 165 ? "초록"
           : h < 195 ? "청록" : h < 250 ? "파랑" : h < 290 ? "보라" : "분홍";
    } catch (e) { return null; }
  }
  // 색 조각 표시 — "■빨강"(범례 칸), 막대처럼 길면 "■빨강 120px"(길이로 비율을 가늠)
  function colorToken(name, w, h) {
    return "■" + name + (w >= 24 && w > h * 1.5 ? " " + Math.round(w) + "px" : h >= 24 && h > w * 1.5 ? " ↕" + Math.round(h) + "px" : "");
  }

  function htmlStack(el) {
    var kids = el.children;
    if (!kids || kids.length < 2 || kids.length > 40) return null;
    var view = el.ownerDocument.defaultView || window, items = [], colored = 0;
    for (var i = 0; i < kids.length; i++) {
      var k = kids[i], b = k.getBoundingClientRect();
      if (!b.width || !b.height) continue;
      var name = colorName(view.getComputedStyle(k).backgroundColor);
      if (!name) continue;
      colored++;
      items.push({ seg: name, l: b.left, t: b.top, r: b.right, b: b.bottom, cw: b.width, ch: b.height });
      var tx = oneLine(k.innerText || k.textContent);
      if (tx) items.push({ t: tx, x: b.left + 1, y: b.top + b.height / 2, cx: b.left + b.width / 2 });
    }
    if (colored < 2 || colored < kids.length * 0.6) return null;
    var out = stacks(items).filter(function (it) { return /^\[/.test(it.t); });
    return out.length === 1 ? out[0].t : null;        // 맞닿은 막대 하나로 묶일 때만
  }

  function rowsOf(items) {
    // items: {t, x, y} — 위→아래, 높이 차 6px 안이면 같은 줄, 줄 안은 왼→오른. 줄마다 "|a|b|c|"
    var rows = [], seenT = {};
    items.slice().sort(function (a, b) { return a.y - b.y || a.x - b.x; }).forEach(function (it) {
      var t = oneLine(it.t);
      if (!t) return;
      var key = t + "@" + Math.round(it.x) + "," + Math.round(it.y);
      if (seenT[key]) return; seenT[key] = 1;
      var r = rows[rows.length - 1];
      if (r && Math.abs(r.y - it.y) <= 6) r.items.push({ t: t, x: it.x }); else rows.push({ y: it.y, items: [{ t: t, x: it.x }] });
    });
    return rows.map(function (r) {
      return "|" + r.items.sort(function (a, b) { return a.x - b.x; }).map(function (it) { return it.t.replace(/\|/g, "/"); }).join("|") + "|";
    });
  }
  function svgLines(svg) {
    var items = [];
    Array.prototype.forEach.call(svg.querySelectorAll("text"), function (t) {
      if (t.closest("defs, clipPath, mask")) return;
      var b = t.getBoundingClientRect();
      if (!b.width && !b.height) return;
      items.push({ t: t.textContent, x: b.left, y: b.top + b.height / 2, cx: b.left + b.width / 2 });
    });
    // 막대·범례 칸의 색 — 글자와 같은 줄에 x 순서대로 끼워 넣어 "■빨강 33.8%" 처럼 짝이 보이게
    var sb = svg.getBoundingClientRect(), whole = sb.width * sb.height;
    Array.prototype.forEach.call(svg.querySelectorAll("rect, path, circle, polygon, ellipse"), function (el) {
      if (el.closest("defs, clipPath, mask, marker, pattern")) return;
      var b = el.getBoundingClientRect();
      if (b.width < 3 || b.height < 3 || b.width * b.height < 16 || b.width * b.height > whole * 0.6) return;   // 선·점·배경 제외
      var cs = (el.ownerDocument.defaultView || window).getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden" || +cs.opacity === 0) return;
      var name = colorName(cs.fill) || (el.tagName === "path" ? null : colorName(el.getAttribute("fill")));
      if (name) items.push({ seg: name, l: b.left, t: b.top, r: b.right, b: b.bottom, cw: b.width, ch: b.height });
    });
    // HTML 로 그린 툴팁·라벨이 SVG 위에 겹쳐 있는 경우(foreignObject)도 글자로
    Array.prototype.forEach.call(svg.querySelectorAll("foreignObject"), function (f) {
      var b = f.getBoundingClientRect(); items.push({ t: f.textContent, x: b.left, y: b.top + b.height / 2 });
    });
    return items.length ? rowsOf(stacks(items)) : null;
  }
  function hookAll() {
    hookCanvasText(window);
    Array.prototype.forEach.call(document.querySelectorAll("iframe"), function (f) {
      var d = frameDoc(f); if (d) hookCanvasText(d.defaultView);
    });
  }

  // ── 입력칸 채우기 — 사이트 페이지의 입력칸 목록을 위젯에 주고(wave:read-fields), 사용자가 위젯 카드에서
  //    [채우기]를 누르면 받은 값으로 채운다(wave:fill). 제출 버튼은 누르지 않는다.
  //    비밀번호·카드번호·인증번호 같은 칸은 목록에도 안 넣고 채우지도 않는다. 다른 주소 iframe 안은 못 닿는다.
  var MAX_FIELDS = 80, MAX_VALUE = 5000;
  var SKIP_TYPES = /^(password|hidden|file|submit|button|reset|image)$/;
  var SECRET = /pass|pwd|비밀번호|암호|otp|one-time|인증번호|cvc|cvv|card.?num|cc-|카드번호|주민|ssn|pin\b|security.?code|계좌.?비밀/i;
  function fieldLabel(el) {
    var t = "", d = el.ownerDocument;
    if (el.id) { try { var l = d.querySelector('label[for="' + cssEsc(el.id) + '"]'); if (l) t = l.innerText; } catch (e) { /* 이상한 id */ } }
    if (!t && el.closest("label")) t = el.closest("label").innerText;
    if (!t && el.getAttribute("aria-labelledby")) {
      t = el.getAttribute("aria-labelledby").split(/\s+/).map(function (i) { var n = d.getElementById(i); return n ? n.innerText : ""; }).join(" ");
    }
    if (!t) t = el.getAttribute("aria-label") || "";
    if (!t) {   // 표 양식 — 같은 행 첫 칸(th), dt/dd — 바로 앞 짧은 글
      var cell = el.closest("td,dd");
      var head = cell && (cell.previousElementSibling || (cell.parentElement && cell.parentElement.querySelector("th")));
      if (head && head !== cell) t = head.innerText;
      else if (el.previousElementSibling && !/^(INPUT|SELECT|TEXTAREA)$/.test(el.previousElementSibling.tagName)) t = el.previousElementSibling.innerText;
    }
    if (el.type === "radio" || el.type === "checkbox") {   // 묶음 제목(fieldset legend·role=group 이름)
      var g = el.closest("fieldset,[role=radiogroup],[role=group]");
      var lg = g && (g.querySelector("legend") || (g.getAttribute("aria-label") ? { innerText: g.getAttribute("aria-label") } : null));
      if (el.type === "radio" && lg) t = lg.innerText;
    }
    return oneLine(t).slice(0, 80);
  }
  function cssEsc(s) { return window.CSS && CSS.escape ? CSS.escape(s) : String(s).replace(/["\\]/g, "\\$&"); }
  function secret(el) {
    var hint = [el.type, el.name, el.id, el.getAttribute("autocomplete"), el.getAttribute("placeholder"), el.getAttribute("aria-label")].join(" ");
    return SECRET.test(hint) || SECRET.test(fieldLabel(el));
  }
  function shown(el) {
    if (el.getClientRects().length && getComputedStyle(el).visibility !== "hidden") return true;
    // 꾸민 체크박스·라디오 — 진짜 칸은 숨기고 label 을 보여 준다
    var l = el.closest("label") || (el.id && el.ownerDocument.querySelector('label[for="' + cssEsc(el.id) + '"]'));
    return !!(l && l.getClientRects().length);
  }
  function fillable(el) {
    if (el.closest("[data-wave-ignore]") || el.disabled || el.readOnly) return false;
    if (el.tagName === "INPUT" && SKIP_TYPES.test(el.type)) return false;
    return shown(el) && !secret(el);
  }
  function fieldKey(el, i) {
    if (el.type === "radio" && el.name) return "@" + el.name;
    if (el.id) return "#" + el.id;
    if (el.name && el.ownerDocument.querySelectorAll('[name="' + cssEsc(el.name) + '"]').length === 1) return "@" + el.name;
    return "~" + i;
  }
  function allInputs() {
    return Array.prototype.filter.call(document.querySelectorAll("input,textarea,select"), function (el) { return !host.contains(el); });
  }
  function readFields() {
    var out = [], radios = {}, skipped = 0;
    allInputs().forEach(function (el, i) {
      if (!fillable(el)) { if (el.tagName !== "INPUT" || !/^(hidden|submit|button|reset|image)$/.test(el.type)) skipped++; return; }
      if (out.length >= MAX_FIELDS) return;
      var key = fieldKey(el, i), f;
      if (el.type === "radio") {
        f = radios[key];
        if (!f) { f = radios[key] = { key: key, type: "radio", label: fieldLabel(el) || el.name, options: [], value: "" }; out.push(f); }
        var opt = oneLine((el.closest("label") || {}).innerText || (el.id && (document.querySelector('label[for="' + cssEsc(el.id) + '"]') || {}).innerText) || el.value);
        if (f.options.length < 30) f.options.push(opt);
        if (el.checked) f.value = opt;
        return;
      }
      f = { key: key, type: el.tagName === "INPUT" ? (el.type || "text") : el.tagName.toLowerCase(), label: fieldLabel(el) };
      if (el.name) f.name = el.name;
      if (el.placeholder) f.placeholder = oneLine(el.placeholder).slice(0, 80);
      if (el.required) f.required = true;
      if (el.tagName === "SELECT") {
        f.options = Array.prototype.slice.call(el.options, 0, 50).map(function (o) { return oneLine(o.text) || o.value; });
        f.value = el.selectedIndex >= 0 ? oneLine(el.options[el.selectedIndex].text) : "";
      } else if (el.type === "checkbox") {
        f.value = el.checked;
      } else {
        f.value = String(el.value || "").slice(0, 300);
        if (el.maxLength > 0) f.maxlength = el.maxLength;
      }
      out.push(f);
    });
    return { fields: out, skipped: skipped, url: location.origin + location.pathname, title: document.title || "" };
  }
  function findField(key) {
    var list = allInputs(), els;
    if (key.charAt(0) === "#") els = list.filter(function (el) { return el.id === key.slice(1); });
    else if (key.charAt(0) === "@") els = list.filter(function (el) { return el.name === key.slice(1); });
    else els = [list[Number(key.slice(1))]].filter(Boolean);
    return els.filter(fillable);
  }
  // React·Vue 가 관리하는 칸 — el.value = 로 넣으면 프레임워크가 모르고 되돌린다. 원래 setter 로 넣고 input 이벤트를 보낸다.
  function setNative(el, prop, v) {
    var proto = Object.getPrototypeOf(el);
    var desc = Object.getOwnPropertyDescriptor(proto, prop);
    if (desc && desc.set) desc.set.call(el, v); else el[prop] = v;
  }
  function fire(el, names) {
    names.forEach(function (n) { el.dispatchEvent(new Event(n, { bubbles: true })); });
  }
  function pickOption(texts, want) {
    var w = oneLine(want).toLowerCase(), i;
    for (i = 0; i < texts.length; i++) if (texts[i].toLowerCase() === w) return i;
    for (i = 0; i < texts.length; i++) if (w && (texts[i].toLowerCase().indexOf(w) >= 0 || w.indexOf(texts[i].toLowerCase()) >= 0) && texts[i]) return i;
    return -1;
  }
  function truthy(v) { return v === true || /^(true|1|y|yes|on|예|네|체크|선택)$/i.test(String(v).trim()); }
  var lit = [];
  function flash(el) {
    var t = (el.type === "checkbox" || el.type === "radio") && el.closest("label") ? el.closest("label") : el;
    lit.push([t, t.style.outline, t.style.outlineOffset]);
    t.style.outline = "2px solid #3b6cf6"; t.style.outlineOffset = "1px";
  }
  function fillOne(item) {
    var els = findField(String(item.key || ""));
    if (!els.length) return { key: item.key, ok: false, why: "칸을 찾지 못함" };
    var el = els[0], v = item.value;
    if (el.type === "radio") {
      var texts = els.map(function (r) { return oneLine((r.closest("label") || {}).innerText || (r.id && (document.querySelector('label[for="' + cssEsc(r.id) + '"]') || {}).innerText) || r.value); });
      var i = pickOption(texts, String(v));
      if (i < 0) return { key: item.key, ok: false, why: "고를 거리에 없음" };
      if (!els[i].checked) els[i].click();
      flash(els[i]); return { key: item.key, ok: true };
    }
    if (el.type === "checkbox") {
      if (el.checked !== truthy(v)) el.click();   // click 이 checked·input·change 를 다 처리한다(React 도 click 을 듣는다)
      flash(el); return { key: item.key, ok: true };
    }
    if (el.tagName === "SELECT") {
      var opts = Array.prototype.map.call(el.options, function (o) { return oneLine(o.text) || o.value; });
      var j = pickOption(opts, String(v));
      if (j < 0) j = Array.prototype.findIndex.call(el.options, function (o) { return o.value === String(v); });
      if (j < 0) return { key: item.key, ok: false, why: "고를 거리에 없음" };
      setNative(el, "value", el.options[j].value);
      fire(el, ["input", "change"]); flash(el); return { key: item.key, ok: true };
    }
    var s = String(v == null ? "" : v).slice(0, MAX_VALUE);
    if (el.maxLength > 0) s = s.slice(0, el.maxLength);
    setNative(el, "value", s);
    fire(el, ["input", "change"]);
    if (el.value !== s && s) return { key: item.key, ok: false, why: "이 칸이 값을 받지 않음" };
    flash(el); return { key: item.key, ok: true };
  }
  function fillFields(id, items) {
    lit.forEach(function (m) { m[0].style.outline = m[1]; m[0].style.outlineOffset = m[2]; });
    lit = [];
    var results = (Array.isArray(items) ? items : []).slice(0, MAX_FIELDS).map(function (it) {
      try { return fillOne(it || {}); } catch (e) { return { key: it && it.key, ok: false, why: "채우다 오류" }; }
    });
    var first = lit[0] && lit[0][0];
    if (first && first.scrollIntoView) first.scrollIntoView({ block: "center", behavior: "smooth" });
    var keep = lit.slice();
    setTimeout(function () {
      keep.forEach(function (m) { m[0].style.outline = m[1]; m[0].style.outlineOffset = m[2]; });
    }, 2500);
    toFrame({ type: "wave:filled", id: id, results: results });
  }

  function sendPage(id, full) {
    // 처음 부탁받았을 때 감싸고, 페이지에 창 크기 변경을 알려 차트를 다시 그리게 한 뒤(그때 찍히는 글자를 모은다) 읽는다
    var fresh = !window.__waveHooked;
    window.__waveHooked = true;
    hookAll();
    if (fresh) {
      try {
        window.dispatchEvent(new Event("resize"));
        // ResizeObserver 로 다시 그리는 페이지도 있어 같은 주소 iframe 은 폭을 1px 줄였다 되돌린다(눈에 거의 안 띈다)
        Array.prototype.forEach.call(document.querySelectorAll("iframe"), function (f) {
          var d = frameDoc(f); if (!d) return;
          d.defaultView.dispatchEvent(new d.defaultView.Event("resize"));
          var old = f.style.width;
          f.style.width = (f.offsetWidth - 1) + "px";
          setTimeout(function () { f.style.width = old; }, 120);
        });
      } catch (e) { /* 다시 그리기 실패 — 그림 글자 없이 읽는다 */ }
      setTimeout(function () { readAndSend(id, full); }, 400);
    } else readAndSend(id, full);
  }
  function readAndSend(id, full) {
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
    // 이 페이지가 연 로그인 창이 "이 코드, 당신이 기다리던 것 맞나요?" 하고 묻는다(남이 만든 링크로 열린
    // 창이면 opener 가 없거나 다른 사이트라 확인을 못 받고, 위젯 로그인을 하지 않는다 — main.jsx).
    if (e.data && e.data.type === "wave:login-check") {
      if (e.origin === ORIGIN && loginWin && e.source === loginWin && loginCode && e.data.code === loginCode) {
        loginWin.postMessage({ type: "wave:login-ok", code: loginCode }, ORIGIN);
      }
      return;
    }
    if (!frame || e.source !== frame.contentWindow || e.origin !== ORIGIN) return;
    var d = e.data || {};
    if (d.type === "wave:ready") {
      frameReady = true; sendSso(); applySize(); if (open) focusFrame();
      if (loginWin && !loginWin.closed) toFrame({ type: "wave:login-window" });
    }
    else if (d.type === "wave:auth") {
      authed = d.state === "in";
      try { localStorage.setItem("wave-embed-authed", authed ? "1" : "0"); } catch (err) { /* 저장소 막힘 */ }
      if (authed) closeLoginWin();
    }
    else if (d.type === "wave:login-url") {
      if (loginWin && !loginWin.closed && typeof d.url === "string" && d.url.indexOf(ORIGIN + "/") === 0) {
        try { loginCode = new URL(d.url).searchParams.get("embed_login") || ""; } catch (err) { loginCode = ""; }
        loginWin.location.href = d.url;
      }
    }
    else if (d.type === "wave:login-close") closeLoginWin();
    else if (d.type === "wave:token-refresh") { if (readSiteToken()) sendSso(); }
    else if (d.type === "wave:token-key") {
      var k = typeof d.key === "string" && /^[A-Za-z0-9_.:-]{1,100}$/.test(d.key) ? d.key : "";
      tokenKey = k;
      try { k ? localStorage.setItem("wave-embed-token-key", k) : localStorage.removeItem("wave-embed-token-key"); } catch (err) { /* 저장소 막힘 */ }
      readSiteToken(); sendSso();
    }
    else if (d.type === "wave:size") {
      size = d.size === "large" ? "large" : "normal";
      try { localStorage.setItem("wave-embed-size", size); } catch (err) { /* 저장소 막힘 */ }
      applySize();
    }
    else if (d.type === "wave:close") setOpen(false);
    else if (d.type === "wave:move") moveBy(Number(d.dx), Number(d.dy));
    else if (d.type === "wave:move-end") moveEnd();
    else if (d.type === "wave:move-reset") moveReset();
    else if (d.type === "wave:capture") (d.mode === "area" ? captureArea : captureFull)(d.id);
    else if (d.type === "wave:read-page") sendPage(d.id, !!d.full);
    else if (d.type === "wave:read-fields") { var r = readFields(); r.type = "wave:fields"; r.id = d.id; toFrame(r); }
    else if (d.type === "wave:fill") fillFields(d.id, d.fields);
    else if (d.type === "wave:capture-cancel") { if (cancelArea) cancelArea(); }
  });

  // ── 상대 사이트가 쓰는 함수 ───────────────────────────────────────────────
  // 미리 감싸 둔다 — 처음 그릴 때 찍히는 글자도 모이게(iframe 은 다 뜬 뒤에)
  hookAll();
  window.addEventListener("load", function () { setTimeout(hookAll, 0); });

  window.WAVE = {
    open: function () { setOpen(true); },
    close: function () { setOpen(false); },
    login: function (payload) { sso = payload || null; sendSso(); },
    // 점검용 — 개발자 도구 콘솔에서 WAVE.readPage(true).text 로 [전체 텍스트]가 무엇을 읽는지 본다
    readPage: function (full) { return readPage(!!full); },
    // 점검용 — 콘솔에서 WAVE.checkCapture() 로 캡처 도구가 이 화면을 어떻게 찍는지(하얀 비율·오류) 본다
    checkCapture: function () {
      return loadCapture().then(function (h2c) {
        return h2c(document.body, { x: window.scrollX, y: window.scrollY, width: window.innerWidth, height: window.innerHeight,
          scale: 1, useCORS: true, logging: true, backgroundColor: "#ffffff", ignoreElements: function (el) { return el === host; } });
      }).then(function (c) {
        var r = { white: Math.round(whiteRatio(c, null) * 1000) / 10 + "%", size: c.width + "x" + c.height,
                  canvases: document.querySelectorAll("canvas").length, iframes: document.querySelectorAll("iframe").length,
                  secure: window.isSecureContext, bodyHeight: document.body.scrollHeight };
        try { c.toDataURL(); r.readable = true; } catch (e) { r.readable = false; r.error = String(e); }
        console.log("[WAVE 캡처 점검]", r);
        return r;
      }, function (e) { console.log("[WAVE 캡처 점검] 실패", e); return { error: String(e && e.message || e) }; });
    }
  };
})();
