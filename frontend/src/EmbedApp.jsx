// 위젯(embed) — 다른 사내 사이트의 팝업 안에서 뜨는 미니 WAVE.
//
// 상대 사이트는 <script src="https://WAVE/embed.js"> 만 넣는다(frontend/public/embed.js).
// 그 스크립트가 버튼·팝업을 만들고 이 화면(/embed)을 iframe 으로 띄우며, 화면 캡처도 맡는다.
// 이 화면은 대화만 한다 — 사이드바·스킬북·설정은 없다. 큰 표·차트는 [WAVE 에서 크게 열기].
//
// 답변은 위젯용 모양(EmbedAnswer — 상자 없는 글·작은 표, SQL·되묻기·메일·레포트도 위젯 모양)으로 그린다.
// 발송 같은 규칙은 App.jsx 와 같은 훅을 쓴다(useMailSend 등). 질문 보내기·실시간
// 받기는 App 의 큰 컴포넌트 안에 묶여 있어 떼어 오지 않고, 여기서 필요한 만큼만 따로 둔다.
//
// 로그인 — 두 길(qai_utils/embed.py):
//   a) 상대 사이트가 SSO 토큰을 넘겨주면(embed.js 의 WAVE.login) 로그인 화면 없이 바로
//   b) 아니면 [SSO 로 로그인] → 작은 창에서 WAVE 로그인 → 일회용 코드로 결과를 받아 온다
// 세션은 이 위젯 전용 키에 둔다. 브라우저가 사이트마다 따로 보관하므로 사이트별로 한 번 로그인한다.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import WaveMark from "./WaveMark";
import WaveWhale from "./WaveWhale";
import { applyLiveEvent, isLiveEvent, readSse } from "./stream";
import {
  ANSWER_HOLD_CHARS, ArtifactCards, EvidenceButton, FeedbackBar, MarkdownContent, NoticeBanner, ReasoningPanel,
  ResultsDownloadButton,
  api, normalizeArtifacts,
  useMailSend, useStoredBody, withSandboxShim, BodyPlaceholder, formatBytes, MAIL_BODY_LIMIT, formatSql, copyToClipboard,
  SlashMenu, slashMatches, isPlainEnter, newlineKey,
} from "./App";

const TOKEN_KEY = "qai_embed_token";
const THREAD_KEY = "qai_embed_thread";
const SYNC_KEY = "qai_embed_sync";         // 화면 동기화 켬/끔 — 사이트마다 기억(기본 끔)
const MAX_ATTACH = 5;                      // 서버 한도와 같다(qai_utils/voc.MAX_IMAGES)
const MAX_SIDE = 2000;                     // 붙여넣은 그림 긴 변 — embed.js 캡처와 같은 기준
const MAX_BYTES = 4.5 * 1024 * 1024;       // 첨부 한도(장당 5MB) 아래로

/** 이미지 파일 → data URL. 긴 변 2000px·4.5MB 를 넘으면 줄인다(PNG → 안 되면 JPEG). */
function shrinkImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      const k = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
      const c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(img.naturalWidth * k));
      c.height = Math.max(1, Math.round(img.naturalHeight * k));
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      let out = c.toDataURL("image/png");
      if (out.length * 0.75 > MAX_BYTES) out = c.toDataURL("image/jpeg", 0.85);
      if (out.length * 0.75 > MAX_BYTES) out = c.toDataURL("image/jpeg", 0.7);
      resolve(out);
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("image")); };
    img.src = url;
  });
}
const IMAGE_NOTE_RE = /\n\n\[이미지 (\d+)장 첨부\]$/;
const PAGE_NOTE_RE = /\n\n\[화면 내용 첨부\]$/;     // 서버 qai_utils/page_context.STORED_NOTE

/** 짧은 지문(FNV-1a) — 화면 내용이 바뀌었는지만 본다. */
function fingerprint(str) {
  let h = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193); }
  return (h >>> 0).toString(36) + ":" + str.length;
}

const store = {
  get(k) { try { return localStorage.getItem(k) || ""; } catch { return ""; } },
  set(k, v) { try { v ? localStorage.setItem(k, v) : localStorage.removeItem(k); } catch { /* 막힘 */ } },
  sget(k) { try { return sessionStorage.getItem(k) || ""; } catch { return ""; } },
  sset(k, v) { try { v ? sessionStorage.setItem(k, v) : sessionStorage.removeItem(k); } catch { /* 막힘 */ } },
};

const IN_FRAME = window.parent !== window;
// 어느 사이트에 떠 있나 — embed.js 가 iframe 주소에 싣는다. 질문마다 함께 보내 저장하고, 사이트 전용 스킬을 거른다.
const SOURCE = { kind: "widget", origin: new URLSearchParams(window.location.search).get("host") || "" };
const FILL_ASK = /채워|채우|입력|기입|작성|넣어|fill/i;   // 이런 질문이면 사이트 입력칸 목록을 같이 보낸다
const postParent = (msg) => { if (IN_FRAME) window.parent.postMessage(msg, "*"); };

function pairsOf(messages) {
  const out = [];
  for (let i = 0; i < (messages || []).length; i++) {
    if (messages[i].role !== "user") continue;
    const assistant = messages[i + 1]?.role === "assistant" ? messages[i + 1] : null;
    out.push({ user: messages[i], assistant });
    if (assistant) i++;
  }
  return out;
}

// 첫 화면 질문 예시 — 누르면 입력창에 채운다(바로 보내지 않는다). 차트는 글자로 못 읽으니 영역 선택도 띄운다.
const EXAMPLES = [
  ["summarize", "이 화면 내용 요약해줘", ""],
  ["monitoring", "이 차트 해석해줘", "area"],
];

const TABLE_PREVIEW_ROWS = 5;
// WAVE 본 화면을 새 탭으로 — 대화가 있으면 그 대화로 바로(main.jsx 의 ?thread=)
const openFullWave = (threadId) => window.open(
  `${window.location.origin}/${threadId ? `?thread=${encodeURIComponent(threadId)}` : ""}`, "_blank", "noopener");
/** 결과 엑셀 내려받기 — 일반 화면과 같은 서버 경로(/api/result/{id}/excel: 모든 탭, 5만 행 넘으면 xlsx+CSV zip). */
async function downloadResult(resultId, token) {
  const res = await fetch(`/api/result/${resultId}/excel`, { headers: { "X-Session-Token": token } });
  if (!res.ok) throw new Error(res.status === 404 ? "보관 기간이 지나 파일이 지워졌습니다." : `내려받지 못했습니다(오류 ${res.status}).`);
  const zip = /zip/i.test(res.headers.get("content-type") || "");
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url; a.download = `${resultId}.${zip ? "zip" : "xlsx"}`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const cellText = (v) => (v === null || v === undefined ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

/** 표 크게 보기 — 위젯 창(머리줄 아래)을 덮는 판. 일반 화면 표 탐색기(TableModal)처럼
 *  전체 데이터를 서버에서 쪽 단위로 받아 온다(/api/result/{id}/rows — 검색·정렬·쪽 나누기는 서버가).
 *  브라우저에는 한 쪽(최대 SHEET_PAGE_SIZES 의 큰 값)만 올라오므로 큰 결과여도 무겁지 않다.
 *  result_id 가 없는(저장 안 된) 표는 받아 온 행 안에서만 검색·정렬한다. */
const SHEET_PAGE_SIZES = [100, 500, 1000];
/** 찾은 글자를 칸 안에서 강조 — 대소문자 무시, 첫 군데만(칸이 짧다). */
function marked(text, q) {
  const k = q.trim();
  if (!k) return text;
  const at = text.toLowerCase().indexOf(k.toLowerCase());
  if (at < 0) return text;
  return <>{text.slice(0, at)}<mark>{text.slice(at, at + k.length)}</mark>{text.slice(at + k.length)}</>;
}
function TableSheet({ tabs, title, threadId, onClose, start = 0, onDownload, downloading, resultId, token }) {
  const [ti, setTi] = useState(start);
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState(null);             // {field, dir}
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(SHEET_PAGE_SIZES[0]);
  const [srv, setSrv] = useState(null);               // {rows, total} — 서버에서 받은 한 쪽
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const server = Boolean(resultId && token);
  useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  useEffect(() => {
    if (!server) return undefined;
    setLoading(true); setErr("");
    let alive = true;
    const t = setTimeout(() => {
      const q = new URLSearchParams({ tab: String(ti), page: String(page), page_size: String(pageSize) });
      if (search.trim()) q.set("search", search.trim());
      if (sort) { q.set("sort_field", sort.field); q.set("sort_dir", sort.dir); }
      api(token, `/api/result/${resultId}/rows?${q.toString()}`)
        .then((d) => { if (alive) setSrv({ rows: d.rows ?? [], total: Number(d.total ?? 0) }); })
        .catch((e) => { if (alive) setErr(e?.message || "전체 데이터를 불러오지 못했습니다."); })
        .finally(() => { if (alive) setLoading(false); });
    }, search ? 300 : 0);
    return () => { alive = false; clearTimeout(t); };
  }, [server, resultId, token, ti, page, pageSize, search, sort]);

  const tab = tabs[ti] || tabs[0];
  const cols = (tab.columns || []).map((c) => (typeof c === "string" ? { field: c, label: c } : c));
  // 서버 모드가 아니면(또는 첫 응답 전·실패 시) 받아 온 행으로 검색·정렬·쪽 나누기
  const local = useMemo(() => {
    let rows = tab.rows || [];
    const q = search.trim().toLowerCase();
    if (q) rows = rows.filter((r) => cols.some((c) => cellText(r[c.field]).toLowerCase().includes(q)));
    if (sort) {
      const k = sort.dir === "asc" ? 1 : -1;
      rows = [...rows].sort((a, b) => {
        const x = a[sort.field], y = b[sort.field];
        const nx = Number(x), ny = Number(y);
        const cmp = x !== "" && y !== "" && !Number.isNaN(nx) && !Number.isNaN(ny) ? nx - ny : cellText(x).localeCompare(cellText(y));
        return cmp * k;
      });
    }
    return rows;
  }, [tab, search, sort]); // eslint-disable-line react-hooks/exhaustive-deps
  const useSrv = server && srv && !err;
  const total = useSrv ? srv.total : local.length;
  const rows = useSrv ? srv.rows : local.slice((page - 1) * pageSize, page * pageSize);
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const from = total ? (page - 1) * pageSize + 1 : 0;
  const to = Math.min(total, page * pageSize);
  const numeric = (f) => rows.length > 0 && rows.every((r) => r[f] === "" || r[f] == null || !Number.isNaN(Number(r[f])));
  const name = (t, i) => (t.title && t.title !== "result" ? t.title : i === 0 ? title : `표 ${i + 1}`);
  const pickTab = (i) => { setTi(i); setSearch(""); setSort(null); setPage(1); setSrv(null); };
  const toggleSort = (f) => {
    setSort((s) => (!s || s.field !== f ? { field: f, dir: "asc" } : s.dir === "asc" ? { field: f, dir: "desc" } : null));
    setPage(1);
  };
  return (
    <div className="em-sheet" role="dialog" aria-modal="true" aria-label={name(tab, ti)}>
      <div className={`em-sheet-h${tabs.length > 1 ? " tabbed" : ""}`}>
        {tabs.length > 1 ? (
          <div className="em-tabs" role="tablist" aria-label="표 고르기">
            {tabs.map((t, i) => (
              <button type="button" role="tab" key={i} aria-selected={i === ti} onClick={() => pickTab(i)}>{name(t, i)}</button>
            ))}
          </div>
        ) : <b>{name(tab, ti)}</b>}
        <span />
        {onDownload ? (
          <button type="button" className="em-icon" onClick={onDownload} disabled={downloading} title="엑셀 내려받기" aria-label="엑셀 내려받기">
            <span className="material-symbols-outlined">{downloading ? "hourglass_empty" : "file_download"}</span>
          </button>
        ) : null}
        <button type="button" className="em-icon" onClick={() => openFullWave(threadId)} title="WAVE에서 열기" aria-label="WAVE에서 열기">
          <span className="material-symbols-outlined">open_in_new</span>
        </button>
        <button type="button" className="em-icon" onClick={onClose} title="닫기" aria-label="닫기" autoFocus>
          <span className="material-symbols-outlined">close</span>
        </button>
      </div>
      <div className="em-sheet-bar">
        <label className="em-sheet-search">
          <span className="material-symbols-outlined">search</span>
          <input type="search" value={search} placeholder="표에서 찾기" aria-label="표에서 찾기"
            onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
          {search.trim() && !loading ? <em>{total.toLocaleString()}행 찾음</em> : null}
          {search ? (
            <button type="button" className="em-sheet-clear" onClick={() => { setSearch(""); setPage(1); }} aria-label="찾기 지우기">
              <span className="material-symbols-outlined">close</span>
            </button>
          ) : null}
        </label>
      </div>
      {err ? <p className="em-sheet-more bad">{err} 받아 온 행만 보여 줍니다.</p> : null}
      <div className={`em-sheet-scroll${loading ? " loading" : ""}`}>
        <table>
          <thead><tr>{cols.map((c) => (
            <th key={c.field} className={numeric(c.field) ? "n" : ""}
              aria-sort={sort?.field === c.field ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
              <button type="button" onClick={() => toggleSort(c.field)}>
                {c.label || c.field}
                {sort?.field === c.field ? <span className="material-symbols-outlined">{sort.dir === "asc" ? "arrow_upward" : "arrow_downward"}</span> : null}
              </button>
            </th>
          ))}</tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>{cols.map((c) => <td key={c.field} className={numeric(c.field) ? "n" : ""}>{marked(cellText(r[c.field]), search)}</td>)}</tr>
            ))}
          </tbody>
        </table>
        {!loading && !rows.length ? <p className="em-sheet-empty">{search ? "찾는 내용이 없습니다." : "행이 없습니다."}</p> : null}
      </div>
      <div className="em-sheet-foot">
        <span>{total ? `${from.toLocaleString()}–${to.toLocaleString()} / ${total.toLocaleString()}행` : "0행"}{loading ? " · 불러오는 중" : ""}</span>
        {/* 한 번에 볼 행 수 — 쪽 넘김 옆(검색창을 넓게 쓰려고 아래로 내렸다) */}
        <label className="em-size">
          <select value={pageSize} aria-label="한 번에 볼 행 수" onChange={(e) => { setPageSize(Number(e.target.value)); setPage(1); }}>
            {SHEET_PAGE_SIZES.map((n) => <option key={n} value={n}>{n}행씩</option>)}
          </select>
          <span className="material-symbols-outlined">expand_more</span>
        </label>
        <button type="button" className="em-icon" onClick={() => setPage((p) => Math.max(1, p - 1))} disabled={page <= 1} aria-label="이전 쪽">
          <span className="material-symbols-outlined">chevron_left</span>
        </button>
        <span className="em-sheet-page">{page} / {pages}</span>
        <button type="button" className="em-icon" onClick={() => setPage((p) => Math.min(pages, p + 1))} disabled={page >= pages} aria-label="다음 쪽">
          <span className="material-symbols-outlined">chevron_right</span>
        </button>
      </div>
    </div>
  );
}

/** 작은 창용 표 — 앞 몇 행만. [크게 보기] 는 위젯 안에서 판으로 연다(TableSheet). */
function EmbedTable({ art, token, threadId }) {
  const [sheet, setSheet] = useState(false);
  const [ti, setTi] = useState(0);                   // 표가 여러 장이면 고른 탭
  const [dl, setDl] = useState("");                  // "" | "busy" | 오류 문구
  const download = art.result_id && token ? () => {
    if (dl === "busy") return;
    setDl("busy");
    downloadResult(art.result_id, token).then(() => setDl("")).catch((e) => setDl(e.message));
  } : null;
  // 저장된 답변은 표를 빼고 result_id 만 남기기도 한다 — 그때는 서버에서 받아 온다(일반 화면 TablesCard 와 같다).
  const [tabs, setTabs] = useState(art.tabs?.length ? art.tabs : null);
  useEffect(() => {
    if (tabs !== null || !art.result_id) return;
    let alive = true;
    api(token, `/api/result/${art.result_id}`)
      .then((d) => alive && setTabs(d.tabs ?? []))
      .catch(() => alive && setTabs([]));
    return () => { alive = false; };
  }, [art.result_id]); // eslint-disable-line react-hooks/exhaustive-deps
  if (tabs === null) return <div className="em-tbl em-tbl-loading" aria-label="표 불러오는 중" />;
  const tab = tabs[ti] || tabs[0];
  if (!tab?.columns?.length) return null;
  const tabName = (t, i) => (t.title && t.title !== "result" ? t.title : i === 0 ? art.title || "조회 결과" : `표 ${i + 1}`);
  const cols = tab.columns.map((c) => (typeof c === "string" ? { field: c, label: c } : c));
  const rows = (tab.rows || []).slice(0, TABLE_PREVIEW_ROWS);
  const total = Number(tab.total_rows ?? art.rows ?? (tab.rows || []).length) || 0;
  const numeric = (f) => rows.length > 0 && rows.every((r) => r[f] === "" || r[f] == null || !Number.isNaN(Number(r[f])));
  return (
    <div className="em-tbl">
      <div className={`em-tbl-h${tabs.length > 1 ? " tabbed" : ""}`}>
        {tabs.length > 1 ? (
          // 표가 여러 장이면 제목 자리에 탭(밑줄) — 열 이름과 헷갈리지 않게 머리줄에 둔다
          <div className="em-tabs" role="tablist" aria-label="표 고르기">
            {tabs.map((t, i) => (
              <button type="button" role="tab" key={i} aria-selected={i === ti} onClick={() => setTi(i)}>{tabName(t, i)}</button>
            ))}
          </div>
        ) : <b>{tabName(tab, ti)}</b>}
        <span>{total.toLocaleString()}행{total > rows.length ? ` 중 ${rows.length}행` : ""}</span>
        <button type="button" className="em-tbl-ic" onClick={() => setSheet(true)} title="크게 보기" aria-label="크게 보기">
          <span className="material-symbols-outlined">open_in_full</span>
        </button>
        {download ? (
          <button type="button" className="em-tbl-ic" onClick={download} disabled={dl === "busy"} title="엑셀 내려받기" aria-label="엑셀 내려받기">
            <span className="material-symbols-outlined">{dl === "busy" ? "hourglass_empty" : "file_download"}</span>
          </button>
        ) : null}
      </div>
      {dl && dl !== "busy" ? <p className="em-tbl-err" role="alert">{dl}</p> : null}
      <div className="em-tbl-scroll">
        <table>
          <thead><tr>{cols.map((c) => <th key={c.field} className={numeric(c.field) ? "n" : ""}>{c.label || c.field}</th>)}</tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>{cols.map((c) => <td key={c.field} className={numeric(c.field) ? "n" : ""}>{cellText(r[c.field])}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
      {sheet ? <TableSheet tabs={tabs} start={ti} resultId={art.result_id} token={token} onDownload={download} downloading={dl === "busy"} title={art.title || "조회 결과"} threadId={threadId} onClose={() => setSheet(false)} /> : null}
    </div>
  );
}

/** 판(머리줄 아래를 덮는 창)을 Esc 로 닫는다 — 표·레포트·근거·대화 목록이 같이 쓴다. */
function useEscClose(onClose) {
  useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
}

/** HTML 을 파일로 내려받는다(레포트). 서버 왕복 없이 화면에 있는 본문 그대로. */
function downloadHtml(html, title) {
  const url = URL.createObjectURL(new Blob([html], { type: "text/html;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url; a.download = `${String(title || "레포트").replace(/[\\/:*?"<>|]+/g, "_")}.html`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** SQL — 표 위에 접힘 줄로(일반 화면처럼 SQL → 표 → 해석). 펼치면 밝은 코드 상자. */
const SQL_WORDS = /\b(SELECT|FROM|WHERE|AND|OR|NOT|IN|IS|NULL|AS|ON|JOIN|LEFT|RIGHT|INNER|OUTER|FULL|GROUP|ORDER|BY|HAVING|LIMIT|OFFSET|UNION|ALL|DISTINCT|CASE|WHEN|THEN|ELSE|END|WITH|BETWEEN|LIKE|ASC|DESC|COUNT|SUM|AVG|MIN|MAX|OVER|PARTITION|FETCH|FIRST|ROWS|ONLY)\b/i;
function sqlTokens(line) {
  return line.split(/('(?:[^']|'')*'|\b[A-Za-z_]+\b)/).map((t, i) => (
    !t ? null : t.startsWith("'") ? <span key={i} className="s">{t}</span>
      : SQL_WORDS.test(t) && /^[A-Za-z_]+$/.test(t) ? <span key={i} className="k">{t}</span> : t
  ));
}
function EmbedSql({ sql }) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const formatted = useMemo(() => formatSql(sql), [sql]);
  if (!sql) return null;
  const lines = formatted.split("\n");
  const copy = async () => { await copyToClipboard(sql); setCopied(true); setTimeout(() => setCopied(false), 1500); };
  return (
    <div className="em-sql">
      <button type="button" className="em-sql-t" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span className="material-symbols-outlined">{open ? "expand_less" : "expand_more"}</span>SQL<em>{lines.length}줄</em>
      </button>
      {open ? (
        <div className="em-sql-code">
          <button type="button" className="em-sql-copy" onClick={copy} title={copied ? "복사했습니다" : "복사"} aria-label="SQL 복사">
            <span className="material-symbols-outlined">{copied ? "check" : "content_copy"}</span>
          </button>
          <pre>{lines.map((l, i) => <span key={i}>{sqlTokens(l)}{i < lines.length - 1 ? "\n" : ""}</span>)}</pre>
        </div>
      ) : null}
    </div>
  );
}

/** 되묻기 — 답을 기다리는 동안은 질문과 고를 거리 묶음, 답한 뒤에는 한 줄로 접힌다.
 *  입력창에 쓴 글도 이 질문의 답으로 간다(EmbedApp.send). */
function EmbedClarify({ clarify, onAnswer }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!clarify) return null;
  const status = clarify.status || "pending";
  const live = status === "pending" && typeof onAnswer === "function";
  const choices = Array.isArray(clarify.choices) ? clarify.choices : [];
  if (status === "answered") {
    return (
      <p className="em-asked"><span className="material-symbols-outlined">check_circle</span>
        <span>{clarify.question} <b>{clarify.answer}</b></span></p>
    );
  }
  const ended = {
    expired: "답이 없어 시간이 지났습니다. 무난한 해석으로 진행했습니다.",
    cancelled: "답하기 전에 실행이 멈췄습니다.",
    interrupted: "답 대신 새 질문을 보내 이 질문은 넘어갔습니다.",
  }[status];
  const pick = async (c) => {
    setBusy(true); setError("");
    try { await onAnswer(clarify.id, c); } catch (e) { setError(e?.message || "답을 보내지 못했습니다."); setBusy(false); }
  };
  return (
    <div className="em-ask">
      <p className="em-ask-q">{clarify.question}</p>
      {live && choices.length ? (
        <div className="em-ask-list" role="group" aria-label="고를 거리">
          {choices.map((c, i) => (
            <button type="button" key={`${c}-${i}`} disabled={busy} onClick={() => pick(c)}>
              <span className="material-symbols-outlined">radio_button_unchecked</span>{c}
            </button>
          ))}
        </div>
      ) : null}
      {live ? <p className="em-ask-hint">{choices.length ? "목록에 없으면 아래 입력창에 적으면 됩니다." : "아래 입력창에 답을 적어 주세요."}</p> : null}
      {ended ? <p className="em-ask-hint">{ended}</p> : null}
      {error ? <p className="em-ask-err" role="alert">{error}</p> : null}
    </div>
  );
}

/** HTML 판 — 레포트·메일 본문을 위젯 안에서 크게. 일반 화면 미리보기와 같은 칸막이(allow-scripts 만). */
function HtmlSheet({ title, html, onClose }) {
  useEscClose(onClose);
  return (
    <div className="em-sheet" role="dialog" aria-modal="true" aria-label={title}>
      <div className="em-sheet-h">
        <b className="em-sheet-name">{title}</b>
        <button type="button" className="em-icon" onClick={() => downloadHtml(html, title)} title="내려받기" aria-label="내려받기">
          <span className="material-symbols-outlined">file_download</span>
        </button>
        <button type="button" className="em-icon" onClick={onClose} title="닫기" aria-label="닫기" autoFocus>
          <span className="material-symbols-outlined">close</span>
        </button>
      </div>
      <iframe className="em-html-full" sandbox="allow-scripts" referrerPolicy="no-referrer" srcDoc={withSandboxShim(html)} title={title} />
    </div>
  );
}

/** HTML 레포트 — 작은 미리보기가 붙은 한 줄. 누르면 위젯 안 판으로 크게. */
function EmbedReport({ doc, token }) {
  const [open, setOpen] = useState(false);
  const body = useStoredBody(token, doc?.body_id, doc?.html);
  const ready = typeof body.html === "string";
  const title = doc?.title || "레포트";
  const sub = body.loading ? "불러오는 중…" : body.gone ? "보관기간이 지나 삭제됨" : body.error ? body.error : "HTML 레포트";
  return (
    <>
      <div className={`em-doc${ready ? "" : " off"}`} role="button" tabIndex={ready ? 0 : -1} aria-label={`${title} 크게 보기`}
        onClick={() => ready && setOpen(true)} onKeyDown={(e) => { if (ready && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); setOpen(true); } }}>
        <div className="em-doc-thumb" aria-hidden="true">
          {ready ? <iframe sandbox="allow-scripts" referrerPolicy="no-referrer" srcDoc={withSandboxShim(body.html)} tabIndex={-1} title="" /> : null}
        </div>
        <div className="em-doc-t"><b>{title}</b><small>{sub}</small></div>
        {ready ? (
          <button type="button" className="em-tbl-ic" onClick={(e) => { e.stopPropagation(); downloadHtml(body.html, title); }} title="내려받기" aria-label="내려받기">
            <span className="material-symbols-outlined">file_download</span>
          </button>
        ) : null}
      </div>
      {open && ready ? <HtmlSheet title={title} html={body.html} onClose={() => setOpen(false)} /> : null}
    </>
  );
}

/** 메일 확인 — 발송 규칙은 일반 카드와 같은 훅(useMailSend). 보낸 메일은 한 줄로 줄어든다. */
function EmbedMail({ mail, token }) {
  const body = useStoredBody(token, mail?.body_id, mail?.body_html);
  const [full, setFull] = useState(false);
  const { state, busy, error, known, sent, send } = useMailSend(mail, token);
  if (!mail) return null;
  const bytes = Number(mail.bytes ?? mail.body_bytes ?? 0);
  const over = bytes >= MAIL_BODY_LIMIT;
  const ready = typeof body.html === "string";
  if (sent) {
    return <p className="em-sent"><span className="material-symbols-outlined">mark_email_read</span><span>메일을 보냈습니다: {mail.subject}</span></p>;
  }
  const stale = known === "gone" || state.expired;
  const files = mail.attachments || [];
  return (
    <div className="em-mail">
      <div className="em-mail-h"><span className="material-symbols-outlined">mail</span><b>{mail.subject}</b><span>{stale ? "만료됨" : "보내기 전"}</span></div>
      <dl>
        <dt>받는 사람</dt>
        <dd>{(mail.to || []).join(", ") || "나"}<small>지금은 본인에게만 보낼 수 있습니다</small></dd>
        {mail.cc?.length ? <><dt>참조</dt><dd>{mail.cc.join(", ")}</dd></> : null}
        {files.length ? (
          <><dt>첨부</dt><dd>{files.map((f, i) => (
            <span className="em-file" key={i}>
              <span className="material-symbols-outlined">{f.kind === "body" || f.kind === "html" ? "description" : "table_view"}</span>{f.filename}
            </span>
          ))}</dd></>
        ) : null}
      </dl>
      {mail.external?.length ? (
        <p className="em-mail-warn"><span className="material-symbols-outlined">warning</span>사외 주소가 있습니다: {mail.external.join(", ")}</p>
      ) : null}
      <div className="em-mail-prev">
        {ready ? <iframe sandbox="allow-scripts" referrerPolicy="no-referrer" srcDoc={withSandboxShim(body.html)} tabIndex={-1} title="메일 본문 미리보기" />
          : <BodyPlaceholder state={body} />}
      </div>
      {error ? <p className="em-mail-err" role="alert">{error}</p> : null}
      {over ? <p className="em-mail-err">본문이 {formatBytes(bytes)}로 1MB 제한을 넘어 보낼 수 없습니다.</p> : null}
      <div className="em-mail-act">
        <button type="button" className="em-link" onClick={() => setFull(true)} disabled={!ready}>
          <span className="material-symbols-outlined">open_in_full</span>본문 전체 보기
        </button>
        {stale ? (
          <span className="em-mail-stale">{state.expired ? "준비한 지 오래되어 만료됐습니다" : "오래된 카드입니다. 다시 준비해 주세요"}</span>
        ) : (
          <button type="button" className="em-primary" onClick={send} disabled={busy || over}>
            <span className="material-symbols-outlined">send</span>{busy ? "보내는 중…" : "보내기"}
          </button>
        )}
      </div>
      {full && ready ? <HtmlSheet title={mail.subject || "메일 본문"} html={body.html} onClose={() => setFull(false)} /> : null}
    </div>
  );
}

/** 근거 문서 보기 — 일반 화면의 큰 문서 창 대신 위젯 안 판. 문서는 맨 위 이름을 눌러 바꾸고,
 *  페이지는 탭(인용한 쪽엔 주황 점), 폭에 맞춘 그림을 확대·축소한다. 카드(목록)는 일반 화면 것 그대로. */
const EV_ZOOMS = [1, 1.5, 2, 3];
function EvidenceSheet({ docs, initialDoc = 0, token, onClose }) {
  const start = Math.min(Math.max(initialDoc, 0), docs.length - 1);
  const firstCited = (d) => Math.max(0, d?.files.findIndex((f) => d.citedPages.has(f.page)) ?? 0);
  const [di, setDi] = useState(start);
  const [fi, setFi] = useState(() => firstCited(docs[start]));
  const [zi, setZi] = useState(0);
  const [menu, setMenu] = useState(false);
  const [urls, setUrls] = useState({});
  const [error, setError] = useState("");
  const stageRef = useRef(null);
  const center = useRef(null);                  // 확대 전 보던 자리(비율) — 확대 뒤에도 그 자리를 보게
  const drag = useRef(null);
  const [dragging, setDragging] = useState(false);
  useEscClose(useCallback(() => (menu ? setMenu(false) : onClose()), [menu, onClose]));
  const zoomTo = (next) => {
    const el = stageRef.current;
    if (el) center.current = { x: (el.scrollLeft + el.clientWidth / 2) / el.scrollWidth, y: (el.scrollTop + el.clientHeight / 2) / el.scrollHeight };
    setZi(Math.min(EV_ZOOMS.length - 1, Math.max(0, next)));
  };
  useEffect(() => {
    const el = stageRef.current, c = center.current;
    if (!el || !c) return;
    center.current = null;
    el.scrollLeft = c.x * el.scrollWidth - el.clientWidth / 2;
    el.scrollTop = c.y * el.scrollHeight - el.clientHeight / 2;
  }, [zi]);
  // 확대했을 때 끌어서 옮기기(손바닥). 맞춤 상태에서는 보통 스크롤.
  const onDown = (e) => {
    if (zi === 0 || e.button !== 0) return;
    const el = stageRef.current;
    drag.current = { x: e.clientX, y: e.clientY, l: el.scrollLeft, t: el.scrollTop };
    setDragging(true);
    e.currentTarget.setPointerCapture?.(e.pointerId);
    e.preventDefault();
  };
  const onMove = (e) => {
    const d = drag.current, el = stageRef.current;
    if (!d || !el) return;
    el.scrollLeft = d.l - (e.clientX - d.x);
    el.scrollTop = d.t - (e.clientY - d.y);
  };
  const onUp = () => { drag.current = null; setDragging(false); };
  const doc = docs[di];
  const file = doc?.files[fi];
  useEffect(() => {
    const names = (doc?.files || []).map((f) => f.name).filter((n) => !urls[n]);
    if (!names.length) return undefined;
    let alive = true;
    api(token, "/api/rag-images", { method: "POST", body: JSON.stringify({ names }) })
      .then((r) => { if (alive) setUrls((u) => ({ ...u, ...(r.urls || {}) })); })
      .catch((e) => { if (alive) setError(e?.message || "문서 그림을 받지 못했습니다."); });
    return () => { alive = false; };
  }, [doc]); // eslint-disable-line react-hooks/exhaustive-deps
  const pick = (i) => { setDi(i); setFi(firstCited(docs[i])); setZi(0); setMenu(false); setError(""); };
  const pageLabel = (f, i) => (f.page != null ? `${f.page}p` : `${i + 1}쪽`);
  const cited = docs.map((d, i) => [d, i]).filter(([d]) => d.cited);
  const extra = docs.map((d, i) => [d, i]).filter(([d]) => !d.cited);
  const row = ([d, i]) => (
    <button type="button" key={i} className={i === di ? "on" : ""} onClick={() => pick(i)}>
      <span className={`em-ev-dot${d.cited ? "" : " muted"}`} />
      <span className="t">{d.title}</span>
      <small className={d.citedPages.size ? "" : "g"}>
        {d.citedPages.size ? `인용 ${[...d.citedPages].sort((a, b) => a - b).map((p) => `${p}p`).join(", ")}` : `${d.files.length}쪽`}
      </small>
    </button>
  );
  const n = doc?.files.length || 0;
  return (
    <div className="em-sheet em-ev" role="dialog" aria-modal="true" aria-label={doc?.title || "근거 문서"}>
      <div className="em-ev-h">
        <button type="button" className={`em-ev-doc${menu ? " open" : ""}`} aria-expanded={menu} onClick={() => setMenu((v) => !v)}
          disabled={docs.length < 2} title={docs.length > 1 ? "다른 문서 보기" : undefined}>
          <b>{doc?.title}</b>{docs.length > 1 ? <span className="material-symbols-outlined">expand_more</span> : null}
        </button>
        <button type="button" className="em-icon" onClick={onClose} title="닫기" aria-label="닫기" autoFocus>
          <span className="material-symbols-outlined">close</span>
        </button>
      </div>
      {menu ? (
        <div className="em-ev-menu" role="menu">
          {cited.length ? <><p>인용 문서 {cited.length}건</p>{cited.map(row)}</> : null}
          {cited.length && extra.length ? <hr /> : null}
          {extra.length ? <><p>{cited.length ? "추가 문서" : "근거 문서"} {extra.length}건</p>{extra.map(row)}</> : null}
        </div>
      ) : null}
      {n > 1 ? (
        <div className="em-tabs em-ev-tabs" role="tablist" aria-label="페이지">
          {doc.files.map((f, i) => (
            <button type="button" role="tab" key={f.name} aria-selected={i === fi} onClick={() => { setFi(i); setZi(0); }}>
              {doc.citedPages.has(f.page) ? <span className="em-ev-dot" /> : null}{pageLabel(f, i)}
            </button>
          ))}
        </div>
      ) : null}
      <div ref={stageRef} className={`em-ev-stage${zi ? " zoomed" : ""}${dragging ? " dragging" : ""}`}
        onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}
        onWheel={(e) => { if (e.ctrlKey || e.metaKey) { e.preventDefault(); zoomTo(zi + (e.deltaY < 0 ? 1 : -1)); } }}>
        {error ? <p className="em-sheet-empty">{error}</p>
          : file && urls[file.name] ? <img src={urls[file.name]} alt={`${doc.title} ${pageLabel(file, fi)}`} draggable={false} style={{ width: `${EV_ZOOMS[zi] * 100}%` }} />
          : <p className="em-sheet-empty">문서를 불러오는 중…</p>}
      </div>
      {n > 1 ? (
        <>
          <button type="button" className="em-ev-nav l" onClick={() => { setFi((i) => i - 1); setZi(0); }} disabled={fi <= 0} aria-label="이전 쪽">
            <span className="material-symbols-outlined">chevron_left</span>
          </button>
          <button type="button" className="em-ev-nav r" onClick={() => { setFi((i) => i + 1); setZi(0); }} disabled={fi >= n - 1} aria-label="다음 쪽">
            <span className="material-symbols-outlined">chevron_right</span>
          </button>
        </>
      ) : null}
      <div className="em-sheet-foot">
        <span>{n ? `${n}쪽 중 ${fi + 1}쪽` : ""}</span>
        <span className="em-zoom" role="group" aria-label="확대">
          <button type="button" onClick={() => zoomTo(zi - 1)} disabled={zi === 0} aria-label="축소"><span className="material-symbols-outlined">remove</span></button>
          <button type="button" onClick={() => zoomTo(0)} aria-pressed={zi === 0}>{zi === 0 ? "맞춤" : `${Math.round(EV_ZOOMS[zi] * 100)}%`}</button>
          <button type="button" onClick={() => zoomTo(zi + 1)} disabled={zi === EV_ZOOMS.length - 1} aria-label="확대"><span className="material-symbols-outlined">add</span></button>
        </span>
      </div>
    </div>
  );
}

/** 대화 목록 — 머리줄 [대화 목록] 으로 여는 판. 즐겨찾기·오늘·어제·이번 주·이전으로 묶는다. */
const dayKey = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
function threadWhen(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return { group: "이전", label: "" };
  const now = new Date();
  const y = new Date(now); y.setDate(now.getDate() - 1);
  const hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const md = `${d.getMonth() + 1}/${d.getDate()}`;
  if (dayKey(d) === dayKey(now)) return { group: "오늘", label: hm };
  if (dayKey(d) === dayKey(y)) return { group: "어제", label: hm };
  if (now - d < 7 * 864e5) return { group: "이번 주", label: md };
  return { group: "이전", label: md };
}
const threadTitle = (t) => (t?.title && t.title !== "새 대화" ? t.title : t?.last_preview || t?.title || "새 대화");
function ThreadSheet({ token, currentId, onPick, onClose }) {
  const [list, setList] = useState(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  useEscClose(onClose);
  useEffect(() => {
    let alive = true;
    api(token, "/api/threads")
      .then((d) => alive && setList(d.threads || []))
      .catch((e) => alive && setError(e?.message || "대화 목록을 불러오지 못했습니다."));
    return () => { alive = false; };
  }, [token]);
  const groups = useMemo(() => {
    const k = q.trim().toLowerCase();
    const out = new Map();
    for (const t of list || []) {
      if (k && !`${t.title || ""} ${t.last_preview || ""}`.toLowerCase().includes(k)) continue;
      const w = threadWhen(t.updated_at || t.created_at);
      const g = t.favorite ? "즐겨찾기" : w.group;
      if (!out.has(g)) out.set(g, []);
      out.get(g).push({ ...t, when: w.label });
    }
    return [...out.entries()];
  }, [list, q]);
  return (
    <div className="em-sheet" role="dialog" aria-modal="true" aria-label="대화 목록">
      <div className="em-th-bar">
        <label className="em-sheet-search">
          <span className="material-symbols-outlined">search</span>
          <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="대화 찾기" aria-label="대화 찾기" autoFocus />
        </label>
        <button type="button" className="em-icon" onClick={onClose} title="닫기" aria-label="닫기">
          <span className="material-symbols-outlined">close</span>
        </button>
      </div>
      <div className="em-th-list">
        {error ? <p className="em-sheet-empty">{error}</p>
          : list === null ? <p className="em-sheet-empty">불러오는 중…</p>
          : !groups.length ? <p className="em-sheet-empty">{q ? "찾는 대화가 없습니다." : "대화가 없습니다."}</p>
          : groups.map(([g, items]) => (
            <section key={g}>
              <p>{g}</p>
              {items.map((t) => (
                <button type="button" key={t.id} className={`em-th-row${t.id === currentId ? " cur" : ""}`}
                  aria-current={t.id === currentId ? "true" : undefined} onClick={() => onPick(t)}>
                  <span className={`material-symbols-outlined${t.favorite ? " star" : ""}`}>{t.favorite ? "star" : "chat_bubble"}</span>
                  <span className="t">{threadTitle(t)}</span><small>{t.when}</small>
                </button>
              ))}
            </section>
          ))}
      </div>
    </div>
  );
}

/** 위젯 답변 — 진행 상태 한 줄 → 작은 표(결과) → 답변 글(해석, 상자 없음) → 근거 목록 → 아이콘.
 *  일반 화면과 같이 SQL → 결과 표 → 해석 순서.
 *  카드는 위젯 모양으로 따로 그린다 — SQL·되묻기·메일·레포트(위). 근거 목록은 일반 화면 것 그대로,
 *  문서를 누르면 뜨는 창만 위젯 판(EvidenceSheet). 개인 스킬 초안만 일반 카드. */
/** 입력칸 채우기 — 답 끝의 ```wave-fill {"fields":[{key,label,value}]}``` 블록을 꺼낸다(qai_utils/form_fill.py 안내).
 *  받는 중에 아직 닫히지 않은 블록은 숨긴다. 글이 아닌 블록이면 그대로 둔다. */
const FILL_RE = /```wave-fill[^\n]*\n([\s\S]*?)```\s*/;
function splitFill(text) {
  const s = String(text || "");
  const m = s.match(FILL_RE);
  if (!m) {
    const open = s.indexOf("```wave-fill");
    return open >= 0 ? { text: s.slice(0, open).trimEnd(), fill: null, pending: true } : { text: s, fill: null };
  }
  try {
    const d = JSON.parse(m[1]);
    const fields = (Array.isArray(d) ? d : d?.fields || [])
      .filter((f) => f && typeof f.key === "string" && f.value !== undefined && f.value !== null)
      .slice(0, 80);
    if (!fields.length) return { text: s, fill: null };
    return { text: (s.slice(0, m.index) + s.slice(m.index + m[0].length)).trim(), fill: fields };
  } catch {
    return { text: s, fill: null };
  }
}
const fillShown = (v) => (v === true ? "선택" : v === false ? "선택 안 함" : String(v));

/** "이렇게 채울게요" — 무엇을 어느 칸에 넣을지 보여 주고, [채우기]를 눌러야 사이트 페이지의 칸에 넣는다.
 *  넣을 칸을 빼려면 줄 앞 체크를 끈다. 제출(저장·신청) 버튼은 누르지 않는다. */
function EmbedFill({ fields }) {
  const [on, setOn] = useState(() => fields.map(() => true));
  const [vals, setVals] = useState(() => fields.map((f) => (typeof f.value === "boolean" ? f.value : String(f.value))));
  // 값을 고치면 그 줄의 지난 결과(✓)는 지운다 — [다시 채우기]로 새 값을 넣는다
  const edit = (i, v) => { setVals((o) => o.map((x, j) => (j === i ? v : x))); setRes((r) => (r ? { ...r, [fields[i].key]: undefined } : r)); };
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState(null);   // {key: {ok, why}}
  const [error, setError] = useState("");
  const n = on.filter(Boolean).length;
  const fill = () => {
    if (!IN_FRAME || !n) return;
    const id = Math.random().toString(36).slice(2);
    setBusy(true); setError("");
    const done = (d) => {
      window.removeEventListener("message", onMsg); clearTimeout(timer); setBusy(false);
      if (!d) { setError("이 사이트의 WAVE 스크립트가 예전 것이라 채우지 못했습니다."); return; }
      setRes(Object.fromEntries((d.results || []).map((r) => [r.key, r])));
    };
    const onMsg = (e) => { if (e.source === window.parent && e.data?.type === "wave:filled" && e.data.id === id) done(e.data); };
    const timer = setTimeout(() => done(null), 3000);
    window.addEventListener("message", onMsg);
    postParent({ type: "wave:fill", id, fields: fields.map((f, i) => ({ key: f.key, value: vals[i] })).filter((_, i) => on[i]) });
  };
  const okN = res ? fields.filter((f, i) => on[i] && res[f.key]?.ok).length : 0;
  return (
    <div className="em-fill">
      <div className="em-fill-h">
        <span className="material-symbols-outlined">edit_note</span>
        <b>이렇게 채울게요</b>
        <span>{res ? `${okN}칸 채움` : `${fields.length}칸`}</span>
      </div>
      <ul>
        {fields.map((f, i) => {
          const r = res?.[f.key];
          return (
            <li key={`${f.key}-${i}`} className={on[i] ? "" : "off"}>
              <span className="em-fill-k">{f.label || f.key}</span>
              {typeof vals[i] === "boolean" ? (
                <button type="button" className="em-fill-v em-fill-tg" disabled={busy || !on[i]} aria-pressed={vals[i]}
                  onClick={() => edit(i, !vals[i])} title="눌러서 바꾸기">
                  <span className="material-symbols-outlined">{vals[i] ? "check_box" : "check_box_outline_blank"}</span>{fillShown(vals[i])}
                </button>
              ) : (
                <textarea className="em-fill-v em-fill-in" rows={1} value={vals[i]} disabled={busy || !on[i]}
                  aria-label={`${f.label || f.key} 값`} onChange={(e) => edit(i, e.target.value)} />
              )}
              <span className="em-fill-end">
                {r && on[i] ? (
                  <span className={`em-fill-r${r.ok ? "" : " bad"}`} title={r.ok ? "채웠습니다" : r.why}>
                    <span className="material-symbols-outlined">{r.ok ? "check" : "error"}</span>{r.ok ? "" : r.why}
                  </span>
                ) : null}
                <button type="button" className="em-fill-x" disabled={busy}
                  onClick={() => setOn((o) => o.map((v, j) => (j === i ? !v : v)))}
                  title={on[i] ? "이 칸은 채우지 않기" : "다시 넣기"} aria-label={on[i] ? `${f.label || f.key} 빼기` : `${f.label || f.key} 다시 넣기`}>
                  <span className="material-symbols-outlined">{on[i] ? "close" : "undo"}</span>
                </button>
              </span>
            </li>
          );
        })}
      </ul>
      {error ? <p className="em-mail-err" role="alert">{error}</p> : null}
      <div className="em-fill-act">
        <small>{res ? <>내용을 확인하고<br />제출은 직접 눌러 주세요.</> : <>값을 눌러 고칠 수 있어요.<br />제출은 직접 눌러 주세요.</>}</small>
        {IN_FRAME ? (
          <button type="button" className="em-primary" onClick={fill} disabled={busy || !n}>
            <span className="material-symbols-outlined">{res ? "refresh" : "edit"}</span>
            {busy ? "채우는 중…" : res ? `${n}칸 다시 채우기` : `${n}칸 채우기`}
          </button>
        ) : null}
      </div>
    </div>
  );
}

function EmbedAnswer({ message, token, live = null, onClarify, threadId }) {
  const payload = message?.payload || {};
  const artifacts = live ? (live.artifacts || []) : normalizeArtifacts(payload);
  const insights = live
    ? (live.answer.length >= ANSWER_HOLD_CHARS ? [live.answer] : [])
    : (payload.insights?.length ? payload.insights : message?.content ? [message.content] : []);
  const reasoning = live ? live.reasoning : payload.reasoning;
  const notices = artifacts.map((a) => a?.notice).filter(Boolean);
  const evidences = artifacts.map((a) => a?.evidence).filter((x) => x?.docs?.length);
  const tables = artifacts.filter((a) => a && !a.notice && !a.evidence && (a.tabs?.length || a.result_id));
  const sqlOnly = artifacts.filter((a) => a?.sql && !tables.includes(a)).map((a) => a.sql);
  const clarifies = artifacts.map((a) => a?.clarify).filter(Boolean);
  const mails = artifacts.map((a) => a?.mail).filter(Boolean);
  // 메일 확인이 본문을 이미 보여준다 — 같은 본문의 레포트 줄은 접는다(일반 화면 ArtifactCards 와 같다)
  const claimed = new Set(mails.map((m) => m.body_id).filter(Boolean));
  const reports = artifacts.flatMap((a) => a?.html || []).filter((d) => d && !claimed.has(d.body_id));
  const drafts = artifacts.filter((a) => a?.skill_draft).map((a) => ({ skill_draft: a.skill_draft }));
  const { text, fill } = splitFill(insights.join("\n\n"));
  return (
    <article className="em-ans">
      {/* 상태 한 줄 — 받는 중엔 진행 단계(파란 점 깜빡임), 끝나면 저장된 상태(초록 점)를 그대로 남긴다.
          일반 화면 답변 옆 상태줄(AssistantStatus)과 같은 값: "데이터 응답 · 2건 · GaussO3.7" 등 */}
      {live ? (
        live.stage ? <span className="em-status live"><i />{live.stage.label}</span> : null
      ) : payload.status?.detail ? (
        <span className={`em-status ${/error/i.test(payload.status.label || "") ? "bad" : ""}`}>
          <i />{payload.status.detail}
        </span>
      ) : null}
      {/* 진행 과정 — 받는 동안은 펼쳐서 흐르고, 끝나면 접힌 한 줄로 남는다(눌러서 다시 볼 수 있게) */}
      {reasoning && (Array.isArray(reasoning) ? reasoning.length : String(reasoning).trim()) ? (
        <div className="em-reason"><ReasoningPanel parts={reasoning} live={!!live} /></div>
      ) : null}
      <NoticeBanner notices={notices} />
      {clarifies.map((c, i) => <EmbedClarify key={c.id || i} clarify={c} onAnswer={onClarify} />)}
      {sqlOnly.map((q, i) => <EmbedSql key={`sql-${i}`} sql={q} />)}
      {tables.map((a, i) => (
        <div className="em-res" key={a.id || a.result_id || i}>
          {a.sql ? <EmbedSql sql={a.sql} /> : null}
          <EmbedTable art={a} token={token} threadId={threadId} />
        </div>
      ))}
      {text ? <MarkdownContent content={text} /> : null}
      {fill && !live ? <EmbedFill fields={fill} /> : null}
      {reports.map((d, i) => <EmbedReport key={d.body_id || d.title || i} doc={d} token={token} />)}
      {mails.map((m, i) => <EmbedMail key={m.pending_id || i} mail={m} token={token} />)}
      {drafts.length ? <ArtifactCards artifacts={drafts} token={token} /> : null}
      {evidences.length ? <EvidenceButton evidences={evidences} token={token} answer={text} Viewer={EvidenceSheet} /> : null}
      {!live && message?.id ? (
        <FeedbackBar messageId={message.id} token={token}
          initialReaction={message.reaction ?? null} initialComment={message.comment ?? ""}
          action={<ResultsDownloadButton artifacts={tables} token={token} />} />
      ) : null}
    </article>
  );
}

function UserBubble({ text }) {
  let body = String(text || "");
  const m = body.match(IMAGE_NOTE_RE);
  if (m) body = body.replace(IMAGE_NOTE_RE, "");
  const page = PAGE_NOTE_RE.test(body);
  if (page) body = body.replace(PAGE_NOTE_RE, "");
  return (
    <div className="em-user">
      {page || m ? (
        <span className="em-user-att">
          {page ? <><span className="material-symbols-outlined">article</span>화면 내용</> : null}
          {m ? <><span className="material-symbols-outlined">image</span>캡처 {m[1]}장</> : null}
        </span>
      ) : null}
      <div className="em-user-text">{body}</div>
    </div>
  );
}

// 아래 줄의 소속·이름 — 누르면 위로 작은 메뉴(로그아웃). 바깥을 누르거나 Esc 면 닫힌다.
function AccountMenu({ me, onLogout }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e) => { if (!ref.current?.contains(e.target)) setOpen(false); };
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); } };
    document.addEventListener("pointerdown", onDown, true);
    document.addEventListener("keydown", onKey, true);
    return () => { document.removeEventListener("pointerdown", onDown, true); document.removeEventListener("keydown", onKey, true); };
  }, [open]);
  const name = [me?.deptname, me?.username || me?.loginid].filter(Boolean).join(" ");
  if (!name) return <span />;
  return (
    <span className="em-acct" ref={ref}>
      <button type="button" className={`em-acct-btn${open ? " on" : ""}`} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {name}<span className="material-symbols-outlined" aria-hidden="true">{open ? "expand_more" : "expand_less"}</span>
      </button>
      {open ? (
        <div className="em-acct-menu" role="menu">
          <button type="button" role="menuitem" autoFocus onClick={() => { setOpen(false); onLogout(); }}>
            <span className="material-symbols-outlined" aria-hidden="true">logout</span>로그아웃
          </button>
        </div>
      ) : null}
    </span>
  );
}

export default function EmbedApp() {
  const [token, setTokenState] = useState(() => store.get(TOKEN_KEY));
  const [phase, setPhase] = useState(() => (store.get(TOKEN_KEY) ? "checking" : "login"));
  const [loginBusy, setLoginBusy] = useState(false);
  const [loginNote, setLoginNote] = useState("");
  const [model, setModel] = useState("");
  const [thread, setThread] = useState(null);
  const [live, setLive] = useState(null);           // 답변 받는 중: {user, stage, reasoning, answer, artifacts}
  const [text, setText] = useState("");
  const [me, setMe] = useState(null);               // 로그인한 사람 — 아래 줄에 소속·이름
  const [atts, setAtts] = useState([]);             // [{name, data_url, label}]
  const [fullPage, setFullPage] = useState(null);   // [전체 텍스트]로 읽어 둔 페이지 전체 — 다음 질문에 한 번 붙는다
  const [fullBusy, setFullBusy] = useState(false);
  const [capBusy, setCapBusy] = useState("");
  const [sync, setSyncState] = useState(() => store.get(SYNC_KEY) === "1");   // 화면 동기화
  const [notice, setNotice] = useState("");          // 회색 안내(오류 아님) — 차트는 글자로 못 읽음 등
  const lastPage = useRef({ tid: "", fp: "" });      // 이 대화에 마지막으로 보낸 화면 내용의 지문
  const [error, setError] = useState("");
  const [threads, setThreads] = useState(false);    // 대화 목록 판
  const [picked, setPicked] = useState(false);      // 목록에서 고른 대화를 보는 중(위에 "< 목록" 줄)
  const bodyRef = useRef(null);
  const inputRef = useRef(null);
  const ctrlRef = useRef(null);
  const runRef = useRef(0);                         // 보낸 질문 차례 — 끼어들기 때 이전 실행과 구분
  const [stopping, setStopping] = useState(false);  // 끼어들기로 멈추는 중(두 번 보내기 막기)
  const capWaiters = useRef({});
  const pollRef = useRef(null);
  const loginUrlRef = useRef("");
  const loginWinRef = useRef(null);   // 작은 로그인 창이 연 주소 — [창 크게 열기] 때 같은 주소로 다시 연다
  // 상대 사이트가 넘긴 SSO 정보 — 받은 것을 들고 있다가 로그인이 필요할 때마다(세션 만료 포함) 쓴다.
  const ssoRef = useRef(null);                      // {payload, origin}
  const ssoTried = useRef("");                      // 이미 시도한 토큰(같은 토큰으로 되풀이하지 않게)
  // 사이트 토큰 — embed_sites.yaml 에 이 사이트의 token_key 가 있으면 embed.js 에 그 이름을 알려 주고,
  // embed.js 가 읽어 넘기는 동안(wave:sso / sso-none 이 올 때까지) 작은 창을 미루어 둔다.
  const [siteTok, setSiteTok] = useState(IN_FRAME ? "asking" : "done");   // asking | done
  const [sso, setSso] = useState("waiting");        // waiting | none | trying | ok | failed
  const [ssoError, setSsoError] = useState("");
  const [ssoTick, setSsoTick] = useState(0);
  // 자동 로그인 — WAVE 버튼을 누른 순간 embed.js 가 작은 창을 열어 두면(wave:login-window) 로그인 화면일 때 그 창으로 로그인한다
  const autoLoginRef = useRef(false);
  const [autoTick, setAutoTick] = useState(0);

  const setToken = useCallback((t) => { store.set(TOKEN_KEY, t); setTokenState(t); }, []);
  const logout = useCallback((note = "") => {
    setToken(""); store.sset(THREAD_KEY, ""); setThread(null); setPhase("login"); setLoginNote(note);
    ssoTried.current = "";
    postParent({ type: "wave:token-refresh" });   // 사이트 토큰을 다시 읽어 달라(새 토큰이면 바로 다시 들어간다)
  }, [setToken]);

  // 기본 모델
  useEffect(() => {
    api("", "/api/config", { timeoutMs: 15000 })
      .then((cfg) => setModel(cfg.default_model || (cfg.models || [])[0] || ""))
      .catch(() => {});
  }, []);

  // 세션 확인 → 이어서 보던 대화(이 탭에서만)
  useEffect(() => {
    if (!token) { setPhase("login"); return; }
    let alive = true;
    api(token, "/api/me", { timeoutMs: 15000 })
      .then((d) => {
        if (!alive) return;
        setMe(d?.user || null);
        setPhase("ready");
        const tid = store.sget(THREAD_KEY);
        if (tid) {
          api(token, `/api/threads/${tid}`).then((d) => alive && setThread(d.thread || d)).catch(() => store.sset(THREAD_KEY, ""));
        }
      })
      .catch((e) => { if (alive) logout(e?.unreachable ? "WAVE 서버에 닿지 못했습니다. 잠시 뒤 다시 시도해 주세요." : ""); });
    return () => { alive = false; };
  }, [token, logout]);

  // 상대 사이트가 넘긴 SSO 정보로 로그인 — 로그인 화면일 때 받은 정보가 있으면 바로 시도한다.
  // (저장된 위젯 세션이 만료돼 로그인 화면으로 떨어진 경우에도 다시 시도한다)
  useEffect(() => {
    const s = ssoRef.current;
    if (phase !== "login" || !s?.payload?.token || ssoTried.current === s.payload.token) return;
    ssoTried.current = s.payload.token;
    setSso("trying"); setLoginBusy(true); setLoginNote("");
    // 일시 오류(서버·연결 문제, 5xx)면 한 번만 다시 해 본다 — 거절(4xx)은 다시 해도 같다.
    const post = () => api("", "/api/embed/sso", { method: "POST", body: JSON.stringify({ ...s.payload, origin: s.origin }) });
    const transient = (err) => !err?.status || err.status >= 500;
    post()
      .catch((err) => (transient(err) ? new Promise((r) => setTimeout(r, 1500)).then(post) : Promise.reject(err)))
      .then((r) => { setSso("ok"); setToken(r.token); })
      .catch((err) => { setSso("failed"); setSsoError(err?.message || "실패"); })
      .finally(() => setLoginBusy(false));
  }, [phase, ssoTick, setToken]);

  // 상대 사이트와 주고받기 — SSO 정보, 캡처 결과
  useEffect(() => {
    const onMsg = (e) => {
      if (e.source !== window.parent || !e.data || typeof e.data !== "object") return;
      const d = e.data;
      if (d.type === "wave:captured" || d.type === "wave:capture-error" || d.type === "wave:page" || d.type === "wave:page-error") {
        const w = capWaiters.current[d.id];
        if (w) { delete capWaiters.current[d.id]; w(d); }
        return;
      }
      if (d.type === "wave:sso" || d.type === "wave:sso-none") setSiteTok("done");
      if (d.type === "wave:sso" && d.payload?.token) {
        ssoRef.current = { payload: d.payload, origin: e.origin };
        setSso((v) => (v === "waiting" || v === "none" ? "received" : v));
        setSsoTick((n) => n + 1);
      } else if (d.type === "wave:login-window") {
        autoLoginRef.current = true;
        setAutoTick((n) => n + 1);
      } else if (d.type === "wave:sso-none") {
        setSso((v) => (v === "waiting" ? "none" : v));
      }
    };
    window.addEventListener("message", onMsg);
    postParent({ type: "wave:ready" });
    let siteT = null;
    if (IN_FRAME) {
      const host = new URLSearchParams(window.location.search).get("host") || "";
      api("", `/api/embed/site?origin=${encodeURIComponent(host)}`, { timeoutMs: 8000 })
        .then((c) => {
          postParent({ type: "wave:token-key", key: c?.token_key || "" });   // 빈 값이면 embed.js 가 기억한 이름을 지운다
          if (!c?.token_key) setSiteTok("done");
          else siteT = setTimeout(() => setSiteTok("done"), 3000);            // 예전 embed.js 는 대답이 없다
        })
        .catch(() => setSiteTok("done"));
    }
    // 예전 embed.js 는 "없음" 을 알려 주지 않는다 — 잠깐 기다려도 안 오면 없는 것으로 본다.
    const t = setTimeout(() => setSso((v) => (v === "waiting" ? "none" : v)), 1500);
    return () => { window.removeEventListener("message", onMsg); clearTimeout(t); clearTimeout(siteT); };
  }, []);

  // 사이트 사용자가 바뀌었으면(넘겨받은 로그인 아이디 ≠ 지금 위젯 사용자) 앞사람 위젯 로그인을 끝내고
  // 넘겨받은 정보로 다시 들어간다 — 공용 PC 에서 앞사람으로 질문이 나가지 않게.
  useEffect(() => {
    const want = (ssoRef.current?.payload?.loginid || "").trim().toLowerCase();
    const have = (me?.loginid || "").trim().toLowerCase();
    if (phase !== "ready" || !want || !have || want === have) return;
    console.info("[WAVE] 사이트 사용자가 바뀌어 위젯을 다시 로그인합니다.");
    api(token, "/api/logout", { method: "POST" }).catch(() => {});
    ssoTried.current = "";
    logout("");
  }, [phase, me, ssoTick, token, logout]);

  useEffect(() => () => clearInterval(pollRef.current), []);

  // 로그인 상태를 embed.js 에 알린다 — 다음에 WAVE 버튼을 누를 때 작은 창을 미리 열지 정한다(in 이면 열린 창도 닫는다)
  useEffect(() => {
    if (phase === "ready" || phase === "login") postParent({ type: "wave:auth", state: phase === "ready" ? "in" : "out" });
  }, [phase]);

  useEffect(() => {
    if (!autoLoginRef.current) return;
    if (phase === "ready") { autoLoginRef.current = false; return; }
    if (phase !== "login" || loginBusy || siteTok === "asking") return;
    if (sso === "received" || sso === "trying") return;   // 넘겨받은 정보로 들어가는 중 — 안 되면(failed) 그때 작은 창
    autoLoginRef.current = false;
    popupLogin(false, true);
  }, [phase, autoTick, loginBusy, siteTok, sso]); // eslint-disable-line react-hooks/exhaustive-deps

  // 영역 고르는 중 Esc — 초점이 위젯에 남아 있어도 취소되게 embed.js 에 알린다
  useEffect(() => {
    if (capBusy !== "area") return undefined;
    const onKey = (e) => { if (e.key === "Escape") { e.preventDefault(); postParent({ type: "wave:capture-cancel" }); } };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [capBusy]);

  // 로그인 창 — 누른 순간 열어야 팝업 차단에 안 걸린다(주소는 코드를 받은 뒤 넣는다).
  //   small: SSO 가 이미 로그인돼 있으면 혼자 넘어가니 브라우저가 허용하는 가장 작은 창을 화면 오른쪽 아래 구석에.
  //          (크롬·엣지는 정한 크기보다 작게 못 만들고 화면 밖에도 못 둔다. 다른 주소 창이라 열고 나서 키울 수도 없다)
  //   big:   아이디를 쳐야 할 때 — 화면 전체 크기로(작업 표시줄 뺀 만큼). 로그인이 끝나면 작은 창처럼 알아서 닫힌다.
  const openLoginWindow = (big, url = "about:blank", name = "wave-login") => {
    const sc = window.screen;
    const W = big ? sc.availWidth : 100, H = big ? sc.availHeight : 100;
    const x0 = sc.availLeft || 0, y0 = sc.availTop || 0;
    const left = big ? x0 : x0 + sc.availWidth - W;
    const top = big ? y0 : y0 + sc.availHeight - H;
    return window.open(url, name, `popup=yes,width=${W},height=${H},left=${left},top=${top}`);
  };

  // 위젯이 직접 연 로그인 창(작은 창·[창 크게 열기])이 "이 코드, 당신이 기다리던 것 맞나요?" 하고 묻는다.
  // 남이 만든 링크로 열린 창은 이 확인을 못 받아 위젯 로그인을 하지 않는다(main.jsx).
  useEffect(() => {
    const onMsg = (e) => {
      const d = e.data;
      if (!d || d.type !== "wave:login-check" || e.origin !== window.location.origin) return;
      const w = loginWinRef.current;
      let code = "";
      try { code = new URL(loginUrlRef.current).searchParams.get("embed_login") || ""; } catch { /* 아직 없음 */ }
      if (w && e.source === w && code && d.code === code) w.postMessage({ type: "wave:login-ok", code }, window.location.origin);
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, []);

  // [창 크게 열기] — 작은 창은 다른 주소라 키울 수 없으니 닫고 같은 주소로 크게 다시 연다(코드·확인은 그대로)
  const enlargeLogin = () => {
    if (!loginUrlRef.current) return;
    try { loginWinRef.current?.close(); } catch { /* 이미 닫힘 */ }
    postParent({ type: "wave:login-close" });   // WAVE 버튼을 누를 때 embed.js 가 연 작은 창이면 그쪽이 닫는다
    // 이름을 달리한다 — 같은 이름이면 아직 안 닫힌 작은 창을 그대로 다시 써서 크기가 안 바뀐다
    const w = openLoginWindow(true, loginUrlRef.current, "wave-login-big");
    loginWinRef.current = w;
    if (!w) setLoginNote("팝업이 차단되었습니다. 이 사이트의 팝업을 허용한 뒤 다시 눌러 주세요.");
  };

  // big — [아이디로 로그인 · 창 크게 열기]: 처음부터 아이디를 칠 수 있는 크기로 연다
  // external — WAVE 버튼을 누를 때 embed.js 가 이미 작은 창을 열어 두었다(자동 로그인). 주소만 그쪽에 넘긴다.
  const popupLogin = async (big = false, external = false) => {
    setLoginNote("");
    loginUrlRef.current = "";
    const w = external ? null : openLoginWindow(big === true);
    loginWinRef.current = w;
    if (!w && !external) { setLoginNote("팝업이 차단되었습니다. 이 사이트의 팝업을 허용한 뒤 다시 눌러 주세요."); return; }
    setLoginBusy(true);
    try {
      const { code, url, ttl } = await api("", "/api/embed/login/start", { method: "POST" });
      loginUrlRef.current = new URL(url, window.location.origin).href;
      if (w) w.location.href = loginUrlRef.current;
      else postParent({ type: "wave:login-url", url: loginUrlRef.current });
      const until = Date.now() + (ttl || 300) * 1000;
      clearInterval(pollRef.current);
      pollRef.current = setInterval(async () => {
        if (Date.now() > until) {
          clearInterval(pollRef.current); setLoginBusy(false);
          setLoginNote("로그인 시간이 지났습니다. 다시 눌러 주세요."); return;
        }
        try {
          const r = await api("", `/api/embed/login/poll?code=${encodeURIComponent(code)}`);
          if (r.status === "done" && r.token) {
            clearInterval(pollRef.current); setLoginBusy(false); setToken(r.token);
          } else if (r.status === "expired") {
            clearInterval(pollRef.current); setLoginBusy(false);
            setLoginNote("로그인 요청이 만료되었습니다. 다시 눌러 주세요.");
          }
        } catch { /* 잠깐 끊김 — 다음 차례에 다시 */ }
      }, 1500);
    } catch (e) {
      if (w) w.close(); else postParent({ type: "wave:login-close" });
      setLoginBusy(false);
      setLoginNote(e?.message || "로그인을 시작하지 못했습니다.");
    }
  };

  // 캡처 — 상대 사이트의 embed.js 에 부탁하고 결과(이미지)를 기다린다.
  const capture = (mode) => {
    if (!IN_FRAME || capBusy) return;
    if (atts.length >= MAX_ATTACH) { setError(`이미지는 한 번에 ${MAX_ATTACH}장까지 붙일 수 있습니다.`); return; }
    const id = Math.random().toString(36).slice(2);
    setCapBusy(mode); setError("");
    capWaiters.current[id] = (d) => {
      setCapBusy("");
      if (d.type === "wave:captured" && d.data_url) {
        setAtts((a) => [...a, { name: d.name || `capture-${Date.now()}.png`, data_url: d.data_url,
                                label: mode === "area" ? "선택 영역" : "전체 화면" }].slice(0, MAX_ATTACH));
      } else if (!d.cancelled) {
        setError(d.message || "화면을 캡처하지 못했습니다.");
      }
    };
    postParent({ type: "wave:capture", mode, id });
  };

  // 화면 동기화 — 켜 두면 보낼 때마다 embed.js 에 지금 보이는 부분의 글자(표·본문)를 받아 질문에 붙인다.
  const setSync = (v) => { setSyncState(v); store.set(SYNC_KEY, v ? "1" : ""); setNotice(""); };
  const readPage = (full = false) => new Promise((resolve) => {
    const id = Math.random().toString(36).slice(2);
    capWaiters.current[id] = resolve;
    // 예전 embed.js 는 이 요청을 모른다 — 답이 없으면 없는 것으로
    setTimeout(() => {
      if (capWaiters.current[id]) { delete capWaiters.current[id]; resolve({ type: "wave:page-error", old: true }); }
    }, full ? 15000 : 3000);   // 페이지 전체는 큰 페이지에서 몇 초 걸릴 수 있다
    postParent({ type: "wave:read-page", id, full });
  });
  // 입력칸 채우기 — "채워 줘" 같은 질문이면 사이트 페이지의 입력칸 목록(이름·종류·고를 거리·지금 값)을 같이 보낸다.
  // 비밀번호·카드번호 같은 칸은 embed.js 가 뺀다. 답에 wave-fill 블록이 오면 EmbedFill 카드로 보여 준다.
  const readFields = () => new Promise((resolve) => {
    const id = Math.random().toString(36).slice(2);
    const onMsg = (e) => {
      if (e.source !== window.parent || e.data?.type !== "wave:fields" || e.data.id !== id) return;
      window.removeEventListener("message", onMsg); clearTimeout(timer); resolve(e.data);
    };
    const timer = setTimeout(() => { window.removeEventListener("message", onMsg); resolve(null); }, 3000);
    window.addEventListener("message", onMsg);
    postParent({ type: "wave:read-fields", id });
  });
  // [전체 텍스트] — 필요할 때만 스크롤 밖까지 페이지 전체를 읽어 첨부해 둔다(보낼 때 한 번 쓰고 비운다).
  // 이미 그려진 내용만 읽는다(가상 스크롤 표는 그려진 행만). 자르지 않고 통째로 보내고, 서버 필터가 줄인다.
  const readFull = async () => {
    if (fullBusy) return;
    setFullBusy(true); setError(""); setNotice("");
    const d = await readPage(true);
    setFullBusy(false);
    if (d.type === "wave:page" && d.text) {
      setFullPage(d);
      inputRef.current?.focus();
    } else {
      setNotice(d.old ? "이 사이트의 WAVE 스크립트가 예전 것이라 전체를 읽지 못했습니다." : (d.message || "페이지 내용을 읽지 못했습니다."));
    }
  };

  // 붙여넣기(Ctrl+V) — 윈도우 캡처 도구 등으로 찍은 그림을 입력창에 바로 붙인다. 캡처와 같은 한도·크기로 줄인다.
  const onPaste = async (e) => {
    const files = [...(e.clipboardData?.items || [])]
      .filter((it) => it.kind === "file" && it.type.startsWith("image/"))
      .map((it) => it.getAsFile()).filter(Boolean);
    if (!files.length) return;                      // 글자 붙여넣기는 그대로
    e.preventDefault();
    const room = MAX_ATTACH - atts.length;
    if (room <= 0) { setError(`이미지는 한 번에 ${MAX_ATTACH}장까지 붙일 수 있습니다.`); return; }
    setError("");
    for (const f of files.slice(0, room)) {
      try {
        const data_url = await shrinkImage(f);
        setAtts((a) => [...a, { name: `paste-${Date.now()}.${data_url.startsWith("data:image/jpeg") ? "jpg" : "png"}`,
                                data_url, label: "붙여넣기" }].slice(0, MAX_ATTACH));
      } catch {
        setError("붙여 넣은 이미지를 읽지 못했습니다.");
      }
    }
    if (files.length > room) setError(`이미지는 한 번에 ${MAX_ATTACH}장까지 붙일 수 있습니다.`);
  };

  // 답변을 따라 내려가기 — 사용자가 위로 올려 읽는 중이면(stick=false) 끌어내리지 않는다.
  // 맨 아래 근처(40px)로 다시 내리면 따라가기를 다시 한다. 질문을 보낼 때·대화를 바꿀 때만 강제로 내린다.
  // ⚠️ "지금 바닥인가" 만으로 정하면 안 된다 — 내려 준 뒤 scroll 이벤트가 오기 전에 글이 더 붙어
  //    바닥에서 멀어진 것으로 읽혀 따라가기가 혼자 꺼진다. 우리가 내려 준 자리(autoTop)보다 위로
  //    올라갔을 때만 사용자가 올린 것으로 본다.
  const stick = useRef(true);
  const autoTop = useRef(0);
  const held = useRef(false);                       // 본문을 누르고 있다(스크롤바 끌기·글 고르기) — 그동안은 안 내린다
  const [away, setAway] = useState(false);          // 위로 올려 읽는 중 → [최신 답변] 버튼
  const scrollDown = (force = false) => requestAnimationFrame(() => {
    const el = bodyRef.current;
    if (!el || (!force && (!stick.current || held.current))) return;
    el.scrollTop = el.scrollHeight;
    autoTop.current = el.scrollTop;
    stick.current = true;
    setAway(false);
  });
  const onBodyScroll = () => {
    const el = bodyRef.current;
    if (!el) return;
    if (el.scrollHeight - el.scrollTop - el.clientHeight < 40) stick.current = true;
    else if (el.scrollTop < autoTop.current - 2) stick.current = false;
    setAway(!stick.current);
  };
  // 휠·손가락으로 위로 올리는 순간 바로 멈춘다 — scroll 이벤트를 기다리면 그새 다음 글 조각이 다시 끌어내린다.
  const userUp = () => { stick.current = false; setAway(true); };
  const bodyEvents = {
    onScroll: onBodyScroll,
    onWheel: (e) => {
      if (e.deltaY >= 0) return;
      // 안쪽 스크롤 칸(추론·표)이 먼저 올라가는 중이면 본문은 그대로다 — 따라가기를 끄지 않는다
      for (let n = e.target; n && n !== e.currentTarget; n = n.parentElement) {
        if (n.scrollTop > 0 && n.scrollHeight > n.clientHeight && /auto|scroll/.test(getComputedStyle(n).overflowY)) return;
      }
      userUp();
    },
    onTouchMove: userUp,
    onPointerDown: () => { held.current = true; },
    onPointerUp: () => { held.current = false; },
    onPointerCancel: () => { held.current = false; },
  };

  // 답을 기다리는 되묻기 — 입력창에 쓴 글을 그 답으로 보낸다(일반 화면과 같다)
  const asking = live?.artifacts?.map((a) => a?.clarify).find((c) => c && (c.status || "pending") === "pending") || null;

  // 입력창 `/` 목록 — 일반 화면(App)과 같은 목록·모양. `/` 를 새로 칠 때마다 받고, 이어 치는 동안은 30초에 한 번만.
  const [slashItems, setSlashItems] = useState([]);
  const [slashOff, setSlashOff] = useState(false);   // Esc·바깥 누르기로 닫았다 — `/` 를 지울 때까지
  const slashRef = useRef(null);
  const slashAt = useRef(0);
  const slashList = slashOff ? [] : slashMatches(slashItems, text);
  const slashOpen = slashList.length > 0;
  const loadSlash = async (fresh) => {
    if ((!fresh && Date.now() - slashAt.current < 30000) || !token) return;
    slashAt.current = Date.now();
    try {
      const d = await api(token, `/api/skills?site_origin=${encodeURIComponent(SOURCE.origin)}`);
      setSlashItems([
        ...(d.commands || []).flatMap((c) => [{ kind: "command", name: c.name, description: c.description },
          ...(c.aliases || []).map((a) => ({ kind: "command", name: a, description: c.description }))]),
        ...(d.public || []).filter((x) => x.usable !== false).map((x) => ({ kind: "public", name: x.name, description: x.description })),
        ...(d.personal || []).filter((x) => x.usable !== false).map((x) => ({ kind: "personal", name: x.name, description: x.description })),
      ]);
    } catch {
      slashAt.current = 0;
    }
  };
  const onText = (v) => {
    setText(v);
    if (v.startsWith("/")) loadSlash(!text.startsWith("/")); else setSlashOff(false);
  };
  const pickSlash = (it) => {
    setText(`/${it.name} `);
    requestAnimationFrame(() => { const el = inputRef.current; if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); } });
  };

  const send = async () => {
    if (live) {
      const a = text.trim();
      if (asking) { if (a) { setText(""); answerClarify(asking.id, a); } return; }
      // 답변 중에 새 질문 — 일반 화면(App interruptAndSend)처럼 지금 실행을 멈추고 이어서 묻는다.
      if (!a && !atts.length && !fullPage) return;
      if (!(await interrupt())) return;
    }
    const content = text.trim() || (atts.length ? "첨부한 화면을 분석해줘" : fullPage ? "첨부한 페이지 내용을 요약해줘" : "");
    if (!content) return;
    const images = atts.map(({ name, data_url }) => ({ name, data_url }));
    const full = fullPage;
    setText(""); setAtts([]); setFullPage(null); setError(""); setNotice("");
    // 화면 동기화 — 지금 화면을 읽는다. 이 대화에 직전에 보낸 것과 같으면 "변화 없음" 만 보낸다.
    // [전체 텍스트]로 읽어 둔 게 있으면 그걸 보낸다(보이는 부분보다 넓다).
    let pageBody = null, pageFp = "";
    if (full) {
      const { title, url, text: t, tables, charts, data, truncated, html_chars } = full;
      pageFp = fingerprint(url + "\n" + t);
      pageBody = { title, url, text: t, tables, charts, data, truncated, html_chars, full: true };
    } else if (sync && IN_FRAME) {
      const d = await readPage();
      if (d.type === "wave:page" && d.text) {
        const { title, url, text: t, tables, charts, data, frames, truncated } = d;
        pageFp = fingerprint(url + "\n" + t);
        const same = thread?.id && lastPage.current.tid === thread.id && lastPage.current.fp === pageFp;
        pageBody = same ? { unchanged: true, title, url } : { title, url, text: t, tables, charts, data, truncated };
        const miss = (charts || 0) + (frames || 0);
        if (miss && !images.length) setNotice(`차트 ${miss}개는 글자로 못 읽었습니다. 필요하면 캡처해 주세요.`);
      } else {
        setNotice(d.old ? "화면 내용 없이 보냈습니다(예전 WAVE 스크립트)." : (d.message || "화면 내용 없이 보냈습니다."));
      }
    }
    let fields = null;
    if (IN_FRAME && (FILL_ASK.test(content) || content.startsWith("/"))) {   // 스킬(/양식이름)로 부르면 채우기일 수 있다
      const d = await readFields();
      if (d?.fields?.length) fields = { title: d.title, url: d.url, fields: d.fields, skipped: d.skipped };
    }
    const shown = content + (pageBody ? "\n\n[화면 내용 첨부]" : "") + (images.length ? `\n\n[이미지 ${images.length}장 첨부]` : "");
    const run = ++runRef.current;   // 끼어들기로 끊긴 이전 실행의 finally 가 이 실행의 표시를 지우지 않게
    setLive({ user: shown, stage: { icon: "hourglass_empty", label: "요청 전송 중" }, reasoning: "", answer: "", artifacts: [] });
    scrollDown(true);
    let tid = thread?.id;
    try {
      if (!tid) {
        const d = await api(token, "/api/threads", { method: "POST" });
        tid = d.thread?.id;
        store.sset(THREAD_KEY, tid);
        setThread(d.thread);
      }
      const ctrl = new AbortController();
      ctrlRef.current = ctrl;
      const res = await fetch(`/api/threads/${tid}/messages/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Session-Token": token },
        body: JSON.stringify({ content, model, images, page: pageBody, fields, source: SOURCE }),
        signal: ctrl.signal,
      });
      if (pageBody && res.ok) lastPage.current = { tid, fp: pageFp };
      if (res.status === 401) { logout("로그인이 만료되었습니다. 다시 로그인해 주세요."); setLive(null); return; }
      if (!res.ok || !res.body) {
        const p = await res.json().catch(() => ({}));
        throw new Error(typeof p.detail === "string" ? p.detail : `질문을 보내지 못했습니다(오류 ${res.status}). 다시 보내 주세요.`);
      }
      let done = false;
      await readSse(res.body.getReader(), (evt) => {
        if (isLiveEvent(evt)) setLive((l) => l && applyLiveEvent(l, evt, "stage"));
        else if (evt.event === "done") {
          done = true;
          if (evt.thread) setThread(evt.thread);
        }
      }, { onChunk: scrollDown, stop: () => done });
      if (!done) {
        // done 없이 끊김 — 저장된 대화를 다시 읽어 온다(서버는 끝까지 돌아 저장한다).
        const d = await api(token, `/api/threads/${tid}`).catch(() => null);
        if (d) setThread(d.thread || d);
      }
    } catch (e) {
      if (e?.name !== "AbortError") setError(e?.message || "질문을 보내지 못했습니다. 다시 보내 주세요.");
    } finally {
      if (runRef.current === run) {
        ctrlRef.current = null;
        setLive(null);
      }
      scrollDown();
    }
  };

  /** 끼어들기 — 서버(/interrupt)가 실행을 멈추고 중간 답변을 "중단됨" 으로 남긴다.
   *  멈춘 뒤에 보내야 한다(같은 대화에 실행은 하나뿐, 서버가 409 로 막는다). */
  const interrupt = async () => {
    const tid = thread?.id;
    if (!tid || stopping) return false;
    setStopping(true);
    setLive((l) => l && { ...l, stage: { icon: "front_hand", label: "지금 답변을 멈추고 이어서 묻는 중" } });
    try {
      const r = await api(token, `/api/threads/${tid}/interrupt`, { method: "POST" });
      if (!r?.stopped) {
        for (let i = 0; i < 120; i++) {
          const st = await api(token, `/api/threads/${tid}/messages/streaming`).catch(() => null);
          if (!st?.streaming) break;
          await new Promise((ok) => setTimeout(ok, 500));
        }
      }
    } catch (e) {
      console.error("끼어들기 처리 실패:", e);
    }
    ctrlRef.current?.abort();   // 늦게 온 done 이 새 질문의 진행 상태를 지우지 않게
    const d = await api(token, `/api/threads/${tid}`).catch(() => null);
    if (d) setThread(d.thread || d);   // "중단됨" 으로 남은 답변을 반영
    setStopping(false);
    return true;
  };

  const stop = async () => {
    if (!thread?.id) return;
    ctrlRef.current?.abort();
    await api(token, `/api/threads/${thread.id}/cancel`, { method: "POST" }).catch(() => {});
    const d = await api(token, `/api/threads/${thread.id}`).catch(() => null);
    if (d) setThread(d.thread || d);
  };

  const answerClarify = async (cid, answer) => {
    if (!thread?.id) return;
    setLive((l) => l && { ...l, artifacts: l.artifacts.map((a) => (a?.clarify?.id === cid
      ? { ...a, clarify: { ...a.clarify, status: "answered", answer } } : a)) });
    await api(token, `/api/threads/${thread.id}/clarify`, {
      method: "POST", body: JSON.stringify({ clarify_id: cid, answer }),
    }).catch((e) => setError(e?.message || "선택한 답을 보내지 못했습니다. 다시 눌러 주세요."));
  };

  const focusInput = () => requestAnimationFrame(() => inputRef.current?.focus());
  const newChat = () => { if (live) return; store.sset(THREAD_KEY, ""); setThread(null); setError(""); setPicked(false); setThreads(false); focusInput(); };
  const pickThread = async (t) => {
    setThreads(false);
    if (t.id === thread?.id) return;
    try {
      const d = await api(token, `/api/threads/${t.id}`);
      store.sset(THREAD_KEY, t.id); setThread(d.thread || d); setPicked(true); setError("");
    } catch (e) {
      setError(e?.message || "대화를 열지 못했습니다.");
    }
  };
  const openFull = () => openFullWave(thread?.id);
  const close = () => postParent({ type: "wave:close" });
  // 창 크기 — 상대 사이트의 embed.js 가 팝업 크기를 바꾼다(기본 ↔ 크게). 상태는 embed.js 가 알려 준다.
  const [big, setBig] = useState(false);
  useEffect(() => {
    const onMsg = (e) => { if (e.source === window.parent && e.data?.type === "wave:size-state") setBig(e.data.size === "large"); };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, []);
  const toggleSize = () => postParent({ type: "wave:size", size: big ? "normal" : "large" });
  // 위젯을 열면(embed.js 가 wave:focus) 바로 입력창에 쓸 수 있게. 처음 열 때는 로그인 확인이 끝나
  // 입력창이 생긴 뒤에 맞춘다(wantFocus). 다시 열 때는 wave:focus 로.
  // 위젯 화면(iframe)은 사용자가 열 때 처음 로드된다 — 그러니 처음 뜨면 늘 입력창에 초점을 준다.
  const wantFocus = useRef(true);
  useEffect(() => {
    const onMsg = (e) => {
      if (e.source !== window.parent || e.data?.type !== "wave:focus") return;
      if (inputRef.current) inputRef.current.focus(); else wantFocus.current = true;
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, []);
  useEffect(() => {
    if (phase === "ready" && wantFocus.current && inputRef.current) { wantFocus.current = false; inputRef.current.focus(); }
  }, [phase]);

  const pairs = useMemo(() => pairsOf(thread?.messages), [thread]);
  useEffect(() => { scrollDown(); }, [pairs.length]);
  useEffect(() => { scrollDown(true); }, [thread?.id]);

  // 창 옮기기 — 머리줄 빈 곳을 잡고 끌면 embed.js 가 바깥 창을 옮긴다. 버튼 위에서 누른 건 끌기가 아니다.
  // 4px 넘게 움직여야 끌기로 본다(그냥 누르기·두 번 누르기와 구분). 두 번 누르면 원래 오른쪽 아래로.
  const drag = useRef(null);
  const onHead = !IN_FRAME ? {} : {
    onPointerDown: (e) => {
      if (e.button !== 0 || e.target.closest("button, a, input")) return;
      drag.current = { x: e.screenX, y: e.screenY, moving: false };
      e.currentTarget.setPointerCapture?.(e.pointerId);
    },
    onPointerMove: (e) => {
      const d = drag.current;
      if (!d) return;
      const dx = e.screenX - d.x, dy = e.screenY - d.y;
      if (!d.moving && Math.abs(dx) + Math.abs(dy) < 4) return;
      d.moving = true;
      postParent({ type: "wave:move", dx, dy });
    },
    onPointerUp: () => { const d = drag.current; drag.current = null; if (d?.moving) postParent({ type: "wave:move-end" }); },
    onPointerCancel: () => { const d = drag.current; drag.current = null; if (d?.moving) postParent({ type: "wave:move-end" }); },
    onDoubleClick: (e) => { if (!e.target.closest("button, a, input")) postParent({ type: "wave:move-reset" }); },
  };

  const head = (
    <header className={`em-head${IN_FRAME ? " movable" : ""}`} {...onHead}
      title={IN_FRAME ? "끌어서 옮기기, 두 번 누르면 원래 자리로" : undefined}>
      <span className="em-badge"><WaveMark size={20} /></span>
      <span className="em-title"><b>WAVE</b></span>
      {phase === "ready" ? (
        <>
          <button type="button" className="em-icon" onClick={newChat} disabled={!!live} title="새 대화" aria-label="새 대화">
            <span className="material-symbols-outlined">edit_square</span>
          </button>
          <button type="button" className={`em-icon${threads ? " on" : ""}`} onClick={() => setThreads((v) => !v)} disabled={!!live}
            title="대화 목록" aria-label="대화 목록" aria-expanded={threads}>
            <span className="material-symbols-outlined">history</span>
          </button>
          <button type="button" className="em-icon" onClick={openFull} title="WAVE에서 크게 열기" aria-label="WAVE에서 크게 열기">
            <span className="material-symbols-outlined">open_in_new</span>
          </button>
        </>
      ) : null}
      {IN_FRAME ? (
        <button type="button" className="em-icon" onClick={toggleSize} title={big ? "창 작게" : "창 크게"} aria-label={big ? "창 작게" : "창 크게"}>
          <span className="material-symbols-outlined">{big ? "close_fullscreen" : "open_in_full"}</span>
        </button>
      ) : null}
      {IN_FRAME ? (
        <button type="button" className="em-icon" onClick={close} title="접기" aria-label="접기">
          <span className="material-symbols-outlined">keyboard_arrow_down</span>
        </button>
      ) : null}
    </header>
  );

  if (phase !== "ready") {
    return (
      <div className="em-app">
        {head}
        <div className="em-body">
          <div className="em-login">
            <div className="em-login-title"><span className="em-badge md"><WaveMark size={32} /></span><h3>WAVE</h3></div>
            <p className="em-login-lead">처음 접속할 때 한 번 로그인이 필요합니다.</p>
            {phase === "login" ? (
              <button type="button" className="em-primary" onClick={() => popupLogin()} disabled={loginBusy}>
                <span className="material-symbols-outlined">login</span>SSO로 로그인
              </button>
            ) : null}
            {/* 버튼 아래 한 줄 — 왜 로그인 화면이 떴는지, 진행 중·실패면 그 상태 */}
            {loginNote ? <p className="em-note">{loginNote}</p>
              : phase === "checking" ? <p>로그인 확인 중…</p>
              : IN_FRAME && sso === "trying" ? <p>사이트 로그인 정보로 들어가는 중…</p>
              : IN_FRAME && sso === "failed" ? <p className="em-note">사이트 로그인 정보로 들어가지 못했습니다: {ssoError}</p>
              : loginBusy ? (
                <p className="em-login-wait">로그인 중입니다.<br />
                  아이디 입력이 필요하면{" "}
                  <button type="button" className="em-link" onClick={enlargeLogin}>창 크게 열기</button></p>
              )
              : phase === "login" ? (
                <p>아이디로 로그인하려면{" "}
                  <button type="button" className="em-link" onClick={() => popupLogin(true)}>창 크게 열기</button></p>
              )
              : null}
          </div>
        </div>
      </div>
    );
  }

  const empty = !pairs.length && !live;
  return (
    <div className="em-app">
      {head}
      {picked && thread ? (
        <div className="em-sub">
          <button type="button" onClick={() => setThreads(true)}><span className="material-symbols-outlined">chevron_left</span>목록</button>
          <b>{threadTitle(thread)}</b>
          <small>{threadWhen(thread.updated_at || thread.created_at).label}</small>
        </div>
      ) : null}
      {threads ? <ThreadSheet token={token} currentId={thread?.id} onPick={pickThread} onClose={() => setThreads(false)} /> : null}
      <div className="em-body" ref={bodyRef} {...bodyEvents}>
        {empty ? (
          <div className="em-empty">
            <WaveWhale className="em-whale" />
            <h3>보고 있는 화면을 바로 물어보세요</h3>
            <p>화면 동기화를 켜면 보이는 글자와 표가 함께 갑니다.<br />전체 텍스트는 스크롤을 끝까지 내려야 보이는 내용까지 보냅니다.<br />차트는 캡처하거나 Ctrl+V로 붙여 넣으세요.</p>
            <div className="em-ex" aria-label="질문 예시">
              {EXAMPLES.map(([icon, q, cap]) => (
                <button type="button" key={q} onClick={() => { setText(q); inputRef.current?.focus(); if (cap && IN_FRAME) capture(cap); }}>
                  <span className="material-symbols-outlined">{icon}</span>{q}
                </button>
              ))}
            </div>
          </div>
        ) : null}
        {pairs.map((pair) => (
          <div className="em-turn" key={pair.user.id}>
            <UserBubble text={pair.user.content} />
            {pair.assistant ? <EmbedAnswer message={pair.assistant} token={token} threadId={thread?.id} /> : null}
          </div>
        ))}
        {live ? (
          <div className="em-turn">
            <UserBubble text={live.user} />
            <EmbedAnswer live={live} token={token} onClarify={answerClarify} threadId={thread?.id} />
          </div>
        ) : null}
        {away && (live || pairs.length) ? (
          <button type="button" className={`em-latest${live ? " live" : ""}`} onClick={() => scrollDown(true)}
            title="최신 답변으로" aria-label="최신 답변으로">
            <span className="material-symbols-outlined">arrow_downward</span>
          </button>
        ) : null}
      </div>
      <div className="em-comp">
        {error ? <p className="em-error" role="alert">{error}</p> : null}
        {notice && !error ? <p className="em-notice">{notice}</p> : null}
        {IN_FRAME ? (
          <div className="em-tools">
            <button type="button" className="em-cap" onClick={() => capture("full")} disabled={!!capBusy || !!live}>
              <span className="material-symbols-outlined">screenshot_monitor</span>
              {capBusy === "full" ? "캡처 중…" : "화면 캡처"}
            </button>
            <button type="button" className="em-cap" onClick={() => capture("area")} disabled={!!capBusy || !!live}>
              <span className="material-symbols-outlined">crop</span>
              {capBusy === "area" ? "영역을 고르세요…" : "영역 선택"}
            </button>
            <button type="button" className="em-cap" onClick={readFull} disabled={fullBusy || !!live}
              title="스크롤을 끝까지 내려야 보이는 내용까지, 페이지 전체 글자를 다음 질문에 붙입니다">
              <span className="material-symbols-outlined">subject</span>
              {fullBusy ? "읽는 중…" : "전체 텍스트"}
            </button>
            <button type="button" role="switch" aria-checked={sync} className={`em-sync${sync ? " on" : ""}`}
              onClick={() => setSync(!sync)}
              title="보낼 때 지금 화면의 글자·표를 함께 보냅니다">
              화면 동기화
              <span className="em-sync-track"><span className="em-sync-knob" /></span>
            </button>
          </div>
        ) : null}
        {atts.length || fullPage ? (
          <div className="em-atts">
            {fullPage ? (
              <div className="em-thumb em-thumb-page" title={fullPage.title || "전체 텍스트"}>
                <span className="material-symbols-outlined">article</span>
                <b>전체 텍스트</b>
                <small>{fullPage.text.length.toLocaleString()}자{fullPage.truncated ? ", 뒤 잘림" : ""}</small>
                <button type="button" onClick={() => setFullPage(null)} aria-label="전체 텍스트 빼기">×</button>
              </div>
            ) : null}
            {atts.map((a, i) => (
              <div className="em-thumb" key={i} style={{ backgroundImage: `url(${a.data_url})` }}>
                <span>{a.label}</span>
                <button type="button" onClick={() => setAtts((x) => x.filter((_, j) => j !== i))} aria-label="첨부 빼기">×</button>
              </div>
            ))}
          </div>
        ) : null}
        <div className="em-input">
          {slashOpen ? <SlashMenu ref={slashRef} items={slashList} query={text.slice(1).trim()} onPick={pickSlash} /> : null}
          <textarea
            ref={inputRef}
            value={text}
            onChange={(e) => onText(e.target.value)}
            onPaste={onPaste}
            onBlur={() => { if (slashOpen) setSlashOff(true); }}
            onFocus={(e) => { if (e.target.value.startsWith("/")) setSlashOff(false); }}
            onKeyDown={(e) => {
              // `/` 목록이 떠 있으면 ↑↓·Enter·Tab·Esc 는 목록 몫(한글 조합 중 Enter 는 조합 확정)
              if (slashOpen && !e.nativeEvent.isComposing) {
                if (e.key === "ArrowDown") { e.preventDefault(); slashRef.current?.move(1); return; }
                if (e.key === "ArrowUp") { e.preventDefault(); slashRef.current?.move(-1); return; }
                if (isPlainEnter(e) || e.key === "Tab") { e.preventDefault(); slashRef.current?.pick(); return; }
                if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); setSlashOff(true); return; }
              }
              if (newlineKey(e, onText)) return;
              if (isPlainEnter(e) && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
            }}
            placeholder={asking ? "질문에 답을 적어 주세요" : atts.length || fullPage || sync ? "보던 화면에 대해 물어보세요" : pairs.length ? "이어서 물어보세요" : "질문을 입력하세요"}
            rows={1}
          />
          {live && !text.trim() && !atts.length && !fullPage ? (
            <button type="button" className="em-send stop" onClick={stop} title="멈추기" aria-label="멈추기">
              <span className="material-symbols-outlined">stop</span>
            </button>
          ) : (
            <button type="button" className="em-send" onClick={send} disabled={stopping || (!text.trim() && !atts.length && !fullPage)}
              title={asking ? "질문에 답하기" : live ? "지금 답변을 멈추고 이어서 묻기" : "보내기"}
              aria-label={asking ? "답변 보내기" : live ? "지금 답변을 멈추고 이어서 묻기" : "보내기"}>
              <span className="material-symbols-outlined">arrow_upward</span>
            </button>
          )}
        </div>
        <div className="em-foot"><span>{model}</span><AccountMenu me={me} onLogout={() => { api(token, "/api/logout", { method: "POST" }).catch(() => {}); logout("로그아웃했습니다."); ssoTried.current = ssoRef.current?.payload?.token || ""; }} /></div>
      </div>
    </div>
  );
}
