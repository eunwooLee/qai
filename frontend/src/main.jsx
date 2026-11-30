import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import EmbedApp from "./EmbedApp";
import "./styles.css";
// 다크 모드 — 라이트(네이비) 위에 색만 덧씌운다. html[data-theme="dark"] 로 켠다.
import "./styles-dark.css";
// 위젯(embed) 미니 화면 — html[data-embed] 일 때만 적용된다.
import "./styles-embed.css";

// 위젯(다른 사이트에 띄우는 미니 WAVE) — /embed 로 열리면 그 화면만 그린다.
const IS_EMBED = window.location.pathname.replace(/\/+$/, "") === "/embed";

// 특정 대화로 바로 열기(?thread=대화id) — 위젯의 [WAVE 에서 크게 열기]·[크게 보기] 가 이렇게 연다.
// App 은 시작할 때 qai_active_thread 에 저장된 대화를 연다 — 그 자리에 넣고 주소에서 지운다.
try {
  const q = new URLSearchParams(window.location.search);
  const tid = q.get("thread");
  if (tid && !IS_EMBED) {
    localStorage.setItem("qai_active_thread", tid);
    q.delete("thread");
    const rest = q.toString();
    window.history.replaceState(null, "", window.location.pathname + (rest ? `?${rest}` : ""));
  }
} catch {
  // 저장소가 막힌 환경 — 평소처럼 최근 대화로 열린다
}

// 위젯 작은 창 로그인으로 열린 창(?embed_login=코드) — 코드를 옮겨 두고 주소에서 지운다.
// SSO 에 다녀오면 주소의 값이 사라지므로 sessionStorage 로 넘긴다(App 이 로그인 직후 읽는다).
try {
  const q = new URLSearchParams(window.location.search);
  const code = q.get("embed_login");
  if (code) {
    sessionStorage.setItem("qai_embed_login", code);
    // SSO 를 다녀오는 동안 sessionStorage 가 비는 브라우저가 있어(첫 로그인만 실패, 두 번째엔 성공)
    // localStorage 에도 5분짜리로 둔다(App 이 sessionStorage 에 없을 때만 읽고 지운다).
    localStorage.setItem("qai_embed_login", JSON.stringify({ code, at: Date.now() }));
    q.delete("embed_login");
    const rest = q.toString();
    window.history.replaceState(null, "", window.location.pathname + (rest ? `?${rest}` : ""));
  }
} catch {
  // 저장소가 막힌 환경 — 위젯 로그인만 안 된다
}

// ⚠️ 다크를 고른 사용자는 렌더 **전에** 색 층을 얹는다 — App 에서만 하면 라이트로 한 번
//    그려졌다 바뀌어 깜빡인다. 기본(라이트)은 styles.css 그대로라 할 일이 없다.
//    예전 "classic"(없앤 기존 밝은 화면)이 저장돼 있어도 라이트로 뜬다.
try {
  if (IS_EMBED) {
    // 위젯은 상대 사이트 안에서 뜬다 — 사용자의 시스템 설정(라이트/다크)을 따른다.
    document.documentElement.dataset.embed = "";
    if (window.matchMedia?.("(prefers-color-scheme: dark)").matches) document.documentElement.dataset.theme = "dark";
  } else if (localStorage.getItem("qai-ui") === "dark") {
    document.documentElement.dataset.theme = "dark";
  }
} catch {
  // 사생활 모드 등에서 접근이 막힐 수 있다 — 기본값(라이트)으로 둔다.
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    {IS_EMBED ? <EmbedApp /> : <App />}
  </React.StrictMode>
);
