import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import designPreviewPlugin from "./design-preview-plugin.js";

export default defineConfig(({ mode }) => ({
  plugins: [react(), ...(mode === "design-preview" ? [designPreviewPlugin()] : [])],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
        // SSE(스트리밍) 응답이 오래 열려 있어도 dev 프록시가 끊지 않도록
        // 소켓/프록시 타임아웃을 비활성화한다.
        timeout: 0,
        proxyTimeout: 0,
      },
      "/health": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
      },
      // MCP 엔드포인트. 외부 MCP 클라이언트(VSCode 확장 등)가 프론트 주소로
      // 붙을 수 있게 넘겨준다 — 규칙이 없으면 vite 가 자기가 처리하려다
      // 500 을 낸다(실측). /mcp-sql 도 이 접두에 걸린다.
      //
      // ⚠️ 접근 통제는 app_server 쪽 미들웨어가 한다(qai_utils/mcp_auth.py).
      //    루프백은 통과라 프록시를 거치면 **인증 없이 들어온다** — 프록시가
      //    127.0.0.1 로 붙기 때문이다. dev 편의용이므로 운영 프록시에
      //    그대로 옮기지 말 것.
      "/mcp": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
        // ⚠️ xfwd 가 있어야 X-Forwarded-For 가 붙는다(기본은 false).
        //    이게 없으면 app_server 입장에서 client host 가 127.0.0.1 이고
        //    프록시 헤더도 없어서 **루프백 통과**에 걸린다 — 외부 요청이
        //    토큰 없이 들어온다(qai_utils/mcp_auth.py 의 _via_proxy 참고).
        xfwd: true,
        // SSE 스트림이 오래 열려 있어도 끊지 않는다(/api 와 같은 이유).
        timeout: 0,
        proxyTimeout: 0,
      },
    },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
  },
}));
