// 실시간 답변(SSE) — 서버가 보내는 이벤트를 읽고 화면 상태에 쌓는 규칙을 한 곳에 둔다.
//
// 쓰는 곳 네 군데: App.jsx 질문 보내기·재접속(탭 복귀)·새로고침 후 이어받기, EmbedApp.jsx 질문 보내기.
// 예전엔 네 곳에 같은 코드가 복사돼 있어서, 이벤트 하나를 바꾸면 넷을 다 고쳐야 했다.
// 이벤트 종류(서버 hermes_bridge/hermes_session_agent.py → app_server._sse_from_session):
//   stage {icon,label} · reasoning {delta|text} · token {delta} · answer_reset · artifact {artifact} · done {thread,threads}
//
// 순수 함수만 둔다(React 없음) — frontend/tests/stream.test.js 가 node 로 바로 돌린다.

/** 스트리밍 중 도착한 아티팩트를 id 슬롯에 병합한다(처음 보는 id 면 뒤에 붙인다).
 *  같은 툴이 여러 번 되쏴도(부분 갱신) 카드가 늘어나지 않고 제자리에서 채워진다.
 *  removed 표식이 오면 그 슬롯을 걷어낸다 — 에이전트가 잘못된 조회를 다시 한 경우
 *  (supersedes), 이미 그려진 틀린 표를 사용자가 답으로 읽지 않게 한다. */
export function mergeArtifact(list, incoming) {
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

const LIVE_EVENTS = new Set(["stage", "reasoning", "token", "answer_reset", "artifact"]);

/** 답변이 오는 동안의 이벤트인가(done 은 아니다 — 끝내는 처리는 쓰는 곳마다 다르다). */
export function isLiveEvent(evt) {
  return LIVE_EVENTS.has(evt?.event);
}

/** 진행 중 답변 상태(cur)에 이벤트 하나를 적용한 새 상태. 해당 없는 이벤트면 cur 그대로.
 *  stageKey — 진행 단계를 담는 칸 이름(일반 화면 pendingStage, 위젯 stage). */
export function applyLiveEvent(cur, evt, stageKey = "pendingStage") {
  const s = cur || {};
  switch (evt?.event) {
    case "stage":
      return { ...s, [stageKey]: { icon: evt.icon, label: evt.label } };
    case "reasoning":
      return { ...s, reasoning: (typeof s.reasoning === "string" ? s.reasoning : "") + (evt.delta || evt.text || "") };
    case "token":
      return { ...s, answer: (s.answer || "") + (evt.delta || "") };
    case "answer_reset":
      // 툴 직전까지의 중간 말은 서버가 추론(reasoning)으로 옮겼다 — 해석 칸에는 최종 답변만.
      return { ...s, answer: "" };
    case "artifact":
      // id 슬롯에 병합 — 한 답변에 툴이 여러 번 불리면 카드도 여러 장이 된다.
      return { ...s, artifacts: mergeArtifact(s.artifacts, evt.artifact) };
    default:
      return cur;
  }
}

/** SSE 블록 하나("data: {...}") → 이벤트. 다른 줄(": ping" 등)·깨진 JSON 은 null. */
export function parseSseBlock(block) {
  if (!block.startsWith("data: ")) return null;
  try { return JSON.parse(block.slice(6)); } catch { return null; }
}

/** 응답 본문(reader)을 끝까지 읽으며 이벤트마다 onEvent(evt) 를 부른다.
 *  skip()      — 참이면 받은 덩어리의 남은 이벤트를 버린다(정지 뒤 늦게 온 것)
 *  onChunk()   — 덩어리 하나를 다 처리할 때마다(위젯 스크롤)
 *  stop()      — 덩어리 처리 뒤 참이면 그만 읽는다(위젯은 done 을 받으면 끝) */
export async function readSse(reader, onEvent, { skip, onChunk, stop } = {}) {
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      if (skip?.()) break;
      const evt = parseSseBlock(block);
      if (evt) onEvent(evt);
    }
    onChunk?.();
    if (stop?.()) break;
  }
}
