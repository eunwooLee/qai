"""소개 슬라이드 만들기 — src/wave-intro.src.html 을 채워 파일 하나짜리 HTML 두 개를 만든다
(업로드할 때 HTML 하나만 올리면 되게).

    wave-intro.html         넘겨 보는 슬라이드
    wave-intro-scroll.html  같은 카드를 아래로 쭉 붙인 스크롤판
                            (frontend/src/docs/wave-intro.html 에도 써서 화면 [사용 가이드] 탭에 뜬다)

채우는 것
    {{img:이름}}     src/img/이름.webp → data URI
    {{tools}}        src/tools.py 의 툴 목록 → '연결된 품질 툴' 장들(목록은 거기서 고친다)
    {{skills}}       src/skills.py 의 스킬 목록 → 스킬북 장 뒤 '바로 쓸 수 있는 스킬' 장들
    {{slide_count}}  전체 장 수. 장 번호(aria-label)도 순서대로 다시 매긴다

    python3 docs/intro/build_intro.py
"""
import base64
import itertools
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "src"))
import skills  # noqa: E402
import tools  # noqa: E402

src = (HERE / "src" / "wave-intro.src.html").read_text(encoding="utf-8")


def _img(m: re.Match) -> str:
    data = (HERE / "src" / "img" / f"{m.group(1)}.webp").read_bytes()
    return "data:image/webp;base64," + base64.b64encode(data).decode()


out = (src.replace("/*{{tools-css}}*/", tools.CSS).replace("{{tools}}", tools.slides(4))
       .replace("/*{{skills-css}}*/", skills.CSS).replace("{{skills}}", skills.slides(0)))
out = re.sub(r"\{\{img:([\w-]+)\}\}", _img, out)
n = itertools.count(1)
out = re.sub(r'(<section class="slide[^"]*"[^>]*aria-label=")\d+\.', lambda m: f"{m.group(1)}{next(n)}.", out)
total = out.count('<section class="slide')
out = out.replace("{{slide_count}}", str(total)).replace('id="count">1 / 14<', f'id="count">1 / {total}<')
scroll = out.replace("<body>", '<body class="scroll-mode">', 1).replace("<title>WAVE 소개</title>", "<title>WAVE 소개 (스크롤)</title>", 1)
for name, text in (("wave-intro.html", out), ("wave-intro-scroll.html", scroll)):
    (HERE / name).write_text(text, encoding="utf-8")
    print(f"{name} {len(text.encode()) / 1024:,.0f} KB · {total}장")
# 화면의 [사용 가이드] → [서비스 소개] 탭(frontend/src/App.jsx DocumentModal)이 스크롤판을 띄운다
(HERE.parent.parent / "frontend" / "src" / "docs" / "wave-intro.html").write_text(scroll, encoding="utf-8")
print("frontend/src/docs/wave-intro.html (사용 가이드 탭)")
