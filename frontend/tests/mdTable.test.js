import { test } from "node:test";
import assert from "node:assert/strict";
import { marked } from "marked";
import { fixMdTables, isTableBlock } from "../src/mdTable.js";

const isTable = (s) => marked.parse(fixMdTables(s)).includes("<table");

test("이미 맞는 표는 그대로 표", () => {
  const s = "| a | b |\n|---|---|\n| 1 | 2 |";
  assert.equal(fixMdTables(s), s);
  assert.ok(isTable(s));
});
test("행 사이 빈 줄", () => assert.ok(isTable("| a | b |\n\n|---|---|\n\n| 1 | 2 |\n\n| 3 | 4 |")));
test("구분줄 칸 수가 다름", () => assert.ok(isTable("| a | b | c |\n|---|---|\n| 1 | 2 | 3 |")));
test("구분줄 없음", () => assert.ok(isTable("| a | b |\n| 1 | 2 |")));
test("CRLF", () => assert.ok(isTable("| a | b |\r\n|---|---|\r\n| 1 | 2 |")));
test("표가 아닌 글·한 줄짜리는 그대로", () => {
  for (const s of ["그냥 글\n다음 줄", "| 혼자 |", "a | b 사이"]) assert.equal(fixMdTables(s), s);
});
test("표 뒤 글은 붙지 않는다", () => {
  const html = marked.parse(fixMdTables("| a | b |\n|---|---|\n| 1 | 2 |\n\n끝 문장"));
  assert.ok(html.includes("<p>끝 문장</p>"));
});
test("코드블록이 통째로 표인지", () => {
  assert.ok(isTableBlock("| a | b |\n|---|---|\n| 1 | 2 |\n"));
  assert.ok(!isTableBlock("SELECT a | b FROM t"));
});
test("바깥 | 없고 구분줄도 없는 표(실제 답)", () => {
  const s = "1. Overall Risk Status (W-8 ~ W-0)\n\n구분 | RED | ORANGE | YELLOW | GREEN | Non-green(R+O+Y)\nALL LOT | 6.9% | 7.1% | 12.6% | 73.4% | 26.6%\n";
  const html = marked.parse(fixMdTables(s));
  assert.ok(html.includes("<table"));
  assert.ok(html.includes("<th>구분</th>") && html.includes("<td>26.6%</td>"));
  assert.ok(html.includes("<li>Overall Risk Status"), "위 번호 목록은 그대로");
});
test("바깥 | 없는 GFM 표(구분줄 있음)", () => assert.ok(isTable("a | b | c\n--- | --- | ---\n1 | 2 | 3")));
test("바깥 | 없는 줄이 한 줄이거나 칸 수가 다르면 그대로", () => {
  for (const s of ["A | B | C 한 줄뿐", "a | b | c\nx | y", "- 목록 | 하나 | 둘\n- 목록 | 셋 | 넷"]) assert.equal(fixMdTables(s), s);
});
