import { createContext, forwardRef, Fragment, memo, useCallback, useContext, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from "react";
import { FixedSizeList as VirtualList } from "react-window";
import { createPortal } from "react-dom";
import WaveLines from "./WaveLines";
import WaveMark from "./WaveMark";
import * as echarts from "echarts/core";
import { BarChart, LineChart, PieChart, ScatterChart, BoxplotChart } from "echarts/charts";
import { GridComponent, TooltipComponent, LegendComponent, ToolboxComponent, DataZoomComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";

echarts.use([BarChart, LineChart, PieChart, ScatterChart, BoxplotChart, GridComponent, TooltipComponent, LegendComponent, ToolboxComponent, DataZoomComponent, CanvasRenderer]);
import { marked } from "marked";
import { Prism as SyntaxHighlighter } from "react-syntax-highlighter";
import { vscDarkPlus } from "react-syntax-highlighter/dist/esm/styles/prism";
// 문서는 **HTML 조각**으로 쓴다(마크다운 변환 없이 그대로 심는다).
// 조각인 이유와 표 래핑 규칙은 docs/data.html 첫머리 주석 참고.
import dataHtml from "./docs/data.html?raw";

marked.setOptions({ breaks: true });
// 물결표 하나(~)는 취소선으로 읽지 않는다. marked(GFM)는 ~글자~ 도 취소선으로 그려서,
// 답변의 "2~4p … 10~20%" 같은 범위 표기 사이가 통째로 줄이 그어졌다.
// 취소선은 물결표 둘(~~글자~~)일 때만 — 그건 아래에서 원래 규칙이 그대로 처리한다.
marked.use({
  extensions: [{
    name: "plainTilde",
    level: "inline",
    start(src) { const i = src.indexOf("~"); return i < 0 ? undefined : i; },
    tokenizer(src) {
      if (/^~(?!~)/.test(src)) return { type: "text", raw: "~", text: "~" };
      return undefined;
    },
  }, {
    // 한국어 조사 앞 굵게. CommonMark 는 굵게가 기호로 끝나고 바로 글자가 붙으면(**[보내기]**를,
    // **1.5%**로) 닫는 ** 로 보지 않아 별표가 그대로 보였다. 같은 줄 안의 **…** 짝이면 굵게로 읽는다.
    name: "strongKo",
    level: "inline",
    start(src) { const i = src.indexOf("**"); return i < 0 ? undefined : i; },
    tokenizer(src) {
      const m = /^\*\*(?![\s*])([^\n]*?[^\s*\\])\*\*(?!\*)/.exec(src);
      if (!m) return undefined;
      return { type: "strong", raw: m[0], text: m[1], tokens: this.lexer.inlineTokens(m[1]) };
    },
  }],
});

function formatSql(sql) {  
  if (!sql) return "";

  // 1️⃣  한 줄·여러 줄 주석을 찾아서 임시 토큰으로 대체  
  const commentMap = new Map();        // 토큰 → 원본 주석  
  let commentIdx = 0;

  const replaceComments = (match) => {  
    const token = `/*__COMMENT_${commentIdx++}__*/`;  
    commentMap.set(token, match);  
    return token;  
  };

  //   -- single line comment  
  //   /* block comment */  
  const sqlWithoutComments = sql  
    .replace(/(--[^\r\n]*($|\r?\n))/g, replaceComments)   // -- 주석  
    .replace(/(\/\*[\s\S]*?\*\/)/g, replaceComments);    // /* … */ 주석

  // 2️⃣  공백 정리  
  let s = sqlWithoutComments.replace(/\s+/g, " ").trim();

  // 3️⃣  키워드 목록 (대소문자 구분 없이 매칭)  
  const keywords = [  
    "SELECT", "FROM", "WHERE", "AND", "OR",  
    "GROUP BY", "ORDER BY", "HAVING",  
    "LIMIT", "OFFSET",  
    "UNION ALL", "UNION", "INTERSECT", "EXCEPT",  
    "LEFT JOIN", "RIGHT JOIN", "INNER JOIN",  
    "OUTER JOIN", "FULL JOIN", "CROSS JOIN", "JOIN"  
  ];

  //   키워드 앞에 개행 삽입 (주석 토큰은 이미 대체돼 있으므로 무시됨)  
  const pattern = new RegExp(  
    `\\s*(${keywords.map(k => k.replace(/\s+/g, "\\s+")).join("|")})\\b`,  
    "gi"  
  );

  s = s.replace(pattern, (_, keyword) => `\n${keyword.toUpperCase()}`);

  // 4️⃣  AND / OR 들여쓰기  
  s = s.replace(/\n(AND|OR)\b/gi, "\n  $1");

  // 5️⃣  임시 토큰을 원래 주석으로 복원  
  commentMap.forEach((original, token) => {  
    s = s.replace(new RegExp(token, "g"), original);  
  });

  return s.trim();  
}  
function CodeBlock({ code, language = "sql", preFormatted = false }) {
  const formatted = preFormatted || language !== "sql" ? code : formatSql(code);
  return (
    <SyntaxHighlighter
      language={language}
      style={vscDarkPlus}
      wrapLongLines
      customStyle={{
        margin: 0,
        padding: "16px 20px",
        fontSize: "12.5px",
        lineHeight: 1.6,
        borderRadius: "0 0 14px 14px",
        background: "#1e1e1e",
        whiteSpace: "pre-wrap",
        wordBreak: "break-word",
      }}
      // 코드 글꼴도 디자인을 따라간다. --font-mono 를 정의하지 않은 기존 디자인에서는
      // var() 의 폴백이 그대로 쓰이므로, 한 줄로 두 디자인이 모두 맞는다.
      codeTagProps={{
        style: {
          fontFamily:
            "var(--font-mono, Consolas, Menlo, Monaco, 'Courier New', monospace)",
        },
      }}
    >
      {formatted}
    </SyntaxHighlighter>
  );
}

async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // HTTPS가 아닌 환경 폴백
    const el = document.createElement("textarea");
    el.value = text;
    el.style.cssText = "position:fixed;opacity:0";
    document.body.appendChild(el);
    el.focus();
    el.select();
    document.execCommand("copy");
    document.body.removeChild(el);
  }
}

// 마크다운 내 코드 블록 — SQL 카드와 동일한 SyntaxHighlighter 사용
function MarkdownCodeBlock({ code, lang }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    await copyToClipboard(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };
  return (
    <div className="md-code-wrap">
      <div className="md-code-header">
        {lang && <span className="md-code-lang">{lang}</span>}
        <button type="button" className="md-copy-btn" onClick={copy} aria-label="코드 복사">
          <span className="material-symbols-outlined">{copied ? "check" : "content_copy"}</span>
        </button>
      </div>
      <CodeBlock code={code} language={lang || "text"} preFormatted />
    </div>
  );
}

// 마크다운을 코드 블록과 텍스트로 분리해 렌더링
// 인라인 객체 리터럴을 props 로 주면 렌더마다 새 값이라 memo 가 무의미해진다.
const NO_TOP_MARGIN = { marginTop: 0 };

// 스킬 본문의 ```표 [이름] 블록 — 스킬을 쓰면 서버가 결과 파일로 저장해 툴에 데이터로 넘긴다
// (qai_utils/pasted_table.py "스킬 표"). 화면에서는 진짜 표로 그리고 이름표로 예시 표와 구분한다.
// 칸 나눔은 탭(엑셀 복사) 또는 `|` 마크다운 표. 서버 parse_table_text 와 같은 규칙이다.
function parseSkillTable(code) {
  const lines = String(code || "").replace(/\r\n?/g, "\n").split("\n").filter((l) => l.trim());
  if (!lines.length) return null;
  const pipe = lines[0].trim().startsWith("|") && !lines[0].includes("\t");
  const rows = lines
    .filter((l) => !(pipe && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l)))
    .map((l) => {
      if (!pipe) return l.split("\t");
      let t = l.trim();
      if (t.startsWith("|")) t = t.slice(1);
      if (t.endsWith("|") && !t.endsWith("\\|")) t = t.slice(0, -1);
      return t.split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, "|"));
    });
  if (rows.length < 2) return null;
  return rows;
}

const SKILL_TABLE_PREVIEW_ROWS = 10;

function SkillTableBlock({ name, code }) {
  const [open, setOpen] = useState(false);
  const rows = parseSkillTable(code);
  if (!rows) return <MarkdownCodeBlock code={code} lang="" />;
  const width = Math.max(...rows.map((r) => r.length));
  const [head, ...body] = rows;
  const shown = open ? body : body.slice(0, SKILL_TABLE_PREVIEW_ROWS);
  const cells = (r) => Array.from({ length: width }, (_, i) => r[i] ?? "");
  return (
    <div className="skill-table-block">
      <div className="skill-table-label">
        <span className="material-symbols-outlined">table_chart</span>
        <b>{name || "스킬 표"}</b>
        <span>· {body.length.toLocaleString()}행 × {width}열 · 스킬을 쓰면 툴에 데이터로 넘어갑니다</span>
      </div>
      <div className="table-scroll-wrap">
        <table>
          <thead><tr>{cells(head).map((c, i) => <th key={i}>{c}</th>)}</tr></thead>
          <tbody>{shown.map((r, ri) => <tr key={ri}>{cells(r).map((c, i) => <td key={i}>{c}</td>)}</tr>)}</tbody>
        </table>
      </div>
      {body.length > SKILL_TABLE_PREVIEW_ROWS ? (
        <button type="button" className="skill-link" onClick={() => setOpen((o) => !o)}>
          {open ? "접기" : `외 ${(body.length - SKILL_TABLE_PREVIEW_ROWS).toLocaleString()}행 더 보기`}
        </button>
      ) : null}
    </div>
  );
}

function MarkdownContentImpl({ content, style }) {
  const segments = [];
  // ⚠️ 언어 칸을 \w* 로 읽으면 한글(```표 기준정보)을 못 읽어 블록이 통째로 깨진다 — 줄 끝까지 읽는다.
  const fence = /^```([^\n`]*)\r?\n([\s\S]*?)^```/gm;
  let last = 0;
  let m;
  while ((m = fence.exec(content)) !== null) {
    if (m.index > last) segments.push({ type: "text", value: content.slice(last, m.index) });
    segments.push({ type: "code", lang: m[1].trim(), code: m[2].replace(/\n$/, "") });
    last = m.index + m[0].length;
  }
  if (last < content.length) segments.push({ type: "text", value: content.slice(last) });


  return (
    <div className="insight-markdown" style={style}>
      {segments.map((seg, i) =>
        seg.type === "code" && /^표(\s|$)/.test(seg.lang) ? (
          <SkillTableBlock key={i} name={seg.lang.replace(/^표\s*/, "")} code={seg.code} />
        ) : seg.type === "code" ? (
          <MarkdownCodeBlock key={i} code={seg.code} lang={seg.lang} />
        ) : (
          <div key={i} dangerouslySetInnerHTML={{
            __html: marked.parse(seg.value).replace(
              /<table>/g,
              '<div class="table-scroll-wrap"><table>'
            ).replace(/<\/table>/g, "</table></div>")
          }} />
        )
      )}
    </div>
  );
}

const MarkdownContent = memo(MarkdownContentImpl);

const initialState = {
  token: localStorage.getItem("qai_token") || "",
  user: null,
  threads: [],
  activeThread: null,
};

// 모델 목록·기본값은 **서버의 models.yaml** 에서 온다(/api/config 의 models·default_model).
// 모델을 바꿀 때 여기를 고치지 않는다 — 빌드 없이 models.yaml 만 고치면 된다.
// 아래 두 값은 /api/config 를 받기 전·못 받았을 때의 임시값일 뿐이다.
const FALLBACK_MODELS = ["GaussO3.7"];
const FALLBACK_DEFAULT_MODEL = "GaussO3.7";
// 이 브라우저가 기본값 표시를 한 번도 안 남긴(=기본값 옮기기 도입 전) 경우의 옛 기본값.
const PREVIOUS_DEFAULT_MODELS = ["GaussO3.7"];

// 처음 열 때 고를 모델.
// ⚠️ 저장 effect 는 처음 열 때도 현재 값을 써서, 브라우저에 남은 옛 기본값은 "일부러
//    고른 것" 인지 "그냥 기본값이라 저장된 것" 인지 구분이 안 된다. 그대로 두면 기본
//    모델을 바꿔도 기존 사용자는 영영 옛 모델에 남는다. 그래서 기본값이 바뀐 뒤 **처음
//    한 번만**, 저장된 값이 옛 기본값이면 새 기본값으로 옮긴다. 다른 모델(일부러 고른
//    것)은 그대로 두고, 옮긴 뒤 다시 옛 모델을 고르면 그다음부터는 그대로 기억한다.
//    다음에 기본값을 또 바꿀 때도 models.yaml 의 default 만 바꾸면 같은 방식으로 옮겨진다.
function initialModel(models = FALLBACK_MODELS, defaultModel = FALLBACK_DEFAULT_MODEL) {
  try {
    const saved = localStorage.getItem("qai_model");
    const seenDefault = localStorage.getItem("qai_model_default");
    if (seenDefault !== defaultModel) {
      localStorage.setItem("qai_model_default", defaultModel);
      const oldDefaults = seenDefault ? [seenDefault] : PREVIOUS_DEFAULT_MODELS;
      if (!saved || oldDefaults.includes(saved)) return defaultModel;
    }
    // 목록에서 빠진 모델이 남아 있으면 기본값으로 — 고를 수 없는 이름을 계속 보내면
    // 서버가 조용히 기본 모델로 답해, 화면 표시와 실제 모델이 어긋난다.
    return saved && models.includes(saved) ? saved : defaultModel;
  } catch {
    return defaultModel;      // 저장소를 못 쓰는 브라우저(사생활 보호 모드 등)
  }
}

// 화면에 보이는 서비스 이름. 사이드바·첫 화면·로그인 카드가 이 값을 쓴다
// (브라우저 탭 제목은 index.html 의 <title>). 내부 이름(qai_* 저장소 키, QAI_* 환경변수,
// MCP 서버 이름)은 그대로 둔다 — 바꾸면 로그인·도구 연결이 끊긴다.
const BRAND = "WAVE";

// 스트리밍 중 해석 칸에 말을 보여 주기 시작하는 길이(글자). App 의 pendingAnswer 참고.
const ANSWER_HOLD_CHARS = 120;

// 서버가 응답을 안 줄 때 쓰는 문구. 시간 초과와 연결 실패를 같은 말로 알린다 —
// 사용자에게는 둘 다 "지금 서버에 닿지 않는다" 이고, 할 일(잠시 후 다시 시도)도 같다.
const SERVER_UNREACHABLE_MSG = "서버 응답이 없습니다. 잠시 후 다시 시도해 주세요.";

// 서버에 닿지 못한 실패인가(시간 초과·연결 실패). 권한 오류와 구분해야 한다 —
// 권한 오류는 SSO 로 다시 보내지만, 서버가 안 받는데 SSO 로 보내 봐야 소용없다.
// ⚠️ api() 가 fetch 자체의 실패에만 붙이는 표시로 판정한다. TypeError 로 가르면
//    우리 코드의 버그(undefined 접근 등)까지 "서버 응답 없음" 으로 오인한다.
function isUnreachable(error) {
  return Boolean(error?.unreachable);
}

// 서버가 이유를 안 실어 보낸 실패(500·502·504, 프록시가 돌려준 HTML 등)에 보이는 말.
// 겁주는 말("Request failed.")을 쓰지 않는다. 원인 확인용 상태 코드는 콘솔(F12)에만 남긴다.
const SOFT_FAIL_MSG = "연결이 잠시 원활하지 않습니다. 다시 로그인해 주세요.";

// 로그인이 끊긴 응답인가 — 401(우리 서버의 Invalid or expired session), 또는 이유 없는 403
// (앞단 프록시가 HTML 로 막은 것). 이유가 실린 403("본인 대화만…" 등)은 진짜 권한 오류라 아니다.
function isAuthLost(status, detail) {
  return status === 401 || (status === 403 && !detail);
}

// 로그인이 끊기면 부를 것 — App 이 등록한다(SSO 재로그인). 로그인한 요청(token 있음)에서만 부른다.
let authLostHandler = null;

function api(token, path, options = {}) {
  // timeoutMs 를 주면 그 안에 답이 없을 때 포기한다. 기본은 없음(기존 동작 그대로) —
  // 오래 걸리는 게 정상인 요청도 있어서 전역으로 걸지 않는다.
  const { timeoutMs, ...fetchOptions } = options;
  let timer = null;
  if (timeoutMs && !fetchOptions.signal) {
    const ctrl = new AbortController();
    fetchOptions.signal = ctrl.signal;
    timer = setTimeout(() => ctrl.abort(), timeoutMs);
  }
  return fetch(path, {
    ...fetchOptions,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { "X-Session-Token": token } : {}),
      ...(fetchOptions.headers || {}),
    },
  }).catch((error) => {
    // 호출한 쪽이 직접 취소한 것(자기 signal)은 그대로 넘긴다 — 그쪽이 AbortError 로 가른다.
    if (error?.name === "AbortError" && timer === null) throw error;
    // 여기까지 온 것은 fetch 자체의 실패다 = 서버에 닿지 못했다(연결 실패·시간 초과).
    const err = new Error(SERVER_UNREACHABLE_MSG);
    err.unreachable = true;
    err.timeout = error?.name === "AbortError";
    err.cause = error;
    throw err;
  }).finally(() => {
    if (timer !== null) clearTimeout(timer);
  }).then(async (response) => {
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      if (!payload.detail) console.warn(`[api] ${path} 실패: HTTP ${response.status}`);
      const err = new Error(payload.detail || SOFT_FAIL_MSG);
      err.status = response.status;
      err.authLost = isAuthLost(response.status, payload.detail);
      if (err.authLost && token && authLostHandler) authLostHandler(err);
      throw err;
    }
    return response.json();
  });
}

function formatDate(value) {
  if (!value) return "";
  return new Date(value).toLocaleString("ko-KR", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function currency(value) {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(value || 0);
}

function growth(value) {
  const numeric = Number(value || 0);
  return `${numeric > 0 ? "+" : ""}${numeric.toFixed(1)}%`;
}

// 측정값 계열 컬럼 — 소수 6자리로 맞춰 보여준다.
// ⚠️ 백엔드(qai_utils/common.py 의 is_spec_column)와 **같은 규칙**이어야 한다.
//    예전엔 백엔드가 "9.500000" 처럼 문자열로 저장해서 자릿수를 맞췄는데,
//    그 값이 그대로 분석 경로(load_data_refs → DataFrame)로 흘러 숫자 컬럼이
//    문자열이 되고 비교가 사전순이 됐다("9.5" > "100.0" 이 참). 저장은 숫자로
//    되돌리고, 자릿수 표기는 표시 책임인 여기로 옮겼다 — 화면 결과는 종전과 동일.
const SPEC_FIELD_RE = /spec|value|^(ucl|lcl|usl|lsl|target)$/i;

function valueForField(field, value) {
  if (field.includes("revenue")) return currency(value);
  if (field.includes("churn")) return `${Number(value).toFixed(1)}%`;
  if (field.includes("growth")) return growth(value);
  if (value != null && SPEC_FIELD_RE.test(field) && isNumericLike(value)) {
    return Number(value).toFixed(6);
  }
  return String(value ?? "");
}

/** 셀 값이 URL 하나뿐인가.
 *
 *  공백이 없어야 한다 — "자세히는 https://... 참고" 같은 문장까지 링크로 바꾸면
 *  본문이 사라진다. 값 전체가 주소일 때만 줄인다.
 */
const CELL_URL_RE = /^https?:\/\/[^\s]+$/i;

/** 표에 그릴 **글자**. 폭 계산과 화면 표시가 같은 값을 봐야 한다.
 *
 *  URL 은 200자를 넘기도 하는데, 그대로 두면 colWidths 가 그 길이를 재서 컬럼
 *  하나가 표를 밀어낸다(상한 420px 까지 늘어난다). 주소 전체를 읽을 일은 없으니
 *  "Link" 로 줄이고, 원문은 링크의 href·title 로 남긴다.
 */
function cellText(field, value) {
  const text = valueForField(field, value);
  if (CELL_URL_RE.test(text.trim())) return "Link";
  // 접힌 셀은 접힌 모양 그대로 잰다 — 전문 길이로 재면 컬럼 하나가 표를 밀어낸다.
  return text.length > CELL_FOLD_CHARS ? `${text.slice(0, CELL_FOLD_CHARS)}… 전체 보기` : text;
}

/** 이보다 긴 셀은 접는다. 셀에 회의록 전문이 든 표(MRB 회의록 — 한 칸 2~5MB)가 있다.
 *  표에서는 앞부분만, [전체 보기] 를 누르면 창으로 전문을 본다. 펼치지 않고 창으로 띄우는
 *  이유: 전체화면 표는 행 높이가 고정된 가상 목록이라 셀이 늘어나면 행이 겹친다.
 *  서버도 화면으로는 셀을 2만 자까지만 보낸다(app_server PREVIEW_CELL_MAX_CHARS). */
const CELL_FOLD_CHARS = 120;

/** 표 한 칸. URL 이면 새 탭으로 여는 "Link" 로 줄여 그린다.
 *
 *  ⚠️ rel="noopener noreferrer" — 새 탭이 window.opener 로 이 페이지를 조작하지
 *     못하게 한다. 표 값은 조회 결과라 우리가 고른 주소가 아니다.
 *  검색·정렬·엑셀 내려받기는 **원래 값** 그대로다(여기는 표시만 바꾼다).
 */
function CellValue({ field, value }) {
  // ⚠️ 훅은 조기 반환보다 먼저 — 값에 따라 훅 개수가 달라지면 React 가 터진다.
  const [open, setOpen] = useState(false);
  const text = valueForField(field, value);
  const url = text.trim();
  if (CELL_URL_RE.test(url)) {
    return (
      <a className="cell-link" href={url} title={url}
         target="_blank" rel="noopener noreferrer">
        Link
      </a>
    );
  }
  if (text.length <= CELL_FOLD_CHARS) return <>{text}</>;
  return (
    <span className="cell-fold-wrap" title={text.slice(0, 300)}>
      <span className="cell-fold">{text.slice(0, CELL_FOLD_CHARS)}…</span>
      <button
        type="button"
        className="cell-more"
        // 행 클릭·정렬 같은 바깥 동작을 깨우지 않는다
        onClick={(e) => { e.stopPropagation(); setOpen(true); }}
      >
        전체 보기 ({text.length.toLocaleString()}자)
      </button>
      {open ? createPortal(
        <CellTextModal field={field} text={text} onClose={() => setOpen(false)} />,
        document.body,
      ) : null}
    </span>
  );
}

// "| A | B |" 꼴 한 줄 — 표의 한 행. "|---|---|" 는 머리 행 아래 구분선이다.
const PIPE_ROW_RE = /^\s*\|.*\|\s*$/;
const PIPE_SEP_RE = /^\s*\|(\s*:?-{3,}:?\s*\|)+\s*$/;

function pipeCells(line) {
  return line.trim().slice(1, -1).split("|").map((c) => c.trim());
}

/** 글자를 문단 덩어리와 표 덩어리로 나눈다.
 *  "| … |" 줄이 이어진 곳이 표다(MRB 회의록처럼 HTML 을 글자로 펼쳐 저장한 칸).
 *  한 줄짜리는 칸이 둘 이상일 때만 표로 본다 — "|주의|" 같은 문장 하나를 표로 만들지 않게.
 *  구분선이 있으면 그 위 행이 머리 행이다. 행마다 칸 수가 달라도 그대로 그린다. */
function splitTextBlocks(text) {
  const blocks = [];
  let para = [];
  let rows = [];
  const flushPara = () => {
    // 표 앞뒤의 빈 줄은 표 여백이 대신한다 — 남기면 간격이 두 배가 된다.
    const t = para.join("\n").replace(/^\s*\n|\n\s*$/g, "");
    if (t.trim()) blocks.push({ type: "text", text: t });
    para = [];
  };
  const flushRows = () => {
    if (!rows.length) return;
    const body = rows.filter((l) => !PIPE_SEP_RE.test(l));
    const sepAt = rows.findIndex((l) => PIPE_SEP_RE.test(l));
    const cells = body.map(pipeCells);
    if (body.length === 1 && cells[0].length < 2) {
      para.push(...rows);                 // 표가 아니다 — 글자로 돌린다
    } else if (cells.length) {
      flushPara();
      const hasHead = sepAt === 1;
      blocks.push({ type: "table", head: hasHead ? cells[0] : null, rows: hasHead ? cells.slice(1) : cells });
    }
    rows = [];
  };
  for (const line of String(text).split("\n")) {
    if (PIPE_ROW_RE.test(line)) {
      if (!rows.length) flushPara();
      rows.push(line);
    } else {
      flushRows();
      para.push(line);
    }
  }
  flushRows();
  flushPara();
  return blocks;
}

/** 긴 셀 전문 보기. 표 안(가상 목록·overflow 숨김)에 두면 잘리므로 body 로 띄운다.
 *  "| … |" 줄은 실제 표로 그린다. 값은 글자로만 넣는다(HTML 로 해석하지 않는다). */
function CellTextModal({ field, text, onClose }) {
  const blocks = useMemo(() => splitTextBlocks(text), [text]);
  useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="cell-text-modal" role="dialog" aria-label={`${field} 전체 내용`}>
        <header className="cell-text-head">
          <strong>{field}</strong>
          <span className="cell-text-size">{text.length.toLocaleString()}자</span>
          <button type="button" className="explorer-btn" onClick={onClose}>
            <span className="material-symbols-outlined">close</span>
            닫기
          </button>
        </header>
        <div className="cell-text-body">
          {blocks.map((b, i) => (b.type === "table" ? (
            <div className="cell-text-table-wrap" key={i}>
              <table className="cell-text-table">
                {b.head ? (
                  <thead>
                    <tr>{b.head.map((c, j) => <th key={j}>{c}</th>)}</tr>
                  </thead>
                ) : null}
                <tbody>
                  {b.rows.map((r, k) => (
                    <tr key={k}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="cell-text-para" key={i}>{b.text}</div>
          )))}
        </div>
      </div>
    </div>
  );
}

function SplitLabel({ value }) {
  const idx = (value || "").indexOf("·");
  if (idx < 0) return <>{value}</>;
  return (
    <>
      <span className="label-prefix">{value.slice(0, idx).trim()}</span>
      <span className="label-sep"> · </span>
      <span className="label-suffix">{value.slice(idx + 1).trim()}</span>
    </>
  );
}

// 예전 이름(Q:AI)으로 DB 에 저장된 지난 답변의 라벨도 지금 이름으로 보여 준다(DB 는 그대로).
const LEGACY_BRAND_RE = /^Q:AI(?=\s|$)/;

function AssistantLabel({ value }) {
  const raw = (value || "").replace(LEGACY_BRAND_RE, BRAND);
  const separatorMatch = raw.match(/\s[·•]\s/);

  if (!separatorMatch || separatorMatch.index == null) {
    return <span className="assistant-label">{raw}</span>;
  }

  const idx = separatorMatch.index;
  const separator = separatorMatch[0];

  return (
    <span className="assistant-label">
      <span className="label-prefix">{raw.slice(0, idx).trim()}</span>
      <span className="label-sep" aria-hidden="true">
        {separator}
      </span>
      <span className="label-suffix">{raw.slice(idx + separator.length).trim()}</span>
    </span>
  );
}

function PendingMessage({ stage }) {
  if (!stage) return null;
  return (
    <div className="assistant-status pending">
      <div className="assistant-badge pending">
        <span className="material-symbols-outlined">{stage.icon}</span>
      </div>
      <div>
        <span className="assistant-label">
          <SplitLabel value={`${BRAND} · Hermes`} />
        </span>
        <div className="assistant-detail">
          <span className="loading-dots">
            <span></span>
            <span></span>
            <span></span>
          </span>
          <span>{stage.label}…</span>
        </div>
      </div>
    </div>
  );
}

function LimitColumnSelect({ value, onChange, options }) {
  const [open, setOpen] = useState(false);
  const [dropPos, setDropPos] = useState({ top: 0, left: 0, width: 0 });
  const ref = useRef(null);
  const dropRef = useRef(null);

  useEffect(() => {
    const close = (e) => {
      const insideTrigger = ref.current?.contains(e.target);
      const insideDrop = dropRef.current?.contains(e.target);
      if (!insideTrigger && !insideDrop) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  const handleToggle = () => {
    if (!open && ref.current) {
      const r = ref.current.getBoundingClientRect();
      const estHeight = Math.min(options.length * 32 + 8, 200);
      const openUpward = r.bottom + estHeight + 8 > window.innerHeight;
      const top = openUpward ? Math.max(8, r.top - estHeight - 4) : r.bottom + 4;
      setDropPos({ top, left: r.left, width: r.width });
    }
    setOpen((v) => !v);
  };

  const selected = options.find((o) => o.value === value);

  return (
    <div className={`limit-col-select ${open ? "open" : ""}`} ref={ref} onClick={handleToggle}>
      <span className="limit-col-value">{selected?.label || "컬럼 선택..."}</span>
      <span className="material-symbols-outlined limit-col-chevron">expand_more</span>
      {open && createPortal(
        <div
          ref={dropRef}
          className="limit-col-dropdown"
          style={{ position: "fixed", top: dropPos.top, left: dropPos.left, width: dropPos.width, maxHeight: 200, zIndex: 9999 }}
        >
          {options.map((opt) => (
            <div
              key={opt.value}
              className={`limit-col-option ${opt.value === value ? "active" : ""}`}
              onClick={(e) => { e.stopPropagation(); onChange(opt.value); setOpen(false); }}
            >
              {opt.label}
            </div>
          ))}
        </div>,
        document.body,
      )}
    </div>
  );
}

function StudioSelect({ label, icon, value, onChange, options, compact = false, fitContent = false }) {
  const [open, setOpen] = useState(false);
  const [dropPos, setDropPos] = useState({ top: 0, left: 0, width: 0 });
  const ref = useRef(null);
  const dropRef = useRef(null);

  useEffect(() => {
    const close = (e) => {
      const insideTrigger = ref.current?.contains(e.target);
      const insideDrop = dropRef.current?.contains(e.target);
      if (!insideTrigger && !insideDrop) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  const handleToggle = () => {
    if (!open && ref.current) {
      const r = ref.current.getBoundingClientRect();
      const dropWidth = compact ? Math.max(r.width, 200) : r.width;
      let left = r.left;
      const maxLeft = window.innerWidth - dropWidth - 8;
      if (left > maxLeft) left = Math.max(8, maxLeft);
      setDropPos({ top: r.bottom + 6, left, width: dropWidth });
    }
    setOpen((v) => !v);
  };
  const selected = options.find((o) => o.value === value);

  return (
    <div
      className={`studio-field studio-select-field ${compact ? "studio-select-compact" : ""} ${fitContent ? "studio-select-fit" : ""} ${open ? "open" : ""}`}
      ref={ref}
      onClick={handleToggle}
    >
      {compact ? (
        <span className={`studio-select-value ${!value ? "studio-select-value-placeholder" : ""}`}>{selected?.label || value || label || "—"}</span>
      ) : (
        <>
          <span className="material-symbols-outlined field-icon">{icon}</span>
          <div className="field-body">
            <span className="field-label">{label}</span>
            <span className={`studio-select-value ${!value ? "studio-select-value-placeholder" : ""}`}>{selected?.label || value || "—"}</span>
          </div>
        </>
      )}
      <span className="material-symbols-outlined studio-select-chevron">expand_more</span>
            {open && createPortal(
        <div
          ref={dropRef}
          className="studio-select-dropdown"
          style={{ position: "fixed", top: dropPos.top, left: dropPos.left, width: dropPos.width, zIndex: 9999 }}
        >
          {options.length === 0 ? (
            <div className="studio-select-option studio-select-empty">수치형 컬럼 없음</div>
          ) : (
            options.map((opt) => (
              <div
                key={opt.value}
                className={`studio-select-option ${opt.value === value ? "active" : ""} ${opt.muted ? "studio-select-option-muted" : ""}`}
                onClick={(e) => { e.stopPropagation(); onChange(opt.value); setOpen(false); }}
              >
                <span className="opt-label-text">{opt.label}</span>
                {opt.type && <span className={`field-type-tag field-type-${opt.type}`}>{opt.type}</span>}
              </div>
            ))
          )}
        </div>,
        document.body,
      )}
    </div>
  );
}

const SERIES_PALETTE = [
  { fill: "rgba(0, 76, 202, 0.8)", line: "#004cca" },
  { fill: "rgba(16, 185, 129, 0.75)", line: "#10b981" },
  { fill: "rgba(245, 158, 11, 0.75)", line: "#f59e0b" },
  { fill: "rgba(239, 68, 68, 0.75)", line: "#ef4444" },
  { fill: "rgba(168, 85, 247, 0.75)", line: "#a855f7" },
  { fill: "rgba(6, 182, 212, 0.75)", line: "#06b6d4" },
  { fill: "rgba(132, 204, 22, 0.75)", line: "#84cc16" },
  { fill: "rgba(249, 115, 22, 0.75)", line: "#f97316" },
];


const LIMIT_COLORS = ["#f43f5e", "#f59e0b", "#10b981", "#a855f7", "#06b6d4"];

function hexToRgba(hex, alpha = 0.8) {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function tryParseDate(val) {
  if (val == null || val === "") return null;
  const s = String(val).trim();
  // ⚠️ Date() 는 관대해서 식별자까지 날짜로 읽는다 — 'SNM-2201' 을 2201년으로,
  //    'KU-07' 을 7년으로 해석한다. 그러면 LOT ID·공법 컬럼이 날짜축으로 분류돼
  //    차트가 통째로 엉뚱하게 그려진다. 숫자만 걸러내는 것으로는 못 막는다.
  //    연·월·일이 **명시된** 값만 날짜로 본다.
  if (!/^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:$|[T\s])/.test(s)) return null;
  const d = new Date(s);
  return isNaN(d.getTime()) ? null : d;
}

function isDateField(rows, field) {
  const sample = rows.slice(0, 5);
  return sample.length > 0 && sample.every((r) => tryParseDate(r[field]) !== null);
}

function formatDateLabel(timestamp) {
  const d = new Date(timestamp);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function formatFullDate(timestamp) {
  const d = new Date(timestamp);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}년 ${pad(d.getMonth() + 1)}월 ${pad(d.getDate())}일  ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function isNumericLike(v) {
  if (typeof v === "number") return Number.isFinite(v);
  if (typeof v === "string") {
    const t = v.trim();
    if (t === "") return false;
    return !Number.isNaN(Number(t));
  }
  return false;
}

function getFieldType(rows, field) {
  if (!rows?.length) return "text";
  const sample = rows.find((r) => r[field] != null);
  if (!sample) return "text";
  if (isNumericLike(sample[field])) return "num";
  if (isDateField(rows, field)) return "date";
  return "text";
}


function aggregateRows(rows, xField, yFieldNames, groupField, mode) {
  const keyFn = (r) => {
    const x = String(r[xField] ?? "");
    return groupField ? `${x}\0${String(r[groupField] ?? "")}` : x;
  };
  const buckets = new Map();
  rows.forEach((r) => {
    const k = keyFn(r);
    if (!buckets.has(k)) buckets.set(k, []);
    buckets.get(k).push(r);
  });
  return [...buckets.values()].map((grp) => {
    const out = { ...grp[0] };
    yFieldNames.forEach((field) => {
      const vals = grp.map((r) => Number(r[field] || 0));
      if (mode === "sum") out[field] = vals.reduce((a, b) => a + b, 0);
      else if (mode === "avg") out[field] = vals.reduce((a, b) => a + b, 0) / vals.length;
      else if (mode === "count") out[field] = grp.length;
    });
    return out;
  });
}

function boxplotStats(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const n = sorted.length;
  if (!n) return null;
  const pct = (p) => {
    const idx = (n - 1) * p;
    const lo = Math.floor(idx);
    const hi = Math.ceil(idx);
    if (lo === hi) return sorted[lo];
    return sorted[lo] + (sorted[hi] - sorted[lo]) * (idx - lo);
  };
  const q1 = pct(0.25);
  const median = pct(0.5);
  const q3 = pct(0.75);
  const iqr = q3 - q1;
  const lowBound = q1 - 1.5 * iqr;
  const highBound = q3 + 1.5 * iqr;
  const within = sorted.filter((v) => v >= lowBound && v <= highBound);
  const whiskerLow = within.length ? within[0] : sorted[0];
  const whiskerHigh = within.length ? within[within.length - 1] : sorted[n - 1];
  const outliers = sorted.filter((v) => v < lowBound || v > highBound);
  return { box: [whiskerLow, q1, median, q3, whiskerHigh], outliers };
}

function buildChartData({ rows, chartType, xField, yFields, groupField, allFields, limits, aggregateMode }) {
  if (!rows.length || !xField || !yFields?.length) return null;
  const isScatter = chartType === "scatter";

  // 날짜 감지 및 정렬
  const xIsDate = isDateField(rows, xField);
  const useLinearX = false;
  const xKey = (r) => (xIsDate ? formatDateLabel(tryParseDate(r[xField])?.getTime() ?? 0) : String(r[xField] ?? ""));

  let processed = xIsDate
    ? [...rows].sort((a, b) => (tryParseDate(a[xField])?.getTime() ?? 0) - (tryParseDate(b[xField])?.getTime() ?? 0))
    : rows;

  // 집계 적용
  if (aggregateMode && aggregateMode !== "none") {
    const yNames = yFields.map((yf) => yf.field);
    processed = aggregateRows(processed, xField, yNames, groupField, aggregateMode);
    if (xIsDate) {
      processed = processed.sort((a, b) => (tryParseDate(a[xField])?.getTime() ?? 0) - (tryParseDate(b[xField])?.getTime() ?? 0));
    }
  }

  // 날짜 범위 (tick 포맷 결정용)
  let dateSpanMs = 0;
  if (xIsDate && processed.length > 1) {
    const ts = processed.map((r) => tryParseDate(r[xField])?.getTime()).filter(Boolean);
    let tsMin = Infinity;
    let tsMax = -Infinity;
    for (const t of ts) {
      if (t < tsMin) tsMin = t;
      if (t > tsMax) tsMax = t;
    }
    dateSpanMs = tsMax - tsMin;
  }

  if (chartType === "pie") {
    const { field: yf0 } = yFields[0];
    const yLabel = allFields.find((c) => c.field === yf0)?.label || yf0;

    const sums = new Map();
    for (const r of processed) {
      const k = xKey(r);
      sums.set(k, (sums.get(k) || 0) + Number(r[yf0] || 0));
    }
    const entries = [...sums.entries()].sort((a, b) => b[1] - a[1]);

    const PIE_SLICE_LIMIT = 20;
    let pieLabels;
    let pieValues;
    if (entries.length > PIE_SLICE_LIMIT) {
      const top = entries.slice(0, PIE_SLICE_LIMIT);
      const restSum = entries.slice(PIE_SLICE_LIMIT).reduce((acc, [, v]) => acc + v, 0);
      pieLabels = [...top.map(([k]) => k), `기타 (${entries.length - PIE_SLICE_LIMIT}건)`];
      pieValues = [...top.map(([, v]) => v), restSum];
    } else {
      pieLabels = entries.map(([k]) => k);
      pieValues = entries.map(([, v]) => v);
    }

    return {
      labels: pieLabels,
      datasets: [{
        label: yLabel,
        data: pieValues,
        backgroundColor: ["#004cca", "#10b981", "#f59e0b", "#f43f5e", "#06b6d4", "#a855f7", "#84cc16", "#525252"],
      }],
      xIsDate: false, useLinearX: false, dateSpanMs: 0,
    };
  }

  if (chartType === "boxplot") {
    const { field: yf0 } = yFields[0];
    const yLabel = allFields.find((c) => c.field === yf0)?.label || yf0;

    if (groupField) {
      const xKeysOrdered = [...new Set(processed.map((r) => xKey(r)))];
      const groups = [...new Set(processed.map((r) => String(r[groupField] ?? "")))];

      const categories = [];
      const cellIndex = new Map();
      xKeysOrdered.forEach((x) => {
        groups.forEach((grp) => {
          cellIndex.set(`${x}__${grp}`, categories.length);
          categories.push(x);
        });
      });

      const byCell = new Map();
      for (const r of processed) {
        const k = `${xKey(r)}__${String(r[groupField] ?? "")}`;
        if (!byCell.has(k)) byCell.set(k, []);
        const v = Number(r[yf0]);
        if (Number.isFinite(v)) byCell.get(k).push(v);
      }

      const datasets = groups.map((grp, gi) => {
        const pal = SERIES_PALETTE[gi % SERIES_PALETTE.length];
        const data = categories.map(() => undefined);
        const outliers = [];
        xKeysOrdered.forEach((x) => {
          const idx = cellIndex.get(`${x}__${grp}`);
          const vals = byCell.get(`${x}__${grp}`) || [];
          const s = vals.length ? boxplotStats(vals) : null;
          if (s) {
            data[idx] = s.box;
            s.outliers.forEach((v) => outliers.push([idx, v]));
          }
        });
        return { label: grp, data, isBoxplot: true, outliers, color: pal.line };
      });

      return { labels: categories, datasets, xIsDate: false, useLinearX: false, dateSpanMs: 0 };
    }

    const byKey = new Map();
    for (const r of processed) {
      const k = xKey(r);
      if (!byKey.has(k)) byKey.set(k, []);
      const v = Number(r[yf0]);
      if (Number.isFinite(v)) byKey.get(k).push(v);
    }

    const boxLabels = [...byKey.keys()];
    const stats = boxLabels.map((k) => boxplotStats(byKey.get(k)));
    const boxData = stats.map((s) => (s ? s.box : [0, 0, 0, 0, 0]));
    const outlierPoints = [];
    stats.forEach((s, i) => {
      if (!s) return;
      s.outliers.forEach((v) => outlierPoints.push([i, v]));
    });

    return {
      labels: boxLabels,
      datasets: [{ label: yLabel, data: boxData, isBoxplot: true, outliers: outlierPoints }],
      xIsDate: false, useLinearX: false, dateSpanMs: 0,
    };
  }

  const toXY = (r, field) => ({ value: Number(r[field] || 0), row: r });


  let labels;
  let mainDatasets;

  if (groupField) {
    const { field: yf0 } = yFields[0];
    labels = [...new Set(processed.map((r) => xKey(r)))];
    const groups = [...new Set(processed.map((r) => String(r[groupField] ?? "")))];
    const byGroup = new Map();
    for (const r of processed) {
      const grp = String(r[groupField] ?? "");
      if (!byGroup.has(grp)) byGroup.set(grp, new Map());
      const inner = byGroup.get(grp);
      const k = xKey(r);
      if (!inner.has(k)) inner.set(k, r);
    }
    mainDatasets = groups.map((grp, i) => {
      const pal = SERIES_PALETTE[i % SERIES_PALETTE.length];
      const grpData = byGroup.get(grp);
      const data = labels.map((lbl) => {
        const row = grpData.get(lbl);
        return row != null ? { value: Number(row[yf0] || 0), row } : null;
      });
      return {
        label: grp, data,
        backgroundColor: pal.fill, borderColor: pal.line,
        borderRadius: isScatter ? 0 : 6, tension: isScatter ? 0 : 0.35,
        fill: false, showLine: !isScatter,
        pointRadius: 3, pointHoverRadius: isScatter ? 4 : 5,
        pointBackgroundColor: pal.line,
      };
    });
  } else {
    labels = processed.map((r) => xKey(r));
    mainDatasets = yFields.map(({ field, color }) => {
      const yLabel = allFields.find((c) => c.field === field)?.label || field;
      return {
        label: yLabel,
        data: processed.map((r) => toXY(r, field)),
        backgroundColor: hexToRgba(color, 0.75), borderColor: color,
        borderRadius: isScatter ? 0 : 8, tension: isScatter ? 0 : 0.35,
        fill: false, showLine: !isScatter,
        pointRadius: 3, pointHoverRadius: isScatter ? 4 : 5,
        pointBackgroundColor: color,
      };
    });
  }

  const byLabel = !limits.some((lim) => lim.kind !== "fixed")
    ? null
    : (() => {
        const m = new Map();
        for (const r of processed) {
          const k = xKey(r);
          if (!m.has(k)) m.set(k, r);
        }
        return m;
      })();

  const limitDatasets = limits.map((lim, i) => {
    const color = LIMIT_COLORS[i % LIMIT_COLORS.length];
    const data = lim.kind === "fixed"
      ? labels.map(() => Number(lim.value))
      : labels.map((lbl) => {
          const row = byLabel.get(lbl);
          return row ? Number(row[lim.value] || 0) : null;
        });
    return {
      type: "line", label: lim.label, data,
      borderColor: color, backgroundColor: "transparent",
      borderDash: [6, 5], borderWidth: 2, pointRadius: 0, tension: 0.35, fill: false,
    };
  });

  return { labels, datasets: [...mainDatasets, ...limitDatasets], xIsDate, useLinearX, dateSpanMs };
}

function yAxisTickFormatter(value) {
  if (Math.abs(value) >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (Math.abs(value) >= 1_000) return `${(value / 1_000).toFixed(0)}K`;
  return value;
}

function axisBottomMargin(rotate, compact) {
  if (!rotate) return compact ? 24 : 32;
  if (rotate <= 30) return compact ? 36 : 48;
  if (rotate <= 45) return compact ? 44 : 60;
  return compact ? 52 : 72;
}

function axisLeftMargin(rotate, compact) {
  if (!rotate) return compact ? 28 : 40;
  if (rotate <= 30) return compact ? 40 : 56;
  if (rotate <= 45) return compact ? 48 : 68;
  return compact ? 56 : 80;
}

// 회전된 X축 라벨을 틱 중앙(align:center, verticalAlign:middle)에 두면서
// 라벨 윗부분이 축선(그래프 영역)을 침범하지 않도록 필요한 margin을 계산한다.
// 라벨을 중심점 기준으로 회전하면 모서리가 중심보다 위로 (W/2)|sinθ| + (H/2)|cosθ| 만큼 올라가므로
// 그만큼 라벨 중심을 축선 아래로 내려준다.
function xLabelMargin(labels, rotate, compact) {
  if (!rotate) return 8;
  const fontSize = compact ? 10 : 12;
  const maxChars = (labels || []).reduce(
    (m, l) => Math.max(m, String(l ?? "").length),
    0,
  );
  const W = maxChars * fontSize * 0.62;
  const H = fontSize * 1.2;
  const rad = (rotate * Math.PI) / 180;
  const topExtent =
    (W / 2) * Math.abs(Math.sin(rad)) + (H / 2) * Math.abs(Math.cos(rad));
  return Math.round(topExtent + 4);
}

const ChartCanvas = forwardRef(function ChartCanvas(
  { type, labels, datasets, useLinearX, dateSpanMs, compact, xField, yFieldNames, allFields, xLabelRotate = 0, yLabelRotate = 0 },
  ref,
) {
  const containerRef = useRef(null);
  const chartRef = useRef(null);

  useImperativeHandle(ref, () => ({
    getDataURL: () => chartRef.current?.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: "#fff" }),
  }));

  useEffect(() => {
    if (!containerRef.current) return undefined;

    const chart = echarts.init(containerRef.current);
    chartRef.current = chart;
    const isPie = type === "pie" || type === "doughnut";
    const isBoxplot = type === "boxplot";
    const isScatter = type === "scatter";

    let option;

    if (isBoxplot) {
      const isGrouped = datasets.length > 1;
      const MAX_TICKS = compact ? 8 : 16;
      const tickInterval = labels.length <= MAX_TICKS ? 0 : Math.ceil(labels.length / MAX_TICKS) - 1;
      const series = isGrouped
        ? datasets.flatMap((ds) => [
            {
              name: ds.label,
              type: "boxplot",
              data: ds.data,
              itemStyle: { color: "#fff", borderColor: ds.color, borderWidth: 1.5 },
            },
            {
              name: `${ds.label} 이상치`,
              type: "scatter",
              data: ds.outliers || [],
              symbolSize: 6,
              itemStyle: { color: ds.color },
              legendHoverLink: false,
            },
          ])
        : [
            {
              name: datasets[0].label,
              type: "boxplot",
              data: datasets[0].data,
              itemStyle: { color: "#fff", borderColor: "#004cca", borderWidth: 1.5 },
            },
            {
              name: "이상치",
              type: "scatter",
              data: datasets[0].outliers || [],
              symbolSize: 6,
              itemStyle: { color: "#f43f5e" },
            },
          ];
      option = {
        tooltip: { trigger: "item" },
        legend: isGrouped
          ? { top: 0, data: datasets.map((ds) => ds.label), textStyle: { color: "#525252", fontSize: 11 } }
          : undefined,
        toolbox: compact ? undefined : {
          right: 10,
          top: 4,
          feature: {
            dataZoom: { yAxisIndex: "none", title: { zoom: "드래그 줌", back: "줌 초기화" } },
            restore: { title: "초기화" },
          },
        },
        dataZoom: [{ type: "inside", xAxisIndex: 0, filterMode: "filter" }],
        grid: {
          left: axisLeftMargin(yLabelRotate, compact),
          right: compact ? 20 : 60,
          top: isGrouped ? (compact ? 40 : 48) : (compact ? 24 : 32),
          bottom: axisBottomMargin(xLabelRotate, compact),
          containLabel: true,
        },
        xAxis: {
          type: "category",
          data: labels,
          axisLine: { show: false },
          axisTick: { show: true, alignWithLabel: true, length: 4, lineStyle: { color: "#d4d4d4" } },
          splitLine: { show: false },
          axisLabel: {
            color: "#525252",
            rotate: xLabelRotate,
            interval: tickInterval,
            align: xLabelRotate ? "center" : undefined,
            verticalAlign: xLabelRotate ? "middle" : undefined,
            margin: xLabelMargin(labels, xLabelRotate, compact),
          },
        },
        yAxis: {
          type: "value",
          axisLine: { show: false },
          axisLabel: { color: "#737373", fontSize: compact ? 9 : 11, rotate: yLabelRotate, formatter: yAxisTickFormatter },
          splitLine: { lineStyle: { color: "rgba(229, 229, 229, 0.5)" } },
        },
        series,
      };
    } else if (isPie) {
      const ds = datasets[0];
      option = {
        tooltip: { trigger: "item" },
        legend: {
          orient: "vertical",
          right: 10,
          top: "middle",
          textStyle: { color: "#525252", fontSize: compact ? 10 : 12 },
        },
        series: [{
          type: "pie",
          radius: "70%",
          data: labels.map((lbl, i) => ({
            name: lbl,
            value: ds.data[i],
            itemStyle: { color: ds.backgroundColor[i % ds.backgroundColor.length] },
          })),
          label: { color: "#525252" },
        }],
      };
    } else {
      const series = datasets.map((ds) => {
        const isLimit = Boolean(ds.borderDash);
        const seriesType = isLimit ? "line" : isScatter ? "scatter" : type;
        return {
          name: ds.label,
          type: seriesType,
          data: ds.data,
          progressive: 0,
          large: true,
          largeThreshold: 2000,
          showSymbol: seriesType === "line" ? !isLimit : true,
          symbolSize: isLimit ? 0 : seriesType === "scatter" ? 6 : 5,
          smooth: isLimit ? false : (ds.tension ?? 0) > 0,
          color: ds.borderColor,
          lineStyle: isLimit
            ? { color: ds.borderColor, type: "dashed", width: ds.borderWidth || 2 }
            : { color: ds.borderColor, width: 2 },
          itemStyle: { color: ds.pointBackgroundColor || ds.borderColor },
        };
      });

      const shownFields = new Set([xField, ...(yFieldNames || [])]);
      const extraCols = (allFields || []).filter((c) => !shownFields.has(c.field)).slice(0, 6);

      const xColLabel = (allFields || []).find((c) => c.field === xField)?.label || xField || "X";

      const MAX_TICKS = compact ? 8 : 16;
      const tickInterval = labels.length <= MAX_TICKS
        ? 0
        : Math.ceil(labels.length / MAX_TICKS) - 1;

      option = {
        tooltip: {
          trigger: "axis",
          formatter: (params) => {
            if (!params.length) return "";
            const xVal = params[0].axisValueLabel ?? params[0].name ?? "";
            const lines = params.map((p) => {
              const v = Array.isArray(p.value) ? p.value[1] : p.value;
              const row = p.data && typeof p.data === "object" ? p.data.row : null;
              let extra = `<br/>&nbsp;&nbsp;${xColLabel}: ${xVal}`;
              if (row && extraCols.length) {
                extra += extraCols
                  .map((c) => `<br/>&nbsp;&nbsp;${c.label}: ${row[c.field] ?? "-"}`)
                  .join("");
              }
              return `${p.marker} ${p.seriesName}: ${v}${extra}`;
            });
            return lines.join("<br/>");
          },
        },
        legend: {
          top: 0,
          textStyle: { color: "#525252", fontSize: compact ? 10 : 12 },
        },
        toolbox: compact ? undefined : {
          right: 10,
          top: 4,
          feature: {
            dataZoom: { yAxisIndex: "none", title: { zoom: "드래그 줌", back: "줌 초기화" } },
            restore: { title: "초기화" },
          },
        },
        dataZoom: [
          { type: "inside", xAxisIndex: 0, filterMode: "filter" },
        ],
        grid: {
          left: axisLeftMargin(yLabelRotate, compact),
          right: compact ? 20 : 60,
          top: compact ? 36 : 56,
          bottom: axisBottomMargin(xLabelRotate, compact),
          containLabel: true,
        },
        xAxis: {
          type: "category",
          data: labels,
          axisLine: { show: false },
          axisTick: { show: true, alignWithLabel: true, length: 4, lineStyle: { color: "#d4d4d4" } },
          splitLine: { show: false },
          axisLabel: {
            color: "#525252",
            rotate: xLabelRotate,
            interval: tickInterval,
            align: xLabelRotate ? "center" : undefined,
            verticalAlign: xLabelRotate ? "middle" : undefined,
            margin: xLabelMargin(labels, xLabelRotate, compact),
          },
        },
        yAxis: {
          type: "value",
          axisLine: { show: false },
          axisLabel: { color: "#737373", fontSize: compact ? 9 : 11, rotate: yLabelRotate, formatter: yAxisTickFormatter },
          splitLine: { lineStyle: { color: "rgba(229, 229, 229, 0.5)" } },
        },
        series,
      };
    }

    chart.setOption({ animation: false, ...option }, true);

    const resize = () => chart.resize();
    const ro = new ResizeObserver(resize);
    ro.observe(containerRef.current);

    return () => {
      ro.disconnect();
      chart.dispose();
    };
  }, [type, labels, datasets, useLinearX, dateSpanMs, compact, xField, yFieldNames, allFields, xLabelRotate, yLabelRotate]);

  return <div ref={containerRef} className="chart-canvas-wrap" />;
});

function StudioGroup({ icon, title, children, collapsible = false, defaultOpen = true, count }) {
  const [open, setOpen] = useState(defaultOpen);
  const expanded = collapsible ? open : true;
  return (
    <section className={`studio-section ${collapsible ? "is-collapsible" : ""} ${expanded ? "open" : "collapsed"}`}>
      {collapsible ? (
        <button type="button" className="studio-section-head" onClick={() => setOpen((v) => !v)}>
          <span className="studio-section-title">
            <span className="material-symbols-outlined studio-section-icon">{icon}</span>
            {title}
          </span>
          {count ? <span className="studio-section-count">{count}</span> : null}
          <span className="material-symbols-outlined studio-section-chevron">expand_more</span>
        </button>
      ) : (
        <label>
          <span className="material-symbols-outlined studio-section-icon">{icon}</span>
          {title}
        </label>
      )}
      {expanded && <div className="studio-section-body">{children}</div>}
    </section>
  );
}

function ChartModal({ table: tableProp, resultId, token, tab = 0, onClose }) {
  const [fullRows, setFullRows] = useState(null);
  const [loadingFull, setLoadingFull] = useState(false);

  useEffect(() => {
    setFullRows(null);
    const totalRows = tableProp?.total_rows ?? 0;
    const previewLen = tableProp?.rows?.length ?? 0;
    if (!resultId || !token || totalRows <= previewLen) return;

    let cancelled = false;
    setLoadingFull(true);
    const pageSize = 5000;

    (async () => {
      let page = 1;
      let all = [];
      while (true) {
        const data = await api(token, `/api/result/${resultId}/rows?tab=${tab}&page=${page}&page_size=${pageSize}`);
        all = all.concat(data.rows);
        if (cancelled) return;
        if (all.length >= data.total || data.rows.length < pageSize) {
          setFullRows(all);
          break;
        }
        page += 1;
      }
    })()
      .catch(() => setFullRows(null))
      .finally(() => { if (!cancelled) setLoadingFull(false); });

    return () => { cancelled = true; };
  }, [resultId, token, tab, tableProp]);

  const table = useMemo(
    () => (fullRows ? { ...tableProp, rows: fullRows } : tableProp),
    [tableProp, fullRows],
  );

  const numericFields = useMemo(
    () => (table?.columns || []).filter((c) => getFieldType(table?.rows, c.field) === "num"),
    [table],
  );
  const allFields = table?.columns || [];

  const fieldOptions = useMemo(
    () => allFields.map((c) => ({ value: c.field, label: c.label, type: getFieldType(table?.rows, c.field) })),
    [allFields, table],
  );

  const defaultX = (allFields.find((c) => getFieldType(table?.rows, c.field) === "date") ||
    allFields.find((c) => !numericFields.find((n) => n.field === c.field) && c.field !== "id") ||
    allFields.find((c) => c.field !== "id") ||
    allFields[0])?.field;
  const defaultY = numericFields[0]?.field;

  const [chartType, setChartType] = useState("bar");
  const [xField, setXField] = useState(defaultX);
  const [yFields, setYFields] = useState(
    defaultY ? [{ field: defaultY, color: SERIES_PALETTE[0].line }] : [],
  );
  const [groupField, setGroupField] = useState("");
  const [splitField, setSplitField] = useState("");
  const [aggregateMode, setAggregateMode] = useState("none");
  const [xLabelRotate, setXLabelRotate] = useState(30);
  const [yLabelRotate, setYLabelRotate] = useState(0);
  const [imgCopied, setImgCopied] = useState(false);
  const chartCanvasRef = useRef(null);

  const handleChartTypeChange = (newType) => {
    setChartType(newType);     
  };

  const addYField = () => {
    const used = new Set(yFields.map((yf) => yf.field));
    const next = allFields.find((f) => !used.has(f.field));
    if (!next) return;
    setYFields((prev) => [
      ...prev,
      { field: next.field, color: SERIES_PALETTE[prev.length % SERIES_PALETTE.length].line },
    ]);
  };

  const removeYField = (idx) => {
    if (yFields.length <= 1) return;
    setYFields((prev) => prev.filter((_, i) => i !== idx));
  };

  const updateYFieldVal = (idx, field) =>
    setYFields((prev) => prev.map((yf, i) => (i === idx ? { ...yf, field } : yf)));

  const updateYFieldColor = (idx, color) =>
    setYFields((prev) => prev.map((yf, i) => (i === idx ? { ...yf, color } : yf)));

  const [limits, setLimits] = useState([]); // [{kind:'column'|'fixed', value, label}]
  const [draftKind, setDraftKind] = useState("column");
  const [draftValue, setDraftValue] = useState("");


  const addLimit = () => {
    const v = draftValue.trim();
    if (!v) return;
    if (draftKind === "fixed") {
      const num = Number(v);
      if (Number.isNaN(num)) return;
      setLimits((prev) => [...prev, { kind: "fixed", value: num, label: `Limit ${num}` }]);
    } else {
      const col = numericFields.find((c) => c.field === v);
      if (!col) return;
      setLimits((prev) => [...prev, { kind: "column", value: v, label: col.label }]);
    }
    setDraftValue("");
  };

  const removeLimit = (idx) => setLimits((prev) => prev.filter((_, i) => i !== idx));

  const copyChartImage = async () => {
    const dataUrl = chartCanvasRef.current?.getDataURL();
    if (!dataUrl) return;
    try {
      const blob = await (await fetch(dataUrl)).blob();
      await navigator.clipboard.write([new ClipboardItem({ [blob.type]: blob })]);
      setImgCopied(true);
      setTimeout(() => setImgCopied(false), 1500);
    } catch {
      /* ignore */
    }
  };

  const chartData = useMemo(
    () => (table?.rows?.length ? buildChartData({ rows: table.rows, chartType, xField, yFields, groupField, allFields, limits, aggregateMode }) : null),
    [table, chartType, xField, yFields, groupField, allFields, limits, aggregateMode],
  );

    const splitGroups = useMemo(
    () => (splitField && table?.rows?.length ? [...new Set(table.rows.map((r) => String(r[splitField] ?? "")))] : null),
    [splitField, table],
  );

  if (!table) return null;

  const chartTypes = [
    { id: "line", label: "Line", icon: "stacked_line_chart" },
    { id: "bar", label: "Bar", icon: "bar_chart" },
    { id: "scatter", label: "Scatter", icon: "scatter_plot" },
    { id: "pie", label: "Pie", icon: "pie_chart" },
    { id: "boxplot", label: "Box", icon: "candlestick_chart" },
  ];

return (
    <div className="modal-backdrop chart-studio-backdrop" onClick={(event) => event.target === event.currentTarget && onClose()}>
      <div className="chart-studio">
        <div className="studio-toolbar">
          <button
            type="button"
            className="studio-toolbar-btn"
            onClick={copyChartImage}
            disabled={Boolean(splitGroups)}
            title={splitGroups ? "분할 보기에서는 이미지 복사를 지원하지 않습니다" : (imgCopied ? "복사됨" : "이미지 복사")}
          >
            <span className="material-symbols-outlined">{imgCopied ? "check" : "content_copy"}</span>
          </button>
          <button type="button" className="studio-toolbar-btn" onClick={onClose} title="닫기">
            <span className="material-symbols-outlined">close</span>
          </button>
        </div>
        <aside className="studio-sidebar">
          <div className="studio-sidebar-header">
            <h2>Visualization Studio</h2>
          </div>

          <StudioGroup icon="insert_chart" title="Chart Type">
            <div className="chart-type-grid">
              {chartTypes.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`chart-type-btn ${chartType === t.id ? "active" : ""}`}
                  onClick={() => handleChartTypeChange(t.id)}
                >
                  <span className="material-symbols-outlined">{t.icon}</span>
                  <span>{t.label}</span>
                </button>
              ))}
            </div>
          </StudioGroup>

          <StudioGroup icon="tune" title="Data">
            <div className="axis-row">
              <span className="axis-badge">X</span>
              <div className="x-field-pill">
                <StudioSelect compact value={xField || ""} onChange={setXField} options={fieldOptions} />
              </div>
            </div>
            <div className="axis-row">
              <span className="axis-badge">Y</span>
              <div className="y-field-list">
                {yFields.map((yf, i) => (
                  <div key={i} className="y-field-pill">
                    <label className="y-color-dot" style={{ background: yf.color }} title="색상 선택">
                      <input type="color" value={yf.color} onChange={(e) => updateYFieldColor(i, e.target.value)} />
                    </label>
                    <StudioSelect compact value={yf.field || ""} onChange={(val) => updateYFieldVal(i, val)} options={fieldOptions} />
                    {yFields.length > 1 && (
                      <button type="button" className="y-field-remove-sm" onClick={() => removeYField(i)}>
                        <span className="material-symbols-outlined">close</span>
                      </button>
                    )}
                  </div>
                ))}
                <button type="button" className="y-field-add-link" onClick={addYField}>
                  <span className="material-symbols-outlined">add</span>
                  Y 추가
                </button>
              </div>
            </div>
            {chartType !== "pie" && (
              <>
                <div className="studio-subdivider" />
                <div className="field-row">
                  <span className="field-row-label">집계</span>
                  <div className="agg-mode-row">
                    {[
                      { id: "none", label: "원본" },
                      { id: "sum", label: "합계" },
                      { id: "avg", label: "평균" },
                      { id: "count", label: "카운트" },
                    ].map((m) => (
                      <button
                        key={m.id}
                        type="button"
                        className={`agg-btn ${aggregateMode === m.id ? "active" : ""}`}
                        onClick={() => setAggregateMode(m.id)}
                      >
                        {m.label}
                      </button>
                    ))}
                  </div>
                </div>
              </>
            )}
          </StudioGroup>

          <StudioGroup icon="hub" title="Breakdown">
            <div className="field-row">
              <span className="field-row-label">Color</span>
              <div className="x-field-pill">
                <StudioSelect compact value={groupField} onChange={setGroupField} options={[{ value: "", label: "None", muted: true }, ...fieldOptions]} />
              </div>
              {groupField && (
                <button type="button" className="y-field-remove-sm" onClick={() => setGroupField("")} title="해제">
                  <span className="material-symbols-outlined">close</span>
                </button>
              )}
            </div>
            <div className="field-row">
              <span className="field-row-label">Split</span>
              <div className="x-field-pill">
                <StudioSelect compact value={splitField} onChange={setSplitField} options={[{ value: "", label: "None", muted: true }, ...fieldOptions]} />
              </div>
              {splitField && (
                <button type="button" className="y-field-remove-sm" onClick={() => setSplitField("")} title="해제">
                  <span className="material-symbols-outlined">close</span>
                </button>
              )}
            </div>
          </StudioGroup>

          {chartType !== "pie" && (
            <StudioGroup icon="text_rotation_none" title="Axis Labels" collapsible defaultOpen={false}>
              <div className="x-label-rotate-row">
                <span className="x-label-rotate-title">X축</span>
                <div className="agg-mode-row">
                  {[0, 30, 45, 90].map((deg) => (
                    <button
                      key={deg}
                      type="button"
                      className={`agg-btn ${xLabelRotate === deg ? "active" : ""}`}
                      onClick={() => setXLabelRotate(deg)}
                    >
                      {deg}°
                    </button>
                  ))}
                </div>
              </div>
              <div className="x-label-rotate-row">
                <span className="x-label-rotate-title">Y축</span>
                <div className="agg-mode-row">
                  {[0, 30, 45, 90].map((deg) => (
                    <button
                      key={deg}
                      type="button"
                      className={`agg-btn ${yLabelRotate === deg ? "active" : ""}`}
                      onClick={() => setYLabelRotate(deg)}
                    >
                      {deg}°
                    </button>
                  ))}
                </div>
              </div>
            </StudioGroup>
          )}

          <StudioGroup icon="horizontal_rule" title="Reference Lines" collapsible defaultOpen={false} count={limits.length}>
            {limits.length ? (
              <div className="limit-list">
                {limits.map((lim, i) => (
                  <div key={i} className="limit-chip" style={{ borderColor: LIMIT_COLORS[i % LIMIT_COLORS.length] }}>
                    <span
                      className="limit-dot"
                      style={{ background: LIMIT_COLORS[i % LIMIT_COLORS.length] }}
                    ></span>
                    <span className="limit-chip-label">
                      {lim.kind === "fixed" ? `= ${lim.value}` : lim.label}
                    </span>
                    <button type="button" className="limit-remove" onClick={() => removeLimit(i)}>
                      <span className="material-symbols-outlined">close</span>
                    </button>
                  </div>
                ))}
              </div>
            ) : null}
            <div className="limit-add">
              <div className="limit-kind">
                <button
                  type="button"
                  className={draftKind === "column" ? "active" : ""}
                  onClick={() => { setDraftKind("column"); setDraftValue(""); }}
                >
                  Column
                </button>
                <button
                  type="button"
                  className={draftKind === "fixed" ? "active" : ""}
                  onClick={() => { setDraftKind("fixed"); setDraftValue(""); }}
                >
                  Fixed
                </button>
              </div>
              <div className="limit-input-row">
                {draftKind === "fixed" ? (
                  <input
                    type="number"
                    placeholder="값 입력"
                    value={draftValue}
                    onChange={(e) => setDraftValue(e.target.value)}
                    onKeyDown={(e) => { if (e.key === "Enter") addLimit(); }}
                  />
                ) : (
                  <LimitColumnSelect
                    value={draftValue}
                    onChange={setDraftValue}
                    options={numericFields.map((c) => ({ value: c.field, label: c.label }))}
                  />
                )}
                <button type="button" className="limit-add-btn" onClick={addLimit}>
                  <span className="material-symbols-outlined">add</span>
                </button>
              </div>
            </div>
          </StudioGroup>
        </aside>

<main className="studio-canvas">
          <header className="studio-canvas-header">
            <div>
              <span className="studio-eyebrow">Current Preview</span>
              <h1>{table.title || "Chart"}</h1>
            </div>
          </header>
          <div className="studio-chart-shell">
            {loadingFull ? (
              <div className="explorer-loading-overlay">
                <span className="spinner" />
              </div>
            ) : null}
            {splitGroups ? (() => {
              const count = splitGroups.length;
              const cols = count === 1 ? 1 : 2;
              const itemHeight = count === 1 ? "100%" : count === 2 ? 340 : 280;
              return (
                <div
                  className="studio-split-grid"
                  style={{ gridTemplateColumns: `repeat(${cols}, 1fr)` }}
                >
                  {splitGroups.map((grp) => {
                    const filteredRows = table.rows.filter((r) => String(r[splitField] ?? "") === grp);
                    const data = buildChartData({ rows: filteredRows, chartType, xField, yFields, groupField, allFields, limits, aggregateMode });
                    return data ? (
                      <div key={grp} className="split-item" style={count === 1 ? { flex: 1 } : { height: itemHeight }}>
                        <span className="split-item-title">{grp}</span>
                        <ChartCanvas type={chartType} labels={data.labels} datasets={data.datasets} useLinearX={data.useLinearX} dateSpanMs={data.dateSpanMs} compact={count > 1} xField={xField} yFieldNames={yFields.map((yf) => yf.field)} allFields={allFields} xLabelRotate={xLabelRotate} yLabelRotate={yLabelRotate} />
                      </div>
                    ) : null;
                  })}
                </div>
              );
            })() : chartData ? (
              <ChartCanvas ref={chartCanvasRef} type={chartType} labels={chartData.labels} datasets={chartData.datasets} useLinearX={chartData.useLinearX} dateSpanMs={chartData.dateSpanMs} xField={xField} yFieldNames={yFields.map((yf) => yf.field)} allFields={allFields} xLabelRotate={xLabelRotate} yLabelRotate={yLabelRotate} />
            ) : (
              <p className="studio-empty">그래프로 변환 가능한 데이터가 없습니다.</p>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}

const SQL_PREVIEW_LINES = 8;

function SqlCard({ sql }) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  if (!sql) return null;

  const formatted = formatSql(sql);
  const lines = formatted.split("\n");
  const isLong = lines.length > SQL_PREVIEW_LINES;
  const displayCode = isLong && !expanded ? lines.slice(0, SQL_PREVIEW_LINES).join("\n") : formatted;

  const copySql = async () => {
    await copyToClipboard(sql);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <section className={`sql-card card${isLong ? " sql-has-expand" : ""}`}>
      <div className="card-top-accent"></div>
      <div className="table-card-header sql-card-header">
        <h3>Code</h3>
        <button
          type="button"
          className="icon-button copy-icon"
          onClick={copySql}
          title={copied ? "Copied" : "Copy"}
        >
          <span className="material-symbols-outlined">
            {copied ? "check" : "content_copy"}
          </span>
        </button>
      </div>
      <div className={`sql-code-wrap ${isLong && !expanded ? "sql-collapsed" : ""}`}>
        <CodeBlock code={displayCode} language="sql" preFormatted />
        {isLong && !expanded && <div className="sql-fade-overlay" />}
      </div>
      {isLong && (
        <button
          type="button"
          className="sql-expand-btn"
          onClick={() => setExpanded((v) => !v)}
        >
          <span className="material-symbols-outlined">
            {expanded ? "expand_less" : "expand_more"}
          </span>
          {expanded ? "접기" : `전체 SQL 보기 (${lines.length}줄)`}
        </button>
      )}
    </section>
  );
}

/** 표 헤더 한 칸 — 정렬·필터 드롭다운을 연다.
 *
 *  메뉴를 **portal 로 body 에 띄운다.** 헤더 안에 그대로 두면 조상의 overflow 에
 *  잘린다:
 *      .explorer-thead-wrap { overflow: hidden }   (styles.css 4044) — 가상 스크롤
 *          모드에서 헤더만 담는 래퍼다. 높이가 헤더 한 줄이라 메뉴가 거의 다 잘린다.
 *      .explorer-table-wrap { overflow: auto }     (3733) — 행이 적으면 컨테이너가
 *          짧아 아래가 잘린다.
 *  두 overflow 는 헤더 가로 스크롤을 본문과 맞추려고 있는 것이라 풀 수 없다.
 *
 *  portal 이므로 좌표를 직접 잡는다(position: fixed). 화면 아래 여유가 모자라면
 *  위로 뒤집고, 오른쪽으로 넘치면 안으로 당긴다.
 */
const TH_MENU_W = 220;          // .th-menu 의 min-width 와 같아야 한다
const TH_MENU_MAX_H = 260;      // 정렬 해제 항목까지 있을 때의 대략 높이

function ColumnHeader({ column, sortIndex, sortDir, filterValue, isOpen, onToggle, onSort, onClearSort, onFilterChange }) {
  const anchorRef = useRef(null);
  const menuRef = useRef(null);
  const [pos, setPos] = useState(null);

  // 열릴 때 버튼 위치를 재서 좌표를 잡는다.
  useLayoutEffect(() => {
    if (!isOpen || !anchorRef.current) { setPos(null); return; }
    const r = anchorRef.current.getBoundingClientRect();
    const spaceBelow = window.innerHeight - r.bottom;
    const flip = spaceBelow < TH_MENU_MAX_H && r.top > spaceBelow;
    setPos({
      left: Math.max(8, Math.min(r.left + 12, window.innerWidth - TH_MENU_W - 8)),
      top: flip ? undefined : r.bottom + 4,
      bottom: flip ? window.innerHeight - r.top + 4 : undefined,
    });
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return undefined;
    // 바깥 클릭 — 메뉴가 portal 이라 헤더 안에 없다. 둘 다 본다.
    const onDown = (e) => {
      if (anchorRef.current?.contains(e.target)) return;
      if (menuRef.current?.contains(e.target)) return;
      onToggle(null);
    };
    // 스크롤·리사이즈에는 닫는다. 좌표를 따라 움직이게 하려면 표·모달·창의 스크롤을
    // 전부 따라다녀야 하는데, 메뉴는 원래 오래 열어 두는 것이 아니다.
    const onMove = () => onToggle(null);
    document.addEventListener("mousedown", onDown);
    window.addEventListener("scroll", onMove, true);   // capture: 안쪽 스크롤도 잡는다
    window.addEventListener("resize", onMove);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("scroll", onMove, true);
      window.removeEventListener("resize", onMove);
    };
  }, [isOpen, onToggle]);

  return (
    <div className="th-content" ref={anchorRef}>
      <span className="th-label">{column.label}</span>
      {sortIndex >= 0 ? (
        <span className={`sort-badge ${sortDir}`}>
          {sortDir === "asc" ? "↑" : "↓"}
          {sortIndex + 1}
        </span>
      ) : null}
      {filterValue ? <span className="filter-badge" title={`Filter: ${filterValue}`}>F</span> : null}
      <button type="button" className="th-menu-btn" onClick={() => onToggle(isOpen ? null : column.field)}>
        <span className="material-symbols-outlined">arrow_drop_down</span>
      </button>
      {isOpen && pos ? createPortal(
        <div className="th-menu" ref={menuRef}
             style={{ position: "fixed", left: pos.left, top: pos.top, bottom: pos.bottom }}>
          <button type="button" className="th-menu-item" onClick={() => onSort("asc")}>
            <span className="material-symbols-outlined">arrow_upward</span>
            오름차순 정렬
          </button>
          <button type="button" className="th-menu-item" onClick={() => onSort("desc")}>
            <span className="material-symbols-outlined">arrow_downward</span>
            내림차순 정렬
          </button>
          {sortIndex >= 0 ? (
            <button type="button" className="th-menu-item subtle" onClick={onClearSort}>
              <span className="material-symbols-outlined">close</span>
              정렬 해제
            </button>
          ) : null}
          <div className="th-menu-divider"></div>
          <div className="th-menu-filter">
            <span className="material-symbols-outlined">filter_alt</span>
            <input
              type="text"
              autoFocus
              placeholder="필터 값..."
              value={filterValue || ""}
              onChange={(e) => onFilterChange(e.target.value)}
            />
            {filterValue ? (
              <button type="button" className="th-filter-clear" onClick={() => onFilterChange("")}>
                <span className="material-symbols-outlined">close</span>
              </button>
            ) : null}
          </div>
        </div>,
        document.body
      ) : null}
    </div>
  );
}


const PAGE_SIZE_OPTIONS = [500, 1000, 5000];
const VIRTUAL_ROW_THRESHOLD = 80;

function TableModal({ table, tabs, initialTab, resultId, token, onExcelDownload, downloading, onClose }) {
  const serverMode = Boolean(resultId);

  const [activeTab, setActiveTab] = useState(initialTab ?? 0);
  const [search, setSearch] = useState("");
  const [density, setDensity] = useState("medium");
  const [sorts, setSorts] = useState([]);
  const [filters, setFilters] = useState({});
  const [openMenu, setOpenMenu] = useState(null);

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(500);
  const [serverRows, setServerRows] = useState(table?.rows ?? []);
  const [serverTotal, setServerTotal] = useState(table?.total_rows ?? table?.rows?.length ?? 0);
  const [loading, setLoading] = useState(false);

  const currentTable = tabs?.length > 1 ? { ...tabs[activeTab], rows: tabs[activeTab].rows ?? [] } : table;

  const setColumnSort = (field, dir) => {
    if (serverMode) {
      setSorts([{ field, dir }]);
    } else {
      setSorts((prev) => {
        const without = prev.filter((s) => s.field !== field);
        return [...without, { field, dir }];
      });
    }
    setPage(1);
  };
  const clearColumnSort = (field) => {
    setSorts((prev) => prev.filter((s) => s.field !== field));
    setPage(1);
  };
  const setColumnFilter = (field, value) => {
    setFilters((prev) => {
      const next = { ...prev };
      if (value) next[field] = value;
      else delete next[field];
      return next;
    });
    setPage(1);
  };

  useEffect(() => {
    if (!serverMode) return;
    setLoading(true);
    const timer = setTimeout(() => {
      const params = new URLSearchParams({
        tab:       String(activeTab ?? 0),
        page:      String(page),
        page_size: String(pageSize),
      });
      if (search) params.set("search", search);
      if (sorts.length) {
        params.set("sort_field", sorts[0].field);
        params.set("sort_dir", sorts[0].dir);
      }
      if (Object.keys(filters).length) params.set("filters", JSON.stringify(filters));

      api(token, `/api/result/${resultId}/rows?${params.toString()}`)
        .then((data) => {
          setServerRows(data.rows ?? []);
          setServerTotal(data.total ?? 0);
        })
        .catch(() => {})
        .finally(() => setLoading(false));
    }, 300);
    return () => clearTimeout(timer);
  }, [serverMode, resultId, activeTab, token, page, pageSize, search, sorts, filters]);


  const processed = useMemo(() => {
    if (!currentTable) return [];
    if (serverMode) return serverRows;

    let rows = currentTable.rows;
    const globalQ = search.trim().toLowerCase();
    if (globalQ) {
      rows = rows.filter((r) =>
        currentTable.columns.some((c) => String(r[c.field] ?? "").toLowerCase().includes(globalQ)),
      );
    }
    const filterEntries = Object.entries(filters);
    if (filterEntries.length) {
      rows = rows.filter((r) =>
        filterEntries.every(([field, q]) =>
          String(r[field] ?? "").toLowerCase().includes(q.toLowerCase()),
        ),
      );
    }
    if (sorts.length) {
      rows = [...rows].sort((a, b) => {
        for (const { field, dir } of sorts) {
          const av = a[field];
          const bv = b[field];
          if (av == null && bv == null) continue;
          if (av == null) return dir === "asc" ? -1 : 1;
          if (bv == null) return dir === "asc" ? 1 : -1;
          let cmp;
          if (typeof av === "number" && typeof bv === "number") cmp = av - bv;
          else cmp = String(av).localeCompare(String(bv));
          if (cmp !== 0) return dir === "asc" ? cmp : -cmp;
        }
        return 0;
      });
    }
    return rows;
  }, [currentTable, serverMode, serverRows, search, sorts, filters]);

  const useVirtual = processed.length > VIRTUAL_ROW_THRESHOLD;
  const ROW_HEIGHT = density === "small" ? 33 : 45;

  const colWidths = useMemo(() => {
    if (!currentTable) return [];
    return currentTable.columns.map((col) => {
      let maxLen = (col.label || col.field).length;
      const sampleSize = Math.min(processed.length, 50);
      for (let i = 0; i < sampleSize; i++) {
        const v = cellText(col.field, processed[i][col.field]);
        const len = String(v ?? "").length;
        if (len > maxLen) maxLen = len;
      }
      return Math.min(420, Math.max(120, maxLen * 8 + 48));
    });
  }, [currentTable, processed]);
  const totalColWidth = colWidths.reduce((sum, w) => sum + w, 0);

  const headWrapRef = useRef(null);
  const listOuterRef = useRef(null);
  const bodyFlexRef = useRef(null);
  const [bodyHeight, setBodyHeight] = useState(400);

  useLayoutEffect(() => {
    if (!useVirtual) return;
    const el = bodyFlexRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => {
      const e = entries[0];
      if (e) setBodyHeight(e.contentRect.height);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [useVirtual]);

  useEffect(() => {
    const el = listOuterRef.current;
    if (!el) return;
    const onScroll = () => {
      if (headWrapRef.current) headWrapRef.current.scrollLeft = el.scrollLeft;
    };
    el.addEventListener("scroll", onScroll);
    return () => el.removeEventListener("scroll", onScroll);
  }, [useVirtual]);

  if (!currentTable) return null;

  const sortIndexOf = (field) => sorts.findIndex((s) => s.field === field);
  const activeFilters = Object.keys(filters).length;
  const hasAdjustments = sorts.length > 0 || activeFilters > 0;
  const totalRows  = serverMode ? serverTotal : currentTable.rows.length;
  const totalPages = serverMode ? Math.max(1, Math.ceil(serverTotal / pageSize)) : 1;

return (
    <div className="modal-backdrop" onClick={(event) => event.target === event.currentTarget && onClose()}>
      <div className="explorer-modal">
        <header className="explorer-header">
          <div>
            <div className="explorer-eyebrow">
              <span className="material-symbols-outlined">table_chart</span>
              <span>Explorer Mode</span>
            </div>
            <h1>{currentTable.title || (tabs?.length > 1 ? `결과 ${activeTab + 1}` : "Data Explorer")}</h1>
          </div>
          <div className="explorer-actions">
            {hasAdjustments ? (
              <button
                type="button"
                className="explorer-btn"
                onClick={() => {
                  setSorts([]);
                  setFilters({});
                  setSearch("");
                }}
              >
                <span className="material-symbols-outlined">restart_alt</span>
                Reset
              </button>
            ) : null}
            {onExcelDownload ? (
              <button
                type="button"
                className={`explorer-btn btn-loadable${downloading ? " is-loading" : ""}`}
                onClick={onExcelDownload}
                disabled={downloading}
              >
                <span className="btn-label">
                  <span className="material-symbols-outlined">file_download</span>
                  Export Excel
                </span>
                {downloading ? <span className="spinner spinner-sm" /> : null}
              </button>
            ) : null}
            <div className="explorer-divider"></div>
            <button type="button" className="explorer-btn primary" onClick={onClose}>
              <span className="material-symbols-outlined">close</span>
              Exit View
            </button>
          </div>
        </header>

        {tabs?.length > 1 ? (
          <div className="explorer-tabs">
            {tabs.map((t, i) => (
              <button
                key={i}
                type="button"
                className={`explorer-tab${i === activeTab ? " active" : ""}`}
                onClick={() => { setActiveTab(i); setSorts([]); setFilters({}); setSearch(""); setPage(1); }}
              >
                {t.title || `결과 ${i + 1}`}
              </button>
            ))}
          </div>
        ) : null}
        <div className="explorer-controls">
          <div className="explorer-search">
            <span className="material-symbols-outlined">search</span>
            <input
              type="text"
              placeholder="Search records, columns, or values..."
              value={search}
              onChange={(e) => { setSearch(e.target.value); setPage(1); }}
            />
          </div>
          {serverMode ? (
            <div className="explorer-density explorer-pagesize">
              {PAGE_SIZE_OPTIONS.map((n) => (
                <button
                  key={n}
                  type="button"
                  className={pageSize === n ? "active" : ""}
                  onClick={() => { setPageSize(n); setPage(1); }}
                >
                  {n}
                </button>
              ))}
            </div>
          ) : null}
          <div className="explorer-density">
            <button
              type="button"
              className={density === "medium" ? "active" : ""}
              onClick={() => setDensity("medium")}
            >
              <span className="material-symbols-outlined">density_medium</span>
            </button>
            <button
              type="button"
              className={density === "small" ? "active" : ""}
              onClick={() => setDensity("small")}
            >
              <span className="material-symbols-outlined">density_small</span>
            </button>
          </div>
        </div>

        <div className={`explorer-table-wrap density-${density}${useVirtual ? " virtualized" : ""}`}>
          {useVirtual ? (
            <>
              <div className="explorer-thead-wrap" ref={headWrapRef}>
                <table className="explorer-table" style={{ width: totalColWidth, tableLayout: "fixed" }}>
                  <thead>
                    <tr>
                      {currentTable.columns.map((column, ci) => {
                        const idx = sortIndexOf(column.field);
                        return (
                          <th key={column.field} style={{ width: colWidths[ci] }}>
                            <ColumnHeader
                              column={column}
                              sortIndex={idx}
                              sortDir={idx >= 0 ? sorts[idx].dir : null}
                              filterValue={filters[column.field]}
                              isOpen={openMenu === column.field}
                              onToggle={setOpenMenu}
                              onSort={(dir) => {
                                setColumnSort(column.field, dir);
                                setOpenMenu(null);
                              }}
                              onClearSort={() => {
                                clearColumnSort(column.field);
                                setOpenMenu(null);
                              }}
                              onFilterChange={(v) => setColumnFilter(column.field, v)}
                            />
                          </th>
                        );
                      })}
                    </tr>
                  </thead>
                </table>
              </div>
              <div className="explorer-tbody-flex" ref={bodyFlexRef}>
                <VirtualList
                  outerRef={listOuterRef}
                  height={bodyHeight}
                  width="100%"
                  itemCount={processed.length}
                  itemSize={ROW_HEIGHT}
                  onScroll={() => {
                    const el = listOuterRef.current;
                    if (el && headWrapRef.current) headWrapRef.current.scrollLeft = el.scrollLeft;
                  }}
                >
                  {({ index, style }) => {
                    const row = processed[index];
                    return (
                      <div
                        style={{ ...style, width: totalColWidth }}
                        className={`explorer-vrow${index % 2 === 1 ? " alt" : ""}`}
                      >
                        {currentTable.columns.map((column, ci) => (
                          <div key={column.field} className="explorer-vcell" style={{ width: colWidths[ci] }}>
                            <CellValue field={column.field} value={row[column.field]} />
                          </div>
                        ))}
                      </div>
                    );
                  }}
                </VirtualList>
              </div>
            </>
          ) : (
            <table className="explorer-table">
              <thead>
                <tr>
                  {currentTable.columns.map((column) => {
                    const idx = sortIndexOf(column.field);
                    return (
                      <th key={column.field}>
                        <ColumnHeader
                          column={column}
                          sortIndex={idx}
                          sortDir={idx >= 0 ? sorts[idx].dir : null}
                          filterValue={filters[column.field]}
                          isOpen={openMenu === column.field}
                          onToggle={setOpenMenu}
                          onSort={(dir) => {
                            setColumnSort(column.field, dir);
                            setOpenMenu(null);
                          }}
                          onClearSort={() => {
                            clearColumnSort(column.field);
                            setOpenMenu(null);
                          }}
                          onFilterChange={(v) => setColumnFilter(column.field, v)}
                        />
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {processed.map((row, rowIndex) => (
                  <tr key={row.id || rowIndex}>
                    {currentTable.columns.map((column) => (
                      <td key={column.field}><CellValue field={column.field} value={row[column.field]} /></td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {serverMode && loading ? (
            <div className="explorer-loading-overlay">
              <span className="spinner" />
            </div>
          ) : null}
        </div>

        <footer className="explorer-footer">
          <span>
            Showing <strong>{processed.length}</strong> of {totalRows} rows
            {search ? ` · search "${search}"` : ""}
            {activeFilters ? ` · ${activeFilters} column filter${activeFilters > 1 ? "s" : ""}` : ""}
            {sorts.length ? ` · sorted by ${sorts.map((s, i) => `${i + 1}. ${s.field} ${s.dir}`).join(", ")}` : ""}
          </span>
          {serverMode ? (
            <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
              <button
                type="button"
                className="explorer-btn"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                <span className="material-symbols-outlined">chevron_left</span>
              </button>
              <span>{page} / {totalPages}</span>
              <button
                type="button"
                className="explorer-btn"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              >
                <span className="material-symbols-outlined">chevron_right</span>
              </button>
            </div>
          ) : null}
        </footer>
      </div>
    </div>
  );
}

function AlertModal({ message, onClose }) {
  return createPortal(
    <div className="modal-backdrop" onClick={onClose}>
      <div className="delete-modal" onClick={(e) => e.stopPropagation()} style={{ gap: "16px" }}>
        <div className="delete-modal-icon" style={{ background: "rgba(251,191,36,0.1)" }}>
          <span className="material-symbols-outlined" style={{ color: "#f59e0b" }}>warning</span>
        </div>
        <p className="delete-modal-title" style={{ fontSize: "16px" }}>{message}</p>
        <div className="delete-modal-actions">
          <button type="button" className="delete-modal-cancel" onClick={onClose} style={{ flex: "none", width: "100%" }}>확인</button>
        </div>
      </div>
    </div>,
    document.body
  );
}

/** 문서 모달. 사이드바 왼쪽 아래 "사용 가이드" 버튼으로 열린다.
 *  탭 둘 — [서비스 소개] docs/wave-intro.html(docs/intro/build_intro.py 가 만든다) ·
 *  [사용 가능한 데이터] docs/data.html. 둘 다 아래처럼 iframe 에 띄운다.
 *
 *  docs/data.html 을 **iframe 에 통째로** 띄운다. 그래서 그 파일은 <!DOCTYPE html>
 *  부터 시작하는 **완전한 HTML 문서**이고, <style> 을 자기 안에 얼마든지 박아도 된다.
 *  브라우저로 그 파일을 직접 열었을 때와 여기서 볼 때가 같은 모양이 된다.
 *
 *  왜 iframe 인가 — 직접 심어 보고 갈아탔다
 *  ────────────────────────────────────────────────────────────────────────
 *  예전엔 .insight-markdown 안에 dangerouslySetInnerHTML 로 심었다. 스타일 없는
 *  조각이라면 앱 CSS 를 받아 잘 맞지만, **문서가 자기 CSS 를 들고 오면 무너진다**:
 *    · 앱의 .insight-markdown 규칙(제목 색·th 배경·td 테두리 등 21개)과 충돌한다.
 *    · innerHTML 로 들어간 <style> 도 브라우저가 적용하는데 **문서 전역에 먹는다** —
 *      문서 안의 `body { background }` 한 줄이 WAVE 화면 전체를 덮어쓴다(실측).
 *  iframe 은 그 둘을 한 번에 없앤다. 대신 앱 테마(라이트/네이비) 전환은 따라오지
 *  않으므로, 배경·글자색은 문서가 자기 CSS 로 정해야 한다.
 *
 *  ⚠️ sandbox="allow-scripts" — 문서 안의 탭 전환 같은 스크립트가 돈다.
 *     HTML 카드(HtmlPreviewCard·HtmlPreviewModal)·메일 카드(MailCard)도 같은
 *     allow-scripts 다(우리 HTML 은 .html 첨부로 나가 브라우저에서 스크립트가 돈다).
 *     allow-same-origin 은 **절대 함께 주지 않는다** — 둘이 같이 있으면 프레임이
 *     자기 sandbox 를 지울 수 있어 격리가 무너진다. allow-same-origin 이 없으므로
 *     문서 스크립트는 WAVE 의 쿠키·localStorage(로그인 토큰)에 닿지 못하고,
 *     문서 자신도 localStorage 를 못 쓴다(쓰면 예외가 난다 — try 로 감쌀 것).
 *
 *  ⚠️ LLM 프롬프트는 이 파일이 아니라 docs/data.md·guide.md 를 읽는다
 *     (qai_utils/domain_context.py). 화면과 답변을 맞추려면 양쪽을 같이 고쳐야 한다.
 *
 *  페이지가 하나뿐이라 좌측 네비게이션은 두지 않는다. 문서가 여럿이 되면 그때
 *  다시 넣는다(예전 DOC_PAGES 구조).
 */
// 사용 가이드 탭 — [서비스 소개] 는 docs/intro 소개 자료의 스크롤판(build_intro.py 가 여기로도 쓴다).
// 화면 캡처가 들어 있어 1MB 가까이 되므로 탭을 열 때만 따로 받는다(첫 화면 번들에 넣지 않는다).
const DOC_TABS = [["intro", "서비스 소개"], ["data", "사용 가능한 데이터"]];

function DocumentModal({ onClose }) {
  const [tab, setTab] = useState("intro");
  const [introHtml, setIntroHtml] = useState("");
  useEffect(() => {
    if (tab !== "intro" || introHtml) return;
    let alive = true;
    import("./docs/wave-intro.html?raw")
      .then((m) => { if (alive) setIntroHtml(m.default); })
      .catch(() => { if (alive) setIntroHtml("<p style='font-family:sans-serif;padding:24px'>소개 자료를 불러오지 못했습니다.</p>"); });
    return () => { alive = false; };
  }, [tab, introHtml]);
  const html = tab === "intro" ? introHtml : dataHtml;
  return createPortal(
    // 표의 Fullscreen 모달과 **같은 껍데기**를 쓴다 — .explorer-modal /
    // .explorer-header / .explorer-eyebrow / .explorer-btn(styles.css 3530~).
    // 인라인으로 베끼지 않는 이유: 베끼면 한쪽을 손볼 때 두 모달이 조용히 어긋난다.
    <div className="modal-backdrop"
         onClick={(event) => event.target === event.currentTarget && onClose()}>
      <div className="explorer-modal">
        <header className="explorer-header">
          {/* 제목은 eyebrow 한 줄뿐이다(h1 없음) — 문서가 자기 제목을 이미 갖고
              있어서 두 번 나오면 군더더기다. h1 을 뺀 만큼 eyebrow 아래 여백도
              지운다(클래스 기본값 15px 은 h1 과 띄우려던 간격이다). */}
          <div className="explorer-eyebrow" style={{ marginBottom: 0 }}>
            <span className="material-symbols-outlined">menu_book</span>
            <span>사용 가이드</span>
          </div>
          <div className="mg-seg" role="tablist" aria-label="사용 가이드" style={{ margin: "0 auto 0 18px" }}>
            {DOC_TABS.map(([k, label]) => (
              <button key={k} type="button" role="tab" aria-selected={tab === k}
                      className={tab === k ? "active" : ""} onClick={() => setTab(k)}>{label}</button>
            ))}
          </div>
          <div className="explorer-actions">
            <button type="button" className="explorer-btn primary" onClick={onClose}>
              <span className="material-symbols-outlined">close</span>
              Exit View
            </button>
          </div>
        </header>

        {/* 헤더 바로 아래부터 문서. 스크롤은 문서 자신이 갖는다
            (여기서 overflow 를 잡으면 두 겹이 된다). */}
        {html ? (
          <iframe
            key={tab}
            style={{ flex: 1, width: "100%", border: "none", background: tab === "intro" ? "#050b1c" : "#fff" }}
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            srcDoc={withSandboxShim(html)}
            title={tab === "intro" ? "서비스 소개" : "사용 가능한 데이터"}
          />
        ) : <div className="skill-detail-empty" style={{ flex: 1 }}>불러오는 중…</div>}
      </div>
    </div>,
    document.body
  );
}


// 한 줄 복사 칸 — 경로·명령처럼 짧은 것. [복사] 를 누르면 잠깐 "복사됨".
// 선 아이콘 — VOC·MCP 가이드 창(시안과 같은 모양). 글자색을 따른다.
const LINE_ICONS = {
  copy: <><rect width="14" height="14" x="8" y="8" rx="2" ry="2" /><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" /></>,
  check: <path d="M20 6 9 17l-5-5" />,
  refresh: <><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8" /><path d="M21 3v5h-5" /><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16" /><path d="M8 16H3v5" /></>,
  download: <><path d="M12 15V3" /><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><path d="m7 10 5 5 5-5" /></>,
  key: <><path d="M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z" /><circle cx="16.5" cy="7.5" r=".5" fill="currentColor" /></>,
  file: <><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z" /><path d="M14 2v4a2 2 0 0 0 2 2h4" /><path d="M10 9H8" /><path d="M16 13H8" /><path d="M16 17H8" /></>,
  message: <><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /><path d="M13 8H7" /><path d="M17 12H7" /></>,
  plug: <><path d="M12 22v-5" /><path d="M9 8V2" /><path d="M15 8V2" /><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z" /></>,
  x: <><path d="M18 6 6 18" /><path d="m6 6 12 12" /></>,
};
function LineIcon({ name, size = 15 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
         strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{LINE_ICONS[name]}</svg>
  );
}

// 복사 버튼 — 누르면 1.5초 동안 "복사됨"
function McpCopyButton({ text }) {
  const [copied, setCopied] = useState(false);
  return (
    <button type="button" className="mg-sbtn"
            onClick={async () => { await copyToClipboard(text); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>
      <LineIcon name={copied ? "check" : "copy"} />{copied ? "복사됨" : "복사"}
    </button>
  );
}

function McpCopyRow({ text }) {
  return (
    <div className="mg-row">
      <code>{text}</code>
      <McpCopyButton text={text} />
    </div>
  );
}

// 여러 줄 복사 칸 — 설정 JSON 전체. [복사] 는 위 띠에 둔다(글 위에 떠 있으면 스크롤할 때 겹친다).
function McpCopyBlock({ text, label }) {
  return (
    <div className="mg-block">
      <div className="mg-block-bar">
        <LineIcon name="file" />
        <span className="mg-block-name">{label}</span>
        <McpCopyButton text={text} />
      </div>
      <pre>{text}</pre>
    </div>
  );
}

/** MCP 가이드 — 사이드바 [MCP 가이드]. OpenCode·Roo 에 우리 MCP(wave, wave-sql)를 붙이는 법.
 *
 *  내용(주소·토큰·설정 JSON)은 서버 /api/mcp-guide 가 준다 — 토큰을 프론트 코드에 넣지
 *  않으려는 것이다(qai_utils/mcp_guide.py). 설정 스크립트(ps1)도 서버가 만들어 준다.
 *  사용 가이드(DocumentModal)처럼 iframe 에 띄우지 않는 이유: [복사] 가 sandbox 안에서
 *  클립보드에 닿지 못한다.
 */
// ── VOC — 관리자에게 의견 보내기 ────────────────────────────────────────────────
// 서버는 아무것도 저장하지 않고 메일로만 보낸다(qai_utils/voc.py). 익명이면 발신자도 관리자 계정이다.
const VOC_TYPES = ["데이터 추가", "UI 오류", "기타 개선"];
const VOC_TITLE_MAX = 100;
const VOC_MAX_IMAGES = 5;
const VOC_MAX_IMAGE_MB = 5;

// 붙여넣기에서 **이미지로 붙일 파일**만 꺼낸다. 글자가 함께 있으면 글자가 이긴다([] 반환).
// 엑셀 셀을 복사하면 클립보드에 글자(탭 구분 표)·HTML·**그림(PNG)** 이 한꺼번에 들어간다.
// 파일만 보고 그림을 붙이면 표가 이미지로 들어가 vision 으로 읽히고, 글자 붙여넣기는 막힌다.
// 워드·파워포인트·웹 글 복사도 같은 모양이다. 캡처 도구는 그림만 넣으므로 그대로 붙는다.
// ⚠️ clipboardData.items 를 [...] 로 펼치면 브라우저에 따라 빈 배열이 돼(이터러블이 아니다)
//    캡처가 조용히 안 붙었다 — files 를 먼저 보고, 없으면 items 를 번호로 돈다.
function clipboardImageFiles(cd) {
  if (!cd) return [];
  if ((cd.getData?.("text/plain") || "").trim()) return [];
  const files = Array.from(cd.files || []);
  if (!files.length && cd.items) {
    for (let i = 0; i < cd.items.length; i += 1) {
      const it = cd.items[i];
      if (it.kind === "file") { const f = it.getAsFile(); if (f) files.push(f); }
    }
  }
  return files;
}

// ── 엑셀 표 붙여넣기 ─────────────────────────────────────────────────────────────
// 입력창에 엑셀 셀을 붙이면 글자로 풀지 않고 이미지처럼 **칩**(표 · N행 × M열)으로 붙인다.
// 붙이는 순간 서버(POST /api/pasted-tables)가 조회 결과와 같은 형식의 결과 파일로 저장하고,
// 질문 글에는 **표 내용 없이** 표식 한 줄만 실린다(qai_utils/pasted_table.py build_marker 와 같은 모양):
//     [붙여넣은 표 1 · 2,300행 × 5열 · result_id=paste_…]
// 에이전트는 턴 시작에 이 표식으로 data_ref 를 받아 execute_code·analyze_result·다른 툴로 읽는다.
// 앞 몇 행 미리보기도 싣지 않는다 — 그걸 전체로 알고 답할 수 있다.
const COMPOSER_MAX_TABLES = 5;
const PASTED_TABLE_MARKER_RE = /^\[붙여넣은 표 (\d+) · ([\d,]+)행 × (\d+)열 · result_id=(paste_[0-9_a-fA-F-]+)\]$/;
// 칩 기능 초기(서버 저장 전)에 쓰던 블록 표식 — 예전 대화를 그릴 때만 본다.
const PASTED_TABLE_OPEN_RE = /^\[붙여넣은 표[^\]]*\]$/;
const PASTED_TABLE_CLOSE_RE = /^\[\/붙여넣은 표\]$/;

// 클립보드 글자가 엑셀 표 모양인가(탭이 든 줄 2줄 이상). 정확한 행·열은 서버가 다시 센다.
function parsePastedTable(text) {
  const lines = String(text ?? "").replace(/\r\n?/g, "\n").replace(/\n+$/, "").split("\n");
  if (lines.length < 2 || lines.filter((l) => l.includes("\t")).length < 2) return null;
  return { text: lines.join("\n"), rows: lines.length - 1, cols: Math.max(...lines.map((l) => l.split("\t").length)) };
}

function withPastedTables(content, tables) {
  const ready = tables.filter((t) => t.status === "ready");
  if (!ready.length) return content;
  const marks = ready.map((t, i) =>
    `[붙여넣은 표 ${i + 1} · ${t.rows.toLocaleString("en-US")}행 × ${t.cols}열 · result_id=${t.result_id}]`);
  return [content, marks.join("\n")].filter(Boolean).join("\n\n");
}

function splitUserContent(text) {
  const lines = String(text ?? "").split(/\r?\n/);
  const parts = [];
  let buf = [];
  let rows = [];
  // 표 앞뒤의 빈 줄은 버린다(칩 여백과 겹쳐 큰 공백이 된다). 글자 사이 빈 줄은 그대로.
  const flushText = () => {
    const t = buf.join("\n").replace(/^\n+|\n+$/g, "");
    if (t) parts.push({ kind: "text", text: t });
    buf = [];
  };
  const flushRows = () => {
    if (rows.length >= 2) { flushText(); parts.push({ kind: "table", rows }); }
    else buf.push(...rows.map((r) => r.join("\t")));
    rows = [];
  };
  for (const line of lines) {
    const mk = PASTED_TABLE_MARKER_RE.exec(line);
    if (mk) {
      flushRows(); flushText();
      parts.push({ kind: "ref", rows: Number(mk[2].replace(/,/g, "")), cols: Number(mk[3]), resultId: mk[4] });
      continue;
    }
    if (PASTED_TABLE_OPEN_RE.test(line) || PASTED_TABLE_CLOSE_RE.test(line)) { flushRows(); continue; }
    if (line.includes("\t")) { rows.push(line.split("\t")); continue; }
    flushRows();
    buf.push(line);
  }
  flushRows();
  flushText();
  return parts;
}

const PASTED_TABLE_PREVIEW_ROWS = 10;

// 말풍선 안 표 — 기본은 칩 한 줄. 누르면 앞 10행만 작게 펼친다(전체는 길어서 안 그린다).
// rows(예전에 글자로 실린 표) 또는 resultId(서버에 저장된 표 — 펼칠 때 앞부분만 받아 온다).
function PastedTable({ rows, resultId, total, width: knownWidth, token }) {
  const [open, setOpen] = useState(false);
  const [remote, setRemote] = useState(null);   // {columns, rows} | {error}
  useEffect(() => {
    if (!open || !resultId || remote) return;
    api(token, `/api/result/${resultId}`)
      .then((r) => {
        const t = (r.tabs || [])[0] || {};
        const cols = (t.columns || []).map((c) => (typeof c === "string" ? c : c.field));
        setRemote({ columns: cols, rows: (t.rows || []).map((row) => cols.map((c) => row[c] ?? "")) });
      })
      .catch((e) => setRemote({ error: e.message || "표를 불러오지 못했습니다." }));
  }, [open, resultId, remote, token]);

  let head = [];
  let body = [];
  if (resultId) {
    if (remote?.columns) { head = remote.columns; body = remote.rows; }
  } else {
    [head, ...body] = rows;
  }
  const width = knownWidth ?? Math.max(...(rows || [[]]).map((r) => r.length));
  const count = total ?? body.length;
  const shown = body.slice(0, PASTED_TABLE_PREVIEW_ROWS);
  const cells = (r) => Array.from({ length: Math.max(width, head.length) }, (_, i) => r[i] ?? "");
  const fmt = (v) => (v === null || v === undefined ? "" : String(v));
  return (
    <div className="user-paste-table">
      <button type="button" className="user-paste-chip" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <span className="material-symbols-outlined">table_chart</span>
        붙여넣은 표 · {count.toLocaleString()}행 × {width}열
        <span className="material-symbols-outlined">{open ? "expand_less" : "expand_more"}</span>
      </button>
      {open ? (
        <div className="user-paste-scroll">
          {resultId && !remote ? <div className="user-paste-rest">불러오는 중…</div> : null}
          {remote?.error ? <div className="user-paste-rest">{remote.error}</div> : null}
          {head.length ? (
            <table>
              <thead><tr>{cells(head).map((c, i) => <th key={i}>{fmt(c)}</th>)}</tr></thead>
              <tbody>
                {shown.map((r, ri) => <tr key={ri}>{cells(r).map((c, i) => <td key={i}>{fmt(c)}</td>)}</tr>)}
              </tbody>
            </table>
          ) : null}
          {head.length && count > shown.length ? (
            <div className="user-paste-rest">… 외 {(count - shown.length).toLocaleString()}행</div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function UserContent({ text, token }) {
  return splitUserContent(text).map((p, i) => {
    if (p.kind === "ref") {
      return <PastedTable key={i} resultId={p.resultId} total={p.rows} width={p.cols} token={token} />;
    }
    if (p.kind === "table") return <PastedTable key={i} rows={p.rows} />;
    return <span key={i} className="user-text">{p.text}</span>;
  });
}

function VocModal({ token, user, onClose }) {
  const [type, setType] = useState("");
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [anonymous, setAnonymous] = useState(false);
  const [images, setImages] = useState([]);       // [{name, data_url}]
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const fileRef = useRef(null);

  // 쓰는 데 시간이 걸리는 창이라 바깥 클릭·Esc 로는 닫지 않는다(실수로 날아갔다). ✕·취소로만 닫는다.

  // 캡처를 붙여넣거나(Ctrl+V) [이미지 추가]로 골라서 붙인다(사내 PC 는 끌어다 놓기가 막혀 있다).
  const addFiles = (files) => {
    const list = [...files].filter((f) => /^image\/(png|jpeg|gif|webp)$/.test(f.type));
    if (!list.length) return false;
    setError("");
    list.forEach((f) => {
      if (f.size > VOC_MAX_IMAGE_MB * 1024 * 1024) {
        setError(`이미지 한 장은 ${VOC_MAX_IMAGE_MB}MB 까지입니다.`);
        return;
      }
      const reader = new FileReader();
      reader.onload = () => setImages((cur) => {
        if (cur.length >= VOC_MAX_IMAGES) { setError(`이미지는 ${VOC_MAX_IMAGES}장까지 붙일 수 있습니다.`); return cur; }
        return [...cur, { name: f.name || "capture.png", data_url: String(reader.result) }];
      });
      reader.readAsDataURL(f);
    });
    return true;
  };
  // 파일 꺼내기·글자 우선 규칙은 clipboardImageFiles 머리말.
  const onPaste = (e) => {
    const files = clipboardImageFiles(e.clipboardData);
    if (files.length && addFiles(files)) e.preventDefault();
  };

  const ready = !!type && !!title.trim() && !!text.trim() && !sending;
  const send = async () => {
    if (!ready) return;
    setSending(true);
    setError("");
    try {
      await api(token, "/api/voc", {
        method: "POST",
        body: JSON.stringify({
          type, title, text, anonymous, images,
          client: `${navigator.userAgent} · 화면 ${window.innerWidth}×${window.innerHeight}`,
        }),
      });
      setSent(true);
      setTimeout(onClose, 1600);
    } catch (e) {
      setError(e.message || "보내지 못했습니다.");
    } finally {
      setSending(false);
    }
  };

  const who = user || {};
  const whoName = who.username || who.loginid || "";
  const whoSub = [who.deptname, who.loginid ? `${who.loginid}@samsung.com` : ""].filter(Boolean).join(" · ");
  const ICON = (d, size = 18) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
         strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{d}</svg>
  );

  return createPortal(
    <div className="modal-backdrop">
      <section className="voc-dialog" role="dialog" aria-modal="true" aria-labelledby="voc-title">
        <div className="voc-bar" />

        <header className="voc-head">
          <div className="voc-head-icon">
            {ICON(<><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /><path d="M13 8H7" /><path d="M17 12H7" /></>)}
          </div>
          <div className="voc-head-text">
            <div className="voc-eyebrow">VOC</div>
            <h2 id="voc-title">의견 보내기</h2>
            <p>WAVE 사용 중 불편한 점이나 개선 아이디어를 알려주세요.</p>
          </div>
          <button type="button" className="voc-x" aria-label="닫기" onClick={onClose} disabled={sending}>
            {ICON(<><path d="M18 6 6 18" /><path d="m6 6 12 12" /></>)}
          </button>
        </header>

        {sent ? (
          <div className="voc-done">
            <span className="material-symbols-outlined">check_circle</span>
            <strong>보냈습니다. 감사합니다!</strong>
          </div>
        ) : (
          <div className="voc-body">
            {error ? <p className="mail-error"><span className="material-symbols-outlined">error</span>{error}</p> : null}

            <div className="voc-row">
              <div className="voc-col">
                <label htmlFor="voc-type" className="voc-label">유형</label>
                <div className="voc-select-wrap">
                  <select id="voc-type" className={type ? "voc-input voc-select" : "voc-input voc-select is-empty"}
                          value={type} onChange={(e) => setType(e.target.value)}>
                    <option value="" disabled>선택</option>
                    {VOC_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
                  </select>
                  {ICON(<path d="m6 9 6 6 6-6" />, 16)}
                </div>
              </div>
              <div className="voc-col">
                <label htmlFor="voc-subject" className="voc-label">제목</label>
                <input id="voc-subject" className="voc-input" value={title} maxLength={VOC_TITLE_MAX} autoFocus
                       placeholder="한 줄로 요약해 주세요" onChange={(e) => setTitle(e.target.value)} />
              </div>
            </div>

            <div className="voc-col">
              <div className="voc-label-row">
                <label htmlFor="voc-text" className="voc-label">내용</label>
                <span className="voc-count">{text.length.toLocaleString()} / 5,000</span>
              </div>
              <textarea id="voc-text" className="voc-input voc-textarea" value={text} maxLength={5000}
                        onPaste={onPaste}
                        placeholder={"내용을 작성해 주세요.\n화면을 캡처해 붙여넣으면(Ctrl+V) 이미지도 함께 보냅니다."}
                        onChange={(e) => setText(e.target.value)} />
              {images.length ? (
                <div className="voc-images">
                  {images.map((img, i) => (
                    <figure key={i} className="voc-image">
                      <img src={img.data_url} alt={`첨부 ${i + 1}`} />
                      <button type="button" aria-label="이미지 빼기"
                              onClick={() => setImages((cur) => cur.filter((_, j) => j !== i))}>
                        <span className="material-symbols-outlined">close</span>
                      </button>
                    </figure>
                  ))}
                </div>
              ) : null}
              <div className="voc-attach">
                <button type="button" className="skill-link" onClick={() => fileRef.current?.click()}
                        disabled={images.length >= VOC_MAX_IMAGES}>이미지 추가</button>
                <span>캡처 붙여넣기 · 최대 {VOC_MAX_IMAGES}장</span>
                <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden
                       onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }} />
              </div>
            </div>

            <div className="voc-col">
              <span className="voc-label">보내는 사람</span>
              <div className="voc-sender">
                <div className={anonymous ? "voc-sender-avatar is-anon" : "voc-sender-avatar"}>
                  {anonymous ? "?" : (whoName.charAt(0) || "?")}
                </div>
                <div className="voc-sender-text">
                  <span className="voc-sender-name">{anonymous ? "익명" : whoName}</span>
                  <span className="voc-sender-sub">
                    {anonymous ? "보낸 사람이 메일·서버 어디에도 남지 않습니다 · 회신 불가" : whoSub}
                  </span>
                </div>
                <label className="voc-switch">
                  <input type="checkbox" checked={anonymous} onChange={(e) => setAnonymous(e.target.checked)} />
                  <span className="voc-switch-track" aria-hidden="true"><span /></span>
                  익명
                </label>
              </div>
              {anonymous && images.length ? (
                <span className="voc-warn">
                  <span className="material-symbols-outlined">warning</span>
                  캡처에 내 이름이 보이지 않는지 확인해 주세요(오른쪽 위 이름 등).
                </span>
              ) : null}
            </div>
          </div>
        )}

        {sent ? null : (
          <footer className="voc-foot">
            <button type="button" className="voc-fbtn voc-ghost" onClick={onClose} disabled={sending}>취소</button>
            <button type="button" className="voc-fbtn voc-primary" onClick={send} disabled={!ready}
                    title={!type ? "유형을 골라 주세요" : !title.trim() ? "제목을 적어 주세요"
                      : !text.trim() ? "내용을 적어 주세요" : undefined}>
              {ICON(<><path d="M14.536 21.686a.5.5 0 0 0 .937-.024l6.5-19a.496.496 0 0 0-.635-.635l-19 6.5a.5.5 0 0 0-.024.937l7.93 3.18a2 2 0 0 1 1.112 1.11z" /><path d="m21.854 2.147-10.94 10.939" /></>, 16)}
              {sending ? "보내는 중…" : "보내기"}
            </button>
          </footer>
        )}
      </section>
    </div>,
    document.body,
  );
}

function McpGuideModal({ token, onClose }) {
  const [info, setInfo] = useState(null);
  const [error, setError] = useState("");
  const [tab, setTab] = useState("opencode");
  const [downloading, setDownloading] = useState(false);
  const [issuing, setIssuing] = useState(false);
  const [askReissue, setAskReissue] = useState(false);
  const [tokenCopied, setTokenCopied] = useState(false);
  const mine = info?.my_token || null;

  // 내 토큰 발급·재발급 — 응답에 새 토큰이 든 가이드 전체가 온다(설정 JSON 도 새 토큰으로).
  const issue = async () => {
    if (issuing) return;
    setIssuing(true);
    setError("");
    try {
      setInfo(await api(token, "/api/mcp-guide/token", { method: "POST" }));
    } catch (e) {
      setError(e.message || "토큰을 발급하지 못했습니다.");
    } finally {
      setIssuing(false);
      setAskReissue(false);
    }
  };

  useEffect(() => {
    api(token, "/api/mcp-guide").then(setInfo)
      .catch((e) => setError(e.message || "가이드를 불러오지 못했습니다."));
  }, [token]);
  useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  // 내려받기는 세션 토큰 헤더가 필요해 <a href> 로 못 받는다 — fetch 로 받아 저장한다.
  const download = async () => {
    if (downloading) return;
    setDownloading(true);
    setError("");
    try {
      const res = await fetch("/api/mcp-guide/setup.ps1", { headers: { "X-Session-Token": token } });
      if (!res.ok) {
        const p = await res.json().catch(() => ({}));
        throw new Error(p.detail || "스크립트를 내려받지 못했습니다.");
      }
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = info?.script_name || "wave-mcp-setup.ps1";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setError(e.message || "스크립트를 내려받지 못했습니다.");
    } finally {
      setDownloading(false);
    }
  };

  return createPortal(
    <div className="modal-backdrop" onClick={onClose}>
      <section className="voc-dialog mg-dialog" role="dialog" aria-modal="true" aria-labelledby="mg-title"
               onClick={(e) => e.stopPropagation()}>
        <div className="voc-bar" />
        <header className="voc-head mg-head">
          <div className="voc-head-icon"><LineIcon name="plug" size={18} /></div>
          <div className="voc-head-text">
            <div className="voc-eyebrow">MCP · TOOL</div>
            <h2 id="mg-title">MCP 가이드</h2>
            <p>OpenCode · Roo 에서 WAVE 품질 툴(wave, wave-sql)을 쓰도록 연결합니다.</p>
          </div>
          <button type="button" className="voc-x" aria-label="닫기" onClick={onClose}>
            <LineIcon name="x" size={18} />
          </button>
        </header>

        <div className="mg-body">
          {error ? <p className="mail-error"><span className="material-symbols-outlined">error</span>{error}</p> : null}
          {!info && !error ? <div className="skill-detail-empty">불러오는 중…</div> : null}
          {info ? (
            <>
              {/* 내 토큰 — 사람마다 따로 발급한다. 이 토큰으로 들어온 호출은 내 ID 로 남는다. */}
              <section className="mg-token">
                <div className="mg-token-head">
                  <LineIcon name="key" size={18} />
                  <b>내 토큰</b>
                  {mine ? (
                    <span className="mg-token-meta">
                      발급 {formatDate(mine.created_at)}
                      {mine.last_used_at ? ` · 마지막 사용 ${formatDate(mine.last_used_at)}` : " · 아직 사용 안 함"}
                    </span>
                  ) : null}
                </div>
                {mine ? (
                  <div className="mg-row">
                    <code>{`${mine.token.slice(0, 9)}${"•".repeat(12)}${mine.token.slice(-4)}`}</code>
                    <McpCopyButton text={mine.token} />
                    <button type="button" className="mg-sbtn" disabled={issuing} onClick={() => setAskReissue(true)}>
                      <LineIcon name="refresh" />재발급
                    </button>
                  </div>
                ) : (
                  <div className="mg-token-empty">
                    <span>아직 발급한 토큰이 없습니다. 먼저 내 토큰을 발급해 주세요.</span>
                    <button type="button" className="mg-pbtn" disabled={issuing} onClick={issue}>
                      <LineIcon name="key" size={16} />
                      {issuing ? "발급 중…" : "내 토큰 발급"}
                    </button>
                  </div>
                )}
                <span className="mg-help">나만 쓰는 토큰입니다. 남에게 주지 마세요 — 이 토큰으로 한 조회는 내 ID 로 기록됩니다.</span>
              </section>

              <section className="mg-sec">
              <h3 className="mg-h">
                <span className="mg-num">1</span>한 번에 설정 <em>권장</em>
              </h3>
              <ol className="mg-steps">
                <li>
                  설정 스크립트를 내려받습니다.
                  <div>
                    <button type="button" className="mg-pbtn" disabled={downloading || !mine}
                            onClick={download} title={mine ? "" : "먼저 내 토큰을 발급해 주세요"}>
                      <LineIcon name="download" size={16} />
                      {downloading ? "내려받는 중…" : `${info.script_name} 내려받기`}
                    </button>
                  </div>
                </li>
                <li>
                  PowerShell 을 열고 아래 명령을 붙여넣어 실행합니다.
                  <McpCopyRow text={info.run_command} />
                  <span className="mg-help">내 PC 사용자 폴더(KnoxID)를 알아서 찾습니다. 기존 설정은 .bak 로 백업하고
                    다른 MCP 뒤에 wave · wave-sql 만 덧붙입니다(나머지 내용·주석은 그대로). 예전 이름(qai ·
                    qai-sql)으로 넣어 둔 항목은 지웁니다. Roo 가 없으면 OpenCode 만 설정합니다.</span>
                </li>
                <li>OpenCode 나 VS Code 를 다시 시작하면 적용됩니다.</li>
              </ol>
              </section>

              <section className="mg-sec">
              <div>
                <h3 className="mg-h"><span className="mg-num">2</span>직접 붙여넣기</h3>
                <p className="mg-help mg-sub">스크립트를 받을 수 없거나 직접 넣고 싶을 때.</p>
              </div>
              <div className="mg-seg" role="tablist">
                <button type="button" role="tab" aria-selected={tab === "opencode"}
                        className={tab === "opencode" ? "active" : ""} onClick={() => setTab("opencode")}>OpenCode</button>
                <button type="button" role="tab" aria-selected={tab === "roo"}
                        className={tab === "roo" ? "active" : ""} onClick={() => setTab("roo")}>Roo</button>
              </div>
              {tab === "opencode" ? (
                <ol className="mg-steps">
                  <li>
                    탐색기 주소창에 붙여넣으면 내 설정 폴더가 열립니다.
                    <McpCopyRow text={info.opencode.dir} />
                  </li>
                  <li>
                    <b>opencode.jsonc</b> 를 열어(없으면 만들고) 아래 내용을 붙여넣습니다.
                    opencode.json 을 쓰고 있다면 그 파일에 넣습니다. 이미 내용이 있으면
                    <code className="mg-inline">mcp</code> 안에 <code className="mg-inline">wave</code> ·
                    <code className="mg-inline">wave-sql</code> 두 항목만 옮겨 넣습니다.
                    <McpCopyBlock text={info.opencode.json} label="opencode.jsonc" />
                  </li>
                </ol>
              ) : (
                <ol className="mg-steps">
                  <li>
                    VS Code 의 Roo 패널 → MCP 서버 → <b>전역 MCP 편집</b> 으로 설정 파일을 엽니다.
                    (파일 위치 — 탐색기 주소창에 붙여넣기)
                    <McpCopyRow text={info.roo.file} />
                  </li>
                  <li>
                    아래 내용을 붙여넣습니다. 이미 다른 서버가 있으면 <code className="mg-inline">mcpServers</code> 안에
                    두 항목만 옮겨 넣습니다.
                    <McpCopyBlock text={info.roo.json} label="mcp_settings.json" />
                  </li>
                </ol>
              )}
              </section>
            </>
          ) : null}
        </div>

        <footer className="voc-foot">
          <button type="button" className="voc-fbtn voc-ghost" onClick={onClose}>닫기</button>
        </footer>
      </section>
      {askReissue ? (
        <SkillAskModal icon="autorenew" tone="info" title="토큰을 재발급할까요?"
                       cancelLabel="아니요" confirmLabel="재발급" confirmIcon="autorenew" busy={issuing}
                       onCancel={() => setAskReissue(false)} onConfirm={issue}>
          이전 토큰으로 설정한 곳은 바로 끊깁니다.<br />재발급 뒤 스크립트를 다시 실행해 주세요.
        </SkillAskModal>
      ) : null}
    </div>,
    document.body,
  );
}

function TablesCard({ tabs: initialTabs, resultId, token }) {
  const [tabs, setTabs] = useState(initialTabs ?? null);
  const [loading, setLoading] = useState(false);
  const [activeTab, setActiveTab] = useState(0);
  const [alertMsg, setAlertMsg] = useState(null);
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    if (!resultId || tabs !== null) return;
    setLoading(true);
    api(token, `/api/result/${resultId}`)
      .then((data) => setTabs(data.tabs ?? []))
      .catch(() => setTabs([]))
      .finally(() => setLoading(false));
  }, [resultId]);

  if (loading) return (
    <section className="table-card card">
      <div className="card-top-accent" />
      <div className="table-card-header">
        <div>
          <div className="skeleton-bar" style={{ width: "160px", height: "16px" }} />
          <div className="skeleton-bar" style={{ width: "90px", height: "12px", marginTop: "8px" }} />
        </div>
      </div>
      <div className="table-skeleton">
        {Array.from({ length: 5 }).map((_, i) => (
          <div className="skeleton-bar skeleton-row" key={i} />
        ))}
      </div>
    </section>
  );
  if (!tabs?.length) return null;

  const currentTab = tabs[activeTab] ?? tabs[0];

  const exportExcel = () => {
    if (!resultId || !token || downloading) return;
    setDownloading(true);
    fetch(`/api/result/${resultId}/excel`, { headers: { "X-Session-Token": token } })
      .then(async (res) => {
        if (!res.ok) throw new Error(`다운로드 실패 (${res.status})`);
        // 5만 행이 넘는 탭이 있으면 서버가 xlsx+CSV zip 으로 준다 — 형식을 응답에서 읽는다.
        return { blob: await res.blob(), ext: downloadExt(res) };
      })
      .then(({ blob, ext }) => {
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `${resultId}.${ext}`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);
      })
      .catch(() => setAlertMsg("파일이 삭제 되었습니다."))
      .finally(() => setDownloading(false));
  };

  return (
    <>
      {alertMsg && <AlertModal message={alertMsg} onClose={() => setAlertMsg(null)} />}
      <TableCard
        table={currentTab}
        token={token}
        resultId={resultId}
        tabs={tabs}
        activeTab={activeTab}
        onTabChange={setActiveTab}
        onExcelDownload={resultId ? exportExcel : null}
        downloading={downloading}
      />
    </>
  );
}

function TableCard({ table, token, resultId, tabs, activeTab, onTabChange, onExcelDownload, downloading }) {
  const [open, setOpen] = useState(false);
  const [chartOpen, setChartOpen] = useState(false);

  if (!table) return null;

  const safeRows = table.rows ?? [];
  const PREVIEW_LIMIT = 8;
  const totalRows = table.total_rows ?? safeRows.length;
  const previewRows = safeRows.slice(0, PREVIEW_LIMIT);
  const hiddenCount = totalRows - previewRows.length;

return (
    <>
      <section className="table-card card">
        <div className="card-top-accent"></div>        
        <div className="table-card-header">
          <div>
            <h3>{table.title}</h3>
            <p>{`총 ${totalRows}개의 결과`}</p>
          </div>
          <div className="table-actions">
            <button type="button" className="secondary-button" onClick={() => setOpen(true)}>
              Fullscreen
            </button>
            <button type="button" className="secondary-button" onClick={() => setChartOpen(true)}>
              Chart
            </button>
            {onExcelDownload ? (
              <button
                type="button"
                className={`secondary-button btn-loadable${downloading ? " is-loading" : ""}`}
                onClick={onExcelDownload}
                disabled={downloading}
              >
                <span className="btn-label">Export Excel</span>
                {downloading ? <span className="spinner spinner-sm" /> : null}
              </button>
            ) : null}
          </div>
        </div>
        {tabs?.length > 1 ? (
          <div className="table-tabs">
            {tabs.map((t, i) => (
              <button
                key={i}
                type="button"
                className={`table-tab${i === activeTab ? " active" : ""}`}
                onClick={() => onTabChange(i)}
              >
                {t.title || `결과 ${i + 1}`}
              </button>
            ))}
          </div>
        ) : null}
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                {table.columns.map((column) => (
                  <th key={column.field}>{column.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {previewRows.map((row, rowIndex) => (
                <tr key={row.id || rowIndex}>
                  {table.columns.map((column) => (
                    <td key={column.field}><CellValue field={column.field} value={row[column.field]} /></td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {hiddenCount > 0 ? (
          <div className="table-preview-footer">
            상위 {PREVIEW_LIMIT}개 미리보기 ·{" "}
            <button type="button" className="inline-link strong" onClick={() => setOpen(true)}>
              전체화면에서 보기
            </button>
          </div>
        ) : null}
      </section>
      {open ? (
        <TableModal
          table={{ ...table, rows: safeRows }}
          tabs={tabs}
          initialTab={activeTab}
          resultId={resultId}
          token={token}
          onExcelDownload={onExcelDownload}
          downloading={downloading}
          onClose={() => setOpen(false)}
        />
      ) : null}
      {chartOpen ? (
        <ChartModal
          table={{ ...table, rows: safeRows }}
          resultId={resultId}
          token={token}
          tab={activeTab}
          onClose={() => setChartOpen(false)}
        />
      ) : null}
    </>
  );
}

/** 메일 본문 HTML 미리보기.
 *
 *  왜 iframe 인가 — 두 가지를 동시에 해결한다
 *  ────────────────────────────────────────────────────────────────────────
 *  ① 격리: 이 HTML 은 LLM 이 만든 것이라 우리 페이지에 직접 심으면 안 된다.
 *     dangerouslySetInnerHTML 로 넣으면 우리 CSS·DOM 과 섞이고 스크립트도 돈다.
 *  ② 충실도: 사용자가 확인하려는 것은 "메일에서 어떻게 보이나" 다. iframe 은
 *     우리 페이지 스타일이 상속되지 않아 메일 클라이언트와 같은 조건이 된다.
 *     같은 HTML 을 우리 카드 안에 심으면 우리 CSS 가 먹어서 실제와 달라 보인다.
 *
 *  ⚠️ sandbox="allow-scripts" — 문서 안의 탭 전환 같은 스크립트는 돈다. 이 HTML 은
 *     .html 첨부 파일로도 나가고(브라우저로 열면 스크립트가 돈다) 그 모습을 보여 준다.
 *     폼·팝업·top 이동은 막히고 origin 은 불투명하다 — allow-same-origin 이 **없으므로**
 *     스크립트가 WAVE 의 쿠키·localStorage(로그인 토큰)·화면에 닿지 못한다.
 *     allow-same-origin 은 **절대** 함께 주지 않는다(프레임이 자기 sandbox 를 지울 수
 *     있어 격리가 통째로 무너진다).
 *  ⚠️ 메일 카드(MailCard)의 본문 미리보기도 같은 allow-scripts 다. 메일 프로그램은 본문의
 *     스크립트를 실행하지 않지만, 같은 HTML 이 .html 첨부로 나가므로 그 모습을 보여 주고
 *     본문에 <script> 가 있으면 카드에 "메일 본문에서는 안 된다" 고 안내한다.
 *
 *  사내 메일 API 의 본문 제한(1MB)을 넘었는지 눈에 띄게 보여준다 — 넘으면 메일이
 *  거절당하므로, 보내기 전에 알아야 하는 값이다.
 *  ⚠️ 이 값은 qai_utils/exec_output.MAIL_BODY_LIMIT 과 같아야 한다(파이썬을 여기서
 *     import 할 수 없어 어쩔 수 없이 두 벌이다. 한쪽을 바꾸면 다른 쪽도 바꿀 것).
 */
const MAIL_BODY_LIMIT = 1024 * 1024;

/** iframe(sandbox="allow-scripts", allow-same-origin 없음) 안에서 문서 스크립트가 죽지
 *  않게 하는 보정. srcDoc 맨 앞에 끼운다 — 화면에서만 쓰고, 실제 메일·첨부에는 안 들어간다.
 *
 *  왜 필요한가: 칸막이 안은 origin 이 불투명해서 localStorage·sessionStorage·document.cookie
 *  를 **읽기만 해도** 예외가 나고, history.replaceState 도 예외가 난다. LLM 이 만드는 탭
 *  코드는 "마지막에 본 탭 기억" 때문에 이걸 흔히 쓰는데, 설정 코드 중간에서 예외가 나면
 *  그 뒤의 addEventListener 까지 같이 멈춰 **탭이 안 눌린다**(브라우저로 재현함 —
 *  파일을 직접 열면 멀쩡해서 더 헷갈렸다). 여기서 그 넷을 메모리 대체물로 바꿔 둔다.
 *  격리는 그대로다 — WAVE 의 진짜 저장소에 닿는 게 아니라 이 문서 안의 빈 저장소다.
 *
 *  문서 안 링크(<a href="#3장">, 목차)도 여기서 고친다. srcDoc 문서는 주소가 없어서
 *  "#3장" 이 **WAVE 페이지 주소** 기준으로 해석되고, 문서 안에서 내려가는 대신 그 주소로
 *  이동하려다 막힌다(재현: 스크롤 0 그대로). 그런 링크를 눌렀을 때 대신 그 위치로 스크롤한다. */
const SANDBOX_SHIM = "<script>(function(){function m(){var d={};return{getItem:function(k){return Object.prototype.hasOwnProperty.call(d,k)?d[k]:null},setItem:function(k,v){d[k]=String(v)},removeItem:function(k){delete d[k]},clear:function(){d={}},key:function(i){return Object.keys(d)[i]||null},get length(){return Object.keys(d).length}}}"
  + "[\"localStorage\",\"sessionStorage\"].forEach(function(n){try{window[n].getItem(\"_\")}catch(e){try{Object.defineProperty(window,n,{value:m(),configurable:true})}catch(_){}}});"
  + "try{document.cookie}catch(e){try{Object.defineProperty(document,\"cookie\",{get:function(){return\"\"},set:function(){},configurable:true})}catch(_){}}"
  + "[\"pushState\",\"replaceState\"].forEach(function(n){var f=history[n];history[n]=function(){try{return f.apply(history,arguments)}catch(e){}}});"
  + "document.addEventListener(\"click\",function(e){var a=e.target&&e.target.closest?e.target.closest(\"a[href^='#']\"):null;if(!a||e.defaultPrevented)return;var id=decodeURIComponent(a.getAttribute(\"href\").slice(1));e.preventDefault();if(!id){window.scrollTo(0,0);return;}var t=document.getElementById(id)||document.getElementsByName(id)[0];if(t)t.scrollIntoView({behavior:\"smooth\",block:\"start\"});});"
  + "})();<\/script>";

/** 문서의 다른 스크립트보다 먼저 돌도록 <head> 바로 뒤(없으면 맨 앞)에 보정을 끼운다. */
function withSandboxShim(html) {
  const doc = String(html || "");
  const head = doc.match(/<head[^>]*>/i);
  if (head) return doc.slice(0, head.index + head[0].length) + SANDBOX_SHIM + doc.slice(head.index + head[0].length);
  const root = doc.match(/<html[^>]*>/i);
  if (root) return doc.slice(0, root.index + root[0].length) + SANDBOX_SHIM + doc.slice(root.index + root[0].length);
  return SANDBOX_SHIM + doc;
}

/** 사람이 읽는 크기. 1MB 짜리를 "1,048,576바이트" 로 쓰면 눈에 안 들어온다. */
function formatBytes(n) {
  if (n < 1024) return `${n}바이트`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)}KB`;
  return `${(n / 1024 / 1024).toFixed(2)}MB`;
}

/** 레포트·메일 본문 HTML 을 얻는다.
 *
 *  대화 기록(DB)에는 본문 대신 body_id 만 남는다 — 본문이 수 MB 라 그대로 넣으면 저장이
 *  실패했다(qai_store.slim_payload_for_storage). 그래서:
 *    · 방금 온 카드(스트리밍)는 본문을 들고 온다 → 그대로 쓴다
 *    · 새로고침한 카드는 body_id 만 있다 → /api/body/{body_id} 로 한 번 불러온다
 *  반환 { html } | { loading } | { gone, error }. gone = 보관기간이 지나 지워짐(404). */
const BODY_CACHE_MAX = 8;
const bodyCache = new Map();          // body_id → Promise<html>. 카드와 크게 보기가 같이 쓴다

function fetchBody(token, bodyId) {
  let p = bodyCache.get(bodyId);
  if (!p) {
    p = api(token, `/api/body/${encodeURIComponent(bodyId)}`).then((r) => r.html || "");
    p.catch(() => bodyCache.delete(bodyId));   // 실패는 담아 두지 않는다 — 다음에 다시 시도
    bodyCache.set(bodyId, p);
    // 본문 하나가 MB 단위라 오래된 것부터 버린다(Map 은 넣은 순서를 지킨다).
    while (bodyCache.size > BODY_CACHE_MAX) bodyCache.delete(bodyCache.keys().next().value);
  }
  return p;
}

function useStoredBody(token, bodyId, inlineHtml) {
  const hasInline = typeof inlineHtml === "string";
  const [state, setState] = useState(() => (hasInline ? { html: inlineHtml } : { loading: true }));
  useEffect(() => {
    if (hasInline) { setState({ html: inlineHtml }); return undefined; }
    if (!bodyId || !token) { setState({ error: "본문이 없습니다." }); return undefined; }
    let alive = true;
    setState({ loading: true });
    fetchBody(token, bodyId).then(
      (html) => { if (alive) setState({ html }); },
      (err) => { if (alive) setState({ gone: err?.status === 404, error: err?.message || "본문을 불러오지 못했습니다." }); },
    );
    return () => { alive = false; };
  }, [token, bodyId, hasInline, inlineHtml]);
  return state;
}

/** 본문을 못 띄울 때 iframe 자리에 두는 안내. */
function BodyPlaceholder({ state, tall = false }) {
  const msg = state.loading ? "본문을 불러오는 중…"
    : state.gone ? "보관기간이 지나 본문이 삭제됐습니다."
    : state.error || "";
  return (
    <div className={tall ? "html-preview-missing is-tall" : "html-preview-missing"}>
      {state.loading ? <span className="results-download-spinner" aria-hidden="true" /> : (
        <span className="material-symbols-outlined">{state.gone ? "history" : "error"}</span>
      )}
      <span>{msg}</span>
    </div>
  );
}

/** 메일 본문을 크게 본다. 표의 TableModal 과 같은 껍데기(modal-backdrop)를 쓴다.
 *
 *  ⚠️ 카드의 iframe 과 **같은 sandbox 여야 한다**(allow-scripts 만). 크게 보여주자고
 *     격리를 더 풀면 여기가 구멍이 된다 — 확대 보기는 화면만 넓은 것이다.
 */
function HtmlPreviewModal({ doc, onClose }) {
  useEffect(() => {
    // 표 모달과 같은 규칙 — Esc 로 닫힌다. 없으면 배경을 정확히 눌러야만 닫혀서
    // 전체화면에 갇힌 것처럼 느껴진다.
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  if (!doc) return null;
  const bytes = Number(doc?.bytes ?? 0);
  const over = bytes >= MAIL_BODY_LIMIT;
  return (
    <div
      className="modal-backdrop"
      onClick={(event) => event.target === event.currentTarget && onClose()}
    >
      <div className="explorer-modal">
        <header className="explorer-header">
          <div>
            <div className="explorer-eyebrow">
              <span className="material-symbols-outlined">article</span>
              <span>레포트</span>
            </div>
            <h1>{doc?.title || "레포트"}</h1>
          </div>
          <div className="explorer-actions">
            <span className={over ? "html-preview-size over" : "html-preview-size"}>
              {formatBytes(bytes)}
              {over ? " · 1MB 초과" : ""}
            </span>
            <button type="button" className="explorer-btn" onClick={onClose}>
              <span className="material-symbols-outlined">close</span>
              닫기
            </button>
          </div>
        </header>
        <iframe
          className="html-preview-frame is-full"
          sandbox="allow-scripts"
          referrerPolicy="no-referrer"
          srcDoc={withSandboxShim(doc?.html)}
          title={doc?.title || "레포트"}
        />
      </div>
    </div>
  );
}

function HtmlPreviewCard({ docs, token }) {
  if (!docs?.length) return null;
  return docs.map((doc, i) => (
    <HtmlPreviewDoc key={`${doc?.body_id || doc?.title || "html"}-${i}`} doc={doc} token={token} />
  ));
}

function HtmlPreviewDoc({ doc, token }) {
  const [open, setOpen] = useState(false);
  const body = useStoredBody(token, doc?.body_id, doc?.html);
  const bytes = Number(doc?.bytes ?? 0);
  const over = bytes >= MAIL_BODY_LIMIT;
  const ready = typeof body.html === "string";
  return (
    <section className="insight-card card">
      <div className="card-top-accent"></div>
      <div className="html-preview-head">
        <span className="material-symbols-outlined">article</span>
        <span className="html-preview-title">{doc?.title || "레포트"}</span>
        <span className={over ? "html-preview-size over" : "html-preview-size"}>
          {formatBytes(bytes)}
          {over ? " · 1MB 초과" : ""}
        </span>
        <button
          type="button"
          className="secondary-button html-preview-expand"
          disabled={!ready}
          onClick={() => setOpen(true)}
        >
          Fullscreen
        </button>
      </div>
      {ready ? (
        <iframe
          className="html-preview-frame"
          sandbox="allow-scripts"
          referrerPolicy="no-referrer"
          srcDoc={withSandboxShim(body.html)}
          title={doc?.title || "레포트"}
        />
      ) : <BodyPlaceholder state={body} />}
      {open && ready ? (
        <HtmlPreviewModal doc={{ ...doc, html: body.html }} onClose={() => setOpen(false)} />
      ) : null}
    </section>
  );
}

/** 메일 발송 확인 카드 — **여기가 유일한 발송 버튼**이다.
 *
 *  왜 버튼이 화면에 있나: 메일 발송은 되돌릴 수 없는데, MCP 툴에 confirm 인자를
 *  두면 그 값을 채우는 건 LLM 이라 사용자가 확인했다는 보장이 없다. 발송은 세션
 *  토큰이 실린 이 요청으로만 일어나므로 "사람이 눌렀다" 가 인증으로 증명된다.
 *
 *  ⚠️ 본문은 미리보기와 **같은 바이트**여야 한다. 여기서 다듬거나 감싸지 말 것 —
 *     서버는 body_id 로 저장된 원문을 그대로 보낸다.
 */
/** 메일 카드의 발송 상태·[보내기] — 일반 카드(MailCard)와 위젯(EmbedApp)이 같이 쓴다.
 *  발송 규칙(두 번 눌림 방지, 뜰 때 서버 상태 확인, 404 면 숨김)은 여기 한 곳에만 둔다. */
function useMailSend(mail, token) {
  const [state, setState] = useState({ status: mail?.status || "pending" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // "" 확인 전 · "ok" 서버 상태를 받음 · "gone" 대기 건이 사라짐(보관기간 경과 등)
  const [known, setKnown] = useState("");

  // 카드의 초기 상태는 **준비 시점에 저장된** 아티팩트 payload 에서 온다. 그 값은
  // 영원히 "pending" 이라, 보내고 새로고침하면 보내기 버튼이 되살아난다. 서버는
  // 이미 보낸 걸 알고 있으므로(발송 시 status=sent 를 기록) 뜰 때 한 번 물어본다.
  // 실제로 두 번 나가지는 않았다 — 서버가 already_sent 로 막는다. 여기서 고치는 건
  // "눌러 봐야만 이미 보낸 걸 아는" 상태다.
  const pendingId = mail?.pending_id;
  useEffect(() => {
    if (!pendingId || !token) return undefined;
    let alive = true;
    (async () => {
      try {
        const s = await api(token, `/api/mail/${pendingId}`);
        if (!alive) return;
        setKnown("ok");
        if (s.status === "sent") {
          setState({ status: "sent", mailId: s.mail_id });
        } else if (s.expired) {
          setState({ status: s.status || "pending", expired: true });
        }
      } catch (e) {
        if (!alive) return;
        // 404 = 대기 건이 사라짐(보관기간 경과). 버튼을 남겨 두면 눌러도 404 만 나므로 숨긴다.
        // 그 외(일시적 네트워크 오류 등)는 **숨기지 않는다** — 잠깐 끊겼다고 보낼 수
        // 있는 메일을 못 보내게 만들면 안 된다. 실제로 문제가 있으면 발송 엔드포인트가
        // 다시 막는다(소유자·만료·중복 검사가 거기 다 있다).
        if (e && e.status === 404) setKnown("gone");
      }
    })();
    return () => { alive = false; };
  }, [pendingId, token]);

  const sent = state.status === "sent";

  const send = async () => {
    // 두 번 눌림 방지. 서버도 already_sent 로 막지만, 여기서 먼저 막아야
    // 사용자가 "안 눌렸나" 하고 연타하지 않는다.
    if (busy || sent) return;
    setBusy(true);
    setError("");
    try {
      const res = await api(token, `/api/mail/${mail.pending_id}/send`, { method: "POST" });
      setState({ status: "sent", mailId: res.mail_id, sender: res.sender });
    } catch (e) {
      setError(e.message || "발송에 실패했습니다.");
    } finally {
      setBusy(false);
    }
  };
  return { state, busy, error, known, sent, send };
}

function MailCard({ mail, token }) {
  // 새로고침한 카드에는 본문이 없다(body_id 만 저장) — useStoredBody 참고.
  const body = useStoredBody(token, mail?.body_id, mail?.body_html);
  const [expanded, setExpanded] = useState(false);
  const { state, busy, error, known, sent, send } = useMailSend(mail, token);

  if (!mail) return null;

  const bytes = Number(mail.bytes ?? mail.body_bytes ?? 0);
  const over = bytes >= MAIL_BODY_LIMIT;
  const external = mail.external || [];
  const attachments = mail.attachments || [];

  return (
    <section className="insight-card card mail-card">
      <div className="card-top-accent"></div>
      <div className="mail-head">
        <span className="material-symbols-outlined">outgoing_mail</span>
        <span className="mail-title">{sent ? "메일을 보냈습니다" : "메일 발송 준비"}</span>
        <span className={over ? "html-preview-size over" : "html-preview-size"}>
          {formatBytes(bytes)}
          {over ? " · 1MB 초과" : ""}
        </span>
      </div>

      <dl className="mail-fields">
        <dt>보내는 사람</dt>
        <dd>{state.sender || mail.sender}</dd>
        <dt>제목</dt>
        <dd>{mail.subject}</dd>
        <dt>받는 사람</dt>
        <dd>
          {(mail.to || []).join(", ")}
          {/* 지금은 본인에게만 보낸다. 왜 받는 사람을 못 고르는지 화면에서
              바로 알 수 있어야 문의가 줄어든다. */}
          <span className="mail-self-note">본인에게만 발송</span>
        </dd>
        {mail.cc?.length ? (<><dt>참조</dt><dd>{mail.cc.join(", ")}</dd></>) : null}
        {mail.bcc?.length ? (<><dt>숨은참조</dt><dd>{mail.bcc.join(", ")}</dd></>) : null}
        {attachments.length ? (
          <>
            <dt>첨부</dt>
            <dd>
              {attachments.map((f, i) => (
                <span className="mail-attach" key={i}>
                  <span className="material-symbols-outlined">{f.kind === "body" || f.kind === "html" ? "html" : "description"}</span>
                  {f.filename}
                  {/* 본문 HTML 은 항상 파일로도 붙는다 — 표가 아니라 행 수가 없다.
                      html = 본문과 별도로 붙인 HTML 파일(대시보드 등). */}
                  <em>
                    {f.kind === "body"
                      ? "메일 본문"
                      : f.kind === "html"
                        ? `HTML 파일 · ${Math.max(1, Math.round(Number(f.bytes || 0) / 1024)).toLocaleString()}KB`
                        : `${f.tables}개 표 · ${Number(f.rows || 0).toLocaleString()}행`}
                  </em>
                </span>
              ))}
            </dd>
          </>
        ) : null}
        {mail.doc_secu_type === "OFFICIAL" ? (
          <><dt>등급</dt><dd>공문(OFFICIAL)</dd></>
        ) : null}
      </dl>

      {/* 사외 주소는 잘못 나가면 가장 크게 다친다 — 눌리기 전에 눈에 띄게 알린다. */}
      {external.length && !sent ? (
        <p className="mail-warn">
          <span className="material-symbols-outlined">warning</span>
          사외 주소가 있습니다: {external.join(", ")}
        </p>
      ) : null}

      <div className="mail-preview-wrap">
        <div className="mail-preview-label">본문 미리보기</div>
        {/* 미리보기에서는 스크립트가 돌지만(같은 HTML 이 .html 첨부로 나가 거기서 돈다),
            메일 프로그램은 **본문**의 스크립트를 실행하지 않는다 — 그 차이를 알린다. */}
        {/<script[\s>]/i.test(body.html || "") ? (
          <p className="mail-script-note">
            <span className="material-symbols-outlined">info</span>
            탭 전환 같은 동작은 메일 본문에서는 되지 않습니다(메일 프로그램이 막습니다).
            함께 붙는 .html 첨부 파일을 열면 동작합니다.
          </p>
        ) : null}
        {typeof body.html === "string" ? (
          <iframe
            className={expanded ? "html-preview-frame is-tall" : "html-preview-frame"}
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            srcDoc={withSandboxShim(body.html)}
            title="메일 본문 미리보기"
          />
        ) : <BodyPlaceholder state={body} tall={expanded} />}
      </div>

      {error ? (
        <p className="mail-error">
          <span className="material-symbols-outlined">error</span>
          {error}
        </p>
      ) : null}

      <div className="mail-actions">
        <button
          type="button"
          className="secondary-button"
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? "본문 접기" : "본문 크게 보기"}
        </button>
        {sent ? (
          <span className="mail-sent">
            <span className="material-symbols-outlined">check_circle</span>
            {/* mail_id 는 화면에 쓰지 않는다 — 50자가 넘는 사내 메일 시스템 내부 식별자라
                사용자에게 뜻이 없고, 카드 한 줄을 통째로 차지한다.
                state.mailId 는 그대로 둔다(발송 여부 판정과 로그에 쓰인다). */}
            발송 완료
          </span>
        ) : known === "gone" || state.expired ? (
          /* 대기 건이 사라졌거나(보관기간 경과) 만료됐다. 버튼을 남겨 두면 눌러도
             404·410 만 나므로, 왜 못 보내는지 대신 알려 준다. */
          <span className="mail-sent mail-stale">
            <span className="material-symbols-outlined">history</span>
            {state.expired ? "준비한 지 오래되어 만료됨" : "오래된 카드 — 다시 준비해 주세요"}
          </span>
        ) : (
          <button
            type="button"
            className="mail-send"
            onClick={send}
            disabled={busy || over}
            title={over ? "본문이 1MB 제한을 넘어 발송할 수 없습니다." : ""}
          >
            {busy ? "보내는 중…" : "보내기"}
          </button>
        )}
      </div>
    </section>
  );
}

/* ── 화면 테마 전환 ────────────────────────────────────────────────────────────
   라이트(네이비 사이드바, styles.css)와 다크(그 위에 색만, styles-dark.css) 둘이다.
   스타일시트는 항상 로드돼 있고 html 의 data-theme 속성만 갈리므로 새로고침이 필요 없다.

   예전엔 셋이었다 — "네이비 / 라이트(전체가 밝은 기존 화면, data-ui 없음) / 다크".
   기존 화면은 없앴고(옛 styles-v2.css 는 styles.css 에 합쳤다), 네이비를 "라이트"라
   부른다. 저장값은 그대로 v2 / dark 를 쓴다
   (브라우저마다 이미 저장돼 있다). 예전 "classic" 이 남아 있으면 라이트(v2)로 읽는다.

   ⚠️ 선택은 이 브라우저에만 남는다(localStorage). 서버에 저장하지 않으므로 다른
      PC 나 다른 사용자에게는 영향이 없다 — 취향을 남에게 강요하지 않는 쪽이 맞고,
      계정 설정으로 올리려면 그때 서버에 넣으면 된다.
   ⚠️ 첫 적용은 main.jsx 가 렌더 **전에** 한다. 여기서만 하면 화면이 깜빡인다. */
const UI_STORAGE_KEY = "qai-ui";
// 사이드바를 자동으로 접는 화면 폭 — styles.css 의 "@media (max-width: 700px)" 과 맞물린다.
const MID_WIDTH_QUERY = "(min-width: 701px) and (max-width: 1100px)";
function useUiVariant() {
  // 기본은 라이트(v2)다 — 속성 없는 styles.css 그대로가 라이트다.
  const [ui, setUi] = useState(() => {
    try {
      return localStorage.getItem(UI_STORAGE_KEY) === "dark" ? "dark" : "v2";
    } catch {
      return "v2";
    }
  });

  useEffect(() => {
    const root = document.documentElement;

    // 색이 통째로 갈리는 순간에는 전환(transition)을 꺼 둔다. 안 그러면 배경·글자색에
    // transition 이 걸린 요소들(새 대화, 사이드바 줄이기, 선택된 대화, 사용 가이드)이
    // 그 변화를 0.15초에 걸쳐 애니메이션해서 깜빡여 보인다.
    // 실제로 끄는 건 styles.css 의 [data-ui-switching] 규칙이다.
    root.dataset.uiSwitching = "";
    // 다크는 기본 화면(styles.css = 라이트) 위에 색 층(data-theme="dark")만 얹는다.
    if (ui === "dark") root.dataset.theme = "dark";
    else delete root.dataset.theme;

    // ⚠️ 두 프레임을 기다린다. 한 프레임만 두면 새 색이 아직 그려지기 전에 전환이
    //    살아나, 바로 그 시점부터 애니메이션이 시작돼 문제가 그대로 남는다.
    let second = 0;
    const first = requestAnimationFrame(() => {
      second = requestAnimationFrame(() => { delete root.dataset.uiSwitching; });
    });

    try {
      localStorage.setItem(UI_STORAGE_KEY, ui);   // 예전 "classic" 도 여기서 v2 로 덮인다
    } catch {
      // 저장만 실패한다 — 이번 세션에는 적용돼 있으므로 조용히 넘어간다.
    }

    return () => {
      // 되돌리기 전에 또 바뀌면 예약을 취소한다. 그러면 플래그가 남지만, 다음
      // 실행이 곧바로 다시 붙이고 새로 예약하므로 스스로 풀린다.
      cancelAnimationFrame(first);
      cancelAnimationFrame(second);
    };
  }, [ui]);

  return [ui, setUi];
}

// 라이트·다크 두 칸짜리 스위치 — 지금 고른 칸이 눌려 있다. 글자 없이 아이콘만 둔다(해/달).
const UI_VARIANTS = [
  ["v2", "light_mode", "라이트 모드"],
  ["dark", "dark_mode", "다크 모드"],
];

function UiVariantToggle() {
  const [ui, setUi] = useUiVariant();
  // 아이콘만이라 사이드바를 접어도(72px) 그대로 들어간다 — 접힘 규칙이 칸만 조금 좁힌다.
  return (
    <div className="ui-variant" role="group" aria-label="화면 테마">
      {UI_VARIANTS.map(([value, icon, label]) => (
        <button
          key={value}
          type="button"
          className={ui === value ? "ui-variant-btn is-active" : "ui-variant-btn"}
          // 아이콘만 있으므로 이름은 툴팁·스크린리더로 알린다. 선택 상태도 색으로만 알리지 않는다.
          title={label}
          aria-label={label}
          aria-pressed={ui === value}
          onClick={() => setUi(value)}
        >
          <span className="material-symbols-outlined">{icon}</span>
        </button>
      ))}
    </div>
  );
}

function InsightCard({ insights, footer = null }) {
  if (!insights?.length) return null;
  const combined = insights.join("\n\n");
  return (
    <section className="insight-card card">
      <div className="card-top-accent"></div>
      <div className="insight-row">
        <span className="material-symbols-outlined">insights</span>
        <div>
          <MarkdownContent content={combined} />
          {footer}
        </div>
      </div>
    </section>
  );
}

function AssistantStatus({ status }) {
  if (!status) return null;
  return (
    <div className="assistant-status">
      <div className="assistant-badge">
        <WaveMark size={25} />
      </div>
      <div>
        <span className="assistant-label">
          <AssistantLabel value={status.label} />
        </span>
        <div className={status.warn ? "assistant-detail assistant-detail--warn" : "assistant-detail"}>
          <span className="status-dot"></span>
          <span>
            {status.detail}
            {status.model ? ` · ${status.model}` : ""}
          </span>
        </div>
      </div>
    </div>
  );
}

function FeedbackBar({ messageId, token, initialReaction, initialComment, action = null }) {
  const [reaction, setReaction] = useState(initialReaction ?? null);
  const [showComment, setShowComment] = useState(false);
  const [comment, setComment] = useState(initialComment ?? "");
  const [hasComment, setHasComment] = useState(!!(initialComment));

  const send = async (nextReaction, nextComment) => {
    await fetch(`/api/messages/${messageId}/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Session-Token": token },
      body: JSON.stringify({ reaction: nextReaction, comment: nextComment ?? comment }),
    });
  };

  const handleReaction = async (type) => {
    const next = reaction === type ? null : type;
    setReaction(next);
    await send(next, comment);
  };

  const handleCommentSave = async () => {
    await send(reaction, comment);
    setHasComment(!!comment.trim());
    setShowComment(false);
  };

  const handleCommentDelete = async () => {
    setComment("");
    setHasComment(false);
    await send(reaction, "");
    setShowComment(false);
  };

  return (
    <div className="feedback-bar">
      <button
        type="button"
        className={`feedback-btn ${reaction === "like" ? "active like" : ""}`}
        onClick={() => handleReaction("like")}
        title="좋아요"
      >
        <span className="material-symbols-outlined">thumb_up</span>
      </button>
      <button
        type="button"
        className={`feedback-btn ${reaction === "dislike" ? "active dislike" : ""}`}
        onClick={() => handleReaction("dislike")}
        title="싫어요"
      >
        <span className="material-symbols-outlined">thumb_down</span>
      </button>
      <button
        type="button"
        className={`feedback-btn ${showComment ? "comment-open" : ""} ${hasComment ? "has-comment" : ""}`}
        onClick={() => setShowComment((v) => !v)}
        title="코멘트"
      >
        <span className="material-symbols-outlined">{hasComment ? "check" : "comment"}</span>
      </button>

      {/* 답변 전체에 걸리는 동작(표 전체 다운로드 등)은 이 줄 오른쪽 끝에 둔다 —
          카드 묶음 안에 끼우면 카드 사이 간격이 벌어져 묶음이 깨져 보인다. */}
      {action ? <div className="feedback-bar-actions">{action}</div> : null}

      {showComment && (
        <div className="feedback-comment-box">
          <textarea
            autoFocus
            className="feedback-textarea"
            placeholder="이 답변에 대한 의견을 남겨주세요..."
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) handleCommentSave();
              if (e.key === "Escape") setShowComment(false);
            }}
            rows={3}
          />
          <div className="feedback-comment-actions">
            {hasComment ? (
              <button type="button" className="feedback-comment-delete" onClick={handleCommentDelete}>삭제</button>
            ) : <div />}
            <div className="feedback-comment-right">
              <button type="button" className="feedback-comment-cancel" onClick={() => setShowComment(false)}>취소</button>
              <button type="button" className="feedback-comment-save" onClick={handleCommentSave}>저장</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// Hermes Reasoning 패널 — 접이식.
//  live=true: 스트리밍 중(진행 중 표시, 기본 펼침)
//  live=false: 답변에 영속 부착(payload.reasoning, 기본 접힘)
function ReasoningPanel({ parts, live = false, autoCollapse = false }) {
  const [open, setOpen] = useState(live && !autoCollapse);
  const bodyRef = useRef(null);
  // 바닥에 붙어 따라갈지 여부. 사용자가 위로 올려 읽는 중이면 false 가 되어
  // 새 델타가 와도 끌어내리지 않는다 — 읽던 자리를 뺏으면 안 된다.
  const stickRef = useRef(true);

  // ⚠️ text 계산과 훅은 early return **앞**에 둔다. 훅을 조건부로 부르면
  //    렌더마다 훅 개수가 달라져 React 가 상태를 잘못 짚는다.
  const text = Array.isArray(parts) ? parts.join("\n\n") : String(parts ?? "");

  // SQL/테이블 결과가 준비되면 Reasoning을 자동으로 접는다.
  // 이후 사용자가 직접 다시 펼치는 동작은 유지한다.
  useEffect(() => {
    if (autoCollapse) setOpen(false);
  }, [autoCollapse]);

  // 새 델타가 올 때마다 바닥으로 따라간다 — 없으면 스크롤이 맨 위에 멈춰 있어
  // 정작 지금 생성되는 문장이 화면 밖에 쌓인다(패널 높이가 220px 로 고정이라 금방).
  // 붙어 있을 때(stickRef)만 내린다.
  useEffect(() => {
    if (!live || !open) return;
    const el = bodyRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [text, live, open]);

  if (!parts || (Array.isArray(parts) && parts.length === 0)) return null;
  if (!text.trim()) return null;
  return (
    <div className={`reasoning-panel ${live ? "reasoning-panel--live" : ""}`}>
      <button type="button" className="reasoning-toggle" onClick={() => setOpen((o) => !o)}>
        <span className="material-symbols-outlined reasoning-caret">
          {open ? "expand_more" : "chevron_right"}
        </span>
        <span className="material-symbols-outlined reasoning-icon">psychology</span>
        <span className="reasoning-title">Reasoning</span>
        <span className="reasoning-hint">{open ? "접기" : "펼치기"}</span>
      </button>
      {open ? (
        <div
          className="reasoning-body"
          ref={bodyRef}
          onScroll={() => {
            const el = bodyRef.current;
            if (!el) return;
            // 바닥에서 24px 안쪽이면 "따라가는 중"으로 본다. 딱 0 으로 보면
            // 소수점 높이·관성 스크롤 때문에 한 번 어긋나고 다시는 안 붙는다.
            stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
          }}
        >
          <MarkdownContent content={text} />
        </div>
      ) : null}
    </div>
  );
}

// ── 아티팩트(결과 카드 재료) ─────────────────────────────────────────────────
// 질문 하나에 툴이 여러 번 불릴 수 있으므로 답변 1개가 카드 여러 장을 가진다.
// 서버는 payload.artifacts = [{id, sql, result_id, tabs, title, rows}, ...] 로 보낸다.
// (id = 8자리 핸들. 슬롯 키이자 에이전트가 analyze_result 에 넘기는 값.)

function hasArtifactContent(a) {
  return !!(a && (a.sql || a.result_id || a.tabs?.length || a.html?.length || a.mail || a.clarify || a.skill_draft
    || a.notice?.text || a.evidence?.docs?.length));
}

/** payload → 아티팩트 배열. 옛 형식(최상위 sql/result_id/tabs)도 읽는다.
 *  DB 에 이미 저장된 답변들이 그 형식이라, 지우면 지난 대화의 카드가 사라진다. */
function normalizeArtifacts(payload) {
  if (Array.isArray(payload?.artifacts)) return payload.artifacts.filter(hasArtifactContent);
  const legacy = {
    id: "legacy",
    sql: payload?.sql,
    result_id: payload?.result_id,
    tabs: payload?.tabs,
  };
  return hasArtifactContent(legacy) ? [legacy] : [];
}

/** 스트리밍 중 도착한 아티팩트를 id 슬롯에 병합한다(처음 보는 id 면 뒤에 붙인다).
 *  같은 툴이 여러 번 되쏴도(부분 갱신) 카드가 늘어나지 않고 제자리에서 채워진다.
 *  removed 표식이 오면 그 슬롯을 걷어낸다 — 에이전트가 잘못된 조회를 다시 한 경우
 *  (supersedes), 이미 그려진 틀린 표를 사용자가 답으로 읽지 않게 한다. */
function mergeArtifact(list, incoming) {
  const cur = Array.isArray(list) ? list : [];
  if (!incoming) return cur;
  const key = (a) => a?.id || a?.result_id || "legacy";
  const id = key(incoming);
  if (incoming.removed) return cur.filter((a) => key(a) !== id);
  const i = cur.findIndex((a) => key(a) === id);
  if (i < 0) return [...cur, { ...incoming, id }];
  const next = cur.slice();
  next[i] = { ...next[i], ...incoming, id };
  return next;
}

/** 되묻기(clarify) 카드 — 에이전트가 실행 **도중** 사용자에게 묻는다(Hermes clarify 툴).
 *
 *  에이전트는 이 답을 기다리며 멈춰 있다가, 답을 받으면 같은 실행을 이어간다 —
 *  처음부터 다시 묻는 게 아니다. 선택지를 누르거나, 입력창에 친 말이 답이 된다
 *  (submitMessage 가 기다리는 질문이 있으면 새 질문 대신 답으로 보낸다).
 *
 *  onAnswer 는 **실행 중인** 카드에만 온다. 저장된 메시지의 카드는 무엇을 묻고 뭐라고
 *  답했는지만 보여 준다. 서버 쪽은 hermes_bridge/fine_progress.py "되묻기" 참고. */
function ClarifyCard({ clarify, onAnswer }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!clarify) return null;
  const status = clarify.status || "pending";
  const live = status === "pending" && typeof onAnswer === "function";
  const choices = Array.isArray(clarify.choices) ? clarify.choices : [];
  const pick = async (answer) => {
    setBusy(true);
    setError("");
    try {
      await onAnswer(clarify.id, answer);
    } catch (e) {
      setError(e?.message || "답변을 보내지 못했습니다.");
      setBusy(false);
    }
  };
  const ended = {
    expired: "답이 없어 시간이 지났습니다 — 에이전트가 무난한 해석으로 진행했습니다.",
    cancelled: "답하기 전에 실행이 멈췄습니다.",
    interrupted: "답 대신 새 질문을 보내 이 질문은 넘어갔습니다.",
  }[status];
  return (
    <section className={live ? "insight-card card clarify-card is-live" : "insight-card card clarify-card"}>
      <div className="card-top-accent"></div>
      <div className="clarify-head">
        <span className="material-symbols-outlined">contact_support</span>
        <span>확인이 필요합니다</span>
      </div>
      <p className="clarify-question">{clarify.question}</p>
      {live && choices.length ? (
        <div className="clarify-choices">
          {choices.map((c, i) => (
            <button key={`${c}-${i}`} type="button" className="secondary-button clarify-choice"
                    disabled={busy} onClick={() => pick(c)}>
              {c}
            </button>
          ))}
        </div>
      ) : null}
      {live ? (
        <p className="clarify-hint">
          {choices.length ? "다른 답은 아래 입력창에 쓰면 이 질문의 답으로 보내집니다."
            : "아래 입력창에 답을 쓰면 이 질문의 답으로 보내집니다."}
        </p>
      ) : null}
      {status === "answered" ? (
        <p className="clarify-answer">
          <span className="material-symbols-outlined">check_circle</span>
          <span>답변: {clarify.answer}</span>
        </p>
      ) : null}
      {ended ? <p className="clarify-ended">{ended}</p> : null}
      {error ? (
        <p className="mail-error">
          <span className="material-symbols-outlined">error</span>
          {error}
        </p>
      ) : null}
    </section>
  );
}

// ── 스킬북 ───────────────────────────────────────────────────────────────────
// 스킬북 페이지를 여는 함수. 대화 속 초안 카드(답변 안 깊은 곳)가 "스킬북에서 보기" 를
// 띄울 때 쓴다 — 답변 컴포넌트를 몇 겹 지나 내려보내지 않으려고 context 로 둔다.
const SkillbookNav = createContext(null);

/** 개인 스킬 초안 카드 — 대화 중 에이전트가 제안한 스킬. **여기 [저장] 이 개인 스킬을
 *  만드는 유일한 길**이다(스킬북 페이지에는 "새로 만들기" 가 없다).
 *
 *  왜 버튼이 화면에 있나: 메일 카드와 같다. 툴에 "저장" 인자를 두면 그 값을 채우는 건
 *  LLM 이라 사용자가 확인했다는 보장이 없다. 저장은 세션 토큰이 실린 이 요청으로만 된다.
 *
 *  초기 상태는 답변에 저장된 payload 의 "pending" 이라, 저장하고 새로고침하면 버튼이
 *  되살아난다 — 뜰 때 서버에 한 번 물어 실제 상태로 맞춘다(MailCard 와 같은 이유).
 */
// 줄 단위 비교(LCS). 스킬 본문은 2만 자 이하라 줄 수가 수백 줄 — O(n·m) 로 충분하다.
// 너무 길면(행렬이 커지면) 비교를 포기하고 null — 카드는 그냥 수정안을 보여 준다.
function lineDiff(before, after) {
  const a = String(before ?? "").split("\n");
  const b = String(after ?? "").split("\n");
  if (a.length * b.length > 4_000_000) return null;
  const dp = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const out = [];
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) { out.push({ t: "same", s: a[i] }); i += 1; j += 1; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { out.push({ t: "del", s: a[i] }); i += 1; }
    else { out.push({ t: "add", s: b[j] }); j += 1; }
  }
  while (i < a.length) { out.push({ t: "del", s: a[i] }); i += 1; }
  while (j < b.length) { out.push({ t: "add", s: b[j] }); j += 1; }
  return out;
}

// 바뀐 줄만 보이게 — 바뀌지 않은 긴 구간은 앞뒤 2줄만 남기고 "… N줄 같음" 으로 접는다.
function DiffView({ before, after }) {
  const lines = lineDiff(before, after);
  if (!lines) return <p className="skill-diff-note">본문이 길어 비교를 생략했습니다. [수정안] 에서 보세요.</p>;
  if (!lines.some((l) => l.t !== "same")) return <p className="skill-diff-note">절차 본문은 바뀌지 않았습니다.</p>;
  const keep = lines.map((l, k) => l.t !== "same"
    || lines.slice(Math.max(0, k - 2), k + 3).some((x) => x.t !== "same"));
  const rows = [];
  let hidden = 0;
  lines.forEach((l, k) => {
    if (!keep[k]) { hidden += 1; return; }
    if (hidden) { rows.push(<div key={`h${k}`} className="skill-diff-gap">… {hidden}줄 같음</div>); hidden = 0; }
    rows.push(
      <div key={k} className={`skill-diff-line ${l.t}`}>
        <span className="skill-diff-mark">{l.t === "add" ? "+" : l.t === "del" ? "−" : " "}</span>
        <span>{l.s || "\u00a0"}</span>
      </div>,
    );
  });
  if (hidden) rows.push(<div key="hend" className="skill-diff-gap">… {hidden}줄 같음</div>);
  return <div className="skill-diff">{rows}</div>;
}

function SkillDraftCard({ draft, token }) {
  const openSkillbook = useContext(SkillbookNav);
  const [status, setStatus] = useState(draft?.status || "pending");
  const [savedId, setSavedId] = useState(null);
  const [editing, setEditing] = useState(false);
  // 고치는 초안이면 "바뀐 부분" 을 먼저 보여 준다 — 사용자가 직접 적지 않은 수정일 수 있다(/개인스킬수정).
  const [view, setView] = useState(() => (draft?.mode === "update" && draft?.prev ? "diff" : "new"));
  const [form, setForm] = useState(() => ({
    name: draft?.name || "", description: draft?.description || "", body: draft?.body || "",
  }));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const draftId = draft?.draft_id;

  useEffect(() => {
    if (!draftId || !token) return undefined;
    let alive = true;
    (async () => {
      try {
        const res = await api(token, `/api/skills/drafts/${draftId}`);
        if (!alive) return;
        setStatus(res.draft.status === "saving" ? "pending" : res.draft.status);
        setSavedId(res.draft.saved_skill_id || null);
      } catch (e) {
        // 404 만 "사라짐" 으로 본다. 잠깐 끊긴 것으로 저장 버튼을 숨기면 안 된다.
        if (alive && e?.status === 404) setStatus("gone");
      }
    })();
    return () => { alive = false; };
  }, [draftId, token]);

  if (!draft) return null;
  const isUpdate = draft.mode === "update";
  const pending = status === "pending";

  const decide = async (save) => {
    if (busy || !pending) return;
    setBusy(true);
    setError("");
    try {
      if (save) {
        const res = await api(token, `/api/skills/drafts/${draftId}/save`, {
          method: "POST", body: JSON.stringify(form),
        });
        setSavedId(res.skill?.id || null);
        setStatus("saved");
        setEditing(false);
      } else {
        await api(token, `/api/skills/drafts/${draftId}/discard`, { method: "POST" });
        setStatus("discarded");
      }
    } catch (e) {
      setError(e.message || "처리하지 못했습니다.");
    } finally {
      setBusy(false);
    }
  };

  const shown = view === "prev" && draft.prev ? draft.prev : form;
  const changes = Array.isArray(draft.changes) ? draft.changes : [];
  const skipped = Array.isArray(draft.skipped) ? draft.skipped : [];
  const prevMeta = draft.prev || {};
  return (
    <section className="insight-card card mail-card skill-card">
      <div className="card-top-accent"></div>
      <div className="mail-head">
        <span className="material-symbols-outlined">{isUpdate ? "edit_note" : "bookmark_add"}</span>
        <span className="mail-title">
          {status === "saved" ? "개인 스킬에 저장했습니다" : isUpdate ? "개인 스킬 수정안" : "개인 스킬 초안"}
        </span>
        <span className="skill-chip">나만 보임</span>
      </div>

      {editing && pending ? (
        <div className="skill-form">
          <label>이름<input value={form.name} maxLength={64}
                           onChange={(e) => setForm({ ...form, name: e.target.value })} /></label>
          <label>설명 <em>— 언제 쓰는 스킬인지 한 줄. 에이전트는 이 문장을 보고 스킬을 엽니다.</em>
            <input value={form.description} maxLength={300}
                   onChange={(e) => setForm({ ...form, description: e.target.value })} /></label>
          <label>절차
            <textarea className="skill-textarea" value={form.body} rows={14}
                      onChange={(e) => setForm({ ...form, body: e.target.value })} /></label>
        </div>
      ) : (
        <>
          {isUpdate && (changes.length || skipped.length) ? (
            <div className="skill-changes">
              {changes.length ? (
                <>
                  <div className="skill-changes-title">바뀐 점</div>
                  <ol>{changes.map((c, i) => <li key={i}>{c}</li>)}</ol>
                </>
              ) : null}
              {skipped.length ? (
                <>
                  <div className="skill-changes-title muted">넣지 않은 것</div>
                  <ul className="muted">{skipped.map((c, i) => <li key={i}>{c}</li>)}</ul>
                </>
              ) : null}
            </div>
          ) : null}
          <dl className="mail-fields">
            <dt>이름</dt>
            <dd>{view === "diff" && prevMeta.name && prevMeta.name !== form.name
              ? <><s className="skill-old">{prevMeta.name}</s> → {form.name}</> : shown.name}</dd>
            <dt>설명</dt>
            <dd>{view === "diff" && prevMeta.description && prevMeta.description !== form.description
              ? <><s className="skill-old">{prevMeta.description}</s> → {form.description}</> : shown.description}</dd>
          </dl>
          <div className="mail-preview-label skill-body-label">
            {view === "prev" ? "변경 전 절차" : view === "diff" ? "바뀐 부분" : "절차"}
            {isUpdate && draft.prev ? (
              <span className="skill-view-tabs">
                {[["diff", "바뀐 부분"], ["new", "수정안"], ["prev", "변경 전"]].map(([k, label]) => (
                  <button key={k} type="button" className={`skill-link${view === k ? " active" : ""}`}
                          onClick={() => setView(k)}>{label}</button>
                ))}
              </span>
            ) : null}
          </div>
          {view === "diff" && draft.prev
            ? <DiffView before={draft.prev.body} after={form.body} />
            : <div className="skill-body"><MarkdownContent content={shown.body} style={NO_TOP_MARGIN} /></div>}
        </>
      )}

      {error ? (
        <p className="mail-error">
          <span className="material-symbols-outlined">error</span>
          {error}
        </p>
      ) : null}

      <div className="mail-actions">
        {pending ? (
          <>
            <button type="button" className="secondary-button" onClick={() => { setShowPrev(false); setEditing((v) => !v); }}>
              {editing ? "수정 완료" : "수정"}
            </button>
            {/* 취소·저장은 오른쪽에 나란히 — 취소는 초안을 버리는 동작이라 빨간색으로 구분한다. */}
            <span className="skill-card-decide">
              <button type="button" className="skill-danger-btn" onClick={() => decide(false)} disabled={busy}>
                취소
              </button>
              <button type="button" className="mail-send" onClick={() => decide(true)} disabled={busy}>
                {busy ? "저장 중…" : isUpdate ? "수정 저장" : "저장"}
              </button>
            </span>
          </>
        ) : status === "saved" ? (
          <>
            {openSkillbook ? (
              <button type="button" className="secondary-button" onClick={() => openSkillbook(savedId)}>
                스킬북에서 보기
              </button>
            ) : null}
            <span className="mail-sent">
              <span className="material-symbols-outlined">check_circle</span>
              저장됨
            </span>
          </>
        ) : (
          <span className="mail-sent mail-stale">
            {status === "discarded" ? "취소한 초안입니다" : "초안을 찾을 수 없습니다(보관기간이 지났을 수 있습니다)"}
          </span>
        )}
      </div>
    </section>
  );
}

// 안내 띠 — 조회가 행 수 상한에 걸려 잘렸을 때(서버 qai_utils/row_cap.py). LLM 이 답변에
// 쓰든 말든 **항상** 보이게 코드로 띄운다. 같은 문구가 여러 번 오면 한 번만 보인다.
function NoticeBanner({ notices }) {
  const seen = new Set();
  const list = (notices || []).filter((n) => n?.text && !seen.has(n.text) && seen.add(n.text));
  if (!list.length) return null;
  return list.map((n) => (
    <p key={n.text} className="answer-notice" role="note">
      <span className="material-symbols-outlined">warning</span>
      <span>{n.text}</span>
    </p>
  ));
}

function ArtifactCards({ artifacts, token, onClarify }) {
  const all = artifacts || [];
  const notices = all.map((a) => a?.notice).filter(Boolean);
  const list = all.filter((a) => !a?.notice);

  // 메일 확인 카드가 본문을 이미 보여준다 — 같은 본문의 "메일 본문 미리보기"
  // 카드를 또 띄우면 사용자가 같은 HTML 을 두 번 본다. body_id 로 짝지어 접는다.
  //
  // ⚠️ 카드 두 장은 **다른 아티팩트 슬롯**에서 온다(미리보기는 execute_code 수거
  //    시점, 메일은 qai_prepare_mail 시점). 그래서 슬롯 하나만 봐서는 못 지우고,
  //    메시지 전체를 훑어 body_id 를 모아야 한다.
  const claimed = new Set(
    list.map((a) => a?.mail?.body_id).filter(Boolean)
  );

  return (<>
    <NoticeBanner notices={notices} />
    {list.map((a, i) => (
    <Fragment key={a.id || a.result_id || i}>
      <SqlCard sql={a.sql} />
      <TablesCard tabs={a.tabs} resultId={a.result_id} token={token} />
      <HtmlPreviewCard docs={(a.html || []).filter((d) => !claimed.has(d?.body_id))} token={token} />
      <MailCard mail={a.mail} token={token} />
      <ClarifyCard clarify={a.clarify} onAnswer={onClarify} />
      <SkillDraftCard draft={a.skill_draft} token={token} />
    </Fragment>
    ))}
  </>);
}

/** 다운로드 응답이 xlsx 인지 zip 인지. 서버는 5만 행(QAI_XLSX_MAX_ROWS) 넘는 탭이 있으면
 *  작은 탭은 xlsx, 큰 탭은 CSV 로 나눠 zip 으로 준다(qai_utils/excel.write_download). */
function downloadExt(res) {
  return /zip/i.test(res.headers.get("Content-Type") || "") ? "zip" : "xlsx";
}

// 진행 중인 전체 다운로드 — **버튼이 아니라 여기**에 둔다. key = 결과 id 묶음.
//
// 버튼(컴포넌트) 안에 두면, 다른 대화창에 다녀오는 순간 그 답변 화면이 내려가며
// 상태가 같이 사라졌다. 요청은 계속 돌아 파일은 나중에 받아지는데 화면은 처음
// 상태로 보여서, 다시 누르면 같은 파일을 **한 번 더** 만들고 받았다(실제로 겪음).
// 여기 두면 돌아왔을 때 "만드는 중 · N초" 가 이어서 보이고, 진행 중엔 다시 눌러도
// 새로 시작하지 않는다. 새로고침하면 사라진다 — 그때는 요청도 끊긴다.
const bulkDownloads = new Map();      // key → { started, error }
const bulkListeners = new Set();
function notifyBulk() {
  bulkListeners.forEach((fn) => fn());
}

function startBulkDownload(key, ids, token) {
  if (bulkDownloads.get(key)?.started) return;          // 이미 진행 중 — 중복 금지
  bulkDownloads.set(key, { started: Date.now(), error: null });
  notifyBulk();
  const qs = new URLSearchParams({ ids: ids.join(","), fmt: "auto" });
  // 무한히 돌지 않게 시간 제한을 둔다. 수백만 행이면 정상이어도 수십 초 걸리므로 넉넉히.
  const ctrl = new AbortController();
  const limit = setTimeout(() => ctrl.abort(), 180000);
  let error = null;
  fetch(`/api/results/excel?${qs.toString()}`, {
    headers: { "X-Session-Token": token },
    signal: ctrl.signal,
  })
    .then(async (res) => {
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `다운로드 실패 (${res.status})`);
      }
      return { blob: await res.blob(), ext: downloadExt(res) };
    })
    .then(({ blob, ext }) => {
      // 버튼이 화면에 없어도(다른 대화창) 받는다 — 문서에 직접 링크를 꽂는다.
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      const d = new Date();
      const pad = (n) => String(n).padStart(2, "0");
      link.href = url;
      link.download = `QAI_전체결과_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}.${ext}`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
    })
    .catch((e) => {
      error = e?.name === "AbortError"
        ? "3분 안에 파일을 만들지 못해 중단했습니다. 잠시 후 다시 시도해 주세요."
        : (e.message || "다운로드에 실패했습니다.");
    })
    .finally(() => {
      clearTimeout(limit);
      // 실패는 남겨 둔다 — 그 답변으로 돌아왔을 때 알려야 한다(보여 주면 지운다).
      if (error) bulkDownloads.set(key, { started: 0, error });
      else bulkDownloads.delete(key);
      notifyBulk();
    });
}

/** 한 답변의 표를 **전부** 파일 하나로 받는 버튼. 결과 카드가 두 장 이상일 때만 뜬다.
 *  모든 탭이 5만 행 이하면 xlsx 하나(카드마다 시트, 맨 앞에 목록), 넘는 탭이 있으면
 *  그 탭만 CSV 로 빼서 xlsx+CSV 를 zip 하나로(qai_utils/excel.write_download) — 엑셀은
 *  큰 탭에서 수 분이 걸리고 시트 한도(104만 행)도 있다. 카드별 Excel 도 같은 규칙이다.
 *  자리는 답변 아래 좋아요·싫어요·코멘트 줄의 오른쪽 끝이다(FeedbackBar 의 action).
 *  진행 상태는 bulkDownloads 에 있다 — 위 주석 참고. */
function ResultsDownloadButton({ artifacts, token }) {
  const ids = [...new Set((artifacts || []).map((a) => a?.result_id).filter(Boolean))];
  const key = ids.join(",");
  const [, rerender] = useState(0);
  useEffect(() => {
    const fn = () => rerender((n) => n + 1);
    bulkListeners.add(fn);
    return () => bulkListeners.delete(fn);
  }, []);
  const entry = bulkDownloads.get(key);
  const downloading = Boolean(entry?.started);
  // 지난 시간(초) — 1초마다 다시 그린다. 시작 시각이 밖에 있어서 다녀와도 이어진다.
  useEffect(() => {
    if (!downloading) return undefined;
    const timer = setInterval(() => rerender((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, [downloading]);
  if (ids.length < 2) return null;
  const elapsed = downloading ? Math.floor((Date.now() - entry.started) / 1000) : 0;

  return (
    <>
      {entry?.error && (
        <AlertModal
          message={entry.error}
          onClose={() => { bulkDownloads.delete(key); notifyBulk(); }}
        />
      )}
      <button
        type="button"
        className="results-download-btn"
        onClick={() => startBulkDownload(key, ids, token)}
        disabled={downloading}
        title={`이 답변의 표 ${ids.length}개를 한 번에 받습니다 — 엑셀 하나(5만 행 넘는 표가 있으면 그 표만 CSV 로 나눠 zip)`}
      >
        {downloading
          ? <span className="results-download-spinner" aria-hidden="true" />
          : <span className="material-symbols-outlined">download</span>}
        {downloading ? `만드는 중 · ${elapsed}초` : "전체 다운로드"}
        {!downloading ? <span className="results-download-count">{ids.length}</span> : null}
      </button>
    </>
  );
}

// ── 근거자료(문서 검색 근거 페이지) ─────────────────────────────────────────
// 문서 검색 툴이 화면으로만 보낸 카드(evidence: 문서별 페이지 이미지 파일명)를 답변 아래 버튼과
// 페이지 뷰어로 보여준다. 이미지는 서버가 받지 않는다 — /api/rag-images 로 presigned 주소를
// 받아 브라우저가 S3 에서 직접 그린다(<img> 는 세션 헤더를 못 보내서 주소를 먼저 받는다).
// 모델에는 쪽 번호만 가므로, 답변 끝 "근거: 문서명 2·4쪽" 으로 인용된 문서·쪽을 앞에 둔다.

/** 답변 글에서 이 문서가 처음 나오는 위치(글자 위치). 없으면 -1.
 *  문서명 전체 → 문서 코드(I52·QSS-12 등) → 문서명 낱말 전부 순으로 본다 — 모델이 문서명을
 *  "QSS Defect 등록 규칙(I52)" 처럼 조금 다르게 적어도 같은 문서로 알아보게. */
/** 문서명에서 찾을 열쇠 두 개 — 문서번호(INS04854·I52·ETCH-031)와 꺾쇠·괄호 머리를 뗀 본 이름.
 *  "[INS04854][규칙] (제조) QSS 관리 및 운영 규칙" → code "INS04854", core "QSS 관리 및 운영 규칙".
 *  모델은 이름을 줄여 쓰기 일쑤다(번호만, 본 이름만) — 둘 중 하나만 나와도 같은 문서로 본다. */
function titleKeys(title) {
  const t = String(title || "").trim();
  const code = (t.match(/[A-Za-z]{1,6}[-_ ]?\d{2,6}(?![0-9])/) || [])[0] || "";
  const core = t.replace(/^(?:\s*(?:\[[^\]]*\]|\([^)]*\)|【[^】]*】))+\s*/, "").replace(/[:：]/g, "").replace(/\s+/g, " ").trim();
  return { code, core: core && core !== t ? core : "" };
}
const codeRe = (code, flags = "i") =>
  new RegExp(`(^|[^A-Za-z0-9])${code.replace(/[-_ ]/g, "[-_ ]?")}(?![0-9])`, flags);

function findTitle(text, title) {
  const raw = String(text || "");
  const low = raw.toLowerCase();
  const t = String(title || "").trim();
  if (!t) return -1;
  const exact = low.indexOf(t.toLowerCase());
  if (exact >= 0) return exact;
  // 문서명에서 ':' 같은 기호를 뺀 형태(I52 Defect 등록 규칙)
  const loose = t.replace(/[:：]/g, "").replace(/\s+/g, " ").toLowerCase();
  const li = low.indexOf(loose);
  if (li >= 0) return li;
  const { code, core } = titleKeys(t);
  // 본 이름(꺾쇠 머리 뗀 것) — 너무 짧으면 다른 말과 겹치니 4자 이상만
  if (core.length >= 4) {
    const ci = low.indexOf(core.toLowerCase());
    if (ci >= 0) return ci;
  }
  if (code) {
    const m = codeRe(code).exec(raw);
    if (m) return m.index + m[1].length;
  }
  const words = (core || t).split(/[\s:：·\-_/()\[\]]+/).filter((w) => w.length >= 2);
  if (words.length >= 2 && words.every((w) => low.includes(w.toLowerCase()))) {
    return low.indexOf(words[0].toLowerCase());
  }
  return -1;
}

/** "2p·4p", "2·4p", "2, 4쪽", "p.2", "page 2-4", "2~4페이지" → 숫자 집합 */
function pagesIn(seg) {
  const out = new Set();
  const add = (list) => {
    for (const part of String(list).split(/[·・,\s]+|(?:p|쪽|페이지)(?=\s*[·・,]|\s*$)/i)) {
      const r = part.match(/^(\d{1,4})\s*[~\-–]\s*(\d{1,4})$/);
      if (r) { for (let n = +r[1]; n <= +r[2] && n - +r[1] < 200; n++) out.add(n); }
      else if (/^\d{1,4}$/.test(part)) out.add(+part);
    }
  };
  const num = String.raw`\d{1,4}(?:\s*[~\-–]\s*\d{1,4})?`;
  const list = String.raw`${num}(?:\s*(?:p|쪽|페이지)?\s*[·・,]\s*${num})*`;
  // 뒤에 단위: 2p·4p / 2·4쪽 / 2, 4 페이지 / 3-5 pages
  for (const m of seg.matchAll(new RegExp(String.raw`(${list})\s*(?:쪽|페이지|pages?\b|p\b)`, "gi"))) add(m[1]);
  // 앞에 단위: p.2 / p2 / page 2-4 / 페이지 7
  for (const m of seg.matchAll(new RegExp(String.raw`(?:\bp\.?|\bpages?|페이지)\s*(${list})`, "gi"))) add(m[1]);
  return out;
}

/** 답변 글에서 이 문서가 인용됐는지, 인용된 쪽은 어디인지. 다른 문서명이 나오기 전까지를 이 문서 몫으로 본다. */
function citedIn(answer, title, allTitles = []) {
  const text = String(answer || "");
  const at = findTitle(text, title);
  if (at < 0) return { cited: false, pages: new Set(), at: Infinity };
  const pages = new Set();
  for (const line of text.split("\n")) {
    const start = findTitle(line, title);
    if (start < 0) continue;
    // 이 문서명 뒤 ~ 같은 줄의 다음 문서명 앞까지
    let end = line.length;
    for (const other of allTitles) {
      if (other === title) continue;
      const k = findTitle(line.slice(start + 1), other);
      if (k >= 0) end = Math.min(end, start + 1 + k);
    }
    // 문서명 자체의 숫자(I52 의 52, INS04854)는 쪽이 아니다 — 문서번호를 떼고 본다.
    const { code } = titleKeys(title);
    let seg = line.slice(start, end);
    if (code) seg = seg.replace(codeRe(code, "ig"), "$1 ");
    for (const n of pagesIn(seg)) pages.add(n);
  }
  return { cited: true, pages, at };
}

/** 여러 카드(검색을 여러 번 했을 수 있다)를 문서 하나로 합치고, 답변에 인용된 문서를 앞으로. */
function evidenceDocs(evidences, answer) {
  const byTitle = new Map();
  for (const ev of evidences) {
    for (const d of ev?.docs || []) {
      const cur = byTitle.get(d.title) || { title: d.title, files: [] };
      for (const f of d.files || []) {
        if (!cur.files.some((x) => x.name === f.name)) cur.files.push(f);
      }
      byTitle.set(d.title, cur);
    }
  }
  const titles = [...byTitle.keys()];
  const docs = [...byTitle.values()].map((d, i) => {
    const c = citedIn(answer, d.title, titles);
    const files = [...d.files].sort((a, b) => (a.page ?? 1e9) - (b.page ?? 1e9));
    return { ...d, files, cited: c.cited, citedPages: c.pages, at: c.at, order: i };
  });
  // 인용된 문서는 답변에 적힌 순서대로 앞에, 나머지는 검색 순서대로 뒤에.
  return docs.sort((a, b) => (b.cited - a.cited) || (a.at - b.at) || (a.order - b.order));
}

const EVIDENCE_FOLD_TOP = 5;   // 펼쳤을 때 먼저 보이는 문서 수 — 넘으면 "더보기"

/** 답변 글 아래 "› 근거 문서 N건" — 누르면 문서명 목록이 펼쳐지고, 문서를 누르면 그 문서로 창이 열린다. */
function EvidenceButton({ evidences, answer, token, Viewer = EvidenceViewer }) {
  const [expanded, setExpanded] = useState(true);     // 처음부터 펼쳐 둔다(문서명 5건까지)
  const [more, setMore] = useState(false);
  const [openAt, setOpenAt] = useState(null);      // 연 문서 번호(null = 닫힘)
  const docs = useMemo(() => evidenceDocs(evidences, answer), [evidences, answer]);
  if (!docs.length) return null;
  const shown = more ? docs : docs.slice(0, EVIDENCE_FOLD_TOP);
  const nCited = docs.filter((d) => d.cited).length;
  const nExtra = docs.length - nCited;
  // 인용이 있으면 "인용 문서 N건, 추가 문서 M건". 인용이 하나도 없으면 나눌 게 없어 "근거 문서 N건".
  const label = !nCited ? `근거 문서 ${docs.length}건`
    : nExtra ? `인용 문서 ${nCited}건, 추가 문서 ${nExtra}건` : `인용 문서 ${nCited}건`;
  const hidden = docs.length - shown.length;
  return (
    <div className="evidence-fold">
      <button type="button" className="evidence-toggle" aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}>
        <span className="material-symbols-outlined" aria-hidden="true">chevron_right</span>
        {label}
      </button>
      {expanded ? (
        <ul className="evidence-fold-list">
          {shown.map((d, i) => (
            <li key={d.title}>
              <button type="button" className={`evidence-fold-doc ${d.cited ? "cited" : ""}`}
                onClick={() => setOpenAt(i)} title={d.title}>
                <span className="evidence-fold-mark">
                  {d.cited ? <span className="evidence-dot" /> : nCited ? <span className="evidence-dot muted" /> : null}
                </span>
                <span className="evidence-fold-title">{d.title}</span>
                {d.citedPages.size ? <span className="evidence-fold-pages">{citedText(d)}</span> : null}
              </button>
            </li>
          ))}
          {docs.length > EVIDENCE_FOLD_TOP ? (
            <li>
              <button type="button" className="evidence-fold-more" onClick={() => setMore((v) => !v)}>
                {more ? "접기" : `더보기 (${hidden}건)`}
              </button>
            </li>
          ) : null}
        </ul>
      ) : null}
      {openAt != null ? createPortal(
        <Viewer docs={docs} initialDoc={openAt} token={token} onClose={() => setOpenAt(null)} />,
        document.body,
      ) : null}
    </div>
  );
}

const EVIDENCE_ZOOMS = [1, 1.5, 2, 3, 4];     // 1 = 화면에 맞춤
const EVIDENCE_ZOOM_MAX = 5;
const pageWord = (n) => (n === 1 ? "page" : "pages");
const citedText = (d) => (d.citedPages.size ? [...d.citedPages].sort((a, b) => a - b).map((p) => `${p}p`).join(", ") : "");

function EvidenceViewer({ docs, initialDoc = 0, token, onClose }) {
  const [di, setDi] = useState(() => Math.min(Math.max(initialDoc, 0), docs.length - 1));
  const [fi, setFi] = useState(() => {
    const d = docs[Math.min(Math.max(initialDoc, 0), docs.length - 1)];
    const first = d?.files.findIndex((f) => d.citedPages.has(f.page));
    return first > 0 ? first : 0;
  });
  const [urls, setUrls] = useState({});
  const [failed, setFailed] = useState({});
  const [error, setError] = useState("");
  // 부분 확대 — z 는 "화면에 맞춘 크기" 의 배수다. 1 이면 한 페이지가 다 보인다.
  const [z, setZ] = useState(1);
  const [nat, setNat] = useState(null);          // 이미지 원래 크기
  const [box, setBox] = useState(null);          // 보는 영역 크기
  const [full, setFull] = useState(false);       // 전체화면
  const [dragging, setDragging] = useState(false);
  const [side, setSide] = useState(true);        // 왼쪽 문서 목록 펼침
  const modalRef = useRef(null);
  const sideRef = useRef(null);
  const stageRef = useRef(null);
  const imgRef = useRef(null);
  const anchor = useRef(null);                   // 확대 기준점(누른 곳이 제자리에 남게)
  const drag = useRef(null);
  const doc = docs[di];
  const file = doc?.files[fi];

  // 문서를 열 때 그 문서의 페이지 주소를 한 번에 받는다(장마다 왕복하지 않게).
  useEffect(() => {
    if (!doc) return;
    const names = doc.files.map((f) => f.name).filter((n) => !urls[n]);
    if (!names.length) return;
    let alive = true;
    api(token, "/api/rag-images", { method: "POST", body: JSON.stringify({ names }) })
      .then((r) => { if (alive) setUrls((u) => ({ ...u, ...(r.urls || {}) })); })
      .catch((e) => { if (alive) setError(e.message || "이미지 주소를 받지 못했습니다."); });
    return () => { alive = false; };
  }, [di]); // eslint-disable-line react-hooks/exhaustive-deps

  // 보는 영역 크기 — 창 크기·전체화면이 바뀌면 맞춤 배율도 바뀐다.
  useEffect(() => {
    const el = stageRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      const cs = getComputedStyle(el);
      setBox({
        w: el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight),
        h: el.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom),
      });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const resetView = () => { setZ(1); setNat(null); anchor.current = null; };
  // ←/→ 는 페이지를 넘기고, 문서 끝에서는 옆 문서로 이어진다(다음 문서는 첫 장, 앞 문서는 끝 장).
  const go = useCallback((step) => {
    if (!doc) return;
    const n = fi + step;
    if (n >= 0 && n < doc.files.length) { resetView(); setFi(n); return; }
    const nd = di + (step > 0 ? 1 : -1);
    if (nd < 0 || nd >= docs.length) return;
    resetView(); setDi(nd); setFi(step > 0 ? 0 : docs[nd].files.length - 1);
  }, [doc, docs, di, fi]);
  const pick = (i) => { if (i !== fi) { resetView(); setFi(i); } };
  // 문서를 고르면 답변이 인용한 첫 페이지부터 연다. ↑/↓ 로도 고른다.
  const pickDoc = useCallback((i) => {
    if (i < 0 || i >= docs.length || i === di) return;
    resetView(); setDi(i);
    const first = docs[i].files.findIndex((f) => docs[i].citedPages.has(f.page));
    setFi(first > 0 ? first : 0);
  }, [docs, di]);
  // 키보드로 문서를 옮기면 목록에서도 보이게
  useEffect(() => {
    sideRef.current?.querySelector(".evidence-doc.on")?.scrollIntoView?.({ block: "nearest" });
  }, [di]);

  // 누른 곳(없으면 가운데)을 기준으로 배율을 바꾼다.
  const zoomTo = useCallback((next, clientX, clientY) => {
    const nz = Math.min(Math.max(next, 1), EVIDENCE_ZOOM_MAX);
    const st = stageRef.current;
    const img = imgRef.current;
    if (st && img) {
      const sr = st.getBoundingClientRect();
      const ir = img.getBoundingClientRect();
      const cx = clientX ?? sr.left + sr.width / 2;
      const cy = clientY ?? sr.top + sr.height / 2;
      anchor.current = {
        fx: Math.min(Math.max((cx - ir.left) / ir.width, 0), 1),
        fy: Math.min(Math.max((cy - ir.top) / ir.height, 0), 1),
        ox: cx - sr.left, oy: cy - sr.top,
      };
    }
    setZ(nz);
  }, []);
  const zoomStep = useCallback((dir) => {
    const list = dir > 0 ? EVIDENCE_ZOOMS.filter((v) => v > z + 0.01) : EVIDENCE_ZOOMS.filter((v) => v < z - 0.01).reverse();
    if (list.length) zoomTo(list[0]);
    else if (dir > 0 && z < EVIDENCE_ZOOM_MAX) zoomTo(EVIDENCE_ZOOM_MAX);
  }, [z, zoomTo]);

  // 배율이 바뀐 뒤 기준점이 같은 자리에 오게 스크롤을 맞춘다.
  useLayoutEffect(() => {
    const a = anchor.current;
    const st = stageRef.current;
    const img = imgRef.current;
    anchor.current = null;
    if (!a || !st || !img) return;
    const sr = st.getBoundingClientRect();
    const ir = img.getBoundingClientRect();
    st.scrollLeft += (ir.left + a.fx * ir.width) - (sr.left + a.ox);
    st.scrollTop += (ir.top + a.fy * ir.height) - (sr.top + a.oy);
  }, [z]);

  // Ctrl + 휠 로 확대·축소(브라우저 확대 대신). passive 가 아니어야 막을 수 있다.
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onWheel = (e) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      zoomTo(z * (e.deltaY < 0 ? 1.2 : 1 / 1.2), e.clientX, e.clientY);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [z, zoomTo]);

  // 전체화면 — 브라우저 전체화면을 먼저 쓰고, 막히면(앱 화면 등) 창 안에서 꽉 채운다.
  const toggleFull = useCallback(() => {
    const el = modalRef.current;
    if (document.fullscreenElement) { document.exitFullscreen?.().catch(() => {}); return; }
    if (full) { setFull(false); return; }
    setFull(true);
    el?.requestFullscreen?.().catch(() => {});
  }, [full]);
  useEffect(() => {
    const onChange = () => { if (!document.fullscreenElement) setFull(false); };
    document.addEventListener("fullscreenchange", onChange);
    return () => {
      document.removeEventListener("fullscreenchange", onChange);
      if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
    };
  }, []);

  useEffect(() => {
    const onKey = (e) => {
      // 마우스로 누른 문서·썸네일 버튼에 포커스가 남아 있으면, 방향키를 누르는 순간 브라우저가
      // 키보드 포커스 테두리를 그 버튼에 그린다(이미 다른 문서로 넘어갔는데도 남아 보인다).
      // 방향키로 넘길 때는 그 포커스를 놓는다 — Tab 으로 옮길 때의 테두리는 그대로 둔다.
      if (e.key.startsWith("Arrow")) {
        const a = document.activeElement;
        if (a?.tagName === "BUTTON" && modalRef.current?.contains(a)) a.blur();
      }
      if (e.key === "Escape") { if (!document.fullscreenElement) { if (full) setFull(false); else onClose(); } }
      else if (e.key === "ArrowRight") go(1);
      else if (e.key === "ArrowLeft") go(-1);
      else if (e.key === "ArrowDown") { e.preventDefault(); pickDoc(di + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); pickDoc(di - 1); }
      else if (e.key === "+" || e.key === "=") zoomStep(1);
      else if (e.key === "-") zoomStep(-1);
      else if (e.key === "0") zoomTo(1);
      else if (e.key === "f" || e.key === "F") toggleFull();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, go, pickDoc, di, zoomStep, zoomTo, toggleFull, full]);

  // 다음 장을 미리 받아 둔다 — 넘길 때 기다리지 않게.
  const next = doc?.files[fi + 1];
  useEffect(() => {
    if (next && urls[next.name]) { const img = new Image(); img.src = urls[next.name]; }
  }, [next, urls]);

  // 확대 중에는 끌어서 옮긴다. 조금이라도 움직였으면 클릭(확대)으로 치지 않는다.
  const onPointerDown = (e) => {
    if (z <= 1 || e.button !== 0) return;
    const st = stageRef.current;
    drag.current = { x: e.clientX, y: e.clientY, sl: st.scrollLeft, stp: st.scrollTop, moved: false };
    setDragging(true);
    e.currentTarget.setPointerCapture?.(e.pointerId);
  };
  const onPointerMove = (e) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) d.moved = true;
    stageRef.current.scrollLeft = d.sl - dx;
    stageRef.current.scrollTop = d.stp - dy;
  };
  const onPointerUp = () => { setDragging(false); setTimeout(() => { drag.current = null; }, 0); };
  const onImgClick = (e) => {
    if (drag.current?.moved) return;
    if (z === 1) zoomTo(2, e.clientX, e.clientY);
  };

  if (!doc || !file) return null;
  const src = urls[file.name];
  const fit = nat && box && box.w > 0 && box.h > 0 ? Math.min(box.w / nat.w, box.h / nat.h) : null;
  const imgStyle = fit && z > 1 ? { width: Math.round(nat.w * fit * z), maxWidth: "none", maxHeight: "none" } : undefined;
  const multi = docs.length > 1;
  const showSide = multi && side;
  const atStart = fi === 0 && di === 0;
  const atEnd = fi >= doc.files.length - 1 && di >= docs.length - 1;
  const thumb = (f, i) => (
    <button key={f.name} type="button"
      className={`evidence-thumb ${i === fi ? "on" : ""} ${doc.citedPages.has(f.page) ? "cited" : ""}`}
      onClick={() => pick(i)} aria-label={`${f.page != null ? `${f.page}p` : i + 1}${doc.citedPages.has(f.page) ? " · 답변이 인용" : ""}`}>
      <span className="evidence-thumb-img">
        {urls[f.name] && !failed[f.name] ? <img src={urls[f.name]} alt="" loading="lazy" /> : null}
      </span>
      <span className="evidence-thumb-label">{f.page != null ? `${f.page}p` : i + 1}</span>
    </button>
  );
  // "인용 문서 N건" / "추가 문서 M건" 묶음 이름(docs 는 인용한 것이 앞에 온다).
  // 인용이 있으면 전부 인용이어도 "인용 문서" 이름을 단다 — 답변 아래 목록과 같은 말.
  // 인용이 하나도 없으면 묶음 이름 없이 한 목록.
  const citedCount = docs.filter((d) => d.cited).length;
  const grouped = citedCount > 0;
  const docMeta = (d) => (
    <span className="evidence-doc-meta">
      <span>{d.files.length} {pageWord(d.files.length)}</span>
      {d.citedPages.size ? <span className="evidence-doc-cited">인용 {citedText(d)}</span>
        : d.cited ? <span className="evidence-doc-cited">인용</span> : null}
    </span>
  );
  return (
    <div className="modal-backdrop evidence-backdrop" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div ref={modalRef} className={`explorer-modal evidence-modal ${full ? "full" : ""}`} role="dialog" aria-label={`근거자료 ${doc.title}`}>
        {/* 머리줄은 표 크게 보기(Explorer)와 같은 양식 — 작은 머리말 + 큰 제목 + 오른쪽 버튼 */}
        <header className="explorer-header evidence-head">
          <div className="evidence-title">
            <div className="explorer-eyebrow">
              <span className="material-symbols-outlined">menu_book</span>
              <span>근거자료</span>
            </div>
            <h1 title={doc.title}>{doc.title}</h1>
          </div>
          <div className="explorer-actions">
            <span className="evidence-pos">
              {file.page != null ? <strong>{file.page}p</strong> : null}
              <span>{fi + 1} / {doc.files.length}</span>
            </span>
            <button type="button" className="explorer-btn" onClick={toggleFull} title={full ? "전체화면 끄기 (F)" : "전체화면 (F)"}>
              <span className="material-symbols-outlined">{full ? "close_fullscreen" : "open_in_full"}</span>
              {full ? "전체화면 끄기" : "전체화면"}
            </button>
            <button type="button" className="explorer-btn" onClick={onClose} title="닫기 (Esc)">
              <span className="material-symbols-outlined">close</span>
              닫기
            </button>
          </div>
        </header>
        <div className="evidence-body">
          {showSide ? (
            <aside className="evidence-side" ref={sideRef} aria-label="근거 문서">
              <div className="evidence-side-head">
                {/* 맨 위 줄이 곧 첫 묶음 이름 — "근거 문서 N건" 과 "인용 문서 N건" 이 두 줄로 겹치지 않게 */}
                <span className="evidence-group-title">
                  {grouped ? <>인용 문서 <em>{citedCount}건</em></>
                    : <>근거 문서 <em>{docs.length}건</em></>}
                </span>
                <button type="button" className="evidence-icon-btn" onClick={() => setSide(false)}
                  aria-label="문서 목록 접기" title="문서 목록 접기">
                  <span className="material-symbols-outlined">left_panel_close</span>
                </button>
              </div>
              <ul className={`evidence-doc-list ${grouped ? "grouped" : ""}`}>
                {docs.map((d, i) => (
                  <Fragment key={d.title}>
                  {grouped && i === citedCount ? (
                    <li className="evidence-group-label">
                      <span className="evidence-group-title">추가 문서 <em>{docs.length - citedCount}건</em></span>
                    </li>
                  ) : null}
                  <li className={i === di ? "on" : ""}>
                    <button type="button" className={`evidence-doc ${i === di ? "on" : ""} ${grouped && !d.cited ? "extra" : ""}`}
                      onClick={() => pickDoc(i)} aria-current={i === di ? "true" : undefined}>
                      <span className="evidence-doc-mark">
                        {d.cited ? <span className="evidence-dot" /> : grouped ? <span className="evidence-dot muted" /> : null}
                      </span>
                      <span className="evidence-doc-text">
                        <span className="evidence-doc-title">{d.title}</span>
                        {docMeta(d)}
                      </span>
                    </button>
                  </li>
                  </Fragment>
                ))}
              </ul>
            </aside>
          ) : multi ? (
            <div className="evidence-rail">
              <button type="button" className="evidence-icon-btn" onClick={() => setSide(true)}
                aria-label="문서 목록 펼치기" title={`문서 목록 펼치기 (${docs.length}건)`}>
                <span className="material-symbols-outlined">left_panel_open</span>
              </button>
              <span className="evidence-rail-count">{di + 1}<i />{docs.length}</span>
            </div>
          ) : null}
          <div className="evidence-main">
            <div className="evidence-stage-wrap">
              <div ref={stageRef}
                className={`evidence-stage ${z > 1 ? "zoomed" : ""} ${dragging ? "dragging" : ""}`}
                onPointerDown={onPointerDown} onPointerMove={onPointerMove}
                onPointerUp={onPointerUp} onPointerCancel={onPointerUp}>
                <div className={`evidence-page ${z > 1 ? "" : "fit"}`}>
                  {error ? <p className="evidence-msg">{error}</p>
                    : failed[file.name] ? <p className="evidence-msg">이 페이지 이미지가 아직 등록되지 않았습니다.<br /><small>{file.name}</small></p>
                    : src ? <img ref={imgRef} src={src} alt={`${doc.title} ${file.page ?? ""}p`} draggable={false}
                        style={imgStyle} title={z > 1 ? "끌어서 이동 · 두 번 눌러 맞춤" : "눌러서 확대"}
                        onLoad={(e) => setNat({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })}
                        onClick={onImgClick} onDoubleClick={() => z > 1 && zoomTo(1)}
                        onError={() => setFailed((f) => ({ ...f, [file.name]: true }))} />
                    : <div className="evidence-skeleton" aria-label="불러오는 중" />}
                </div>
              </div>
              <button type="button" className="evidence-nav prev" onClick={() => go(-1)} disabled={atStart} aria-label="이전 페이지">
                <span className="material-symbols-outlined">chevron_left</span>
              </button>
              <button type="button" className="evidence-nav next" onClick={() => go(1)}
                disabled={atEnd} aria-label="다음 페이지">
                <span className="material-symbols-outlined">chevron_right</span>
              </button>
              <div className="evidence-zoombar" role="group" aria-label="확대">
                <button type="button" onClick={() => zoomStep(-1)} disabled={z <= 1} aria-label="축소" title="축소 (-)">
                  <span className="material-symbols-outlined">remove</span>
                </button>
                <button type="button" className="evidence-zoom-level" onClick={() => zoomTo(1)} disabled={z === 1}
                  title="화면에 맞춤 (0)">{z === 1 ? "맞춤" : `${Math.round(z * 100)}%`}</button>
                <button type="button" onClick={() => zoomStep(1)} disabled={z >= EVIDENCE_ZOOM_MAX} aria-label="확대" title="확대 (+)">
                  <span className="material-symbols-outlined">add</span>
                </button>
              </div>
            </div>
            <div className="evidence-thumbs">
              {doc.files.map((f, i) => thumb(f, i))}
              {doc.citedPages.size && !showSide ? (
                <span className="evidence-legend"><i />답변이 인용한 페이지</span>
              ) : null}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function AssistantMessageImpl({ message, token }) {
  const payload = message.payload || {};
  const artifacts = normalizeArtifacts(payload);
  const baseStatus = payload.status ||
    (message.content ? { label: `${BRAND} · 응답`, detail: message.content } : null);
  // 조회가 잘린 답변(안내 띠가 있는 답변)은 아이콘 옆에 "결과 주의" 만 — 세부는 노란 띠에 있다.
  const hasNotice = artifacts.some((a) => a.notice?.text);
  const effectiveStatus = baseStatus && hasNotice ? { ...baseStatus, detail: "결과 주의", warn: true } : baseStatus;
  // 답변이 너무 커서 저장할 때 insights 사본을 뺀 메시지 — 답변은 content 에 있다
  // (qai_store._fit_payload 4단계).
  const insights = payload.insights?.length ? payload.insights
    : (payload.insights_in_content && message.content ? [message.content] : null);
  // 안내 띠(잘림 등)는 카드가 아니다 — 띠만 있는 답변에서 본문이 가려지지 않게 따로 센다.
  const notices = artifacts.map((a) => a.notice).filter(Boolean);
  // 근거자료는 카드가 아니라 답변 글 아래 접힌 목록이다(EvidenceButton).
  const evidences = artifacts.map((a) => a.evidence).filter((e) => e?.docs?.length);
  const cards = artifacts.filter((a) => !a.notice && !a.evidence);
  const hasGroupContent = cards.length || insights?.length;
  const showRawContent = message.content && !hasGroupContent;
  const hasReasoning = !!payload.reasoning?.length;
  const hasAnswerGroup = hasReasoning || showRawContent || hasGroupContent || notices.length || evidences.length;
  // 근거자료는 답변 글에 붙인다 — 답변 끝 '근거:' 줄 바로 아래. 답변 글이 없을 때만 묶음 맨 아래.
  const evidenceEl = evidences.length ? (
    <EvidenceButton evidences={evidences} token={token}
      answer={(insights || []).join("\n") || message.content || ""} />
  ) : null;
  const evidenceInText = !!evidenceEl && (showRawContent || (hasGroupContent && !!insights?.length));
  return (
    <article className="assistant-message">
      <AssistantStatus status={effectiveStatus} />
      {hasAnswerGroup ? (
        <div className="answer-group">
          {hasReasoning ? <ReasoningPanel parts={payload.reasoning} /> : null}
          <NoticeBanner notices={notices} />
          {showRawContent ? (
            <section className="insight-card card">
              <MarkdownContent content={message.content} style={NO_TOP_MARGIN} />
              {evidenceInText ? evidenceEl : null}
            </section>
          ) : null}
          {hasGroupContent ? (
            <>
              <ArtifactCards artifacts={cards} token={token} />
              <InsightCard insights={insights} footer={evidenceInText ? evidenceEl : null} />
            </>
          ) : null}
          {evidenceEl && !evidenceInText ? evidenceEl : null}
        </div>
      ) : null}
      <FeedbackBar
        messageId={message.id}
        token={token}
        initialReaction={message.reaction ?? null}
        initialComment={message.comment ?? ""}
        action={<ResultsDownloadButton artifacts={artifacts} token={token} />}
      />
    </article>
  );
}

const AssistantMessage = memo(AssistantMessageImpl);

function MessagePairImpl({ pair, lastUserRef, hideUser, token, activeThreadId, onDeletePair, streaming }) {
  const [deleteConfirm, setDeleteConfirm] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const handleDelete = async () => {
    setDeleting(true);
    try {
      await onDeletePair(activeThreadId, pair.user.id);
    } finally {
      setDeleting(false);
      setDeleteConfirm(false);
    }
  };

  return (
    <div className={`message-pair ${deleting ? "message-pair-deleting" : ""}`}>
      {!hideUser && (
        <div className="user-row" ref={lastUserRef}>
          <div className="user-message-wrap">
            <button
              type="button"
              className="message-pair-delete-btn"
              title="이 질문·답변 삭제"
              onClick={() => setDeleteConfirm(true)}
              style={streaming ? { visibility: "hidden", pointerEvents: "none" } : undefined}
            >
              <span className="material-symbols-outlined">delete</span>
            </button>
            <div className="user-bubble"><UserContent text={pair.user.content} token={token} /></div>
          </div>
        </div>
      )}
      {pair.assistant && (
        <AssistantMessage message={pair.assistant} token={token} />
      )}
      {deleteConfirm && createPortal(
        <div className="modal-backdrop" onClick={() => setDeleteConfirm(false)}>
          <div className="delete-modal" onClick={(e) => e.stopPropagation()}>
            <div className="delete-modal-icon">
              <span className="material-symbols-outlined">delete_forever</span>
            </div>
            <h3 className="delete-modal-title">질문·답변 삭제</h3>
            <p className="delete-modal-desc">
              이 질문과 답변을 삭제할까요?<br />
              관련 저장 파일 및 이력도 함께 삭제됩니다.
            </p>
            <div className="delete-modal-actions">
              <button type="button" className="delete-modal-cancel" onClick={() => setDeleteConfirm(false)}>
                취소
              </button>
              <button type="button" className="delete-modal-confirm" onClick={handleDelete} disabled={deleting}>
                <span className="material-symbols-outlined">delete</span>
                삭제
              </button>
            </div>
          </div>
        </div>,
        document.body
      )}
    </div>
  );
}

// ⚠️ memo 가 실제로 먹으려면 props 가 렌더마다 같아야 한다:
//    pair        → 호출부에서 useMemo 로 묶어 둔 배열의 원소
//    onDeletePair→ useCallback
//    style 류    → NO_TOP_MARGIN 같은 모듈 상수
//    하나라도 매번 새로 만들면 memo 는 비교 비용만 늘리고 아무것도 못 막는다.
const MessagePair = memo(MessagePairImpl);

function ThreadItem({ thread, active, streaming, onSelect, onFavorite, onRename, onDelete }) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [deleteConfirm, setDeleteConfirm] = useState(false);
  const [draftTitle, setDraftTitle] = useState(thread.title);
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!menuOpen) return undefined;
    const handler = (e) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) setMenuOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [menuOpen]);

  const submitRename = (e) => {
    e?.preventDefault();
    const t = draftTitle.trim();
    if (t && t !== thread.title) onRename(thread.id, t);
    setRenaming(false);
  };

  return (
    <div
      ref={wrapRef}
      className={`thread-item ${active ? "active" : ""} ${menuOpen ? "menu-open" : ""} ${streaming ? "streaming" : ""}`}
    >
      <button
        type="button"
        className="thread-item-main"
        onClick={() => !renaming && onSelect(thread.id)}
      >
        <span className={`material-symbols-outlined thread-icon ${streaming ? "thread-icon-spin" : ""}`}>
          {streaming ? "sync" : thread.favorite ? "star" : "chat"}
        </span>
        <div className="thread-body">
          {renaming ? (
            <form onSubmit={submitRename}>
              <input
                autoFocus
                className="thread-rename-input"
                value={draftTitle}
                onChange={(e) => setDraftTitle(e.target.value)}
                onBlur={submitRename}
                onClick={(e) => e.stopPropagation()}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    setDraftTitle(thread.title);
                    setRenaming(false);
                  }
                }}
              />
            </form>
          ) : (
            <strong title={thread.title}>{thread.title}</strong>
          )}
          {/* 한 줄로 잘리므로 잘린 뒷부분은 마우스를 올려서 본다. */}
          <p title={thread.last_preview}>{thread.last_preview}</p>
          <time>{formatDate(thread.updated_at)}</time>
        </div>
      </button>

      <button
        type="button"
        className="thread-menu-btn"
        onClick={(e) => {
          e.stopPropagation();
          setMenuOpen((v) => !v);
        }}
        aria-label="대화 메뉴"
      >
        <span className="material-symbols-outlined">more_vert</span>
      </button>

      {menuOpen ? (
        <div className="thread-menu">
          <button
            type="button"
            className="thread-menu-item"
            onClick={() => {
              onFavorite(thread.id, !thread.favorite);
              setMenuOpen(false);
            }}
          >
            <span
              className="material-symbols-outlined"
              style={thread.favorite ? { fontVariationSettings: "'FILL' 1" } : undefined}
            >
              star
            </span>
            {thread.favorite ? "즐겨찾기 해제" : "즐겨찾기"}
          </button>
          <button
            type="button"
            className="thread-menu-item"
            onClick={() => {
              setDraftTitle(thread.title);
              setRenaming(true);
              setMenuOpen(false);
            }}
          >
            <span className="material-symbols-outlined">edit</span>
            이름 변경
          </button>
          <button
            type="button"
            className="thread-menu-item danger"
            onClick={() => {
              setMenuOpen(false);
              setDeleteConfirm(true);
            }}
          >
            <span className="material-symbols-outlined">delete</span>
            삭제
          </button>
        </div>
      ) : null}
      {deleteConfirm ? (
        <DeleteConfirmModal
          threadTitle={thread.title}
          onConfirm={() => { setDeleteConfirm(false); onDelete(thread.id); }}
          onCancel={() => setDeleteConfirm(false)}
        />
      ) : null}
    </div>
  );
}

function ThreadList({ threads, activeThreadId, streamingThreadIds, onSelect, onFavorite, onRename, onDelete, collapsed }) {
  const [expanded, setExpanded] = useState(false);
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!expanded) return undefined;
    const handler = (e) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) setExpanded(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [expanded]);

  if (!threads.length) return <div className="thread-list" />;

  if (!collapsed) {
    return (
      <div className="thread-list">
        {threads.map((thread) => (
          <ThreadItem
            key={thread.id}
            thread={thread}
            active={activeThreadId === thread.id}
            streaming={streamingThreadIds?.has(thread.id) ?? false}
            onSelect={onSelect}
            onFavorite={onFavorite}
            onRename={onRename}
            onDelete={onDelete}
          />
        ))}
      </div>
    );
  }

  return (
    <div className="thread-list" ref={wrapRef}>
      <button
        type="button"
        className={`thread-collapsed-trigger ${expanded ? "open" : ""}`}
        onClick={() => setExpanded((v) => !v)}
        title={`대화 ${threads.length}개`}
      >
        <span className="material-symbols-outlined">chat</span>
      </button>
      {expanded ? (
        <div className="thread-other-list">
          {threads.map((t) => (
            <button
              key={t.id}
              type="button"
              className={`thread-title-only ${t.id === activeThreadId ? "active" : ""}`}
              onClick={() => {
                onSelect(t.id);
                setExpanded(false);
              }}
            >
              <span className="material-symbols-outlined">
                {streamingThreadIds?.has(t.id) ? "sync" : t.favorite ? "star" : "chat"}
              </span>
              <span className="title-text">{t.title}</span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** 스킬 공유 탭 — 내 스킬을 올리고, 남이 올린 스킬을 보고·좋아요·가져온다.
 *
 *  공유본은 **사본**이다. 가져오면 내 스킬에 또 사본이 생긴다 — 원작자가 고쳐도 내 사본은
 *  안 바뀐다(남이 고친 절차가 내 에이전트 동작을 몰래 바꾸면 안 된다). 그래서 가져오기 전에
 *  본문을 꼭 보여 준다.
 *
 *  작성자는 실명(이름·부서) 또는 닉네임. 닉네임이어도 서버 DB 에는 실제 계정이 남는다
 *  (화면·API 에는 안 나온다) — 부담 없이 올리되 책임은 추적된다.
 */
// 스킬 본문 — 파일 보기처럼 이름 띠(SKILL.md · N줄) 아래에 렌더한다.
// 제목·설명(머리)과 절차(파일 내용)가 한눈에 갈린다.
function SkillFile({ body }) {
  const lines = (body || "").split("\n").length;
  return (
    <section className="sd-file">
      <div className="sd-file-bar">
        <span className="material-symbols-outlined">description</span>
        <span className="sd-file-name">SKILL.md</span>
        <span className="sd-file-lines">{lines}줄</span>
      </div>
      <div className="skill-body sd-file-body">
        <MarkdownContent content={body} style={NO_TOP_MARGIN} />
      </div>
    </section>
  );
}

// 스킬북 확인 창 — 대화 삭제 확인과 같은 모양. tone: "ok"(초록) | "info"(파랑)
function SkillAskModal({ icon, tone = "info", title, children, cancelLabel, confirmLabel, confirmIcon, busy, onCancel, onConfirm }) {
  useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel(); } };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [onCancel]);
  return createPortal(
    <div className="modal-backdrop modal-backdrop--top" onClick={onCancel}>
      <div className="delete-modal" role="alertdialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
        <div className={`delete-modal-icon delete-modal-icon--${tone}`}>
          <span className="material-symbols-outlined">{icon}</span>
        </div>
        <h3 className="delete-modal-title">{title}</h3>
        <p className="delete-modal-desc">{children}</p>
        <div className="delete-modal-actions">
          <button type="button" className="delete-modal-cancel" onClick={onCancel}>{cancelLabel}</button>
          <button type="button" className="delete-modal-confirm delete-modal-confirm--primary" disabled={busy} onClick={onConfirm}>
            {confirmIcon ? <span className="material-symbols-outlined">{confirmIcon}</span> : null}
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

// modalOnly — 내 스킬 화면에서 [공유하기]/[공유 중 · 보기] 를 눌렀을 때. 탭을 옮기지 않고
// 팝업만 띄우고, 닫으면 onClose 로 알려 원래 보던 화면이 그대로 남는다. 공유를 마치면
// "보러 갈까요?" 를 묻고, [보러 가기] 일 때만 onGoShared 로 스킬 공유 탭으로 옮긴다.
// 새 스킬 본문 칸의 흐린 안내(placeholder) — 쓰기 시작하면 사라진다.
const NEW_SKILL_BODY_HINT = `# 목적
이 스킬이 무엇을 하는지 한두 줄로.

## 언제 쓰나
- 사용자가 이런 요청을 할 때

## 절차
1. 어떤 툴로 무엇을 조회한다
2. 결과를 어떻게 정리한다

## 주의
- 지켜야 할 것, 하지 말아야 할 것`;

function SharedSkillsPanel({ token, personal, shareIntent, focusId, onImported, onSharedChange, modalOnly, onClose, onGoShared }) {
  const [list, setList] = useState(null);
  const [myShares, setMyShares] = useState({});
  const [myNickname, setMyNickname] = useState("");
  const [sort, setSort] = useState("likes");
  const [query, setQuery] = useState("");
  const [selId, setSelId] = useState(null);
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState(null);           // {text, skillId?}
  const [busy, setBusy] = useState(false);
  const [confirmUnshare, setConfirmUnshare] = useState(false);
  const [confirmSync, setConfirmSync] = useState(false);    // 가져온 사본을 최신 공유본으로 덮어쓰기 확인
  const [shareDone, setShareDone] = useState(null);     // modalOnly 에서 공유를 마친 뒤 {id, name}
  // 내 스킬 공유하기 — 고른 스킬, 작성자 표시 방식, 닉네임
  const [picker, setPicker] = useState(null);           // null | {skillId, mode: "name"|"nick", nickname, q}

  const reload = useCallback(async () => {
    try {
      const res = await api(token, `/api/skills/shared?sort=${sort}`);
      setList(res.shared);
      setMyShares(res.my_shares || {});
      setMyNickname(res.my_nickname || "");
      setError("");
      return res;
    } catch (e) {
      setError(e.message || "공유 스킬을 불러오지 못했습니다.");
      return null;
    }
  }, [token, sort]);

  useEffect(() => { reload(); }, [reload]);
  useEffect(() => { if (focusId) setSelId(focusId); }, [focusId]);
  useEffect(() => {
    if (shareIntent?.skillId) {
      setPicker({ skillId: shareIntent.skillId, mode: "name", nickname: "", q: "" });
      setSelId(null);
    }
  }, [shareIntent]);

  useEffect(() => {
    if (!selId) { setDetail(null); return undefined; }
    let alive = true;
    setDetail(null);
    setConfirmUnshare(false);
    api(token, `/api/skills/shared/${selId}`).then((res) => { if (alive) setDetail(res.skill); })
      .catch((e) => { if (alive) setError(e.message || "불러오지 못했습니다."); });
    return () => { alive = false; };
  }, [selId, token]);

  const q = query.trim().toLowerCase();
  const shown = (list || []).filter((x) => !q || [x.name, x.description, x.author_name, x.author_dept]
    .some((v) => (v || "").toLowerCase().includes(q)));
  // 가져온 사본은 뺀다 — 남의 스킬을 내 이름으로 다시 올리면 원작자가 지워진다(서버도 막는다).
  const shareable = personal.filter((sk) => !myShares[sk.id] && !sk.source_shared_id);

  const run = async (fn) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try { await fn(); } catch (e) { setError(e.message || "처리하지 못했습니다."); } finally { setBusy(false); }
  };

  const doShare = () => run(async () => {
    const body = { skill_id: picker.skillId };
    if (picker.mode === "nick") body.nickname = picker.nickname || myNickname;
    const res = await api(token, "/api/skills/shared", { method: "POST", body: JSON.stringify(body) });
    setPicker(null);
    await reload();
    if (modalOnly) {
      onSharedChange?.();
      setShareDone({ id: res.skill.id, name: res.skill.name });
      return;
    }
    setSelId(res.skill.id);
    setNotice({ text: `'${res.skill.name}' 을(를) 공유했습니다.` });
    onSharedChange?.();
  });

  const doLike = () => run(async () => {
    const res = await api(token, `/api/skills/shared/${detail.id}/like`, { method: "POST" });
    setDetail((d) => ({ ...d, ...res }));
    setList((l) => (l || []).map((x) => (x.id === detail.id ? { ...x, ...res } : x)));
  });

  // 가져오기·업데이트 뒤에는 상세를 다시 읽는다 — 내 사본(my_copy)·가져감 수는 서버가 정한다
  // (가져감 수는 사람당 한 번만 오른다).
  const refetchDetail = async (id) => {
    const res = await api(token, `/api/skills/shared/${id}`);
    setDetail(res.skill);
    reload();
  };

  // copy=true — 이미 가져온 사본이 있어도 하나 더 받는다(고친 버전을 남겨 두고 원본도 갖고 싶을 때).
  const doImport = (copy = false) => run(async () => {
    const res = await api(token, `/api/skills/shared/${detail.id}/import`, {
      method: "POST", body: JSON.stringify({ as_copy: copy }),
    });
    setNotice({ text: `내 스킬에 '${res.skill.name}' 으로 가져왔습니다.`, skillId: res.skill.id });
    await refetchDetail(detail.id);
    onImported?.();
  });

  // 가져온 내 사본을 공유본 최신 내용으로 — 설명·본문만 바뀌고 내가 바꾼 이름은 그대로.
  const doSync = () => run(async () => {
    const res = await api(token, `/api/skills/shared/${detail.id}/sync`, { method: "POST" });
    setConfirmSync(false);
    setNotice({ text: `'${res.skill.name}' 을(를) 최신 내용으로 업데이트했습니다.`, skillId: res.skill.id });
    await refetchDetail(detail.id);
    onImported?.();
  });

  const doRefresh = () => run(async () => {
    const res = await api(token, `/api/skills/shared/${detail.id}`, { method: "PUT" });
    setDetail(res.skill);
    setNotice({ text: "공유본을 지금 내 스킬 내용으로 업데이트했습니다." });
    reload();
  });

  const doUnshare = () => run(async () => {
    await api(token, `/api/skills/shared/${detail.id}`, { method: "DELETE" });
    setConfirmUnshare(false);
    setSelId(null);
    setNotice({ text: "공유를 취소했습니다. 이미 가져간 사람의 사본은 남습니다." });
    await reload();
    onSharedChange?.();
    if (modalOnly) onClose?.();
  });

  // 내려받기는 세션 토큰 헤더가 필요해 <a href> 로 못 받는다 — fetch 로 받아 저장한다.
  const doDownload = () => run(async () => {
    const res = await fetch(`/api/skills/shared/${detail.id}/download`, { headers: { "X-Session-Token": token } });
    if (!res.ok) throw new Error("내려받지 못했습니다.");
    const cd = res.headers.get("Content-Disposition") || "";
    const m = cd.match(/filename\*=UTF-8''([^;]+)/i);
    const name = m ? decodeURIComponent(m[1]) : "SKILL.md";
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  const authorLine = (x) => (x.author_is_nickname
    ? <><span className="skill-nick-badge">닉네임</span>{x.author_name}</>
    : <>{x.author_name || "이름 없음"}{x.author_dept ? ` · ${x.author_dept}` : ""}</>);

  const closeModal = () => {
    setSelId(null); setPicker(null); setConfirmUnshare(false); setConfirmSync(false); setShareDone(null);
    if (modalOnly) onClose?.();
  };
  useEffect(() => {
    if (!selId && !picker) return undefined;
    const onKey = (e) => {
      if (e.key !== "Escape") return;
      // 확인 창이 떠 있으면 그것만 닫는다(상세 팝업까지 한 번에 닫히지 않게).
      if (confirmUnshare) setConfirmUnshare(false); else closeModal();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [selId, picker, confirmUnshare]);   // eslint-disable-line react-hooks/exhaustive-deps

  // 완료 알림은 잠깐 보였다 사라진다 — 계속 남아 있으면 다음 동작의 결과와 헷갈린다.
  useEffect(() => {
    if (!notice) return undefined;
    const t = setTimeout(() => setNotice(null), 4000);
    return () => clearTimeout(t);
  }, [notice]);

  const noticeBar = notice ? (
    <p className="skill-notice">
      <span className="material-symbols-outlined">check_circle</span>
      {notice.text}
      {notice.skillId ? (
        <button type="button" className="skill-link" onClick={() => { closeModal(); onImported?.(notice.skillId); }}>
          내 스킬에서 보기
        </button>
      ) : null}
    </p>
  ) : null;
  const errorBar = error ? <p className="mail-error"><span className="material-symbols-outlined">error</span>{error}</p> : null;

  return (
    <div className="skill-shared" style={modalOnly ? { display: "none" } : undefined}>
      {/* 위: 검색 · 정렬 · 공유하기 */}
      <div className="skill-shared-bar">
        <label className="skill-search">
          <span className="material-symbols-outlined">search</span>
          <input value={query} placeholder="이름·설명·작성자로 찾기" onChange={(e) => setQuery(e.target.value)} />
          {query ? (
            <button type="button" aria-label="지우기" onClick={() => setQuery("")}>
              <span className="material-symbols-outlined">close</span>
            </button>
          ) : null}
        </label>
        <div className="skill-sort" role="tablist">
          {[["likes", "좋아요순"], ["recent", "최신순"], ["imports", "많이 가져간 순"]].map(([k, label]) => (
            <button key={k} type="button" className={sort === k ? "active" : ""} onClick={() => setSort(k)}>{label}</button>
          ))}
        </div>
        <button type="button" className="skill-share-open" onClick={() => {
          setPicker({ skillId: null, mode: "name", nickname: "", q: "" }); setSelId(null); setNotice(null);
        }}>
          <span className="material-symbols-outlined">ios_share</span>내 스킬 공유하기
        </button>
      </div>
      {!selId && !picker ? errorBar : null}
      {!selId && !picker ? noticeBar : null}

      {/* 카드 — 한 줄에 여러 장. 누르면 상세가 팝업으로 뜬다. */}
      {list && !shown.length ? (
        <div className="skill-empty">
          <span>{q ? `'${query.trim()}' 에 맞는 공유 스킬이 없습니다.` : "아직 공유된 스킬이 없습니다. 첫 스킬을 공유해 보세요."}</span>
        </div>
      ) : null}
      <div className="skill-card-grid">
        {shown.map((x) => (
          <button key={x.id} type="button" className={x.mine ? "skill-share-card is-mine" : "skill-share-card"}
                  onClick={() => { setSelId(x.id); setPicker(null); setNotice(null); setError(""); }}>
            <span className="skill-share-card-top">
              <span className="skill-share-card-name">{x.name}</span>
              {x.mine ? <span className="skill-mine-badge">내 공유</span> : null}
              {x.my_copy ? (
                <span className={x.my_copy.outdated ? "skill-mine-badge skill-copy-badge is-outdated" : "skill-mine-badge skill-copy-badge"}
                      title={x.my_copy.outdated ? "가져간 뒤에 공유자가 업데이트했습니다" : `내 스킬의 '${x.my_copy.name}'`}>
                  {x.my_copy.outdated ? "업데이트 있음" : "가져옴"}
                </span>
              ) : null}
            </span>
            <span className="skill-share-card-desc">{x.description}</span>
            <span className="skill-share-card-foot">
              <span className="skill-item-author">{authorLine(x)}</span>
              <span className={x.liked ? "skill-like-count liked" : "skill-like-count"} title="좋아요">
                <span className="material-symbols-outlined">favorite</span>{x.likes}
              </span>
              <span className="skill-import-count" title="가져간 수">
                <span className="material-symbols-outlined">download</span>{x.import_count}
              </span>
            </span>
          </button>
        ))}
      </div>

      {/* 상세 팝업 — 머리(제목·설명·작성자·좋아요·닫기) / 본문(스크롤) / 바닥(동작) 세 칸.
          머리와 바닥은 고정이고 본문만 스크롤한다 — 긴 절차에서도 버튼이 늘 같은 자리에 있다. */}
      {selId ? createPortal(
        <div className="modal-backdrop" onClick={closeModal}>
          <div className="skill-modal skill-modal--detail" role="dialog" aria-modal="true" aria-labelledby="sd-title"
               onClick={(e) => e.stopPropagation()}>
            {!detail ? (
              <>
                <header className="sd-head">
                  <div className="sd-head-main"><div className="skill-detail-empty">불러오는 중…</div></div>
                  <button type="button" className="sd-close" aria-label="닫기" onClick={closeModal}>
                    <span className="material-symbols-outlined">close</span>
                  </button>
                </header>
                {errorBar ? <div className="sd-scroll">{errorBar}</div> : null}
              </>
            ) : (
              <>
                <header className="sd-head">
                  <div className="sd-head-main">
                    <div className="sb-eyebrow">{detail.mine ? "MY SHARED SKILL" : "SHARED SKILL"}</div>
                    <h2 id="sd-title" className="sd-title">{detail.name}</h2>
                    <p className="sd-desc">{detail.description}</p>
                    <p className="sd-meta">
                      <span className="sd-author">{authorLine(detail)}</span>
                      <span>공유 {formatDate(detail.created_at)}</span>
                      {detail.updated_at !== detail.created_at ? <span>업데이트 {formatDate(detail.updated_at)}</span> : null}
                      <span>가져감 {detail.import_count}</span>
                    </p>
                  </div>
                  <div className="sd-head-side">
                    <button type="button" className={detail.liked ? "skill-like-btn liked" : "skill-like-btn"}
                            disabled={busy || detail.mine} onClick={doLike} aria-pressed={detail.liked}
                            title={detail.mine ? "내가 공유한 스킬에는 좋아요를 누를 수 없습니다" : detail.liked ? "좋아요 취소" : "좋아요"}>
                      <span className="material-symbols-outlined">favorite</span>{detail.likes}
                    </button>
                    <button type="button" className="sd-close" aria-label="닫기" onClick={closeModal}>
                      <span className="material-symbols-outlined">close</span>
                    </button>
                  </div>
                </header>

                <div className="sd-scroll">
                  {errorBar}
                  {noticeBar}
                  <SkillFile body={detail.body} />
                </div>

                {/* 왼쪽 = 이 스킬에 하는 동작(주 버튼·빨간 글씨), 오른쪽 끝 = 파일로 받기(테두리) */}
                <footer className="sd-foot">
                  {detail.mine ? (
                    <>
                      <button type="button" className="sb-btn sb-btn--success" disabled={busy} onClick={doRefresh}>
                        <span className="material-symbols-outlined">sync</span>공유본 업데이트
                      </button>
                      <button type="button" className="sb-btn sb-btn--danger" onClick={() => setConfirmUnshare(true)}>
                        <span className="material-symbols-outlined">link_off</span>공유 취소
                      </button>
                    </>
                  ) : detail.my_copy ? (
                    <>
                      {/* 이미 가져왔다 — 이름을 바꿨거나 고쳤어도 원본 공유로 알아본다 */}
                      <button type="button" className="sb-btn sb-btn--success" disabled={busy}
                              onClick={() => { const id = detail.my_copy.id; closeModal(); onImported?.(id); }}>
                        <span className="material-symbols-outlined">open_in_new</span>가져온 스킬 열기
                      </button>
                      {detail.my_copy.outdated ? (
                        <button type="button" className="sb-btn sb-btn--primary" disabled={busy}
                                onClick={() => setConfirmSync(true)}>
                          <span className="material-symbols-outlined">sync</span>최신 내용으로 업데이트
                        </button>
                      ) : null}
                      <button type="button" className="sb-btn sb-btn--ghost" disabled={busy} onClick={() => doImport(true)}
                              title="내가 고친 사본은 그대로 두고 원본을 하나 더 받습니다">
                        <span className="material-symbols-outlined">content_copy</span>사본으로 하나 더 받기
                      </button>
                      <span className="sd-foot-hint">
                        <span className="material-symbols-outlined">info</span>
                        {detail.my_copy.outdated
                          ? `'${detail.my_copy.name}' 으로 가져간 뒤 공유자가 업데이트했습니다`
                          : `'${detail.my_copy.name}' 으로 가져왔습니다`}
                      </span>
                    </>
                  ) : (
                    <>
                      <button type="button" className="sb-btn sb-btn--success" disabled={busy} onClick={() => doImport(false)}>
                        <span className="material-symbols-outlined">add_circle</span>내 스킬로 가져오기
                      </button>
                      <span className="sd-foot-hint">
                        <span className="material-symbols-outlined">info</span>가져오면 내 에이전트가 이 절차대로 움직입니다
                      </span>
                    </>
                  )}
                  <span className="sd-foot-spacer" />
                  <button type="button" className="sb-btn sb-btn--ghost" disabled={busy} onClick={doDownload}>
                    <span className="material-symbols-outlined">download</span>SKILL.md 내려받기
                  </button>
                </footer>
              </>
            )}
          </div>
        </div>,
        document.body,
      ) : null}

      {/* 공유 취소 확인 — 대화 삭제와 같은 확인 창. 상세 팝업 위에 뜬다. */}
      {confirmUnshare && detail ? createPortal(
        <div className="modal-backdrop modal-backdrop--top" onClick={() => setConfirmUnshare(false)}>
          {/* 시안 R18 — 가운데 정렬 확인 창: 연빨강 아이콘 타일 · 질문 제목 · 설명 · [아니요][공유 취소] */}
          <section className="wv-confirm" role="alertdialog" aria-modal="true"
                   aria-labelledby="unshare-title" aria-describedby="unshare-desc" onClick={(e) => e.stopPropagation()}>
            <div className="wv-confirm-icon">
              <span className="material-symbols-outlined">link_off</span>
            </div>
            <h3 id="unshare-title">'{detail.name}'<br />공유를 취소할까요?</h3>
            <p id="unshare-desc">스킬 공유 목록에서 내려갑니다.<br />이미 가져간 사람의 사본은 그대로 남습니다.</p>
            <div className="wv-confirm-actions">
              <button type="button" className="wv-confirm-cancel" onClick={() => setConfirmUnshare(false)}>아니요</button>
              <button type="button" className="wv-confirm-danger" disabled={busy} onClick={doUnshare}>공유 취소</button>
            </div>
          </section>
        </div>,
        document.body,
      ) : null}

      {/* 가져온 사본을 최신 공유본으로 덮어쓰기 확인 — 공유 취소 확인과 같은 창 */}
      {confirmSync && detail?.my_copy ? createPortal(
        <div className="modal-backdrop modal-backdrop--top" onClick={() => setConfirmSync(false)}>
          <div className="delete-modal" role="alertdialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
            <div className="delete-modal-icon delete-modal-icon--info">
              <span className="material-symbols-outlined">sync</span>
            </div>
            <h3 className="delete-modal-title">최신 내용으로 업데이트</h3>
            <p className="delete-modal-desc">
              <strong>'{detail.my_copy.name}'</strong><br />공유본의 최신 내용으로 바꿀까요?<br />
              이름은 그대로이고, 내가 고친 설명·본문은 사라집니다.
            </p>
            <div className="delete-modal-actions">
              <button type="button" className="delete-modal-cancel" onClick={() => setConfirmSync(false)}>아니요</button>
              <button type="button" className="delete-modal-confirm delete-modal-confirm--primary" disabled={busy} onClick={doSync}>
                <span className="material-symbols-outlined">sync</span>
                업데이트
              </button>
            </div>
          </div>
        </div>,
        document.body,
      ) : null}

      {/* 내 스킬 공유하기 팝업 — 상세 팝업과 같은 세 칸 구조 */}
      {picker ? createPortal(
        <div className="modal-backdrop" onClick={closeModal}>
          <div className="skill-modal skill-modal--narrow" role="dialog" aria-modal="true" aria-labelledby="sp-title"
               onClick={(e) => e.stopPropagation()}>
            <header className="sd-head">
              <div className="sd-head-main">
                <h2 id="sp-title" className="sd-title">내 스킬 공유하기</h2>
                <p className="sd-desc">공유하는 순간의 내용이 올라갑니다. 이후 내 스킬을 고쳐도 공유본은 그대로이고,
                  '공유본 업데이트' 를 눌러야 바뀝니다.</p>
              </div>
              <button type="button" className="sd-close" aria-label="닫기" onClick={closeModal}>
                <span className="material-symbols-outlined">close</span>
              </button>
            </header>
            <div className="sd-scroll skill-share-picker">
              {errorBar}
              <h3 className="sd-section">공유할 스킬</h3>
              <label className="skill-search">
                <span className="material-symbols-outlined">search</span>
                <input value={picker.q} placeholder="내 스킬 찾기"
                       onChange={(e) => setPicker({ ...picker, q: e.target.value })} />
              </label>
              <div className="skill-share-options">
                {shareable.filter((sk) => !picker.q.trim() || sk.name.toLowerCase().includes(picker.q.trim().toLowerCase()))
                  .map((sk) => (
                    <button key={sk.id} type="button"
                            className={picker.skillId === sk.id ? "skill-share-option active" : "skill-share-option"}
                            onClick={() => setPicker({ ...picker, skillId: sk.id })} aria-pressed={picker.skillId === sk.id}>
                      <span className="material-symbols-outlined">{picker.skillId === sk.id ? "radio_button_checked" : "radio_button_unchecked"}</span>
                      <span><strong>{sk.name}</strong><em>{sk.description}</em></span>
                    </button>
                  ))}
                {!shareable.length ? <p className="skill-hint">공유할 수 있는 내 스킬이 없습니다(모두 공유했거나 아직 없습니다).</p> : null}
              </div>
              <h3 className="sd-section">작성자 표시</h3>
              <div className="skill-share-author">
                <label><input type="radio" checked={picker.mode === "name"}
                              onChange={() => setPicker({ ...picker, mode: "name" })} /> 이름·부서</label>
                <label><input type="radio" checked={picker.mode === "nick"}
                              onChange={() => setPicker({ ...picker, mode: "nick", nickname: picker.nickname || myNickname })} /> 닉네임</label>
                {picker.mode === "nick" ? (
                  <input className="skill-nick-input" value={picker.nickname} maxLength={20}
                         placeholder="닉네임(2~20자)" onChange={(e) => setPicker({ ...picker, nickname: e.target.value })} />
                ) : null}
              </div>
              {picker.mode === "nick" ? (
                <p className="skill-hint">닉네임은 계정당 하나이고 다른 사람과 겹칠 수 없습니다.</p>
              ) : null}
            </div>
            <footer className="sd-foot">
              <span className="sd-foot-spacer" />
              <button type="button" className="sb-btn sb-btn--ghost" onClick={closeModal}>닫기</button>
              <button type="button" className="sb-btn sb-btn--primary" disabled={busy || !picker.skillId ||
                (picker.mode === "nick" && (picker.nickname || "").trim().length < 2)} onClick={doShare}>
                <span className="material-symbols-outlined">ios_share</span>{busy ? "공유 중…" : "공유하기"}
              </button>
            </footer>
          </div>
        </div>,
        document.body,
      ) : null}

      {shareDone ? (
        <SkillAskModal icon="check_circle" tone="ok" title="공유했습니다"
                       cancelLabel="닫기" confirmLabel="보러 가기" confirmIcon="arrow_forward"
                       onCancel={closeModal}
                       onConfirm={() => { const id = shareDone.id; setShareDone(null); onGoShared?.(id); }}>
          <strong>'{shareDone.name}'</strong><br />스킬 공유 탭에서 보시겠어요?
        </SkillAskModal>
      ) : null}
    </div>
  );
}

/** 스킬북 — 공용 스킬(모두에게 보임, 읽기 전용)과 내 개인 스킬(나만 보임)을 보는 곳.
 *
 *  개인 스킬은 여기서 **보고·고치고·지운다.** 새로 만드는 버튼은 일부러 없다 — 처음 만드는
 *  길은 대화뿐이다(에이전트가 실제로 한 절차를 바탕으로 초안을 쓰고 카드에서 저장).
 *  빈 칸에서 절차를 처음부터 쓰기는 어렵고, 실제로 돌아간 절차가 더 믿을 만하다.
 *
 *  "AI 로 수정" 은 고친 **초안만** 받아 편집기에 채운다. 저장은 사용자가 [저장] 을 눌러야
 *  된다 — 서버의 /revise 는 아무것도 저장하지 않는다.
 *
 *  공용 스킬은 관리자가 저장소에서 고친다. 여기서 고치는 길이 없다(서버에도 없다).
 */
function SkillbookPage({ token, focusId, onClose, model }) {
  const [data, setData] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [tab, setTab] = useState("public");   // 처음 열면 공용 스킬(첫 탭)
  const [sel, setSel] = useState(null);           // {kind: "personal"|"public", key}
  const [detail, setDetail] = useState(null);
  const [detailError, setDetailError] = useState("");
  const [mode, setMode] = useState("view");       // view | edit | ai
  const [form, setForm] = useState({ name: "", description: "", body: "" });
  const [creating, setCreating] = useState(null);  // 새 스킬 쓰는 중이면 {folder}, 아니면 null
  const [moreOpen, setMoreOpen] = useState(false); // 상세의 [⋯] 메뉴(삭제)
  const moreRef = useRef(null);
  useEffect(() => { setCreating(null); }, [tab]);
  const [aiText, setAiText] = useState("");
  const [aiNote, setAiNote] = useState("");
  const [aiElapsed, setAiElapsed] = useState(0);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [editPreview, setEditPreview] = useState(false);   // 수정 화면 본문 — 편집 | 미리보기
  // 삭제 확인 창 — {kind: "skill"} 또는 {kind: "folder", path}
  const [confirmDelete, setConfirmDelete] = useState(null);
  const [query, setQuery] = useState("");
  // 펼친 공용 스킬 폴더. "" = 분류 없이 바로 있는 스킬 — 처음엔 그것만 펼쳐 둔다.
  const [openFolders, setOpenFolders] = useState(() => new Set(["public:", "personal:"]));
  // 내 스킬 폴더 편집(VS Code 탐색기처럼 목록 안에서 바로) — {mode: "new", parent} | {mode: "rename", path}
  const [folderEdit, setFolderEdit] = useState(null);
  const [folderName, setFolderName] = useState("");
  const folderSubmitting = useRef(false);
  const [dropTarget, setDropTarget] = useState(null);   // 끌고 있는 스킬을 놓을 폴더 경로("" = Common)
  const [listError, setListError] = useState("");
  // 스킬 공유 탭으로 넘길 것 — 내 스킬 화면의 '공유하기'(shareIntent) / '공유 탭에서 보기'(sharedFocus)
  const [shareIntent, setShareIntent] = useState(null);
  const [sharedFocus, setSharedFocus] = useState(null);
  // 공유 중인 스킬을 고쳐 저장한 뒤 — 공유본도 바꿀지 묻는다 {sharedId, name}
  const [askRefresh, setAskRefresh] = useState(null);
  const [pageNotice, setPageNotice] = useState("");
  const myShares = data?.my_shares || {};

  const reload = useCallback(async () => {
    try {
      const res = await api(token, "/api/skills");
      setData(res);
      setLoadError("");
      return res;
    } catch (e) {
      setLoadError(e.message || "스킬북을 불러오지 못했습니다.");
      return null;
    }
  }, [token]);

  useEffect(() => { reload(); }, [reload]);

  // 초안 카드의 "스킬북에서 보기" 로 들어오면 그 스킬을 바로 연다.
  useEffect(() => {
    if (focusId) { setTab("personal"); setSel({ kind: "personal", key: focusId }); }
  }, [focusId]);

  useEffect(() => {
    if (!sel) { setDetail(null); return undefined; }
    let alive = true;
    setDetail(null);
    setDetailError("");
    setMode("view");
    setAiNote("");
    setActionError("");
    const path = sel.kind === "personal"
      ? `/api/skills/personal/${encodeURIComponent(sel.key)}`
      : `/api/skills/public/${encodeURIComponent(sel.key)}`;
    api(token, path).then((res) => {
      if (alive) setDetail(res.skill);
    }).catch((e) => {
      if (alive) setDetailError(e.status === 404 ? "스킬을 찾을 수 없습니다(지워졌을 수 있습니다)." : (e.message || "불러오지 못했습니다."));
    });
    return () => { alive = false; };
  }, [sel, token]);

  const personal = data?.personal || [];
  const publicSkills = data?.public || [];
  const isPersonal = sel?.kind === "personal";
  const categoryDesc = data?.public_categories || {};

  // 검색 — 이름·설명·분류에서 찾는다. 공용 스킬이 수십 개라 폴더만으로는 찾기 힘들다.
  const q = query.trim().toLowerCase();
  const matches = (sk) => !q || [sk.name, sk.description, sk.category, sk.folder].some((v) => (v || "").toLowerCase().includes(q));
  const list = (tab === "personal" ? personal : publicSkills).filter(matches);
  const personalFolderList = data?.personal_folders || [];

  // 폴더 — 공용은 파일의 분류 폴더 그대로(.hermes/skills/<분류>/<하위분류>/<스킬>/),
  // 내 스킬은 스킬북에서 만든 폴더(빈 폴더 포함). 위 폴더 아래 하위 폴더 한 단계까지.
  // 폴더 없는 스킬은 맨 위 "Common" 에.
  const folderOf = (sk) => (tab === "personal" ? sk.folder : sk.category) || "";
  const folders = useMemo(() => {
    const top = new Map();
    const ensure = (head, sub) => {
      if (!top.has(head)) top.set(head, { skills: [], subs: new Map() });
      const g = top.get(head);
      if (sub && !g.subs.has(sub)) g.subs.set(sub, []);
      return g;
    };
    // 내 스킬은 빈 폴더도 보인다(새 폴더를 만들고 끌어다 넣는다). 검색 중에는 찾은 것만.
    if (tab === "personal" && !q) {
      ensure("");
      for (const path of personalFolderList) {
        const [h, ...r] = path.split("/");
        ensure(h, r.join("/"));
      }
    }
    for (const sk of list) {
      const [head = "", ...rest] = folderOf(sk).split("/");
      const sub = rest.join("/");
      const g = ensure(head, sub);
      (sub ? g.subs.get(sub) : g.skills).push(sk);
    }
    return [...top.entries()].sort(([a], [b]) => (a === "" ? -1 : b === "" ? 1 : a.localeCompare(b)));
  }, [list, tab, personalFolderList, q]);   // eslint-disable-line react-hooks/exhaustive-deps
  // 폴더가 하나도 없으면 폴더 머리 없이 바로 늘어놓는다.
  const flat = tab === "personal"
    ? !personalFolderList.length && !(folderEdit?.mode === "new")
    : folders.length <= 1 && (folders[0]?.[0] ?? "") === "";

  const folderKey = (head) => `${tab}:${head}`;
  const openFolder = (head) => setOpenFolders((prev) => new Set(prev).add(`personal:${head}`));
  const toggleFolder = (head) => setOpenFolders((prev) => {
    const key = folderKey(head);
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  // ── 내 스킬 폴더: 만들기·이름 바꾸기·지우기·끌어다 놓기 ────────────────────
  const startFolder = (edit) => {
    setFolderEdit(edit);
    setFolderName(edit.mode === "rename" ? edit.path.split("/").pop() : "");
    setListError("");
    if (edit.mode === "new" && edit.parent) openFolder(edit.parent);
  };

  const submitFolder = async () => {
    // Enter 와 blur 가 겹쳐 두 번 오는 것을 막는다.
    if (!folderEdit || folderSubmitting.current) return;
    const name = folderName.trim();
    if (!name || name.includes("/")) {
      if (name.includes("/")) setListError("폴더 이름에 / 는 쓸 수 없습니다.");
      setFolderEdit(null);
      return;
    }
    folderSubmitting.current = true;
    try {
      if (folderEdit.mode === "new") {
        const path = folderEdit.parent ? `${folderEdit.parent}/${name}` : name;
        await api(token, "/api/skills/folders", { method: "POST", body: JSON.stringify({ path }) });
        openFolder(path.split("/")[0]);
      } else {
        const parent = folderEdit.path.split("/").slice(0, -1).join("/");
        const newPath = parent ? `${parent}/${name}` : name;
        if (newPath !== folderEdit.path) {
          await api(token, "/api/skills/folders", {
            method: "PATCH", body: JSON.stringify({ path: folderEdit.path, new_path: newPath }),
          });
          if (!parent) openFolder(newPath);
        }
      }
      setFolderEdit(null);
      setListError("");
      await reload();
      if (sel?.kind === "personal") setSel({ ...sel });   // 보고 있던 스킬의 폴더 표시를 새로
    } catch (e) {
      setListError(e.message || "폴더를 저장하지 못했습니다.");
    } finally {
      folderSubmitting.current = false;
    }
  };

  const deleteFolder = async (path) => {
    setListError("");
    try {
      await api(token, `/api/skills/folders?path=${encodeURIComponent(path)}`, { method: "DELETE" });
      await reload();
      if (sel?.kind === "personal") setSel({ ...sel });
    } catch (e) {
      setListError(e.message || "폴더를 지우지 못했습니다.");
    }
  };

  const moveSkill = async (skillId, path) => {
    const sk = personal.find((x) => x.id === skillId);
    if (!sk || (sk.folder || "") === path) return;
    setListError("");
    try {
      const res = await api(token, `/api/skills/personal/${skillId}/folder`, {
        method: "PATCH", body: JSON.stringify({ path }),
      });
      if (path) openFolder(path.split("/")[0]);
      await reload();
      if (sel?.kind === "personal" && sel.key === skillId) setDetail(res.skill);
    } catch (e) {
      setListError(e.message || "옮기지 못했습니다.");
    }
  };

  const SKILL_MIME = "application/x-wave-skill";
  const dropProps = (path) => (tab !== "personal" || q ? {} : {
    onDragOver: (e) => {
      if (!e.dataTransfer.types.includes(SKILL_MIME)) return;
      e.preventDefault();
      e.stopPropagation();          // 하위 폴더에 놓을 때 위 폴더가 가로채지 않게
      e.dataTransfer.dropEffect = "move";
      if (dropTarget !== path) setDropTarget(path);
    },
    onDrop: (e) => {
      const id = e.dataTransfer.getData(SKILL_MIME);
      if (!id) return;
      e.preventDefault();
      e.stopPropagation();
      setDropTarget(null);
      moveSkill(id, path);
    },
  });

  const folderInput = (
    <input className="skill-folder-input" autoFocus value={folderName} maxLength={30}
           placeholder="폴더 이름 (Enter)"
           onChange={(e) => setFolderName(e.target.value)}
           onKeyDown={(e) => {
             if (e.key === "Enter") { e.preventDefault(); submitFolder(); }
             if (e.key === "Escape") setFolderEdit(null);
           }}
           onBlur={submitFolder} />
  );

  const folderActions = (path, canAddSub) => (tab !== "personal" || !path ? null : (
    <span className="skill-folder-actions">
      {canAddSub ? (
        <button type="button" title="하위 폴더 만들기" onClick={() => startFolder({ mode: "new", parent: path })}>
          <span className="material-symbols-outlined">create_new_folder</span>
        </button>
      ) : null}
      <button type="button" title="이름 바꾸기" onClick={() => startFolder({ mode: "rename", path })}>
        <span className="material-symbols-outlined">edit</span>
      </button>
      <button type="button" title="폴더 지우기(안의 스킬은 위로 옮겨집니다)"
              onClick={() => setConfirmDelete({ kind: "folder", path })}>
        <span className="material-symbols-outlined">delete</span>
      </button>
    </span>
  ));

  const renderItem = (sk) => {
    const key = tab === "personal" ? sk.id : sk.name;
    const active = sel && sel.kind === tab && sel.key === key;
    const draggable = tab === "personal" && !q;
    return (
      <button key={key} type="button" className={active ? "skill-item active" : "skill-item"}
              onClick={() => { setCreating(null); setSel({ kind: tab, key }); }}
              draggable={draggable}
              onDragStart={draggable ? (e) => {
                e.dataTransfer.setData(SKILL_MIME, sk.id);
                e.dataTransfer.effectAllowed = "move";
              } : undefined}
              onDragEnd={draggable ? () => setDropTarget(null) : undefined}>
        <span className="skill-item-name">{sk.name}</span>
        <span className="skill-item-desc">{sk.description}</span>
        {sk.updated_at ? <span className="skill-item-date">{formatDate(sk.updated_at)} 수정</span> : null}
      </button>
    );
  };

  const startEdit = (initial) => {
    setForm(initial || { name: detail.name, description: detail.description, body: detail.body });
    setEditPreview(false);
    setActionError("");
    setMode("edit");
  };

  // AI 수정안은 처음부터 바뀐 상태다(저장해야 반영) — 원본과 비교한다.
  const editDirty = !!detail && (form.name !== detail.name || form.description !== detail.description
    || form.body !== detail.body);

  const saveEdit = async () => {
    if (busy || !editDirty) return;
    setBusy(true);
    setActionError("");
    try {
      const res = await api(token, `/api/skills/personal/${detail.id}`, {
        method: "PUT", body: JSON.stringify(form),
      });
      setDetail(res.skill);
      setMode("view");
      setAiNote("");
      reload();
      if (myShares[res.skill.id]) setAskRefresh({ sharedId: myShares[res.skill.id], name: res.skill.name });
    } catch (e) {
      setActionError(e.message || "저장하지 못했습니다.");
    } finally {
      setBusy(false);
    }
  };

  // 새 스킬 — 수정과 같은 편집기를 빈 칸으로 연다. 고른 스킬이 있으면 그 폴더에 만든다.
  const startNew = () => {
    setForm({ name: "", description: "", body: "" });
    setEditPreview(false);
    setActionError("");
    setAiNote("");
    setCreating({ folder: (sel?.kind === "personal" && detail?.folder) || "" });
  };
  const newReady = !!(form.name.trim() && form.description.trim() && form.body.trim());
  const newTouched = !!(form.name || form.description || form.body);

  const saveNew = async () => {
    if (busy || !newReady || !creating) return;
    setBusy(true);
    setActionError("");
    try {
      const res = await api(token, "/api/skills/personal", {
        method: "POST", body: JSON.stringify({ ...form, folder: creating.folder }),
      });
      setCreating(null);
      setMode("view");
      setSel({ kind: "personal", key: res.skill.id });
      reload();
    } catch (e) {
      setActionError(e.message || "저장하지 못했습니다.");
    } finally {
      setBusy(false);
    }
  };

  const refreshShared = async () => {
    if (busy || !askRefresh) return;
    setBusy(true);
    try {
      await api(token, `/api/skills/shared/${askRefresh.sharedId}`, { method: "PUT" });
      setPageNotice("공유본도 지금 내용으로 업데이트했습니다.");
    } catch (e) {
      setActionError(e.message || "공유본을 업데이트하지 못했습니다.");
    } finally {
      setAskRefresh(null);
      setBusy(false);
    }
  };

  useEffect(() => {
    if (!pageNotice) return undefined;
    const t = setTimeout(() => setPageNotice(""), 4000);
    return () => clearTimeout(t);
  }, [pageNotice]);
  useEffect(() => { setPageNotice(""); setAskRefresh(null); setMoreOpen(false); }, [sel]);
  // [⋯] 메뉴 — 바깥을 누르거나 Esc 면 닫는다
  useEffect(() => {
    if (!moreOpen) return undefined;
    const onDown = (e) => { if (moreRef.current && !moreRef.current.contains(e.target)) setMoreOpen(false); };
    const onKey = (e) => { if (e.key === "Escape") setMoreOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [moreOpen]);

  const askAi = async () => {
    if (busy || !aiText.trim()) return;
    setBusy(true);
    setActionError("");
    setAiElapsed(0);
    const started = Date.now();
    const tick = setInterval(() => setAiElapsed(Math.floor((Date.now() - started) / 1000)), 1000);
    try {
      const res = await api(token, `/api/skills/personal/${detail.id}/revise`, {
        method: "POST",
        body: JSON.stringify({ instruction: aiText, model }),
      });
      setAiNote(res.draft.summary || "AI 가 고친 초안입니다.");
      startEdit({ name: res.draft.name, description: res.draft.description, body: res.draft.body });
    } catch (e) {
      setActionError(e.message || "AI 수정에 실패했습니다.");
    } finally {
      clearInterval(tick);
      setBusy(false);
    }
  };

  const doDelete = async () => {
    const target = confirmDelete;
    setConfirmDelete(null);
    if (target?.kind === "folder") { deleteFolder(target.path); return; }
    setBusy(true);
    setActionError("");
    try {
      await api(token, `/api/skills/personal/${detail.id}`, { method: "DELETE" });
      setSel(null);
      reload();
    } catch (e) {
      setActionError(e.message || "삭제하지 못했습니다.");
    } finally {
      setBusy(false);
    }
  };

  const editorJSX = (
            <div className="skill-form se"
                 onKeyDown={(e) => {
                   if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); (creating ? saveNew : saveEdit)(); }
                 }}>
              <div className="se-head">
                <div className="se-head-main">
                  <span className="se-eyebrow">
                    <span className="material-symbols-outlined">{creating ? "note_add" : aiNote ? "auto_awesome" : "edit"}</span>
                    {creating ? `새 스킬${creating.folder ? ` · ${creating.folder}` : ""}` : aiNote ? "AI 수정안 검토" : "스킬 수정"}
                  </span>
                  {creating ? <span className="se-help se-head-hint">직접 쓴 스킬은 원하는대로 동작하지 않을 수 있습니다.</span> : null}
                  {(creating ? newTouched : editDirty) ? <span className="se-dirty">저장 안 됨</span> : null}
                </div>
                <div className="se-actions">
                  <button type="button" className="sb-btn sb-btn--ghost"
                          onClick={() => { setCreating(null); setMode("view"); setAiNote(""); setActionError(""); }}>취소</button>
                  <button type="button" className="sb-btn sb-btn--primary" onClick={creating ? saveNew : saveEdit}
                          disabled={busy || !(creating ? newReady : editDirty)}
                          title={creating && !newReady ? "이름·설명·본문을 모두 채우면 저장할 수 있습니다" : "Ctrl+S"}>
                    <span className="material-symbols-outlined">check</span>{busy ? "저장 중…" : "저장"}
                  </button>
                </div>
              </div>
              {aiNote ? (
                <p className="skill-ai-note">
                  <span className="material-symbols-outlined">auto_awesome</span>
                  <span><strong>AI 수정안</strong> — {aiNote.replace(/[.。]\s*$/, "")}. 확인하고 [저장] 을 눌러야 바뀝니다.</span>
                </p>
              ) : null}
              {actionError ? (
                <p className="mail-error"><span className="material-symbols-outlined">error</span>{actionError}</p>
              ) : null}
              <label className="se-field">
                <span className="se-label">이름</span>
                <input className="se-name" value={form.name} maxLength={64} autoFocus={!!creating}
                       placeholder={creating ? "예: 주간 부적합 현황 정리" : undefined}
                       onChange={(e) => setForm({ ...form, name: e.target.value })} />
              </label>
              <label className="se-field">
                <span className="se-label">설명<span className="se-count">{form.description.length}/300</span></span>
                <input value={form.description} maxLength={300}
                       placeholder={creating ? "예: 주간 부적합 현황을 라인별로 정리해 메일로 보낼 때" : undefined}
                       onChange={(e) => setForm({ ...form, description: e.target.value })} />
                <span className="se-help">언제 쓰는 스킬인지 한 줄로. 에이전트는 이 문장을 보고 스킬을 엽니다.</span>
              </label>
              <section className="sd-file se-file">
                <div className="sd-file-bar">
                  <span className="material-symbols-outlined">description</span>
                  <span className="sd-file-name">SKILL.md</span>
                  <span className="se-seg" role="tablist">
                    <button type="button" role="tab" aria-selected={!editPreview}
                            className={editPreview ? "" : "active"} onClick={() => setEditPreview(false)}>편집</button>
                    <button type="button" role="tab" aria-selected={editPreview}
                            className={editPreview ? "active" : ""} onClick={() => setEditPreview(true)}>미리보기</button>
                  </span>
                  <span className="sd-file-lines">{form.body.split("\n").length}줄</span>
                </div>
                {editPreview ? (
                  <div className="skill-body sd-file-body"><MarkdownContent content={form.body} style={NO_TOP_MARGIN} /></div>
                ) : (
                  <textarea className="se-textarea" value={form.body} rows={18} spellCheck={false}
                            placeholder={creating ? NEW_SKILL_BODY_HINT : undefined}
                            onChange={(e) => setForm({ ...form, body: e.target.value })} />
                )}
              </section>
            </div>
  );

  return (
    <div className="skillbook">
      <div className="skillbook-hero">
        <div className="skillbook-hero-mark">
          <span className="material-symbols-outlined">local_library</span>
        </div>
        <div className="skillbook-hero-text">
          <span className="skillbook-eyebrow">Skill Book</span>
          <h2>스킬북</h2>
          <p>에이전트가 따라 하는 업무 절차입니다. 질문이 스킬 설명과 맞으면 에이전트가 그 절차대로 진행합니다.
            <br />내 스킬은 대화에서 <em>"이 절차를 내 스킬로 저장해줘"</em> 라고 하면 만들 수 있습니다.</p>
        </div>
        <button type="button" className="secondary-button skillbook-back" onClick={onClose}>
          <span className="material-symbols-outlined">arrow_back</span>
          대화로
        </button>
      </div>

      <div className="skillbook-tabs" role="tablist">
        {[["public", "공용 스킬", publicSkills.length], ["personal", "내 스킬", personal.length],
          ["shared", "스킬 공유", null]].map(([k, label, n]) => (
          <button key={k} type="button" role="tab" aria-selected={tab === k}
                  className={tab === k ? "skillbook-tab active" : "skillbook-tab"}
                  onClick={() => { setTab(k); setSel(null); setShareIntent(null); setSharedFocus(null); }}>
            {k === "shared" ? <span className="material-symbols-outlined skillbook-tab-icon">diversity_3</span> : null}
            {label}{n === null ? null : <span className="skillbook-count">{data ? n : "·"}</span>}
          </button>
        ))}
      </div>

      {loadError ? (
        <p className="mail-error"><span className="material-symbols-outlined">error</span>{loadError}</p>
      ) : null}

      {tab === "shared" ? (
        <SharedSkillsPanel token={token} personal={personal} shareIntent={shareIntent} focusId={sharedFocus}
                           onSharedChange={reload}
                           onImported={async (skillId) => {
                             await reload();
                             if (skillId) { setTab("personal"); setSel({ kind: "personal", key: skillId }); }
                           }} />
      ) : (
      <>
      {/* 내 스킬에서 연 공유 팝업 — 탭은 그대로, 팝업만 */}
      {shareIntent || sharedFocus ? (
        <SharedSkillsPanel token={token} personal={personal} shareIntent={shareIntent} focusId={sharedFocus}
                           modalOnly onSharedChange={reload}
                           onClose={() => { setShareIntent(null); setSharedFocus(null); }}
                           onGoShared={(id) => { setShareIntent(null); setSharedFocus(id); setTab("shared"); }} />
      ) : null}
      <div className="skillbook-grid">
        <div className="skill-list">
          <label className="skill-search">
            <span className="material-symbols-outlined">search</span>
            <input value={query} placeholder="이름·설명으로 찾기" onChange={(e) => setQuery(e.target.value)} />
            {query ? (
              <button type="button" aria-label="지우기" onClick={() => setQuery("")}>
                <span className="material-symbols-outlined">close</span>
              </button>
            ) : null}
          </label>
          <div className="skill-list-bar">
            {tab === "personal" ? (
              <p className="skill-list-note">
                <span className="material-symbols-outlined">lock</span>
                나만 보입니다{data ? ` · ${personal.length}/${data.personal_limit}` : ""}
              </p>
            ) : (
              <p className="skill-list-note">
                <span className="material-symbols-outlined">groups</span>
                모두에게 보입니다 · 읽기 전용
              </p>
            )}
            {tab === "personal" ? (
              <span className="skill-list-actions">
                <button type="button" className="skill-icon-btn" onClick={startNew} disabled={!!creating}
                        title="새 스킬" aria-label="새 스킬">
                  <span className="material-symbols-outlined">note_add</span>
                </button>
                <button type="button" className="skill-icon-btn" title="새 폴더"
                        onClick={() => startFolder({ mode: "new", parent: "" })}>
                  <span className="material-symbols-outlined">create_new_folder</span>
                </button>
              </span>
            ) : null}
          </div>
          {listError ? (
            <p className="mail-error"><span className="material-symbols-outlined">error</span>{listError}</p>
          ) : null}
          {folderEdit?.mode === "new" && !folderEdit.parent ? (
            <div className="skill-folder-new">
              <span className="material-symbols-outlined">create_new_folder</span>
              {folderInput}
            </div>
          ) : null}
          {data && !q && !list.length && !(tab === "personal" && personalFolderList.length) ? (
            <div className="skill-empty">
              {tab === "personal" ? (
                <>
                  <strong>아직 개인 스킬이 없습니다</strong>
                  <span>대화에서 어떤 절차를 마친 뒤 <em>"이 절차를 내 스킬로 저장해줘"</em> 라고 하면
                    초안 카드가 뜹니다. 카드에서 [저장] 을 누르면 여기에 생깁니다.</span>
                </>
              ) : <span>공용 스킬이 없습니다.</span>}
            </div>
          ) : null}
          {data && q && !list.length ? (
            <div className="skill-empty"><span>'{query.trim()}' 에 맞는 스킬이 없습니다.</span></div>
          ) : null}
          {flat
            ? list.map(renderItem)
            : folders.map(([head, g]) => {
                // 검색 중에는 전부 펼친다 — 찾은 것이 접힌 폴더 안에 숨으면 안 된다.
                const open = !!q || openFolders.has(folderKey(head));
                const count = g.skills.length + [...g.subs.values()].reduce((n, v) => n + v.length, 0);
                const renaming = folderEdit?.mode === "rename" && folderEdit.path === head;
                return (
                  <div className={dropTarget === head ? "skill-folder is-drop" : "skill-folder"}
                       key={head || "_root"} {...dropProps(head)}>
                    <div className="skill-folder-row">
                      {renaming ? (
                        <div className="skill-folder-new">
                          <span className="material-symbols-outlined">folder</span>
                          {folderInput}
                        </div>
                      ) : (
                        <button type="button" className="skill-folder-head" onClick={() => toggleFolder(head)}
                                title={(tab === "public" && categoryDesc[head]) || undefined} aria-expanded={open}>
                          <span className="material-symbols-outlined">{open ? "folder_open" : "folder"}</span>
                          <span className="skill-folder-name">{head || "Common"}</span>
                          <span className="skillbook-count">{count}</span>
                          <span className="material-symbols-outlined skill-folder-chevron">{open ? "expand_less" : "expand_more"}</span>
                        </button>
                      )}
                      {renaming ? null : folderActions(head, true)}
                    </div>
                    {open ? (
                      <div className="skill-folder-body">
                        {/* head 가 "" 인 "Common" 과 맨 위 새 폴더(parent "")가 겹치지 않게 —
                            겹치면 입력칸이 둘 생겨 서로 포커스를 뺏고 빈 채로 닫혔다. */}
                        {folderEdit?.mode === "new" && folderEdit.parent && folderEdit.parent === head ? (
                          <div className="skill-folder-new skill-folder-new--sub">
                            <span className="material-symbols-outlined">subdirectory_arrow_right</span>
                            {folderInput}
                          </div>
                        ) : null}
                        {g.skills.map(renderItem)}
                        {[...g.subs.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([sub, items]) => {
                          const path = `${head}/${sub}`;
                          const subRenaming = folderEdit?.mode === "rename" && folderEdit.path === path;
                          return (
                            <div className={dropTarget === path ? "skill-subfolder is-drop" : "skill-subfolder"}
                                 key={sub} {...dropProps(path)}>
                              <div className="skill-folder-row">
                                {subRenaming ? (
                                  <div className="skill-folder-new skill-folder-new--sub">
                                    <span className="material-symbols-outlined">subdirectory_arrow_right</span>
                                    {folderInput}
                                  </div>
                                ) : (
                                  <div className="skill-subfolder-head"
                                       title={(tab === "public" && categoryDesc[path]) || undefined}>
                                    <span className="material-symbols-outlined">subdirectory_arrow_right</span>
                                    {sub}<span className="skillbook-count">{items.length}</span>
                                  </div>
                                )}
                                {subRenaming ? null : folderActions(path, false)}
                              </div>
                              {items.map(renderItem)}
                              {tab === "personal" && !items.length && !q ? (
                                <p className="skill-folder-empty">비어 있음 — 스킬을 끌어다 놓으세요</p>
                              ) : null}
                            </div>
                          );
                        })}
                        {tab === "personal" && !count && !g.subs.size && !q ? (
                          <p className="skill-folder-empty">비어 있음 — 스킬을 끌어다 놓으세요</p>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                );
              })}
        </div>

        <div className="skill-detail">
          {creating ? editorJSX : !sel ? (
            <div className="skill-detail-empty">
              <span className="material-symbols-outlined">local_library</span>
              왼쪽에서 스킬을 고르세요.
            </div>
          ) : detailError ? (
            <p className="mail-error"><span className="material-symbols-outlined">error</span>{detailError}</p>
          ) : !detail ? (
            <div className="skill-detail-empty">불러오는 중…</div>
          ) : mode === "edit" ? (
            editorJSX
          ) : (
            <>
              {/* 시안 R05 — 제목·설명·메타·알약 아래에 동작 버튼, 그 아래가 구분선 */}
              <div className="sd-headblock">
                <div className="skill-detail-head sd-page-head">
                  <div className="sd-head-main">
                    <h2 className="sd-title">{detail.name}</h2>
                    <p className="sd-desc">{detail.description}</p>
                    {detail.updated_at ? <p className="sd-meta"><span>마지막 수정 {formatDate(detail.updated_at)}</span></p> : null}
                  </div>
                  <div className="skill-chips">
                    {(isPersonal ? detail.folder : publicSkills.find((x) => x.name === detail.name)?.category) ? (
                      <span className="skill-chip skill-chip--folder">
                        <span className="material-symbols-outlined">folder</span>
                        {isPersonal ? detail.folder : publicSkills.find((x) => x.name === detail.name)?.category}
                      </span>
                    ) : null}
                    {isPersonal && detail.source_shared_id ? <span className="skill-chip">공유에서 가져옴</span> : null}
                    {/* 공개 범위는 하나만 — 공유 중이면 "나만 보임" 과 맞지 않는다 */}
                    {isPersonal && myShares[detail.id]
                      ? <span className="skill-chip skill-chip--shared">공유 중</span>
                      : <span className="skill-chip">{isPersonal ? "나만 보임" : "공용 · 읽기 전용"}</span>}
                  </div>
                </div>
                {isPersonal ? (
                  <div className="sd-actions">
                    <button type="button" aria-pressed={mode === "ai"}
                            className={mode === "ai" ? "sb-btn sb-btn--primary is-on" : "sb-btn sb-btn--primary"}
                            onClick={() => { setMode(mode === "ai" ? "view" : "ai"); setActionError(""); }}>
                      <span className="material-symbols-outlined">auto_awesome</span>AI 로 수정
                    </button>
                    <button type="button" className="sb-btn sb-btn--ghost" onClick={() => startEdit()}>
                      <span className="material-symbols-outlined">edit</span>직접 수정
                    </button>
                    {detail.source_shared_id ? null : myShares[detail.id] ? (
                      <button type="button" className="sb-btn sb-btn--ghost"
                              onClick={() => setSharedFocus(myShares[detail.id])}>
                        <span className="material-symbols-outlined">ios_share</span>공유 중 · 보기
                      </button>
                    ) : (
                      <button type="button" className="sb-btn sb-btn--ghost"
                              onClick={() => setShareIntent({ skillId: detail.id, at: Date.now() })}>
                        <span className="material-symbols-outlined">ios_share</span>공유하기
                      </button>
                    )}
                    {/* 더보기 — 삭제처럼 자주 안 쓰고 되돌릴 수 없는 동작은 한 번 더 열어야 보이게 */}
                    <div className="sd-more" ref={moreRef}>
                      <button type="button" className="sb-btn sb-btn--ghost sd-more-btn" aria-label="더보기"
                              title="더보기" aria-haspopup="menu" aria-expanded={moreOpen}
                              onClick={() => setMoreOpen((o) => !o)}>
                        <span className="material-symbols-outlined">more_horiz</span>
                      </button>
                      {moreOpen ? (
                        <div className="sd-more-menu" role="menu">
                          <button type="button" role="menuitem" className="sd-more-item is-danger"
                                  onClick={() => { setMoreOpen(false); setConfirmDelete({ kind: "skill" }); }}>
                            <span className="material-symbols-outlined">delete</span>삭제
                          </button>
                        </div>
                      ) : null}
                    </div>
                  </div>
                ) : null}
              </div>
              {isPersonal && mode === "ai" ? (
                <div className="skill-ai-box">
                  <textarea className="skill-textarea" rows={3} value={aiText} maxLength={2000} disabled={busy}
                            placeholder="무엇을 고칠지 적어 주세요. 예: 2단계 뒤에 SPC 등급 확인을 넣어줘 / 주의사항을 더 짧게"
                            onChange={(e) => setAiText(e.target.value)} />
                  <div className="mail-actions">
                    {busy ? (
                      // 모델에 따라 수십 초 걸린다 — 멈춘 것처럼 보이지 않게 도는 표시와 경과 시간을 둔다.
                      <span className="skill-ai-progress">
                        <span className="material-symbols-outlined skill-spin">progress_activity</span>
                        {model || "AI"} 가 수정안을 만들고 있습니다 · {aiElapsed}초
                      </span>
                    ) : (
                      <span className="skill-hint">초안만 만듭니다 — 저장 전에는 바뀌지 않습니다.</span>
                    )}
                    <button type="button" className="mail-send skill-ai-go" onClick={askAi} disabled={busy || !aiText.trim()}>
                      {busy ? <span className="material-symbols-outlined skill-spin">progress_activity</span> : null}
                      {busy ? "만드는 중…" : "초안 만들기"}
                    </button>
                  </div>
                </div>
              ) : null}
              {actionError ? (
                <p className="mail-error"><span className="material-symbols-outlined">error</span>{actionError}</p>
              ) : null}
              {pageNotice ? (
                <p className="skill-notice"><span className="material-symbols-outlined">check_circle</span>{pageNotice}</p>
              ) : null}
              <SkillFile body={detail.body} />
            </>
          )}
        </div>
      </div>
      </>
      )}

      {askRefresh ? (
        <SkillAskModal icon="sync" tone="info" title="공유본도 업데이트할까요?"
                       cancelLabel="나중에" confirmLabel="업데이트" confirmIcon="sync" busy={busy}
                       onCancel={() => setAskRefresh(null)} onConfirm={refreshShared}>
          <strong>'{askRefresh.name}'</strong><br />공유 중인 스킬입니다.<br />
          공유본은 저절로 바뀌지 않습니다.
        </SkillAskModal>
      ) : null}

      {confirmDelete && (confirmDelete.kind === "folder" || detail) ? createPortal(
        <div className="modal-backdrop" onClick={() => setConfirmDelete(null)}>
          {/* 공유 취소 확인(시안 R18)과 같은 창 */}
          <section className="wv-confirm" role="alertdialog" aria-modal="true"
                   aria-labelledby="del-title" aria-describedby="del-desc" onClick={(e) => e.stopPropagation()}>
            <div className="wv-confirm-icon">
              <span className="material-symbols-outlined">{confirmDelete.kind === "folder" ? "folder_delete" : "delete_forever"}</span>
            </div>
            {confirmDelete.kind === "folder" ? (
              <>
                <h3 id="del-title">'{confirmDelete.path}'<br />폴더를 삭제할까요?</h3>
                <p id="del-desc">안의 스킬은 지워지지 않고 위 폴더로 옮겨집니다.</p>
              </>
            ) : (
              <>
                <h3 id="del-title">'{detail.name}'<br />스킬을 삭제할까요?</h3>
                <p id="del-desc">삭제한 스킬은 복구할 수 없습니다.</p>
              </>
            )}
            <div className="wv-confirm-actions">
              <button type="button" className="wv-confirm-cancel" onClick={() => setConfirmDelete(null)}>아니요</button>
              <button type="button" className="wv-confirm-danger" onClick={doDelete}>삭제</button>
            </div>
          </section>
        </div>,
        document.body,
      ) : null}
    </div>
  );
}

// ── 입력창 `/` 목록 — 명령 · 공용 스킬 · 내 스킬 ─────────────────────────────────
// 맨 앞 `/` 에서만 뜬다. 고르면 `/이름 ` 이 채워지고, 서버가 보낼 때 스킬 본문을 붙인다
// (qai_utils/slash_skills.py). 띄어쓰기가 든 이름도 있어서 공백만으로 닫지 않는다 — 맞는 항목이
// 없어지거나, 고른 이름 뒤에 공백이 오면(질문을 쓰기 시작) 닫힌다.
const SLASH_GROUPS = [["command", "명령"], ["personal", "내 스킬"], ["public", "공용 스킬"]];
const SLASH_MAX = 30;

function slashMatches(items, value) {
  if (!value.startsWith("/") || value.includes("\n")) return [];
  const q = value.slice(1).toLowerCase();
  const qt = q.trim();
  // 고른 이름 뒤에 공백 — 질문을 쓰는 중이다
  if (q !== qt && items.some((it) => it.name.toLowerCase() === qt)) return [];
  const hits = items.filter((it) => !qt || it.name.toLowerCase().includes(qt)
    || (it.description || "").toLowerCase().includes(qt));
  const rank = (it) => (it.name.toLowerCase().startsWith(qt) ? 0 : it.name.toLowerCase().includes(qt) ? 1 : 2);
  const order = { command: 0, personal: 1, public: 2 };
  return hits.sort((a, b) => order[a.kind] - order[b.kind] || rank(a) - rank(b) || a.name.localeCompare(b.name))
    .slice(0, SLASH_MAX);
}

function SlashHighlight({ text, q }) {
  const i = q ? text.toLowerCase().indexOf(q.toLowerCase()) : -1;
  if (i < 0) return <>{text}</>;
  return <>{text.slice(0, i)}<b>{text.slice(i, i + q.length)}</b>{text.slice(i + q.length)}</>;
}

// 고른 칸(active)은 이 안에만 둔다 — App 에 두면 방향키를 꾹 누를 때 키 반복마다 화면 전체가
// 다시 그려져 칸이 끊겼다가 한 번에 건너뛴다. 입력창은 ref 의 move·pick 으로만 움직인다.
// 마우스는 mousemove 로만 따라간다 — mouseenter 는 목록이 스크롤돼 포인터 밑으로 칸이 지나갈 때도
// 와서, 방향키로 내려가던 칸을 마우스 위치로 되돌렸다.
const SlashMenu = forwardRef(function SlashMenu({ items, query, onPick }, ref) {
  const listRef = useRef(null);
  const [active, setActive] = useState(0);
  const n = items.length;
  const cur = Math.min(active, n - 1);
  useEffect(() => { setActive(0); }, [query]);
  useEffect(() => {
    listRef.current?.querySelector(`[data-idx="${cur}"]`)?.scrollIntoView({ block: "nearest" });
  }, [cur]);
  useImperativeHandle(ref, () => ({
    move: (d) => setActive((i) => (Math.min(i, n - 1) + d + n) % n),
    pick: () => items[cur] && onPick(items[cur]),
  }), [items, cur, n, onPick]);
  let idx = -1;
  return (
    <div className="slash-menu" role="listbox" aria-label="명령과 스킬" ref={listRef}>
      {SLASH_GROUPS.map(([kind, label]) => {
        const group = items.filter((it) => it.kind === kind);
        if (!group.length) return null;
        return (
          <div key={kind} className="slash-group">
            <div className="slash-group-label">{label}</div>
            {group.map((it) => {
              idx += 1;
              const my = idx;
              return (
                <button key={`${kind}:${it.name}`} type="button" role="option" data-idx={my}
                        aria-selected={my === cur} className={my === cur ? "slash-item active" : "slash-item"}
                        onMouseDown={(e) => e.preventDefault()} onMouseMove={() => { if (my !== cur) setActive(my); }}
                        onClick={() => onPick(it)}>
                  <span className="material-symbols-outlined">
                    {kind === "command" ? "bolt" : kind === "public" ? "menu_book" : "person"}
                  </span>
                  <span className="slash-item-text">
                    <span className="slash-item-name">/<SlashHighlight text={it.name} q={query} /></span>
                    {it.description ? <span className="slash-item-desc">{it.description}</span> : null}
                  </span>
                </button>
              );
            })}
          </div>
        );
      })}
      <div className="slash-foot">↑↓ 이동 · Enter 고르기 · Esc 닫기</div>
    </div>
  );
});

function DeleteConfirmModal({ threadTitle, onConfirm, onCancel }) {
  useEffect(() => {
    const handler = (e) => {
      if (e.key === "Enter") onConfirm();
      if (e.key === "Escape") onCancel();
    };
    document.addEventListener("keydown", handler);
    return () => document.removeEventListener("keydown", handler);
  }, [onConfirm, onCancel]);

  return createPortal(
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="delete-modal" onClick={(e) => e.stopPropagation()}>
        <div className="delete-modal-icon">
          <span className="material-symbols-outlined">delete_forever</span>
        </div>
        <h3 className="delete-modal-title">대화 삭제</h3>
        <p className="delete-modal-desc">
          <strong>'{threadTitle}'</strong><br />대화를 삭제할까요?<br />
          삭제된 대화는 복구할 수 없습니다.
        </p>
        <div className="delete-modal-actions">
          <button type="button" className="delete-modal-cancel" onClick={onCancel}>
            취소
          </button>
          <button type="button" className="delete-modal-confirm" onClick={onConfirm}>
            <span className="material-symbols-outlined">delete</span>
            삭제
          </button>
        </div>
      </div>
    </div>,
    document.body
  );
}

function LoginOverlay({ error, onRetry, retryLabel = "다시 로그인" }) {
  // 사용자는 로그인 화면을 보지 않고 사내 SSO로 자동 로그인된다.
  // 에러가 없으면 SSO 처리 중을 의미하므로 로딩 표시,
  // 권한 없음/만료 등 에러가 있으면 에러 메시지와 다시 로그인 버튼을 보여준다.
  return (
    <div className="login-overlay">
      <div className="login-card">
        <div className="login-header">
          <div className="login-mark">
            <WaveMark size={32} />
          </div>
          <h3>{BRAND}</h3>
        </div>
        {error ? (
          <>
            <div className="login-error login-error--blocking">{error}</div>
            {onRetry ? (
              <button type="button" className="login-retry" onClick={onRetry}>
                {retryLabel}
              </button>
            ) : null}
          </>
        ) : (
          <div className="login-loading">
            <span className="login-spinner" />
            <span>로그인 중입니다...</span>
          </div>
        )}
      </div>
    </div>
  );
}

export default function App() {
  const [session, setSession] = useState(initialState);
  const [loginError, setLoginError] = useState("");
  // 서버가 응답하지 않아 생긴 오류면 "다시 시도" 가 새로고침이어야 한다.
  // 권한 오류처럼 SSO 로 보내면, 서버가 안 받는 동안은 다시 같은 화면으로 돌아온다.
  const [loginUnreachable, setLoginUnreachable] = useState(false);
  const [composerValue, setComposerValue] = useState("");
  // 토큰이 있으면 api/me 완료 전까지 초기화 중으로 간주 (hero 화면 깜빡임 방지)
  const [initializing, setInitializing] = useState(() => !!localStorage.getItem("qai_token"));
  // 스레드별 스트리밍 상태: { [threadId]: { pendingUser, pendingStage } }
  const [streamingByThread, setStreamingByThread] = useState({});
  // 정지 요청이 서버에서 완전히 끝날 때까지 같은 스레드의 재전송을 막는다.
  // thread_id 기반 서버/MCP 상태는 한 번에 한 실행만 안전하게 소유할 수 있다.
  const [stoppingByThread, setStoppingByThread] = useState({});
  const abortControllersRef = useRef({});
  const ssoLogoutUrlRef = useRef("");
  const didInitAuthRef = useRef(false);
  const pendingUserRef = useRef(null);
  const lastUserRef = useRef(null);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  // 창을 반쯤으로 줄이면(701~1100px) 사이드바를 아이콘 모드로 접는다 — 펼친 채로 두면
  // 본문이 너무 좁아진다. 폭이 그 구간을 드나들 때만 바꾸므로, 그 안에서 사용자가 직접
  // 펼치거나 접은 것은 그대로 둔다. 700px 이하(휴대폰)는 styles.css 의 위아래 배치가 맡는다.
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    try { return window.matchMedia(MID_WIDTH_QUERY).matches; } catch { return false; }
  });
  useEffect(() => {
    let mq;
    try { mq = window.matchMedia(MID_WIDTH_QUERY); } catch { return undefined; }
    const onChange = (e) => setSidebarCollapsed(e.matches);
    mq.addEventListener?.("change", onChange);
    return () => mq.removeEventListener?.("change", onChange);
  }, []);
  const [selectedModel, setSelectedModel] = useState(() => {
    // 처음엔 저장된 값을 그대로 보여 준다(목록을 아직 모른다). /api/config 를 받으면 다시 고른다.
    try { return localStorage.getItem("qai_model") || FALLBACK_DEFAULT_MODEL; } catch { return FALLBACK_DEFAULT_MODEL; }
  });
  const [modelList, setModelList] = useState(FALLBACK_MODELS);
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const modelMenuRef = useRef(null);
  const composerRef = useRef(null);
  // 입력창 `/` 목록 — 처음 `/` 를 칠 때 /api/skills 를 받는다(30초 동안은 다시 안 받는다)
  const [slashItems, setSlashItems] = useState([]);
  const slashMenuRef = useRef(null);
  // 입력창에 붙인 이미지 — 캡처를 Ctrl+V 로 붙이거나 [+] 로 고른다. 질문과 함께 보내면 서버가 저장해
  // Hermes 에 경로로 넘긴다(qai_utils/chat_images.py, 규칙은 VOC 와 같다: 5장 · 장당 5MB).
  const [composerImages, setComposerImages] = useState([]);   // [{name, data_url}]
  const [composerImageError, setComposerImageError] = useState("");
  // 엑셀 붙여넣기 칩 — [{key, status: "uploading"|"ready"|"error", rows, cols, result_id?, error?}]
  const [composerTables, setComposerTables] = useState([]);
  const composerFileRef = useRef(null);
  // [+] 를 누르면 바로 파일 창이 아니라 첨부 메뉴가 먼저 뜬다 — 나중에 항목이 늘어날 자리다.
  const [attachMenuOpen, setAttachMenuOpen] = useState(false);
  const attachRef = useRef(null);
  useEffect(() => {
    if (!attachMenuOpen) return undefined;
    const onDown = (e) => { if (!attachRef.current?.contains(e.target)) setAttachMenuOpen(false); };
    const onKey = (e) => { if (e.key === "Escape") setAttachMenuOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [attachMenuOpen]);
  const [slashDismissed, setSlashDismissed] = useState(false);   // Esc 로 닫았다 — `/` 를 지울 때까지
  const slashLoadedAt = useRef(0);
  const [docOpen, setDocOpen] = useState(false);
  const [mcpGuideOpen, setMcpGuideOpen] = useState(false);
  const [vocOpen, setVocOpen] = useState(false);
  // 본문 자리에 무엇을 그리나 — 대화(chat) 또는 스킬북(skills). 대화를 고르거나 새로
  // 시작하면 대화로 돌아온다. skillFocus 는 초안 카드의 "스킬북에서 보기" 가 넘긴 스킬 id.
  const [view, setView] = useState("chat");
  const [skillFocus, setSkillFocus] = useState(null);
  const openSkillbook = useCallback((skillId = null) => {
    setSkillFocus(skillId);
    setView("skills");
  }, []);

  useEffect(() => {
    localStorage.setItem("qai_model", selectedModel);
  }, [selectedModel]);

  // streamingByThread의 최신값을 이벤트 핸들러(visibilitychange 등)에서 읽기 위한 ref
  const streamingByThreadRef = useRef({});
  useEffect(() => { streamingByThreadRef.current = streamingByThread; }, [streamingByThread]);
  // 같은 스레드에 재접속을 중복으로 걸지 않기 위한 가드
  const reattachingRef = useRef(new Set());

  // 끊겼거나 백그라운드에서 멎은 스트림에 다시 붙어 답변을 이어받는다.
  // 서버는 _active_sessions로 작업을 유지하고 stage 이벤트를 버퍼링하므로 중단 없이 재개된다.
  const reattachStream = async (threadId) => {
    if (!threadId || reattachingRef.current.has(threadId)) return;
    const token = localStorage.getItem("qai_token");
    if (!token) return;
    reattachingRef.current.add(threadId);
    try {
      let streaming = false;
      try {
        const st = await api(token, `/api/threads/${threadId}/messages/streaming`);
        streaming = !!st?.streaming;
      } catch { streaming = false; }

      if (!streaming) {
        // 서버 작업이 이미 끝났으면 최종 답변을 다시 불러와 반영한다.
        try {
          const data = await api(token, `/api/threads/${threadId}`);
          setSession((prev) => ({
            ...prev,
            activeThread: prev.activeThread?.id === threadId ? (data.thread || prev.activeThread) : prev.activeThread,
          }));
        } catch {}
        setStreamingByThread((prev) => { const next = { ...prev }; delete next[threadId]; return next; });
        return;
      }

      const ctrl = new AbortController();
      abortControllersRef.current[threadId] = ctrl;
      const response = await fetch(`/api/threads/${threadId}/messages/reconnect`, {
        headers: { "X-Session-Token": token },
        signal: ctrl.signal,
      });
      if (!response.ok || !response.body || !response.headers.get("content-type")?.includes("text/event-stream")) return;
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split("\n\n");
        buffer = blocks.pop() ?? "";
        for (const block of blocks) {
          if (!block.startsWith("data: ")) continue;
          let evt;
          try { evt = JSON.parse(block.slice(6)); } catch { continue; }
          if (evt.event === "stage") {
            setStreamingByThread((prev) => ({
              ...prev,
              [threadId]: { ...prev[threadId], pendingStage: { icon: evt.icon, label: evt.label } },
            }));
          } else if (evt.event === "reasoning") {
            setStreamingByThread((prev) => {
              const cur = prev[threadId] || {};
              const acc = (typeof cur.reasoning === "string" ? cur.reasoning : "") + (evt.delta || evt.text || "");
              return { ...prev, [threadId]: { ...cur, reasoning: acc } };
            });
          } else if (evt.event === "token") {
            setStreamingByThread((prev) => {
              const cur = prev[threadId] || {};
              return { ...prev, [threadId]: { ...cur, answer: (cur.answer || "") + (evt.delta || "") } };
            });
          } else if (evt.event === "answer_reset") {
            // 툴 직전까지의 중간 말은 서버가 추론(reasoning)으로 옮겼다 — 해석 칸에는 최종 답변만.
            setStreamingByThread((prev) => {
              const cur = prev[threadId] || {};
              return { ...prev, [threadId]: { ...cur, answer: "" } };
            });
          } else if (evt.event === "artifact") {
            // id 슬롯에 병합 — 한 답변에 툴이 여러 번 불리면 카드도 여러 장이 된다.
            setStreamingByThread((prev) => {
              const cur = prev[threadId] || {};
              return { ...prev, [threadId]: { ...cur, artifacts: mergeArtifact(cur.artifacts, evt.artifact) } };
            });
          } else if (evt.event === "done") {
            setSession((prev) => ({
              ...prev,
              threads: evt.threads || prev.threads,
              activeThread: prev.activeThread?.id === threadId ? (evt.thread || prev.activeThread) : prev.activeThread,
            }));
            setStreamingByThread((prev) => { const next = { ...prev }; delete next[threadId]; return next; });
          }
        }
      }
    } catch {
      // 재접속 실패는 조용히 넘긴다(다음 visibility 복귀나 상호작용에서 재시도).
    } finally {
      reattachingRef.current.delete(threadId);
    }
  };

  // 탭을 백그라운드로 내리면 브라우저가 열린 스트림을 멈춰(throttling) 연결이 끊길 수 있다.
  // 다시 앞으로 돌아온 순간, 아직 서버에서 스트리밍 중인 스레드에 재접속한다.
  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      for (const id of Object.keys(streamingByThreadRef.current || {})) {
        reattachStream(id);
      }
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!modelMenuOpen) return undefined;
    const handler = (e) => {
      if (modelMenuRef.current && !modelMenuRef.current.contains(e.target)) setModelMenuOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [modelMenuOpen]);

  const userMenuRef = useRef(null);

  useEffect(() => {
    const handleClickOutside = (e) => {
      if (userMenuRef.current && !userMenuRef.current.contains(e.target)) {
        setUserMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  const messages = session.activeThread?.messages || [];

  // 질문·답변 쌍으로 묶는다. **useMemo 가 핵심이다** — JSX 안에서 매번 만들면
  // pair 객체가 렌더마다 새 값이라 MessagePair 의 memo 가 통째로 무의미해진다
  // (스트리밍 토큰 하나당 지난 답변 전부가 다시 그려졌다).
  const messagePairs = useMemo(() => {
    const out = [];
    for (let i = 0; i < messages.length; i++) {
      if (messages[i].role === "user") {
        const assistant = messages[i + 1]?.role === "assistant" ? messages[i + 1] : null;
        out.push({ user: messages[i], assistant, userIdx: i });
        if (assistant) i++;
      }
    }
    return out;
  }, [messages]);

  // 현재 활성 스레드의 스트리밍 상태 파생
  const activeThreadId = session.activeThread?.id ?? null;
  const activeStreaming = activeThreadId ? (streamingByThread[activeThreadId] ?? null) : null;
  const isStreaming = !!activeStreaming;
  const isStopping = activeThreadId ? !!stoppingByThread[activeThreadId] : false;
  const pendingUser = activeStreaming?.pendingUser ?? null;
  const pendingStage = activeStreaming?.pendingStage ?? null;
  const pendingReasoning = activeStreaming?.reasoning ?? null;
  // 해석 칸은 지금 말이 ANSWER_HOLD_CHARS 를 넘어야 보여 준다. 툴 직전의 중간 말
  // ("조회해 보겠습니다.")은 대개 한 줄이라, 여기 안 걸리고 툴이 시작될 때 서버가
  // 추론으로 옮긴다(answer_reset) — 해석 칸에 떴다 사라지는 깜빡임이 없다. 최종
  // 답변은 이만큼 쌓인 뒤부터 실시간으로 흐른다. 같은 말 안에서는 길이가 줄지 않으니
  // 한 번 보이면 계속 보인다. 이보다 짧은 답변은 done 에서 저장본으로 나타난다.
  const pendingAnswerRaw = activeStreaming?.answer ?? "";
  const pendingAnswer = pendingAnswerRaw.length >= ANSWER_HOLD_CHARS ? pendingAnswerRaw : "";
  // 스트리밍 중 도착한 결과 카드들(툴 호출 순서). 완료되면 done payload 의 artifacts[] 로 대체된다.
  const pendingArtifacts = activeStreaming?.artifacts ?? null;
  const hasPendingResult = !!pendingArtifacts?.length;
  // 에이전트가 답을 기다리는 되묻기 — 있으면 입력창의 말이 새 질문이 아니라 그 답이 된다.
  const pendingClarify = (pendingArtifacts || []).find((a) => a?.clarify?.status === "pending")?.clarify ?? null;

  // setSession 만 쓰므로 의존성이 없다 — 한 번 만들고 고정한다. 이 함수가 매 렌더
  // 새로 만들어지면 이걸 deps 로 쓰는 deleteMessagePair 의 useCallback 도 같이 깨진다.
  const applyWorkspace = useCallback((data) => {
    setSession((prev) => ({
      ...prev,
      user: data.user || prev.user,
      threads: data.threads || prev.threads,
      activeThread: data.active_thread || data.thread || prev.activeThread,
      // 사이드바가 기간 창 때문에 뭔가 숨겼는지. undefined 면 이전 값을 지킨다
      // (이 필드를 안 싣는 응답도 있다 — 거기서 false 로 덮으면 버튼이 사라진다).
      threadsTruncated: data.threads_truncated ?? prev.threadsTruncated,
    }));
  }, []);

  const setToken = (token) => {
    if (token) {
      localStorage.setItem("qai_token", token);
    } else {
      localStorage.removeItem("qai_token");
    }
    setSession((prev) => ({ ...prev, token: token || "" }));
  };

  // 쓰던 중 로그인이 끊기면(api 가 401·이유 없는 403 을 받으면) 새로고침 없이 바로 SSO 로
  // 다시 보낸다. ⚠️ 한 번만 — qai_relogin_attempted 는 /api/me 가 성공해야 지워지므로,
  // 재로그인하고도 또 끊기면 다시 보내지 않고 안내를 띄운다(무한 루프 방지).
  const authLostFiredRef = useRef(false);
  useEffect(() => {
    authLostHandler = () => {
      if (authLostFiredRef.current) return;      // 동시에 여러 요청이 401 이어도 한 번만
      authLostFiredRef.current = true;
      localStorage.removeItem("qai_token");
      const url = ssoLogoutUrlRef.current;
      if (url && !sessionStorage.getItem("qai_relogin_attempted")) {
        sessionStorage.setItem("qai_relogin_attempted", "1");
        window.location.href = `${url}?furl=${encodeURIComponent(window.location.origin)}`;
        return;
      }
      setSession((prev) => ({ ...prev, token: "", user: null, threads: [], activeThread: null }));
      setLoginError("로그인이 끊겼습니다. 다시 로그인해 주세요.");
      authLostFiredRef.current = false;
    };
    return () => { authLostHandler = null; };
  }, []);

  // SSO config 로드 및 URL 파라미터 감지. 저장된 세션이 없으면 로그인 화면을 보여주지 않고
  // 곧바로 사내 SSO로 리다이렉트(또는 SSO 설정이 없는 로컬 환경에서는 mock 토큰)한다.
  useEffect(() => {
    // StrictMode(개발)에서 effect가 두 번 실행되어 SSO 콜백/리다이렉트가
    // 중복 호출되는 것을 막는다.
    if (didInitAuthRef.current) return;
    didInitAuthRef.current = true;

    // ⚠️ 예전엔 이 요청의 실패를 삼켰다(.catch(() => {})). 그래서 서버가 멈추거나
    //    죽어도 "로그인 중입니다..." 만 무한히 돌았고, 화면만 보고는 원인을 가릴 수
    //    없었다. 시간 제한을 걸고, 실패하면 그렇다고 보여 준다.
    api("", "/api/config", { timeoutMs: 15000 }).then((cfg) => {
      // 모델 목록·기본값(models.yaml). 받은 목록으로 저장된 선택을 다시 맞춘다.
      if (Array.isArray(cfg.models) && cfg.models.length) {
        const def = cfg.models.includes(cfg.default_model) ? cfg.default_model : cfg.models[0];
        setModelList(cfg.models);
        setSelectedModel(initialModel(cfg.models, def));
      }
      const url = cfg.sso_login_url || "";
      // 로그인/로그아웃 URL이 동일하므로 로그인 URL을 그대로 재사용한다.
      ssoLogoutUrlRef.current = url;

      const params = new URLSearchParams(window.location.search);
      const ssoToken = params.get("token");
      const loginid = params.get("loginid");
      if (ssoToken && loginid) {
        // SSO에서 정상 복귀 — 로그인 처리하고 리다이렉트 가드를 해제한다.
        sessionStorage.removeItem("qai_sso_redirecting");
        // ⚠️ qai_relogin_attempted 는 여기서 지우지 않는다 — SSO 는 됐어도 그다음(/api/me)이
        //    또 실패할 수 있다. 여기서 지우면 실패 → 재로그인 → 실패 가 끝없이 돈다.
        //    /api/me 가 성공하면 그때 지운다.
        ssoLogin({
          token: ssoToken,
          username: params.get("username") || "",
          loginid,
          sabun: params.get("sabun") || "",
          deptname: params.get("deptname") || "",
        });
        window.history.replaceState({}, document.title, window.location.pathname);
        return;
      }

      if (session.token) return;

      if (url) {
        // 이미 한 번 SSO로 보냈는데 토큰 없이 돌아왔다면(파라미터 누락 등) 무한 루프를
        // 막기 위해 다시 리다이렉트하지 않고 로그인 화면을 유지한다.
        if (sessionStorage.getItem("qai_sso_redirecting")) {
          sessionStorage.removeItem("qai_sso_redirecting");
          setLoginError("로그인에 실패했습니다. 다시 시도해 주세요.");
          return;
        }
        sessionStorage.setItem("qai_sso_redirecting", "1");
        const redirect = encodeURIComponent(window.location.origin);
        window.location.href = `${url}?furl=${redirect}`;
      } else {
        // 테스트용 mock: SSO 설정이 없는 환경에서는 가상 SSO 콜백으로 자동 로그인
        ssoLogin({
          token: "mock-sso-token-test-12345",
          username: "홍길동",
          loginid: "hong.gd",
          sabun: "EMP001",
          deptname: "IT개발팀",
        });
      }
    }).catch((error) => {
      setLoginUnreachable(isUnreachable(error));
      setLoginError(isUnreachable(error)
        ? SERVER_UNREACHABLE_MSG
        : (error?.message || "로그인을 준비하지 못했습니다. 잠시 후 다시 시도해 주세요."));
    });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!session.token) return;
    const token = session.token;
    // localStorage를 동기적으로 먼저 읽어야 함 — await 이후에 읽으면
    // save-activeThreadId effect가 먼저 실행되어 이미 지워진 상태가 됨
    const savedThreadId = localStorage.getItem("qai_active_thread");

    (async () => {
      try {
        const data = await api(token, "/api/me", { timeoutMs: 20000 });
        sessionStorage.removeItem("qai_relogin_attempted");   // 유효 토큰 확인 → 가드 리셋
        const threads = data.threads || [];
        const exists = savedThreadId && threads.some((t) => t.id === savedThreadId);

        let activeThread = null;
        if (exists) {
          try {
            const threadData = await api(token, `/api/threads/${savedThreadId}`);
            activeThread = threadData.thread || null;
          } catch {
            localStorage.removeItem("qai_active_thread");
          }
        }
        setSession((prev) => ({
          ...prev,
          user: data.user || prev.user,
          threads,
          activeThread,
        }));

if (activeThread) {
          const status = await api(token, `/api/threads/${activeThread.id}/messages/streaming`).catch(() => null);
          if (status?.streaming) {
            const threadId = activeThread.id;
            const ctrl = new AbortController();
            abortControllersRef.current[threadId] = ctrl;
            setStreamingByThread((prev) => ({
              ...prev,
              [threadId]: { pendingUser: null, pendingStage: { icon: "hourglass_empty", label: "응답 생성 중" } },
            }));
            (async () => {
              try {
                const response = await fetch(`/api/threads/${threadId}/messages/reconnect`, {
                  headers: { "X-Session-Token": token },
                  signal: ctrl.signal,
                });
                if (!response.ok || !response.body || !response.headers.get("content-type")?.includes("text/event-stream")) return;
                const reader = response.body.getReader();
                const decoder = new TextDecoder();
                let buffer = "";
                try {
                  while (true) {
                    const { done, value } = await reader.read();
                    if (done) break;
                    buffer += decoder.decode(value, { stream: true });
                    const blocks = buffer.split("\n\n");
                    buffer = blocks.pop() ?? "";
                    for (const block of blocks) {
                      if (!block.startsWith("data: ")) continue;
                      let evt;
                      try { evt = JSON.parse(block.slice(6)); } catch { continue; }
                      if (evt.event === "stage") {
                        setStreamingByThread((prev) => ({
                          ...prev,
                          [threadId]: { ...prev[threadId], pendingStage: { icon: evt.icon, label: evt.label } },
                        }));
                      } else if (evt.event === "reasoning") {
                        setStreamingByThread((prev) => {
                          const cur = prev[threadId] || {};
                          const acc = (typeof cur.reasoning === "string" ? cur.reasoning : "") + (evt.delta || evt.text || "");
                          return { ...prev, [threadId]: { ...cur, reasoning: acc } };
                        });
                      } else if (evt.event === "token") {
                        setStreamingByThread((prev) => {
                          const cur = prev[threadId] || {};
                          return { ...prev, [threadId]: { ...cur, answer: (cur.answer || "") + (evt.delta || "") } };
                        });
                      } else if (evt.event === "answer_reset") {
                        // 툴 직전까지의 중간 말은 서버가 추론(reasoning)으로 옮겼다 — 해석 칸에는 최종 답변만.
                        setStreamingByThread((prev) => {
                          const cur = prev[threadId] || {};
                          return { ...prev, [threadId]: { ...cur, answer: "" } };
                        });
                      } else if (evt.event === "artifact") {
                        // id 슬롯에 병합 — 한 답변에 툴이 여러 번 불리면 카드도 여러 장이 된다.
                        setStreamingByThread((prev) => {
                          const cur = prev[threadId] || {};
                          return { ...prev, [threadId]: { ...cur, artifacts: mergeArtifact(cur.artifacts, evt.artifact) } };
                        });
                      } else if (evt.event === "done") {
                        // session 업데이트와 streaming 상태 제거를 같은 시점에 처리
                        setSession((prev) => ({
                          ...prev,
                          threads: evt.threads || prev.threads,
                          activeThread: prev.activeThread?.id === threadId ? (evt.thread || prev.activeThread) : prev.activeThread,
                        }));
                        setStreamingByThread((prev) => { const next = { ...prev }; delete next[threadId]; return next; });
                      }
                    }
                  }
                } catch (err) {
                  if (err.name === "AbortError") {
                    // 중지 시 note 저장 후 session 업데이트
                    try {
                      const data = await api(token, `/api/threads/${threadId}/messages/note`, {
                        method: "POST",
                        body: JSON.stringify({ content: "", payload: { status: { label: `${BRAND} · 중지됨`, detail: "답변이 중지됐습니다." } } }),
                      });
                      setSession((prev) => ({
                        ...prev,
                        threads: data.threads || prev.threads,
                        activeThread: prev.activeThread?.id === threadId ? (data.thread || prev.activeThread) : prev.activeThread,
                      }));
                    } catch {}
                  }
                }
                } catch {}
              finally {
                setStreamingByThread((prev) => { const next = { ...prev }; delete next[threadId]; return next; });
                delete abortControllersRef.current[threadId];
              }
            })();
          }
        }
      } catch (error) {
        // 서버에 닿지 못한 것이면 저장된 로그인은 **그대로 둔다** — 토큰이 잘못된 게
        // 아니다. 지우면 서버가 돌아온 뒤에도 SSO 를 다시 거쳐야 한다.
        if (isUnreachable(error)) {
          setLoginUnreachable(true);
          setLoginError(SERVER_UNREACHABLE_MSG);
          return;
        }
        localStorage.removeItem("qai_token");
        setSession((prev) => ({ ...prev, token: "", user: null, threads: [], activeThread: null }));
        // 오랜만에 접속해 저장된 토큰이 만료/무효면, 에러를 바로 띄우지 말고 SSO 재로그인을
        // 1회 자동 시도한다(새로고침하면 로그인되던 동작을 자동화). 재로그인 후에도 실패하면
        // (진짜 권한없음 등) qai_relogin_attempted 가드로 무한루프 없이 에러를 보여준다.
        // 로그인 끊김(401·이유 없는 403)은 api() 가 이미 재로그인으로 보냈다(또는 안내를 띄웠다).
        if (error?.authLost) return;
        const _msg = error?.message || "";
        const _isAuthErr = /expired|invalid|권한/i.test(_msg);
        const _ssoUrl = ssoLogoutUrlRef.current;
        if (_isAuthErr && _ssoUrl && !sessionStorage.getItem("qai_relogin_attempted")) {
          sessionStorage.setItem("qai_relogin_attempted", "1");
          window.location.href = `${_ssoUrl}?furl=${encodeURIComponent(window.location.origin)}`;
          return;
        }
        // 이유 없는 실패(500·502 등)도 안내를 띄운다 — 예전엔 숨겨서 "로그인 중입니다..." 에서 멈췄다.
        if (_msg) {
          setLoginError(_msg);
        }
        } finally {
        setInitializing(false);
       }
    })();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

// activeThreadId가 처음 null인 초기 마운트 시에는 저장된 값을 지우지 않음
  const threadSaveInitRef = useRef(false);
  // 현재 스레드 ID를 저장해 새로고침 후 복원
  useEffect(() => {
    if (!threadSaveInitRef.current) {
      if (activeThreadId) threadSaveInitRef.current = true;
      else return;
    }

    if (activeThreadId) {
      localStorage.setItem("qai_active_thread", activeThreadId);
    } else {
      localStorage.removeItem("qai_active_thread");
    }
  }, [activeThreadId]);

  useEffect(() => {
    if (!composerRef.current) return;
    composerRef.current.style.height = "auto";
    composerRef.current.style.height = `${Math.min(composerRef.current.scrollHeight, 180)}px`;
  }, [composerValue]);

  // 로그인 완료·New Chat·스레드 전환 시 인풋 자동 포커스
  useEffect(() => {
    if (session.user) {
      composerRef.current?.focus();
    }
  }, [session.user, activeThreadId]);

  // 맨 위로 가기. 스크롤 컨테이너는 .canvas 가 아니라 .workspace 다
  // (overflow-y: auto 가 거기에 있다) — .canvas 를 잡으면 아무 일도 일어나지 않는다.
  const workspaceRef = useRef(null);
  const [showScrollTop, setShowScrollTop] = useState(false);

  useEffect(() => {
    const el = workspaceRef.current;
    if (!el) return undefined;          // 로그인 전에는 .workspace 자체가 없다
    // 조금만 내려도 뜨면 거슬린다. 한 화면 넘게 내려갔을 때만 보여준다.
    const sync = () => setShowScrollTop(el.scrollTop > 400);
    el.addEventListener("scroll", sync, { passive: true });
    sync();   // 스레드를 바꾸면 scroll 이벤트 없이 위치가 바뀌어 있을 수 있다
    return () => el.removeEventListener("scroll", sync);
  }, [session.token, activeThreadId]);

  useEffect(() => {
    if (pendingUser) {
      pendingUserRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [pendingUser]);

  useEffect(() => {
    if (!pendingUser && session.activeThread?.messages?.length) {
      lastUserRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [session.activeThread?.messages?.length, pendingUser]);

  const currentUserName = useMemo(
    () => (session.user ? session.user.username : ""),
    [session.user]
  );

  // 위젯(embed) 작은 창 로그인 — main.jsx 가 ?embed_login=코드 를 sessionStorage 에 옮겨 둔다.
  // 이 창에서 로그인이 끝나는 대로(이미 로그인돼 있으면 바로) 위젯용 세션을 넘기고 창을 닫는다.
  // 일반 화면은 코드가 없어서 이 분기를 타지 않는다.
  useEffect(() => {
    let code = "";
    try { code = sessionStorage.getItem("qai_embed_login") || ""; } catch { /* 저장소 막힘 */ }
    if (!code) {
      // SSO 를 다녀오며 sessionStorage 가 비었으면 localStorage 사본(5분 안)을 쓴다.
      // (SSO 쪽 보안 헤더 때문에 window.opener 가 끊길 수 있어 "위젯이 연 창" 으로 가리지는 않는다 —
      //  다른 WAVE 탭이 먼저 받아도 같은 사람·같은 브라우저라 위젯 로그인은 그대로 된다)
      try {
        const saved = JSON.parse(localStorage.getItem("qai_embed_login") || "null");
        if (saved?.code && Date.now() - saved.at < 5 * 60 * 1000) code = saved.code;
      } catch { /* 저장소 막힘·모양 틀림 */ }
    }
    if (!code || !session.token) return;
    try { sessionStorage.removeItem("qai_embed_login"); localStorage.removeItem("qai_embed_login"); } catch { /* 저장소 막힘 */ }
    api(session.token, "/api/embed/login/complete", { method: "POST", body: JSON.stringify({ code }) })
      .then(() => { if (window.opener) document.title = "WAVE 로그인 완료"; setTimeout(() => window.close(), 400); })   // 스크립트가 연 창만 닫힌다
      .catch((e) => console.warn("[embed] 위젯 로그인 연결 실패:", e?.message || e));
  }, [session.token]);

const ssoLogin = async ({ token, username, loginid, sabun, deptname }) => {
    setLoginError("");
    try {
      const data = await api("", "/api/sso/callback", {
        method: "POST",
        body: JSON.stringify({ token, username, loginid, sabun, deptname }),
      });
      sessionStorage.removeItem("qai_sso_redirecting");
      setToken(data.token);
      setSession(prev => ({
        ...prev,
        user: data.user || prev.user,
        threads: data.threads || prev.threads,
        activeThread: null,
      }));
    } catch (error) {
      setLoginError(error.message);
    }
  };


  const logout = () => {
    // 로컬 세션은 백엔드에 fire-and-forget으로 정리 요청만 보낸다.
    api(session.token, "/api/logout", { method: "POST" }).catch(() => {});
    localStorage.removeItem("qai_token");

    // 사내 SSO 단일 로그아웃(SLO)으로 곧바로 리다이렉트한다.
    // 로그인 URL은 .../sso, 로그아웃은 .../slo 이므로 끝의 /sso 를 /slo 로 교체한다.
    // (furl을 붙이면 곧바로 재로그인되므로 붙이지 않는다.)
    // 상태를 비우면 리렌더로 화면이 깜빡이므로 건드리지 않고 즉시 페이지를 떠난다.
    const loginUrl = ssoLogoutUrlRef.current;
    if (loginUrl) {
      window.location.href = loginUrl.replace(/\/+$/, "").replace(/\/sso$/, "/slo");
      return;
    }

    // SSO URL이 없는 로컬/테스트 환경에서는 로컬 상태만 비운다.
    setToken("");
    setSession((prev) => ({ ...prev, user: null, threads: [], activeThread: null }));
  };

  // 에러 오버레이(401/403)에서 "다시 로그인" 버튼 → SSO 로그인으로 재이동한다.
  const retryLogin = () => {
    setLoginError("");
    sessionStorage.removeItem("qai_sso_redirecting");
    const loginUrl = ssoLogoutUrlRef.current;
    if (loginUrl) {
      const redirect = encodeURIComponent(window.location.origin);
      window.location.href = `${loginUrl}?furl=${redirect}`;
      return;
    }
    // SSO URL이 없는 로컬/테스트 환경에서는 새로고침으로 재시도한다.
    window.location.reload();
  };

  const createThread = async () => {
    const data = await api(session.token, "/api/threads", { method: "POST" });
    setComposerValue("");
    setView("chat");
    applyWorkspace(data);
  };

  // 화면만 초기화 (DB 스레드 생성 없음) — 브랜드/New Chat 클릭용
  const goNewChat = () => {
    setComposerValue("");
    setView("chat");
    setSession((prev) => ({ ...prev, activeThread: null }));
  };

  const selectThread = async (threadId) => {
    const data = await api(session.token, `/api/threads/${threadId}`);
    setComposerValue("");
    setView("chat");
    applyWorkspace(data);
  };

  // 서버는 대화를 열 때 최근 몇 턴만 싣고(has_more), 사이드바는 최근 기간만
  // 보여 준다(threads_truncated). 데이터는 지운 적이 없으므로 다시 요청하면 전부 온다.
  const [loadingMore, setLoadingMore] = useState(false);

  const loadOlder = useCallback(async (what) => {
    const tid = session.activeThread?.id;
    if (!tid) return;
    setLoadingMore(true);
    try {
      const q = what === "threads" ? "days=0" : "full=1";
      applyWorkspace(await api(session.token, `/api/threads/${tid}?${q}`));
    } finally {
      setLoadingMore(false);
    }
  }, [session.token, session.activeThread?.id, applyWorkspace]);

  const favoriteThread = async (threadId, favorite) => {
    const data = await api(session.token, `/api/threads/${threadId}`, {
      method: "PATCH",
      body: JSON.stringify({ favorite }),
    });
    setSession((prev) => ({ ...prev, threads: data.threads }));
  };

  const renameThread = async (threadId, title) => {
    const data = await api(session.token, `/api/threads/${threadId}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    });
    setSession((prev) => ({
      ...prev,
      threads: data.threads,
      activeThread:
        prev.activeThread?.id === threadId
          ? { ...prev.activeThread, title: data.thread.title }
          : prev.activeThread,
    }));
  };

const deleteThread = async (threadId) => {
    const data = await api(session.token, `/api/threads/${threadId}`, {
      method: "DELETE",
    });
    if (session.activeThread?.id === threadId) setComposerValue("");
    applyWorkspace(data);
  };

  // ⚠️ useCallback 이 없으면 렌더마다 새 함수라, MessagePair 의 memo 가 매번 깨진다.
  //    (deps 는 이 함수가 읽는 값만 — applyWorkspace/setSession 은 setState 계열이라 고정)
  const deleteMessagePair = useCallback(async (threadId, userMessageId) => {
    const data = await api(session.token, `/api/threads/${threadId}/messages/${userMessageId}`, {
      method: "DELETE",
    });
    if (data.deleted_thread) {
      // Thread is now empty — switch to new active thread and remove from list
      setComposerValue("");
      applyWorkspace({ thread: data.new_active, threads: data.threads });
    } else {
      setSession((prev) => ({
        ...prev,
        activeThread: data.thread || prev.activeThread,
        threads: data.threads || prev.threads,
      }));
    }
  }, [session.token, applyWorkspace]);

  const stopStreaming = async () => {
    if (!activeThreadId) return;
    const tid = activeThreadId;
    const questionText = streamingByThread[tid]?.pendingUser ?? null;
    const runningCtrl = abortControllersRef.current[tid];

    // 먼저 현재 요청의 UI 연결만 끊고, 서버 작업이 실제 종료될 때까지 stopping 상태를 유지한다.
    setStoppingByThread((prev) => ({ ...prev, [tid]: true }));
    runningCtrl?.abort();
    if (abortControllersRef.current[tid] === runningCtrl) {
      delete abortControllersRef.current[tid];
    }

    // 질문 + 중지 note 를 즉시 낙관적으로 표시한다.
    setSession((prev) => {
      if (!prev.activeThread || prev.activeThread.id !== tid) return prev;
      const msgs = prev.activeThread.messages || [];
      const last = msgs[msgs.length - 1];
      const optimistic = [...msgs];
      if (questionText && !(last && last.role === "user" && last.content === questionText)) {
        optimistic.push({ id: `local-user-${tid}-${Date.now()}`, role: "user", content: questionText });
      }
      optimistic.push({
        id: `local-stop-${tid}-${Date.now()}`,
        role: "assistant",
        content: "",
        payload: { status: { label: `${BRAND} · 중지됨`, detail: "답변이 중지됐습니다." } },
      });
      return { ...prev, activeThread: { ...prev.activeThread, messages: optimistic } };
    });
    setStreamingByThread((prev) => {
      if (!(tid in prev)) return prev;
      const next = { ...prev };
      delete next[tid];
      return next;
    });

    try {
      const cancelled = await api(session.token, `/api/threads/${tid}/cancel`, { method: "POST" });

      // 게이트웨이가 interrupt 를 받아도 현재 Tool 정리가 잠깐 남을 수 있다.
      // 서버가 아직 실행 중이라고 응답하면 종료가 확인될 때까지 재질문을 열지 않는다.
      if (!cancelled?.stopped) {
        for (let attempt = 0; attempt < 120; attempt++) {
          const status = await api(session.token, `/api/threads/${tid}/messages/streaming`).catch(() => null);
          if (!status?.streaming) break;
          await new Promise((resolve) => setTimeout(resolve, 500));
        }
      }

      // 이전 producer 종료 후 note 를 저장해야 늦게 도착한 이전 답변과 순서가 뒤섞이지 않는다.
      const data = await api(session.token, `/api/threads/${tid}/messages/note`, {
        method: "POST",
        body: JSON.stringify({
          content: "",
          payload: { status: { label: `${BRAND} · 중지됨`, detail: "답변이 중지됐습니다." } },
        }),
      });
      setSession((prev) => ({
        ...prev,
        threads: data.threads || prev.threads,
        activeThread: prev.activeThread?.id === tid ? (data.thread || prev.activeThread) : prev.activeThread,
      }));
    } catch (error) {
      console.error("응답 중지 처리 실패:", error);
    } finally {
      setStoppingByThread((prev) => {
        const next = { ...prev };
        delete next[tid];
        return next;
      });
    }
  };

  /** 되묻기에 답한다. 카드 상태는 서버가 아티팩트로 다시 흘려 주지만, 그 사이 버튼을
   *  또 누르지 않게 화면에서 먼저 "답변함" 으로 바꿔 둔다. 실패하면 되돌린다. */
  const answerClarify = async (tid, clarifyId, answer) => {
    const setCard = (patch) => setStreamingByThread((prev) => {
      const cur = prev[tid];
      if (!cur?.artifacts) return prev;
      const artifacts = cur.artifacts.map((a) => (a?.clarify?.id === clarifyId
        ? { ...a, clarify: { ...a.clarify, ...patch } } : a));
      return { ...prev, [tid]: { ...cur, artifacts } };
    });
    setCard({ status: "answered", answer });
    try {
      await api(session.token, `/api/threads/${tid}/clarify`, {
        method: "POST",
        body: JSON.stringify({ clarify_id: clarifyId, answer }),
      });
    } catch (error) {
      setCard({ status: "pending", answer: undefined });
      throw error;
    }
  };

  /** 실행 중에 새 질문을 보냈다 — CLI 의 끼어들기처럼 지금 실행을 멈추고 이어서 묻는다.
   *
   *  서버(/interrupt)가 Hermes 를 멈추고 중간까지의 답변을 "중단됨" 으로 남긴다. Hermes 도
   *  중간 작업을 세션 기록에 남기므로 새 질문은 그걸 보고 이어서 답한다. 멈춘 뒤에 보내야
   *  한다 — 같은 대화에 실행은 하나뿐이다(서버가 409 로 막는다). */
  const interruptAndSend = async (content, images = []) => {
    const tid = activeThreadId;
    setComposerValue("");
    setStoppingByThread((prev) => ({ ...prev, [tid]: true }));
    setStreamingByThread((prev) => (prev[tid] ? {
      ...prev,
      [tid]: { ...prev[tid], pendingStage: { icon: "front_hand", label: "지금 답변을 멈추고 이어서 묻는 중" } },
    } : prev));
    try {
      const r = await api(session.token, `/api/threads/${tid}/interrupt`, { method: "POST" });
      if (!r?.stopped) {
        for (let attempt = 0; attempt < 120; attempt++) {
          const st = await api(session.token, `/api/threads/${tid}/messages/streaming`).catch(() => null);
          if (!st?.streaming) break;
          await new Promise((resolve) => setTimeout(resolve, 500));
        }
      }
    } catch (error) {
      console.error("끼어들기 처리 실패:", error);
    }
    // 이전 스트림을 끊는다 — 늦게 도착한 done 이 새 질문의 진행 상태를 지우지 않게.
    const old = abortControllersRef.current[tid];
    old?.abort();
    if (abortControllersRef.current[tid] === old) delete abortControllersRef.current[tid];
    // "중단됨" 으로 남은 답변을 화면에 반영한다.
    try {
      const data = await api(session.token, `/api/threads/${tid}`);
      setSession((prev) => ({
        ...prev,
        activeThread: prev.activeThread?.id === tid ? (data.thread || data || prev.activeThread) : prev.activeThread,
      }));
    } catch { /* 새 질문의 done 이 어차피 대화를 다시 싣는다 */ }
    setStreamingByThread((prev) => {
      const next = { ...prev };
      delete next[tid];
      return next;
    });
    setStoppingByThread((prev) => {
      const next = { ...prev };
      delete next[tid];
      return next;
    });
    await sendContent(content, images);
  };

  const submitMessage = async (event) => {
    event.preventDefault();
    // 표가 아직 올라가는 중이면 보내지 않는다 — 표식 없이 질문만 가면 표를 빼먹은 답이 나온다.
    if (composerTables.some((t) => t.status === "uploading")) {
      setComposerImageError("표를 올리는 중입니다. 잠시 후 보내 주세요.");
      return;
    }
    if (composerTables.some((t) => t.status === "error")) {
      setComposerImageError("올리지 못한 표가 있습니다. 그 표를 빼고(X) 다시 붙여 주세요.");
      return;
    }
    const content = withPastedTables(composerValue.trim(), composerTables);
    const images = composerImages;
    if ((!content && !images.length) || isStopping) return;

    if (isStreaming) {
      // 에이전트가 질문하고 기다리는 중이면 → 그 답으로 보낸다(실행이 이어진다).
      // 되묻기 답은 글자만 간다 — 붙인 이미지는 입력창에 남겨 다음 질문에 쓴다.
      if (pendingClarify) {
        if (!content) return;
        setComposerValue("");
        setComposerTables([]);
        try {
          await answerClarify(activeThreadId, pendingClarify.id, content);
        } catch (error) {
          setComposerValue(content);   // 친 말을 잃지 않게 되돌린다
          console.error("되묻기 답변 실패:", error);
        }
        return;
      }
      // 아니면 → 지금 실행을 멈추고 이어서 묻는다.
      setComposerImages([]);
      setComposerTables([]);
      setComposerImageError("");
      await interruptAndSend(content, images);
      return;
    }

    setComposerValue(""); // guard 통과 즉시 클리어 (await 전)
    setComposerImages([]);
    setComposerTables([]);
    setComposerImageError("");
    await sendContent(content, images);
  };

  const sendContent = async (rawContent, images = []) => {
    // 서버와 같은 모양으로 화면에 먼저 띄운다 — 이미지만 보냈으면 기본 질문, 말풍선 끝에 "[이미지 N장 첨부]"
    // (app_server.post_message_stream · qai_utils/chat_images.stored_note).
    const content = rawContent || "첨부한 이미지를 분석해줘";
    const shown = content + (images.length ? `\n\n[이미지 ${images.length}장 첨부]` : "");

    // activeThread가 없으면 새 스레드 자동 생성
    let activeThread = session.activeThread;
    if (!activeThread) {
      const data = await api(session.token, "/api/threads", { method: "POST" });
      applyWorkspace(data);
      activeThread = data.thread;
    }

    const ctrl = new AbortController();
    abortControllersRef.current[activeThread.id] = ctrl;
    setStreamingByThread(prev => ({
      ...prev,
      [activeThread.id]: { pendingUser: shown, pendingStage: { icon: "hourglass_empty", label: "요청 전송 중" } },
    }));


    // 첫 질문이면 백엔드와 동일한 로직으로 제목을 즉시 낙관적 업데이트
    if (activeThread.title === "New chat") {
      const compact = shown.replace(/\s+/g, " ").trim();
      const derivedTitle = compact.length > 44 ? compact.slice(0, 44) + "..." : compact;
      setSession(prev => ({
        ...prev,
        threads: prev.threads.map(t =>
          t.id === activeThread.id ? { ...t, title: derivedTitle } : t
        ),
        activeThread: prev.activeThread?.id === activeThread.id
          ? { ...prev.activeThread, title: derivedTitle }
          : prev.activeThread,
      }));
    }

    const threadId = activeThread.id;
    let sawDone = false;

    // 하나의 SSE reader를 끝까지 소비하며 stage/done 이벤트를 처리한다.
    // done 이벤트를 받으면 sawDone=true로 표시한다.
    const consume = async (reader) => {
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split("\n\n");
        buffer = blocks.pop() ?? "";
        for (const block of blocks) {
          // 정지(abort) 후 버퍼에 남아있던 이벤트는 무시한다. 안 그러면 삭제된 스트리밍
          // 상태를 이 이벤트들이 되살려(cur = prev||{}) 어시스턴트 진행표시가 잠깐 다시
          // 떴다 사라지며 깜빡인다.
          if (ctrl.signal.aborted) break;
          if (!block.startsWith("data: ")) continue;
          let evt;
          try {
            evt = JSON.parse(block.slice(6));
          } catch {
            continue;
          }
          if (evt.event === "stage") {
            setStreamingByThread(prev => ({
              ...prev,
              [threadId]: { ...prev[threadId], pendingStage: { icon: evt.icon, label: evt.label } },
            }));
          } else if (evt.event === "reasoning") {
            setStreamingByThread(prev => {
              const cur = prev[threadId] || {};
              const acc = (typeof cur.reasoning === "string" ? cur.reasoning : "") + (evt.delta || evt.text || "");
              return { ...prev, [threadId]: { ...cur, reasoning: acc } };
            });
          } else if (evt.event === "token") {
            setStreamingByThread((prev) => {
              const cur = prev[threadId] || {};
              return { ...prev, [threadId]: { ...cur, answer: (cur.answer || "") + (evt.delta || "") } };
            });
          } else if (evt.event === "answer_reset") {
            // 툴 직전까지의 중간 말은 서버가 추론(reasoning)으로 옮겼다 — 해석 칸에는 최종 답변만.
            setStreamingByThread((prev) => {
              const cur = prev[threadId] || {};
              return { ...prev, [threadId]: { ...cur, answer: "" } };
            });
          } else if (evt.event === "artifact") {
            // id 슬롯에 병합 — 한 답변에 툴이 여러 번 불리면 카드도 여러 장이 된다.
            setStreamingByThread((prev) => {
              const cur = prev[threadId] || {};
              return { ...prev, [threadId]: { ...cur, artifacts: mergeArtifact(cur.artifacts, evt.artifact) } };
            });
          } else if (evt.event === "done") {
            sawDone = true;
            setSession(prev => ({
              ...prev,
              threads: evt.threads || prev.threads,
              activeThread: prev.activeThread?.id === threadId
                ? (evt.thread || prev.activeThread)
                : prev.activeThread,
            }));
            setStreamingByThread(prev => {
              const next = { ...prev };
              delete next[threadId];
              return next;
            });
          }
        }
      }
    };

    // 스트림이 done 없이 끊겼을 때(네트워크 단절 등), 서버에서 계속 도는 작업에
    // 재접속해서 답변을 이어받는다. 서버는 _active_sessions로 작업을 유지하고
    // stage 이벤트를 버퍼링하므로 중단 없이 재개할 수 있다.
    const resumeFromServer = async () => {
      for (let attempt = 0; attempt < 40 && !sawDone && !ctrl.signal.aborted; attempt++) {
        let streaming = false;
        try {
          const st = await api(session.token, `/api/threads/${threadId}/messages/streaming`);
          streaming = !!st?.streaming;
        } catch {
          streaming = false;
        }

        if (!streaming) {
          // 서버 작업이 이미 끝났을 수 있으니 스레드를 다시 불러 최종 답변을 확인한다.
          try {
            const data = await api(session.token, `/api/threads/${threadId}`);
            const msgs = data?.thread?.messages || data?.messages || [];
            const last = msgs[msgs.length - 1];
            if (last && last.role === "assistant") {
              sawDone = true;
              setSession(prev => ({
                ...prev,
                activeThread: prev.activeThread?.id === threadId
                  ? (data.thread || data || prev.activeThread)
                  : prev.activeThread,
              }));
              return;
            }
          } catch {}
          // 아직 작업 등록 전이거나 정보가 없으면 잠깐 대기 후 재확인
          await new Promise(r => setTimeout(r, 1000));
          continue;
        }

        // 서버가 아직 돌고 있으면 reconnect 스트림에 붙어 이어받는다.
        try {
          const resp = await fetch(`/api/threads/${threadId}/messages/reconnect`, {
            headers: { "X-Session-Token": session.token },
            signal: ctrl.signal,
          });
          if (resp.ok && resp.body && resp.headers.get("content-type")?.includes("text/event-stream")) {
            await consume(resp.body.getReader());
          } else {
            await new Promise(r => setTimeout(r, 1000));
          }
        } catch (e) {
          if (e.name === "AbortError") return;
          await new Promise(r => setTimeout(r, 1000));  // reconnect도 끊김 → 재시도
        }
      }
    };

    try {
      const response = await fetch(
        `/api/threads/${activeThread.id}/messages/stream`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Session-Token": session.token,
          },
          body: JSON.stringify({ content, model: selectedModel, images }),
          signal: ctrl.signal,
                },
      );

      if (!response.ok || !response.body) {
        if (response.status === 401 || response.status === 403) {
          const p = await response.json().catch(() => ({}));
          if (isAuthLost(response.status, p.detail) && authLostHandler) authLostHandler();
        }
        throw new Error(`HTTP ${response.status}`);
      }

      await consume(response.body.getReader());

      // done 이벤트 없이 스트림이 끝났으면(프록시가 조용히 끊음 등) 재접속으로 이어받는다.
      if (!sawDone && !ctrl.signal.aborted) {
        await resumeFromServer();
      }
    } catch (err) {
      const isAbort = err.name === "AbortError";
      const isHttp = typeof err.message === "string" && err.message.startsWith("HTTP");
      // 네트워크 단절(HTTP 응답 자체가 아닌 fetch 실패)로 추정되면, 오류로 처리하기 전에
      // 서버에서 계속 도는 작업에 재접속을 시도한다.
      if (!isAbort && !isHttp) {
        try { await resumeFromServer(); } catch {}
      }
      // 오류일 때만 note를 남긴다. (사용자 중지=abort 는 stopStreaming 이 즉시 "중지됨"을
      // 남기므로 여기선 처리하지 않는다 → 중복 방지)
      if (!sawDone && !isAbort) {
        try {
          const notePayload = { content: "", payload: { status: { label: `${BRAND} · 오류`, detail: String(err.message || err) } } };
          const data = await api(session.token, `/api/threads/${threadId}/messages/note`, {
            method: "POST",
            body: JSON.stringify(notePayload),
          });
          setSession(prev => ({
            ...prev,
            threads: data.threads || prev.threads,
            activeThread: prev.activeThread?.id === threadId
              ? (data.thread || prev.activeThread)
              : prev.activeThread,
          }));
        } catch {
          if (err.name !== "AbortError") console.error(err);
        }
      }
    } finally {
      const tid = activeThread.id;
      // 중지 직후 같은 스레드에 새 요청이 생겼다면 이전 요청이 새 상태/controller를 지우면 안 된다.
      if (abortControllersRef.current[tid] === ctrl) {
        setStreamingByThread(prev => {
          const next = { ...prev };
          delete next[tid];
          return next;
        });
        delete abortControllersRef.current[tid];
      }
    }
  };

  // ── `/` 목록 ──
  const slashList = slashDismissed ? [] : slashMatches(slashItems, composerValue);
  const slashOpen = slashList.length > 0;
  const slashQuery = composerValue.startsWith("/") ? composerValue.slice(1).trim() : "";
  const loadSlashItems = async () => {
    if (Date.now() - slashLoadedAt.current < 30000 || !session.token) return;
    slashLoadedAt.current = Date.now();
    try {
      const d = await api(session.token, "/api/skills");
      setSlashItems([
        ...(d.commands || []).flatMap((c) => [{ kind: "command", name: c.name, description: c.description },
          ...(c.aliases || []).map((a) => ({ kind: "command", name: a, description: c.description }))]),
        ...(d.public || []).map((x) => ({ kind: "public", name: x.name, description: x.description })),
        ...(d.personal || []).map((x) => ({ kind: "personal", name: x.name, description: x.description })),
      ]);
    } catch {
      slashLoadedAt.current = 0;          // 실패하면 다음 `/` 에서 다시 받는다
    }
  };
  const addComposerImages = (files) => {
    const list = [...files].filter((f) => /^image\/(png|jpeg|gif|webp)$/.test(f.type));
    if (!list.length) return false;
    setComposerImageError("");
    list.forEach((f) => {
      if (f.size > VOC_MAX_IMAGE_MB * 1024 * 1024) {
        setComposerImageError(`이미지 한 장은 ${VOC_MAX_IMAGE_MB}MB 까지입니다.`);
        return;
      }
      const reader = new FileReader();
      reader.onload = () => setComposerImages((cur) => {
        if (cur.length >= VOC_MAX_IMAGES) { setComposerImageError(`이미지는 ${VOC_MAX_IMAGES}장까지 붙일 수 있습니다.`); return cur; }
        return [...cur, { name: f.name || "capture.png", data_url: String(reader.result) }];
      });
      reader.readAsDataURL(f);
    });
    return true;
  };
  // 글자가 있으면(엑셀 셀 복사 포함) 평소 붙여넣기 그대로 — 표가 탭 구분 글자로 들어간다.
  // 그림만 있을 때(캡처)만 이미지로 붙인다. 규칙은 clipboardImageFiles 머리말.
  // 엑셀 셀(탭이 든 줄 2줄 이상)은 글자로 풀지 않고 표 칩으로 붙인다(withPastedTables 머리말).
  const onComposerPaste = (e) => {
    const files = clipboardImageFiles(e.clipboardData);
    if (files.length && addComposerImages(files)) { e.preventDefault(); return; }
    const table = parsePastedTable(e.clipboardData?.getData?.("text/plain"));
    if (!table) return;
    e.preventDefault();
    setComposerImageError("");
    if (composerTables.length >= COMPOSER_MAX_TABLES) {
      setComposerImageError(`표는 ${COMPOSER_MAX_TABLES}개까지 붙일 수 있습니다.`);
      return;
    }
    const key = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const patch = (fields) => setComposerTables((cur) => cur.map((t) => (t.key === key ? { ...t, ...fields } : t)));
    setComposerTables((cur) => [...cur, { key, status: "uploading", rows: table.rows, cols: table.cols }]);
    api(session.token, "/api/pasted-tables", { method: "POST", body: JSON.stringify({ text: table.text }) })
      .then((r) => patch({ status: "ready", result_id: r.result_id, rows: r.rows, cols: r.cols }))
      .catch((err) => patch({ status: "error", error: err.message || "표를 올리지 못했습니다." }));
  };

  const pickSlash = (it) => {
    setComposerValue(`/${it.name} `);
    requestAnimationFrame(() => {
      const el = composerRef.current;
      if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
    });
  };
  const onComposerChange = (v) => {
    setComposerValue(v);
    if (!v.startsWith("/")) setSlashDismissed(false);
    else loadSlashItems();
  };

  const composerForm = (
    <form className="composer" onSubmit={submitMessage}>
      <div className="attach-wrap" ref={attachRef}>
        <button type="button" className={attachMenuOpen ? "attach-action open" : "attach-action"} title="첨부"
                aria-label="첨부" aria-haspopup="menu" aria-expanded={attachMenuOpen}
                onClick={() => setAttachMenuOpen((o) => !o)}>
          <span className="material-symbols-outlined">add</span>
        </button>
        {attachMenuOpen ? (
          <div className="attach-menu" role="menu">
            <button type="button" role="menuitem" disabled={composerImages.length >= VOC_MAX_IMAGES}
                    onClick={() => { setAttachMenuOpen(false); composerFileRef.current?.click(); }}>
              <span className="material-symbols-outlined">image</span>
              <span className="attach-menu-text">
                <b>이미지 추가</b>
                <small>{composerImages.length >= VOC_MAX_IMAGES
                  ? `최대 ${VOC_MAX_IMAGES}장까지 붙였습니다`
                  : `캡처는 입력창에 Ctrl+V · 최대 ${VOC_MAX_IMAGES}장`}</small>
              </span>
            </button>
          </div>
        ) : null}
      </div>
      <input ref={composerFileRef} type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden
             onChange={(e) => { addComposerImages(e.target.files || []); e.target.value = ""; }} />
      <div className="composer-input-wrap">
        {composerImages.length || composerTables.length || composerImageError ? (
          <div className="composer-thumbs">
            {composerImages.map((img, i) => (
              <span className="composer-thumb" key={i} title={img.name}>
                <img src={img.data_url} alt={`첨부 이미지 ${i + 1}`} />
                <button type="button" aria-label="이미지 빼기"
                        onClick={() => setComposerImages((cur) => cur.filter((_, k) => k !== i))}>
                  <span className="material-symbols-outlined">close</span>
                </button>
              </span>
            ))}
            {composerTables.map((t, i) => (
              <span className={`composer-table-chip ${t.status}`} key={t.key}
                    title={t.status === "error" ? t.error : t.status === "uploading" ? "올리는 중…"
                      : "서버에 저장됐습니다. 질문에는 표 내용 대신 표식만 실립니다."}>
                <span className="material-symbols-outlined">
                  {t.status === "error" ? "error" : t.status === "uploading" ? "progress_activity" : "table_chart"}
                </span>
                <span>{t.status === "error" ? "표 올리기 실패" : `표 · ${t.rows.toLocaleString()}행 × ${t.cols}열`}</span>
                <button type="button" aria-label="표 빼기"
                        onClick={() => setComposerTables((cur) => cur.filter((_, k) => k !== i))}>
                  <span className="material-symbols-outlined">close</span>
                </button>
              </span>
            ))}
            {composerImageError ? <span className="composer-thumb-error">{composerImageError}</span> : null}
          </div>
        ) : null}
        {slashOpen ? (
          <SlashMenu ref={slashMenuRef} items={slashList} query={slashQuery} onPick={pickSlash} />
        ) : null}
        <textarea
          id="composerInput"
          // 눈에 보이는 label 을 지웠으니 이름을 여기서 준다 —
          // 없으면 스크린리더가 이 입력창을 "편집" 이라고만 읽는다.
          aria-label="분석 질문"
          ref={composerRef}
          rows="1"
          value={composerValue}
          placeholder={pendingClarify ? "질문에 대한 답을 쓰거나 위 선택지를 누르세요"
            : isStreaming ? "덧붙일 내용이 있으면 바로 입력하세요 😊"
            : "무엇이든 물어보세요 😊"}
          onChange={(event) => onComposerChange(event.target.value)}
          onPaste={onComposerPaste}
          // 입력창 밖을 누르면 `/` 목록을 닫는다(목록 칸은 mousedown 을 막아 포커스가 안 빠진다).
          // 다시 입력창을 누르면 그대로 다시 뜬다.
          onBlur={() => { if (slashOpen) setSlashDismissed(true); }}
          onFocus={(event) => { if (event.target.value.startsWith("/")) setSlashDismissed(false); }}
          onKeyDown={(event) => {
            // `/` 목록이 떠 있으면 ↑↓·Enter·Tab·Esc 는 목록 몫이다(한글 조합 중 Enter 는 조합 확정이라 건너뛴다)
            if (slashOpen && !event.nativeEvent.isComposing) {
              if (event.key === "ArrowDown") { event.preventDefault(); slashMenuRef.current?.move(1); return; }
              if (event.key === "ArrowUp") { event.preventDefault(); slashMenuRef.current?.move(-1); return; }
              if ((event.key === "Enter" && !event.shiftKey) || event.key === "Tab") {
                event.preventDefault();
                slashMenuRef.current?.pick();
                return;
              }
              if (event.key === "Escape") { event.preventDefault(); setSlashDismissed(true); return; }
            }
            // isComposing — 한글은 조합 중인 글자를 Enter 로 확정한다. 그 Enter 를
            // 전송으로 읽으면 "안녕하세" 까지만 보내고 마지막 글자를 잃는다.
            // 조합이 끝난 뒤의 Enter 만 전송이다(영문 입력에는 영향이 없다).
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              event.currentTarget.form.requestSubmit();
            }
          }}
        />
      </div>

<div className="composer-actions">
        {/* 실행 중이라도 입력이 있으면 보내기 — 되묻기의 답이거나, 지금 실행을 멈추고
            이어서 묻는 끼어들기다(submitMessage). 입력이 비어 있을 때만 정지 버튼. */}
        {isStreaming && !composerValue.trim() && !composerImages.length && !composerTables.length ? (
          <button type="button" className="send-action stop-action" onClick={stopStreaming} aria-label="중지">
            <span className="material-symbols-outlined">stop</span>
          </button>
        ) : (
          // 빈 입력이면 submitMessage 가 조용히 return 한다. 눌러도 되는 것처럼
          // 보이는데 아무 일이 없으면 고장으로 읽힌다 — 못 누른다는 걸 보여준다.
          <button
            type="submit"
            className="send-action"
            aria-label={pendingClarify ? "답변 보내기" : isStreaming ? "지금 답변을 멈추고 이어서 묻기" : "보내기"}
            title={pendingClarify ? "질문에 답하기" : isStreaming ? "지금 답변을 멈추고 이어서 묻기" : undefined}
            disabled={isStopping || (!composerValue.trim() && !composerImages.length && !composerTables.length)}
          >
            <span className="material-symbols-outlined">send</span>
          </button>
        )}
      </div>
    </form>
  );

  // 로그인 전에는 메인 화면을 그리지 않는다(자동 SSO 리다이렉트 직전 메인이 깜빡이는 것 방지).
  // 권한 없음 등 에러가 있을 때만 블러 오버레이를 보여주고,
  // SSO에서 막 돌아온 직후(처리 중)에는 로딩 표시 없이 빈 화면만 유지하다가 바로 메인으로 넘어간다.
  if (!session.token) {
    if (loginError) {
      return loginUnreachable
        ? <LoginOverlay error={loginError} onRetry={() => window.location.reload()} retryLabel="다시 시도" />
        : <LoginOverlay error={loginError} onRetry={retryLogin} />;
    }
    const returningFromSso = new URLSearchParams(window.location.search).has("token");
    return returningFromSso ? null : <LoginOverlay error="" />;
  }

  return (
    <SkillbookNav.Provider value={openSkillbook}>
      <div className={`app-shell ${sidebarCollapsed ? "sidebar-collapsed" : ""}`}>
        <aside className={`sidebar ${sidebarCollapsed ? "collapsed" : ""}`}>
          <div className="brand">
            {!sidebarCollapsed ? (
              <>
                <div className="brand-mark" onClick={goNewChat} style={{ cursor: "pointer" }}>
                  <WaveMark size={18} />
                </div>
                <div className="brand-text" onClick={goNewChat} style={{ cursor: "pointer" }}>
                  <h1>{BRAND}</h1>
                </div>
              </>
            ) : null}
            <button
              type="button"
              className="sidebar-toggle"
              onClick={() => setSidebarCollapsed((v) => !v)}
              aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
            >
              <span className="material-symbols-outlined">
                {sidebarCollapsed ? "left_panel_open" : "left_panel_close"}
              </span>
            </button>
          </div>

          <button className="primary-nav" onClick={createThread}>
            <span className="material-symbols-outlined">edit_square</span>
            <span className="primary-nav-label">새 대화</span>
          </button>

          <button type="button" className={view === "skills" ? "side-nav active" : "side-nav"}
                  onClick={() => openSkillbook()} title="스킬북">
            <span className="material-symbols-outlined">local_library</span>
            <span className="primary-nav-label">스킬북</span>
          </button>

          <div className="sidebar-section">
            <div className="sidebar-label">최근 대화</div>
            <ThreadList
              threads={session.threads}
              // 스킬북을 보는 동안에는 대화 목록에 선택 표시를 하지 않는다 — 두 곳이 동시에
              // 선택된 것처럼 보였다. 대화로 돌아오면 원래 대화가 다시 선택돼 보인다.
              activeThreadId={view === "skills" ? null : session.activeThread?.id}
              streamingThreadIds={new Set(Object.keys(streamingByThread))}
              onSelect={selectThread}
              onFavorite={favoriteThread}
              onRename={renameThread}
              onDelete={deleteThread}
              collapsed={sidebarCollapsed}
            />
            {session.threadsTruncated && !sidebarCollapsed ? (
              <button type="button" className="load-more load-more--threads"
                      disabled={loadingMore} onClick={() => loadOlder("threads")}>
                {loadingMore ? "불러오는 중…" : "이전 대화 더 보기"}
              </button>
            ) : null}
          </div>

          <div className="sidebar-footer">
            <UiVariantToggle />
            {/* 사용 가이드 · MCP 가이드 — 한 줄에 나란히(접으면 아이콘만 위아래로) */}
            <div className="meta-links">
              <button className="meta-link" type="button" onClick={() => setDocOpen(true)} title="사용 가이드">
                <span className="material-symbols-outlined">menu_book</span>
                <span>사용 가이드</span>
              </button>
              <button className="meta-link" type="button" onClick={() => setMcpGuideOpen(true)} title="MCP 가이드">
                <span className="material-symbols-outlined">hub</span>
                <span>MCP 가이드</span>
              </button>
            </div>
          </div>
        </aside>

        <div className="workspace" ref={workspaceRef}>
          <header className="topbar">
            <div className="topbar-left">
              <div className="model-selector" ref={modelMenuRef}>
                <button
                  type="button"
                  className="model-trigger"
                  onClick={() => setModelMenuOpen((v) => !v)}
                >
                  <span className="model-value">{selectedModel}</span>
                  <span className="material-symbols-outlined">
                    {modelMenuOpen ? "expand_less" : "expand_more"}
                  </span>
                </button>
                {modelMenuOpen ? (
                  <div className="model-menu">
                    {modelList.map((m) => (
                      <button
                        key={m}
                        type="button"
                        className={`model-menu-item ${m === selectedModel ? "active" : ""}`}
                        onClick={() => {
                          setSelectedModel(m);
                          setModelMenuOpen(false);
                        }}
                      >
                        <span>{m}</span>
                        {m === selectedModel ? (
                          <span className="material-symbols-outlined">check</span>
                        ) : null}
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>
            </div>

            <div className="topbar-right">
              <button type="button" className="voc-btn" onClick={() => setVocOpen(true)}
                      title="의견 보내기" aria-label="VOC 보내기">
                VOC
              </button>
              <div
                className="current-user"
                ref={userMenuRef}
                onClick={() => setUserMenuOpen((o) => !o)}
                style={{ cursor: "pointer", position: "relative" }}
              >
                <div className="avatar">{currentUserName.charAt(0).toUpperCase()}</div>
                <div>
                  <strong>{currentUserName}</strong>
                  <span>{session.user?.deptname || "Demo workspace"}</span>
                </div>
                {userMenuOpen && (
                  <div className="user-menu">
                    <button
                      type="button"
                      className="user-menu-item"
                      onClick={(e) => { e.stopPropagation(); logout(); }}
                    >
                      <span className="material-symbols-outlined">logout</span>
                      <span>로그아웃</span>
                    </button>
                  </div>
                )}
              </div>
            </div>
          </header>

          {view === "skills" ? (
            <main className="canvas canvas--skills">
              <SkillbookPage token={session.token} focusId={skillFocus} model={selectedModel}
                             onClose={() => setView("chat")} />
            </main>
          ) : (
          <main className={`canvas ${!messages.length && !pendingUser && !initializing ? "canvas--hero" : ""}`}>
            {!messages.length && !pendingUser && !initializing ? (
              <div className="hero-state">
                <WaveLines />
                <div className="hero-upper">
                  <div className="hero-heading">
                    <span className="hero-eyebrow">Work with AI-Agents for Value Evolution</span>
                    <h1>{BRAND}</h1>
                  </div>
                </div>
                <div className="hero-lower">
                  <div className="hero-composer-wrap">{composerForm}</div>
                  <div className="prompt-grid">
                    {[
                      { label: "Normal · Web ", title: "일반 대화", desc: "일반적인 대화 또는 일상 질문", icon: "chat", q: "안녕하세요 반갑습니다!" },
                      { label: "SQL", title: "테이블 검색", desc: "SQL Query를 사용하여 테이블 직접 검색", icon: "database", q: "SNOWMAN의 PART ID 테이블에서 찾아줘" },
                      { label: "API · Tool", title: "API · Tool 활용", desc: "업무용 API 또는 Tool을 활용하여 답변", icon: "build", q: "NXT12 랏 이력 검색해줘" },
                      { label: "RAG", title: "문서 검색", desc: "저장된 문서에 대한 검색에 활용", icon: "auto_stories", q: "RACB에 대해 용어사전에서 찾아줘" },
                    ].map((item) => (
                      <button
                        key={item.q}
                        type="button"
                        className="prompt-card"
                        onClick={() => {
                          setComposerValue(item.q);
                          composerRef.current?.focus();
                        }}
                      >
                        <span className="prompt-label">{item.label}</span>
                        <h4>{item.title}</h4>
                        <p>{item.desc}</p>
                        <span className="material-symbols-outlined prompt-icon">{item.icon}</span>
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            ) : null}

            <div className="message-list">
              {session.activeThread?.has_more ? (
                <button type="button" className="load-more" disabled={loadingMore}
                        onClick={() => loadOlder("messages")}>
                  {loadingMore ? "불러오는 중…" : "이전 대화 더 보기"}
                </button>
              ) : null}
              {(() => {
                const pairs = messagePairs;
                const lastPairIdx = pairs.length - 1;
                return pairs.map((pair, pairIdx) => {
                  const isLastPair = pairIdx === lastPairIdx;
                  // 아직 답변이 없는 저장 메시지가 pendingUser 와 중복될 때만 하나를 숨긴다.
                  // 이미 답변(중지됨 포함)이 붙은 과거 질문은 내용이 같아도 별도 턴이므로 유지한다.
                  const hideUser = !!pendingUser && isLastPair && !pair.assistant
                    && pair.user.content === pendingUser;
                  if (hideUser) return null;
                  return (
                    <MessagePair
                      key={pair.user.id}
                      pair={pair}
                      isLastPair={isLastPair}
                      lastUserRef={isLastPair ? lastUserRef : null}
                      hideUser={hideUser}
                      token={session.token}
                      activeThreadId={activeThreadId}
                      onDeletePair={deleteMessagePair}
                      streaming={!!pendingUser}
                    />
                  );
                });
              })()}
              {pendingUser ? (
                <div className="user-row" ref={pendingUserRef}>
                  <div className="user-bubble"><UserContent text={pendingUser} token={session.token} /></div>
                </div>
              ) : null}
              {/* 순서: 진행 pill → 추론 패널 → 결과(코드/테이블) → 해석 스트리밍 */}
              {!pendingReasoning?.length && !pendingAnswer && !hasPendingResult && pendingStage ? <PendingMessage stage={pendingStage} /> : null}
              {pendingReasoning?.length || pendingAnswer || hasPendingResult ? (
                <article className="assistant-message">
                  {pendingStage ? <PendingMessage stage={pendingStage} /> : null}
                  <div className="answer-group">
                    {pendingReasoning?.length ? (
                      // 스트리밍 내내 펼쳐 둔다(추론→결과→해석 전부 실시간으로 보이게).
                      // done 이 오면 이 스트리밍 렌더가 최종 AssistantMessage(추론 기본 접힘)로
                      // 교체되면서 자동으로 접힌다 → "다 끝나면 딱 닫힘".
                      <ReasoningPanel parts={pendingReasoning} live />
                    ) : null}
                    {hasPendingResult ? (
                      // 결과(코드/테이블)를 해석보다 먼저 — 툴이 끝나는 순서대로 카드가 쌓인다.
                      <ArtifactCards artifacts={pendingArtifacts} token={session.token}
                                     onClarify={(cid, answer) => answerClarify(activeThreadId, cid, answer)} />
                    ) : null}
                    {pendingAnswer ? (
                      // 해석 스트리밍 중에도 Markdown을 실시간 렌더링한다.
                      <section className="insight-card card">
                        <div className="card-top-accent"></div>
                        <div className="insight-row">
                          <span className="material-symbols-outlined">insights</span>
                          <MarkdownContent content={pendingAnswer} style={NO_TOP_MARGIN} />
                        </div>
                      </section>
                    ) : null}
                  </div>
                </article>
              ) : null}
            </div>
          </main>
          )}

          {showScrollTop ? (
            <button
              type="button"
              className="scroll-top-btn"
              onClick={() => workspaceRef.current?.scrollTo({ top: 0, behavior: "smooth" })}
              aria-label="맨 위로"
              title="맨 위로"
            >
              <span className="material-symbols-outlined" aria-hidden="true">arrow_upward</span>
            </button>
          ) : null}

          {view === "chat" && (messages.length || pendingUser) ? (
            <footer className="composer-wrap">{composerForm}</footer>
          ) : null}
        </div>
      </div>

      {docOpen ? <DocumentModal onClose={() => setDocOpen(false)} /> : null}
      {mcpGuideOpen ? <McpGuideModal token={session.token} onClose={() => setMcpGuideOpen(false)} /> : null}
      {vocOpen ? <VocModal token={session.token} user={session.user} onClose={() => setVocOpen(false)} /> : null}
    </SkillbookNav.Provider>
  );
}

// 위젯(embed) 화면이 그대로 다시 쓰는 것들 — frontend/src/EmbedApp.jsx
export {
  AssistantMessage, ArtifactCards, EvidenceButton, FeedbackBar, MarkdownContent, NoticeBanner, PendingMessage, ReasoningPanel,
  ResultsDownloadButton,
  mergeArtifact, normalizeArtifacts, api, ANSWER_HOLD_CHARS,
  // 위젯(EmbedApp)이 자기 모양으로 그릴 때 같은 규칙을 쓰려고 꺼낸다
  useMailSend, useStoredBody, withSandboxShim, BodyPlaceholder, formatBytes, MAIL_BODY_LIMIT, formatSql, copyToClipboard,
};
