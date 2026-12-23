// WAVE 캐릭터 "웨비" — 로고(WaveMark)와 같은 둥근 네모 칸으로 그린 고래. 지금은 인사하는 모습 하나만 쓴다.
// 다른 모습(찾는 중·찾았어요·되묻기·쉬는 중)과 생성 코드는 docs/character/ 에 있다.
// 등·몸·배 색은 어두운 화면에서 밝게 바뀐다(styles-embed.css 의 --whale-*).
const COLORS = { d: "var(--whale-back, #1e40af)", b: "var(--whale-body, #2f6bea)", l: "var(--whale-belly, #dbeafe)", k: "#0f172a", s: "#60a5fa", c: "#f9a8b8" };
const HELLO = [
  "....ss..ss.............",
  "...s..ss..s............",
  "......ss...............",
  "......ss...............",
  "......ss...............",
  ".......................",
  ".....dddddd......dd..dd",
  "...dddddddddd....dddddd",
  "..dbbbbbbbbbbd....dddd.",
  ".dbbbbbbbbbbbbd....dd..",
  "dbbbbbbbbbbbbbbdd..bb..",
  "bbbbbbbbbbbbbbddd.bbb..",
  "bbkkbbbbkkbbbddddbbbb..",
  "bbkkbbbbkkbbddddbbbbb..",
  "bbkkbbbbkkbbdddbbbbbb..",
  "ccbbkkkkbbccbbbbbbbb...",
  "lllllccllllbbbbbbbbb...",
  ".lllllllllllbbbbbbb....",
  "..lllllllllllbbbbb.....",
  "....llllllllllbb.......",
];
// 눈 속 흰 점: [x, y]
const GLINTS = [[3.2, 12.22], [9.2, 12.22]];

export default function WaveWhale({ width = 113, ...rest }) {
  return (
    <svg width={width} height={Math.round((width * HELLO.length) / HELLO[0].length)} viewBox={`0 0 ${HELLO[0].length} ${HELLO.length}`}
      aria-hidden="true" focusable="false" {...rest}>
      {HELLO.flatMap((row, y) => [...row].map((c, x) => (
        c === "." ? null : <rect key={`${x}-${y}`} x={x + 0.05} y={y + 0.05} width="0.9" height="0.9" rx="0.22" style={{ fill: COLORS[c] }} />
      )))}
      {GLINTS.map(([x, y]) => <rect key={x} x={x} y={y} width="0.58" height="0.58" rx="0.16" fill="#fff" />)}
    </svg>
  );
}
