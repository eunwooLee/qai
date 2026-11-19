import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import "./styles.css";
// 다크 모드 — 라이트(네이비) 위에 색만 덧씌운다. html[data-theme="dark"] 로 켠다.
import "./styles-dark.css";
// 클레이(말랑한 입체) 시험 테마 — html[data-clay] 일 때만 적용된다(안 켜면 아무 변화 없음).
import "./styles-clay.css";

// 클레이 켜고 끄기: 주소에 ?clay=1 / ?clay=0. 이 브라우저에만 남는다(서버·다른 사람 영향 없음).
// 렌더 전에 얹어야 깜빡이지 않는다(다크와 같은 이유).
try {
  const q = new URLSearchParams(window.location.search).get("clay");
  if (q === "1") localStorage.setItem("qai-clay", "1");
  if (q === "0") localStorage.removeItem("qai-clay");
  if (localStorage.getItem("qai-clay") === "1") document.documentElement.dataset.clay = "";
} catch {
  // 저장소가 막힌 환경 — 기본 화면 그대로
}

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
