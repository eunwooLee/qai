// 실시간 답변(SSE) 규칙 — src/stream.js. 실행: cd frontend && npm test  (node 내장 테스트, 설치할 것 없음)
import { test } from "node:test";
import assert from "node:assert/strict";

import { applyLiveEvent, isLiveEvent, mergeArtifact, parseSseBlock, readSse } from "../src/stream.js";

test("토큰은 답변에 이어 붙고, answer_reset 은 답변만 비운다", () => {
  let s = applyLiveEvent(undefined, { event: "token", delta: "중간 " });
  s = applyLiveEvent(s, { event: "token", delta: "말" });
  assert.equal(s.answer, "중간 말");
  s = applyLiveEvent(s, { event: "reasoning", delta: "생각" });
  s = applyLiveEvent(s, { event: "answer_reset" });
  assert.equal(s.answer, "");
  assert.equal(s.reasoning, "생각");
});

test("reasoning 은 delta 가 없으면 text 를 쓴다", () => {
  const s = applyLiveEvent({ reasoning: "a" }, { event: "reasoning", text: "b" });
  assert.equal(s.reasoning, "ab");
});

test("stage 는 칸 이름을 고를 수 있다(일반 화면 pendingStage, 위젯 stage)", () => {
  const ev = { event: "stage", icon: "search", label: "조회 중" };
  assert.deepEqual(applyLiveEvent({}, ev).pendingStage, { icon: "search", label: "조회 중" });
  assert.deepEqual(applyLiveEvent({}, ev, "stage").stage, { icon: "search", label: "조회 중" });
});

test("artifact 는 id 슬롯에 병합, removed 면 걷어낸다", () => {
  let s = applyLiveEvent({}, { event: "artifact", artifact: { id: "a1", sql: "SELECT 1" } });
  s = applyLiveEvent(s, { event: "artifact", artifact: { id: "a1", result_id: "r" } });
  assert.deepEqual(s.artifacts, [{ id: "a1", sql: "SELECT 1", result_id: "r" }]);
  assert.deepEqual(mergeArtifact(s.artifacts, { id: "a1", removed: true }), []);
});

test("done·모르는 이벤트는 상태를 그대로 둔다", () => {
  const cur = { answer: "x" };
  assert.equal(applyLiveEvent(cur, { event: "done" }), cur);
  assert.equal(isLiveEvent({ event: "done" }), false);
  assert.equal(isLiveEvent({ event: "token" }), true);
});

test("SSE 블록 — data 줄만, 깨진 JSON·ping 은 버린다", () => {
  assert.deepEqual(parseSseBlock('data: {"event":"token"}'), { event: "token" });
  assert.equal(parseSseBlock(": ping"), null);
  assert.equal(parseSseBlock("data: {깨짐"), null);
});

function fakeReader(chunks) {
  const enc = new TextEncoder();
  let i = 0;
  return { read: async () => (i < chunks.length ? { done: false, value: enc.encode(chunks[i++]) } : { done: true }) };
}

test("readSse — 덩어리 경계에서 잘린 이벤트도 이어 붙여 읽는다", async () => {
  const got = [];
  await readSse(fakeReader(['data: {"event":"tok', 'en","delta":"가"}\n\n: ping\n\ndata: {"event":"done"}\n\n']),
    (e) => got.push(e.event));
  assert.deepEqual(got, ["token", "done"]);
});

test("readSse — skip 이면 남은 이벤트를 버리고, stop 이면 그만 읽는다", async () => {
  const got = [];
  let stopped = false;
  await readSse(fakeReader(['data: {"event":"a"}\n\ndata: {"event":"b"}\n\n', 'data: {"event":"c"}\n\n']),
    (e) => { got.push(e.event); stopped = true; }, { skip: () => got.length >= 1, stop: () => stopped });
  assert.deepEqual(got, ["a"]);
});
