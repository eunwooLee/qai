// 답변 속 마크다운 표 고치기 — 모델이 흔히 내는 "거의 표" 를 marked(GFM)가 읽는 표로 바로잡는다.
//
// marked 는 아래 경우 표를 못 알아보고 `| a | b |` 글자를 그대로 보여 준다(실측):
//   · 행 사이에 빈 줄이 끼어 있다
//   · 구분줄(|---|---|)의 칸 수가 머리줄과 다르다 / 구분줄이 아예 없다
//   · 표를 ```markdown 코드블록에 넣었다(코드로 그려진다)
// 코드블록 밖 글만 만진다. 순수 함수 — frontend/tests/mdTable.test.js 가 node 로 돌린다.

const ROW = /^\s*\|.*\|\s*$/;
const SEP_CELL = /^\s*:?-{1,}:?\s*$/;

/** "| a | b |" → ["a","b"]. 역슬래시로 막은 \| 는 칸 나눔이 아니다. */
function cells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/);
}

function isSep(line) {
  return ROW.test(line) && cells(line).every((c) => SEP_CELL.test(c));
}

/** 줄 묶음이 통째로 표인가 — ```markdown 블록을 표로 그릴지 고를 때 쓴다. */
export function isTableBlock(code) {
  const lines = String(code || "").split(/\r?\n/).filter((l) => l.trim());
  return lines.length >= 2 && lines.every((l) => ROW.test(l));
}

/** 글 속 표 모양 줄 묶음을 GFM 표로 바로잡는다. 표가 아닌 글은 그대로 둔다. */
export function fixMdTables(text) {
  const src = String(text ?? "").split(/\r?\n/);
  const out = [];
  for (let i = 0; i < src.length; i++) {
    if (!ROW.test(src[i])) { out.push(src[i]); continue; }
    // 표 행 묶음 — 사이의 빈 줄은 다음 줄이 또 표 행일 때만 건너뛴다
    const run = [];
    let j = i;
    while (j < src.length) {
      if (ROW.test(src[j])) { run.push(src[j]); j++; continue; }
      let k = j;
      while (k < src.length && !src[k].trim()) k++;
      if (k > j && k < src.length && ROW.test(src[k])) { j = k; continue; }
      break;
    }
    i = j - 1;
    if (run.length < 2) { out.push(...run); continue; }
    const n = cells(run[0]).length;
    const sep = "|" + " --- |".repeat(n);
    if (isSep(run[1])) {
      if (cells(run[1]).length !== n) run[1] = sep;
    } else if (!run.slice(1).some(isSep)) {
      run.splice(1, 0, sep);   // 구분줄이 없으면 첫 줄을 머리줄로 본다
    }
    // 표 바로 앞이 글줄이면 빈 줄을 하나 둔다(목록 안으로 빨려 들어가지 않게)
    if (out.length && out[out.length - 1].trim()) out.push("");
    out.push(...run);
  }
  return out.join("\n");
}
