import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import "./styles.css";
// 새 디자인은 styles.css 위에 덧씌우는 **차이분**이다. 항상 로드해 두고
// html[data-ui="v2"] 속성 하나로 켜고 끈다(파일 상단 설명 참고).
import "./styles-v2.css";
// 다크 모드 — 라이트(네이비) 위에 색만 덧씌운다. html[data-theme="dark"] 로 켠다.
import "./styles-dark.css";

// ⚠️ 기본값(라이트, data-ui="v2")은 index.html 의 <html data-ui="v2"> 가 이미 적용해 뒀다.
//    여기서는 사용자가 **다크를 고른 경우에만** 색 층을 얹는다. 반대로 짜면(여기서
//    기본값을 켜면) 디자인이 한 박자 늦게 입혀져 화면이 깜빡인다.
//    예전 "classic"(없앤 기존 밝은 화면)이 저장돼 있어도 손대지 않는다 — 라이트로 뜬다.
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
