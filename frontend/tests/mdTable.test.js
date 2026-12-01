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
