import { useEffect, useRef } from "react";

// 흐르는 물결 선 — WAVE 시작 화면 배경.
// 사인 곡선 14개를 리본처럼 묶어 천천히 흘려보낸다. 가운데서 벌어지고 양끝에서 모이며,
// 좌우 끝은 CSS 마스크(.waves, styles.css)로 흐려진다.
// 색·세기는 --wave / --wave-opacity 로 조절한다 — 라이트는 styles.css, 다크는 styles-dark.css 의 :root.
//
// ⚠️ viewBox 좌표(1200×380)로만 그린다. 실제 화면 크기에 맞추는 건
//    preserveAspectRatio="none" 이 늘려서 해 주므로, 창 크기가 바뀌어도 다시 계산할
//    것이 없다. 늘어나도 선이 굵어지지 않는 건 vector-effect: non-scaling-stroke 덕이다.
const W = 1200;
const H = 380;
const N = 14;

export default function WaveLines() {
  const svgRef = useRef(null);

  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const paths = [];
    for (let i = 0; i < N; i++) {
      const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
      const t = i / (N - 1);
      // 가운데 가닥이 가장 진하고 바깥으로 갈수록 옅다. --wave-opacity 에 곱해 두면
      // 테마가 바뀔 때 CSS 변수만 갈려도 세기가 따라온다(자바스크립트가 할 일이 없다).
      p.style.strokeOpacity = `calc(var(--wave-opacity) * ${(0.25 + 0.75 * Math.sin(Math.PI * t)).toFixed(2)})`;
      svg.appendChild(p);
      paths.push({ p, t });
    }

    let raf = null;
    function draw(time) {
      const ph = reduce ? 0 : time / 9000;
      for (const { p, t } of paths) {
        let d = "";
        for (let x = 0; x <= W; x += 12) {
          const u = x / W;
          const spread = 0.25 + 0.75 * Math.sin(Math.PI * u); // 가운데서 벌어지고 양끝에서 모임
          const y =
            H * 0.5 +
            Math.sin(u * 5.2 + ph * 2 + t * 1.6) * H * 0.11 * spread +
            Math.sin(u * 2.1 - ph + t * 0.8) * H * 0.14 +
            (t - 0.5) * H * 0.42 * spread;
          d += (x ? "L" : "M") + x + " " + y.toFixed(1);
        }
        p.setAttribute("d", d);
      }
      if (!reduce) raf = requestAnimationFrame(draw);
    }
    raf = requestAnimationFrame(draw);

    return () => {
      if (raf) cancelAnimationFrame(raf);
      // StrictMode 는 effect 를 두 번 돌린다 — 지우지 않으면 선이 28개가 된다.
      paths.forEach(({ p }) => p.remove());
    };
  }, []);

  return (
    <svg
      ref={svgRef}
      className="waves"
      viewBox={`0 0 ${W} ${H}`}
      preserveAspectRatio="none"
      aria-hidden="true"
    />
  );
}
