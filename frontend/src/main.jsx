import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import "./styles.css";
// 새 디자인은 styles.css 위에 덧씌우는 **차이분**이다. 항상 로드해 두고
// html[data-ui="v2"] 속성 하나로 켜고 끈다(파일 상단 설명 참고).
import "./styles-v2.css";
// 다크 모드(시험판) — 네이비 위에 색만 덧씌운다. html[data-theme="dark"] 로 켠다.
import "./styles-dark.css";

// ⚠️ 기본값(v2)은 index.html 의 <html data-ui="v2"> 가 이미 적용해 뒀다. 여기서는
//    사용자가 **기존 디자인을 고른 경우에만** 그 속성을 지운다. 반대로 짜면(여기서
//    기본값을 켜면) 새 디자인이 한 박자 늦게 입혀져 화면이 깜빡인다.
try {
  const saved = localStorage.getItem("qai-ui");
  if (saved === "classic") {
    delete document.documentElement.dataset.ui;
  } else if (saved === "dark") {
    // 다크는 네이비 배치 위에 색만 바꾼다 — data-ui="v2" 는 index.html 이 이미 켜 뒀다.
    document.documentElement.dataset.theme = "dark";
  }
} catch {
  // 사생활 모드 등에서 접근이 막힐 수 있다 — 기본값(새 디자인)으로 둔다.
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
