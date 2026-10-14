import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import "./styles.css";
// 다크 모드 — 라이트(네이비) 위에 색만 덧씌운다. html[data-theme="dark"] 로 켠다.
import "./styles-dark.css";
// WAVE 첫 화면의 흐르는 물결 선(WaveLines.jsx) — 색·세기를 테마별로 둔다.
import "./wave.css";

// ⚠️ 다크를 고른 사용자는 렌더 **전에** 색 층을 얹는다 — App 에서만 하면 라이트로 한 번
//    그려졌다 바뀌어 깜빡인다. 기본(라이트)은 styles.css 그대로라 할 일이 없다.
//    예전 "classic"(없앤 기존 밝은 화면)이 저장돼 있어도 라이트로 뜬다.
try {
  if (localStorage.getItem("qai-ui") === "dark") {
    document.documentElement.dataset.theme = "dark";
  }
} catch {
  // 사생활 모드 등에서 접근이 막힐 수 있다 — 기본값(라이트)으로 둔다.
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
