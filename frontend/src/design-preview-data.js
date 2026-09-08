// 화면 검토용 예시 데이터. 실제 품질 조회 결과가 아닙니다.
export const MOCK_ACTIVE_THREAD = {
  id: "mock-thread-1",
  title: "SNOWMAN CPK 이상 항목 조회",
  favorite: true,
  messages: [
    {
      id: "mock-m1",
      role: "user",
      content: "SNOWMAN 라인 PART ID 테이블에서 최근 CPK 낮은 항목 찾아줘",
    },
    {
      id: "mock-m2",
      role: "assistant",
      content: "",
      payload: {
        status: { label: "Q:AI · 응답", detail: "CPK 기준 하위 5개 항목을 조회했습니다." },
        reasoning: [
          "SNOWMAN 라인의 최근 30일 측정 데이터에서 항목별 CPK를 계산합니다.",
          "CPK < 1.33 기준으로 관리 이탈 위험이 있는 항목만 필터링합니다.",
        ],
        artifacts: [
          {
            id: "mock-a1",
            sql: "SELECT part_id, item_name, cpk, ucl, lcl, target\nFROM snowman.part_measure\nWHERE cpk < 1.33\nORDER BY cpk ASC\nLIMIT 5;",
            tabs: [
              {
                title: "CPK 하위 5개",
                total_rows: 5,
                columns: [
                  { field: "part_id", label: "PART ID" },
                  { field: "item_name", label: "측정 항목" },
                  { field: "cpk", label: "CPK" },
                  { field: "ucl", label: "UCL" },
                  { field: "lcl", label: "LCL" },
                  { field: "target", label: "Target" },
                ],
                rows: [
                  { part_id: "SNM-2201", item_name: "Thickness", cpk: 0.87, ucl: 12.5, lcl: 9.5, target: 11.0 },
                  { part_id: "SNM-2202", item_name: "Width", cpk: 1.02, ucl: 5.4, lcl: 4.6, target: 5.0 },
                  { part_id: "SNM-2205", item_name: "Height", cpk: 1.11, ucl: 8.2, lcl: 6.8, target: 7.5 },
                  { part_id: "SNM-2209", item_name: "Bow", cpk: 1.18, ucl: 0.35, lcl: 0.05, target: 0.2 },
                  { part_id: "SNM-2214", item_name: "Warpage", cpk: 1.24, ucl: 0.9, lcl: 0.1, target: 0.5 },
                ],
              },
            ],
          },
          // TEMP(UI 비교용, revert 예정): mail/html 카드 스타일 확인용 예시
          {
            id: "mock-a2",
            html: [
              {
                title: "CPK 하위 5개 리포트.html",
                bytes: 12800,
                html: "<div style=\"font-family:sans-serif;padding:16px;\"><h2 style=\"margin:0 0 8px;\">SNOWMAN CPK 리포트</h2><p>CPK 기준 하위 5개 항목입니다.</p><table style=\"border-collapse:collapse;width:100%;font-size:13px;\"><tr><th style=\"border:1px solid #ddd;padding:6px;\">PART ID</th><th style=\"border:1px solid #ddd;padding:6px;\">CPK</th></tr><tr><td style=\"border:1px solid #ddd;padding:6px;\">SNM-2201</td><td style=\"border:1px solid #ddd;padding:6px;\">0.87</td></tr><tr><td style=\"border:1px solid #ddd;padding:6px;\">SNM-2202</td><td style=\"border:1px solid #ddd;padding:6px;\">1.02</td></tr></table></div>",
              },
            ],
            mail: {
              status: "pending",
              pending_id: "mock-pending-1",
              sender: "you@company.com",
              subject: "[Q:AI] SNOWMAN CPK 하위 5개 리포트",
              to: ["team-lead@company.com"],
              cc: ["quality-team@partner.com"],
              external: ["quality-team@partner.com"],
              attachments: [{ filename: "cpk_report.pdf", tables: 1, rows: 5 }],
              doc_secu_type: "GENERAL",
              body_bytes: 12800,
              body_html: "<div style=\"font-family:sans-serif;padding:16px;\"><h2 style=\"margin:0 0 8px;\">SNOWMAN CPK 리포트</h2><p>CPK 기준 하위 5개 항목입니다.</p><table style=\"border-collapse:collapse;width:100%;font-size:13px;\"><tr><th style=\"border:1px solid #ddd;padding:6px;background:#f3f4f6;\">PART ID</th><th style=\"border:1px solid #ddd;padding:6px;background:#f3f4f6;\">측정 항목</th><th style=\"border:1px solid #ddd;padding:6px;background:#f3f4f6;\">CPK</th></tr><tr><td style=\"border:1px solid #ddd;padding:6px;\">SNM-2201</td><td style=\"border:1px solid #ddd;padding:6px;\">Thickness</td><td style=\"border:1px solid #ddd;padding:6px;\">0.87</td></tr><tr><td style=\"border:1px solid #ddd;padding:6px;\">SNM-2202</td><td style=\"border:1px solid #ddd;padding:6px;\">Width</td><td style=\"border:1px solid #ddd;padding:6px;\">1.02</td></tr><tr><td style=\"border:1px solid #ddd;padding:6px;\">SNM-2205</td><td style=\"border:1px solid #ddd;padding:6px;\">Height</td><td style=\"border:1px solid #ddd;padding:6px;\">1.11</td></tr></table></div>",
            },
          },
        ],
        insights: [
          "**SNM-2201 (Thickness)** 의 CPK가 0.87로 가장 낮아 관리 이탈 위험이 큽니다. 최근 공정 변경 이력을 확인해보세요.",
          "하위 5개 항목 모두 CPK 1.33 미만으로, 규격 대비 산포 관리가 필요합니다.",
        ],
      },
    },
  ],
};

export const MOCK_THREADS = [
  { id: "mock-thread-1", title: "SNOWMAN CPK 이상 항목 조회", last_preview: "CPK 기준 하위 5개 항목을 조회했습니다.", updated_at: new Date().toISOString(), favorite: true },
  { id: "mock-thread-2", title: "NXT12 랏 이력 검색", last_preview: "NXT12 랏 이력을 찾았습니다.", updated_at: new Date(Date.now() - 86400000).toISOString() },
];
