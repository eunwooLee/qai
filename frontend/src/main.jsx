import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import "./styles.css";
// import "./workspace-design.css"; // TEMP: 잠시 비교를 위해 꺼둠 — 다시 켜려면 이 줄 주석 해제

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
