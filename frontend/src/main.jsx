import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import "./styles.css";
// 새 디자인은 styles.css 위에 덧씌우는 **차이분**이다. 항상 로드해 두고
// html[data-ui="v2"] 속성 하나로 켜고 끈다(파일 상단 설명 참고).
import "./styles-v2.css";

// ⚠️ 저장된 선택을 **렌더 전에** 적용한다. React 안에서 하면 기본 디자인이 한 번
//    그려진 뒤 바뀌어 화면이 깜빡인다(다크모드에서 흔한 FOUC).
try {
  if (localStorage.getItem("qai-ui") === "v2") {
    document.documentElement.dataset.ui = "v2";
  }
} catch {
  // 사생활 모드 등에서 localStorage 접근이 막힐 수 있다 — 기본 디자인으로 둔다.
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
