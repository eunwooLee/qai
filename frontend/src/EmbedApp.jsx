// 위젯(embed) — 다른 사내 사이트의 팝업 안에서 뜨는 미니 WAVE.
//
// 상대 사이트는 <script src="https://WAVE/embed.js"> 만 넣는다(frontend/public/embed.js).
// 그 스크립트가 버튼·팝업을 만들고 이 화면(/embed)을 iframe 으로 띄우며, 화면 캡처도 맡는다.
// 이 화면은 대화만 한다 — 사이드바·스킬북·설정은 없다. 큰 표·차트는 [WAVE 에서 크게 열기].
//
// 답변은 위젯용 모양(EmbedAnswer — 시안: 상자 없는 글·작은 표·근거 목록)으로 그리고, 메일·되묻기 같은
// 카드는 App.jsx 것(ArtifactCards)을 그대로 쓴다. 질문 보내기·실시간
// 받기는 App 의 큰 컴포넌트 안에 묶여 있어 떼어 오지 않고, 여기서 필요한 만큼만 따로 둔다.
//
// 로그인 — 두 길(qai_utils/embed.py):
//   a) 상대 사이트가 SSO 토큰을 넘겨주면(embed.js 의 WAVE.login) 로그인 화면 없이 바로
//   b) 아니면 [SSO 로 로그인] → 작은 창에서 WAVE 로그인 → 일회용 코드로 결과를 받아 온다
// 세션은 이 위젯 전용 키에 둔다. 브라우저가 사이트마다 따로 보관하므로 사이트별로 한 번 로그인한다.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import WaveMark from "./WaveMark";
import {
  ANSWER_HOLD_CHARS, ArtifactCards, EvidenceButton, FeedbackBar, MarkdownContent, NoticeBanner, ReasoningPanel,
  api, mergeArtifact, normalizeArtifacts,
} from "./App";

const TOKEN_KEY = "qai_embed_token";
const THREAD_KEY = "qai_embed_thread";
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

const store = {
  get(k) { try { return localStorage.getItem(k) || ""; } catch { return ""; } },
  set(k, v) { try { v ? localStorage.setItem(k, v) : localStorage.removeItem(k); } catch { /* 막힘 */ } },
  sget(k) { try { return sessionStorage.getItem(k) || ""; } catch { return ""; } },
  sset(k, v) { try { v ? sessionStorage.setItem(k, v) : sessionStorage.removeItem(k); } catch { /* 막힘 */ } },
};

const IN_FRAME = window.parent !== window;
// 상대 사이트 이름(embed.js 의 data-name) — 머리줄에 "○○ 에서 열림"
const SITE_NAME = (() => { try { return new URLSearchParams(window.location.search).get("name") || ""; } catch { return ""; } })();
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

const TABLE_PREVIEW_ROWS = 5;
// WAVE 본 화면을 새 탭으로 — 대화가 있으면 그 대화로 바로(main.jsx 의 ?thread=)
const openFullWave = (threadId) => window.open(
  `${window.location.origin}/${threadId ? `?thread=${encodeURIComponent(threadId)}` : ""}`, "_blank", "noopener");
const cellText = (v) => (v === null || v === undefined ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

/** 작은 창용 표 — 앞 몇 행만, 크게 보기는 WAVE 본 화면에서. */
function EmbedTable({ art, token, threadId }) {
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
  const tab = tabs[0];
  if (!tab?.columns?.length) return null;
  const cols = tab.columns.map((c) => (typeof c === "string" ? { field: c, label: c } : c));
  const rows = (tab.rows || []).slice(0, TABLE_PREVIEW_ROWS);
  const total = Number(tab.total_rows ?? art.rows ?? (tab.rows || []).length) || 0;
  const numeric = (f) => rows.length > 0 && rows.every((r) => r[f] === "" || r[f] == null || !Number.isNaN(Number(r[f])));
  return (
    <div className="em-tbl">
      <div className="em-tbl-h">
        <b>{tab.title && tab.title !== "result" ? tab.title : art.title || "조회 결과"}</b>
        <span>{total.toLocaleString()}행{total > rows.length ? ` 중 ${rows.length}행` : ""}</span>
        <button type="button" onClick={() => openFullWave(threadId)}>크게 보기<span className="material-symbols-outlined">open_in_new</span></button>
      </div>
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
    </div>
  );
}

/** 위젯 답변 — 시안 그대로: 진행 상태 한 줄 → 답변 글(상자 없음) → 작은 표 → 근거 목록 → 아이콘.
 *  메일·되묻기·레포트 같은 카드는 일반 화면 카드를 그대로 쓴다(표·SQL 만 위젯용으로 따로). */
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
  const others = artifacts
    .filter((a) => a && !a.notice && !a.evidence && (a.html || a.mail || a.clarify || a.skill_draft))
    .map(({ tabs, sql, ...rest }) => rest);
  const text = insights.join("\n\n");
  return (
    <article className="em-ans">
      {/* 상태 한 줄 — 받는 중엔 진행 단계(파란 점 깜빡임), 끝나면 저장된 상태(초록 점)를 그대로 남긴다.
          일반 화면 답변 옆 상태줄(AssistantStatus)과 같은 값: "데이터 응답 · 2건 · GaussO3.7" 등 */}
      {live ? (
        live.stage ? <span className="em-status live"><i />{live.stage.label}</span> : null
      ) : payload.status?.detail ? (
        <span className={`em-status ${/error/i.test(payload.status.label || "") ? "bad" : ""}`}>
          <i />{payload.status.detail}{payload.status.model ? ` · ${payload.status.model}` : ""}
        </span>
      ) : null}
      {/* 진행 과정 — 받는 동안은 펼쳐서 흐르고, 끝나면 접힌 한 줄로 남는다(눌러서 다시 볼 수 있게) */}
      {reasoning && (Array.isArray(reasoning) ? reasoning.length : String(reasoning).trim()) ? (
        <div className="em-reason"><ReasoningPanel parts={reasoning} live={!!live} /></div>
      ) : null}
      <NoticeBanner notices={notices} />
      {text ? <MarkdownContent content={text} /> : null}
      {tables.map((a, i) => <EmbedTable key={a.id || a.result_id || i} art={a} token={token} threadId={threadId} />)}
      {others.length ? <ArtifactCards artifacts={others} token={token} onClarify={onClarify} /> : null}
      {evidences.length ? <EvidenceButton evidences={evidences} token={token} answer={text} /> : null}
      {!live && message?.id ? (
        <FeedbackBar messageId={message.id} token={token}
          initialReaction={message.reaction ?? null} initialComment={message.comment ?? ""} />
      ) : null}
    </article>
  );
}

function UserBubble({ text }) {
  const m = String(text || "").match(IMAGE_NOTE_RE);
  const body = m ? text.replace(IMAGE_NOTE_RE, "") : text;
  return (
    <div className="em-user">
      {m ? <span className="em-user-att"><span className="material-symbols-outlined">image</span>캡처 {m[1]}장</span> : null}
      <div className="em-user-text">{body}</div>
    </div>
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
  const [capBusy, setCapBusy] = useState("");
  const [error, setError] = useState("");
  const bodyRef = useRef(null);
  const ctrlRef = useRef(null);
  const capWaiters = useRef({});
  const pollRef = useRef(null);
  // 상대 사이트가 넘긴 SSO 정보 — 받은 것을 들고 있다가 로그인이 필요할 때마다(세션 만료 포함) 쓴다.
  const ssoRef = useRef(null);                      // {payload, origin}
  const ssoTried = useRef("");                      // 이미 시도한 토큰(같은 토큰으로 되풀이하지 않게)
  const [sso, setSso] = useState("waiting");        // waiting | none | trying | ok | failed
  const [ssoError, setSsoError] = useState("");
  const [ssoTick, setSsoTick] = useState(0);

  const setToken = useCallback((t) => { store.set(TOKEN_KEY, t); setTokenState(t); }, []);
  const logout = useCallback((note = "") => {
    setToken(""); store.sset(THREAD_KEY, ""); setThread(null); setPhase("login"); setLoginNote(note);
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
    api("", "/api/embed/sso", { method: "POST", body: JSON.stringify({ ...s.payload, origin: s.origin }) })
      .then((r) => { setSso("ok"); setToken(r.token); })
      .catch((err) => { setSso("failed"); setSsoError(err?.message || "실패"); })
      .finally(() => setLoginBusy(false));
  }, [phase, ssoTick, setToken]);

  // 상대 사이트와 주고받기 — SSO 정보, 캡처 결과
  useEffect(() => {
    const onMsg = (e) => {
      if (e.source !== window.parent || !e.data || typeof e.data !== "object") return;
      const d = e.data;
      if (d.type === "wave:captured" || d.type === "wave:capture-error") {
        const w = capWaiters.current[d.id];
        if (w) { delete capWaiters.current[d.id]; w(d); }
        return;
      }
      if (d.type === "wave:sso" && d.payload?.token) {
        ssoRef.current = { payload: d.payload, origin: e.origin };
        setSso((v) => (v === "waiting" || v === "none" ? "received" : v));
        setSsoTick((n) => n + 1);
      } else if (d.type === "wave:sso-none") {
        setSso((v) => (v === "waiting" ? "none" : v));
      }
    };
    window.addEventListener("message", onMsg);
    postParent({ type: "wave:ready" });
    // 예전 embed.js 는 "없음" 을 알려 주지 않는다 — 잠깐 기다려도 안 오면 없는 것으로 본다.
    const t = setTimeout(() => setSso((v) => (v === "waiting" ? "none" : v)), 1500);
    return () => { window.removeEventListener("message", onMsg); clearTimeout(t); };
  }, []);

  useEffect(() => () => clearInterval(pollRef.current), []);

  // 작은 창 로그인 — 창은 누른 순간 열어야 팝업 차단에 안 걸린다(주소는 코드를 받은 뒤 넣는다).
  const popupLogin = async () => {
    setLoginNote("");
    const w = window.open("about:blank", "wave-login", "width=520,height=700");
    if (!w) { setLoginNote("팝업이 차단되었습니다. 이 사이트의 팝업을 허용한 뒤 다시 눌러 주세요."); return; }
    setLoginBusy(true);
    try {
      const { code, url, ttl } = await api("", "/api/embed/login/start", { method: "POST" });
      w.location.href = new URL(url, window.location.origin).href;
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
      w.close(); setLoginBusy(false);
      setLoginNote(e?.message || "로그인을 시작하지 못했습니다.");
    }
  };

  // 캡처 — 상대 사이트의 embed.js 에 부탁하고 결과(이미지)를 기다린다.
  const capture = (mode) => {
    if (!IN_FRAME || capBusy) return;
    if (atts.length >= MAX_ATTACH) { setError(`캡처는 한 번에 ${MAX_ATTACH}장까지 붙일 수 있습니다.`); return; }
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

  const scrollDown = () => requestAnimationFrame(() => {
    const el = bodyRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  });

  const send = async () => {
    if (live) return;
    const content = text.trim() || (atts.length ? "첨부한 화면을 분석해줘" : "");
    if (!content) return;
    const images = atts.map(({ name, data_url }) => ({ name, data_url }));
    setText(""); setAtts([]); setError("");
    const shown = content + (images.length ? `\n\n[이미지 ${images.length}장 첨부]` : "");
    setLive({ user: shown, stage: { icon: "hourglass_empty", label: "요청 전송 중" }, reasoning: "", answer: "", artifacts: [] });
    scrollDown();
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
        body: JSON.stringify({ content, model, images }),
        signal: ctrl.signal,
      });
      if (res.status === 401) { logout("로그인이 만료되었습니다. 다시 로그인해 주세요."); setLive(null); return; }
      if (!res.ok || !res.body) {
        const p = await res.json().catch(() => ({}));
        throw new Error(typeof p.detail === "string" ? p.detail : `요청 실패(${res.status})`);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let done = false;
      while (!done) {
        const { done: end, value } = await reader.read();
        if (end) break;
        buf += decoder.decode(value, { stream: true });
        const blocks = buf.split("\n\n");
        buf = blocks.pop() ?? "";
        for (const block of blocks) {
          if (!block.startsWith("data: ")) continue;
          let evt;
          try { evt = JSON.parse(block.slice(6)); } catch { continue; }
          if (evt.event === "stage") setLive((l) => l && { ...l, stage: { icon: evt.icon, label: evt.label } });
          else if (evt.event === "reasoning") setLive((l) => l && { ...l, reasoning: l.reasoning + (evt.delta || evt.text || "") });
          else if (evt.event === "token") setLive((l) => l && { ...l, answer: l.answer + (evt.delta || "") });
          else if (evt.event === "answer_reset") setLive((l) => l && { ...l, answer: "" });
          else if (evt.event === "artifact") setLive((l) => l && { ...l, artifacts: mergeArtifact(l.artifacts, evt.artifact) });
          else if (evt.event === "done") {
            done = true;
            if (evt.thread) setThread(evt.thread);
          }
        }
        scrollDown();
      }
      if (!done) {
        // done 없이 끊김 — 저장된 대화를 다시 읽어 온다(서버는 끝까지 돌아 저장한다).
        const d = await api(token, `/api/threads/${tid}`).catch(() => null);
        if (d) setThread(d.thread || d);
      }
    } catch (e) {
      if (e?.name !== "AbortError") setError(e?.message || "질문을 보내지 못했습니다.");
    } finally {
      ctrlRef.current = null;
      setLive(null);
      scrollDown();
    }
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
    }).catch((e) => setError(e?.message || "답을 보내지 못했습니다."));
  };

  const newChat = () => { if (live) return; store.sset(THREAD_KEY, ""); setThread(null); setError(""); };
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

  const pairs = useMemo(() => pairsOf(thread?.messages), [thread]);
  useEffect(() => { scrollDown(); }, [pairs.length]);

  const head = (
    <header className="em-head">
      <span className="em-badge"><WaveMark size={20} /></span>
      <span className="em-title"><b>WAVE</b>{SITE_NAME ? <span>{`${SITE_NAME}에서 열림`}</span> : null}</span>
      {phase === "ready" ? (
        <>
          <button type="button" className="em-icon" onClick={newChat} disabled={!!live} title="새 대화" aria-label="새 대화">
            <span className="material-symbols-outlined">edit_square</span>
          </button>
          <button type="button" className="em-icon" onClick={openFull} title="WAVE 에서 크게 열기" aria-label="WAVE 에서 크게 열기">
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
            <span className="em-badge lg"><WaveMark size={32} /></span>
            <h3>WAVE 에 로그인</h3>
            {phase === "checking" || (loginBusy && !loginNote) ? (
              <p>{phase === "checking" ? "로그인 정보를 확인하고 있습니다…" : "로그인 창에서 로그인을 마쳐 주세요…"}</p>
            ) : (
              <p>이 사이트에서 WAVE 를 처음 쓰시면 한 번 로그인이 필요합니다.<br />작은 창에서 사내 SSO 로그인 후 바로 이어집니다.</p>
            )}
            {phase === "login" ? (
              <button type="button" className="em-primary" onClick={popupLogin} disabled={loginBusy}>
                <span className="material-symbols-outlined">login</span>SSO 로 로그인
              </button>
            ) : null}
            {loginNote ? <p className="em-note">{loginNote}</p> : null}
            {/* 사이트 로그인 정보(WAVE_SSO) 상태 — 왜 로그인 화면이 떴는지 알 수 있게 */}
            {IN_FRAME && sso === "none" ? (
              <p className="em-sso">이 사이트에서 로그인 정보를 넘겨받지 못했습니다(WAVE_SSO 없음).</p>
            ) : IN_FRAME && sso === "trying" ? (
              <p className="em-sso">사이트 로그인 정보로 들어가는 중…</p>
            ) : IN_FRAME && sso === "failed" ? (
              <p className="em-sso bad">사이트 로그인 정보로 들어가지 못했습니다 — {ssoError}</p>
            ) : null}
            <small>다음부터는 이 사이트에서 자동으로 로그인됩니다</small>
          </div>
        </div>
      </div>
    );
  }

  const empty = !pairs.length && !live;
  return (
    <div className="em-app">
      {head}
      <div className="em-body" ref={bodyRef}>
        {empty ? (
          <div className="em-empty">
            <h3>보고 있는 화면을 캡처해서<br />바로 물어보세요</h3>
            <p>[화면 캡처] 는 지금 화면 전체를, [영역 선택] 은 끌어서 고른 부분만 첨부합니다. LOT·설비·계측 조회와 표준 문서 검색도 그대로 됩니다.</p>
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
      </div>
      <div className="em-comp">
        {error ? <p className="em-error" role="alert">{error}</p> : null}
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
          </div>
        ) : null}
        {atts.length ? (
          <div className="em-atts">
            {atts.map((a, i) => (
              <div className="em-thumb" key={i} style={{ backgroundImage: `url(${a.data_url})` }}>
                <span>{a.label}</span>
                <button type="button" onClick={() => setAtts((x) => x.filter((_, j) => j !== i))} aria-label="첨부 빼기">×</button>
              </div>
            ))}
          </div>
        ) : null}
        <div className="em-input">
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            onPaste={onPaste}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
            }}
            placeholder={atts.length ? "캡처한 화면에 대해 물어보세요" : pairs.length ? "이어서 물어보세요" : "질문을 입력하세요"}
            rows={1}
          />
          {live ? (
            <button type="button" className="em-send stop" onClick={stop} title="멈추기" aria-label="멈추기">
              <span className="material-symbols-outlined">stop</span>
            </button>
          ) : (
            <button type="button" className="em-send" onClick={send} disabled={!text.trim() && !atts.length}
              title="보내기" aria-label="보내기">
              <span className="material-symbols-outlined">arrow_upward</span>
            </button>
          )}
        </div>
        <div className="em-foot"><span>{model}</span><span>{[me?.deptname, me?.username || me?.loginid].filter(Boolean).join(" ")}</span></div>
      </div>
    </div>
  );
}
