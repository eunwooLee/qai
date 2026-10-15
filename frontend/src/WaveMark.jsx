// WAVE 심볼 — 픽셀로 찍은 W.
// 브랜드 마크·답변 배지·로그인 카드가 함께 쓴다. 색은 currentColor(채우기)라 쓰는 자리의 color 만 정하면 된다.
//
//   variant="depth"  (기본) 깊이 W — 위는 옅고 아래로 갈수록 진한 굵은 W. 물속으로 깊어지는 느낌.
//   variant="stack"  (백업) 스택 — 아래부터 쌓은 픽셀 기둥, 맨 위 칸만 진해서 파형이 떠오른다.
//   variant="lines"  (이전) 물결 선 세 줄.
// 바꾸려면 아래 DEFAULT_VARIANT 한 줄만 고치면 앱 전체(사이드바·배지·로그인)가 함께 바뀐다.
const DEFAULT_VARIANT = "stack";

function Depth() {
  return (
    <g fill="currentColor">
      <rect x="1.80" y="3.30" width="2.40" height="2.40" rx="0.53" opacity="0.38"/>
      <rect x="4.80" y="3.30" width="2.40" height="2.40" rx="0.53" opacity="0.38"/>
      <rect x="16.80" y="3.30" width="2.40" height="2.40" rx="0.53" opacity="0.38"/>
      <rect x="19.80" y="3.30" width="2.40" height="2.40" rx="0.53" opacity="0.38"/>
      <rect x="1.80" y="6.30" width="2.40" height="2.40" rx="0.53" opacity="0.5"/>
      <rect x="4.80" y="6.30" width="2.40" height="2.40" rx="0.53" opacity="0.5"/>
      <rect x="16.80" y="6.30" width="2.40" height="2.40" rx="0.53" opacity="0.5"/>
      <rect x="19.80" y="6.30" width="2.40" height="2.40" rx="0.53" opacity="0.5"/>
      <rect x="1.80" y="9.30" width="2.40" height="2.40" rx="0.53" opacity="0.7"/>
      <rect x="4.80" y="9.30" width="2.40" height="2.40" rx="0.53" opacity="0.7"/>
      <rect x="10.80" y="9.30" width="2.40" height="2.40" rx="0.53" opacity="0.5"/>
      <rect x="16.80" y="9.30" width="2.40" height="2.40" rx="0.53" opacity="0.7"/>
      <rect x="19.80" y="9.30" width="2.40" height="2.40" rx="0.53" opacity="0.7"/>
      <rect x="1.80" y="12.30" width="2.40" height="2.40" rx="0.53" opacity="0.9"/>
      <rect x="4.80" y="12.30" width="2.40" height="2.40" rx="0.53" opacity="0.9"/>
      <rect x="7.80" y="12.30" width="2.40" height="2.40" rx="0.53" opacity="0.7"/>
      <rect x="10.80" y="12.30" width="2.40" height="2.40" rx="0.53" opacity="0.9"/>
      <rect x="13.80" y="12.30" width="2.40" height="2.40" rx="0.53" opacity="0.7"/>
      <rect x="16.80" y="12.30" width="2.40" height="2.40" rx="0.53" opacity="0.9"/>
      <rect x="19.80" y="12.30" width="2.40" height="2.40" rx="0.53" opacity="0.9"/>
      <rect x="4.80" y="15.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
      <rect x="7.80" y="15.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
      <rect x="10.80" y="15.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
      <rect x="13.80" y="15.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
      <rect x="16.80" y="15.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
      <rect x="4.80" y="18.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
      <rect x="7.80" y="18.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
      <rect x="13.80" y="18.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
      <rect x="16.80" y="18.30" width="2.40" height="2.40" rx="0.53" opacity="1"/>
    </g>
  );
}

// 스택의 옅은 칸 진하기. 원래 0.36 이었는데 사이드바(28px 상자)·AI 답변 옆 배지처럼 작게
// 쓰면 파란 바탕에 묻혀 맨 위 흰 칸만 점처럼 보였다 — 기둥이 보이도록 올린다.
const STACK_DIM = 0.55;

function Stack() {
  return (
    <g fill="currentColor" transform="translate(0.3 0)">
      <rect x="1.50" y="19.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="1.50" y="16.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="1.50" y="13.50" width="2.4" height="2.4" rx=".55" opacity="1"/>
      <rect x="4.50" y="19.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="4.50" y="16.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="4.50" y="13.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="4.50" y="10.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="4.50" y="7.50" width="2.4" height="2.4" rx=".55" opacity="1"/>
      <rect x="7.50" y="19.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="7.50" y="16.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="7.50" y="13.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="7.50" y="10.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="7.50" y="7.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="7.50" y="4.50" width="2.4" height="2.4" rx=".55" opacity="1"/>
      <rect x="10.50" y="19.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="10.50" y="16.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="10.50" y="13.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="10.50" y="10.50" width="2.4" height="2.4" rx=".55" opacity="1"/>
      <rect x="13.50" y="19.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="13.50" y="16.50" width="2.4" height="2.4" rx=".55" opacity="1"/>
      <rect x="16.50" y="19.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="16.50" y="16.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="16.50" y="13.50" width="2.4" height="2.4" rx=".55" opacity="1"/>
      <rect x="19.50" y="19.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="19.50" y="16.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="19.50" y="13.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="19.50" y="10.50" width="2.4" height="2.4" rx=".55" opacity={STACK_DIM}/>
      <rect x="19.50" y="7.50" width="2.4" height="2.4" rx=".55" opacity="1"/>
    </g>
  );
}

function Lines({ strokeWidth }) {
  return (
    <g fill="none" stroke="currentColor" strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round">
      <path d="M2 6c.6.5 1.2 1 2.5 1C7 7 7 5 9.5 5c2.6 0 2.4 2 5 2 2.5 0 2.5-2 5-2 1.3 0 1.9.5 2.5 1" />
      <path d="M2 12c.6.5 1.2 1 2.5 1 2.5 0 2.5-2 5-2 2.6 0 2.4 2 5 2 2.5 0 2.5-2 5-2 1.3 0 1.9.5 2.5 1" />
      <path d="M2 18c.6.5 1.2 1 2.5 1 2.5 0 2.5-2 5-2 2.6 0 2.4 2 5 2 2.5 0 2.5-2 5-2 1.3 0 1.9.5 2.5 1" />
    </g>
  );
}

const VARIANTS = { depth: Depth, stack: Stack, lines: Lines };

// strokeWidth 는 "lines" 에만 쓰인다(픽셀 마크는 면이라 무시). 예전 호출부 호환용으로 받는다.
export default function WaveMark({ size = 18, strokeWidth = 2, variant = DEFAULT_VARIANT, ...rest }) {
  const Body = VARIANTS[variant] || VARIANTS[DEFAULT_VARIANT];
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false" {...rest}>
      <Body strokeWidth={strokeWidth} />
    </svg>
  );
}
