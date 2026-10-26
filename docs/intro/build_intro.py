"""소개 슬라이드 만들기 — src/wave-intro.src.html 의 {{img:이름}} 을 src/img/이름.webp 로 채워
파일 하나짜리 HTML 두 개를 만든다(업로드할 때 HTML 하나만 올리면 되게).

    wave-intro.html         넘겨 보는 슬라이드
    wave-intro-scroll.html  같은 카드를 아래로 쭉 붙인 스크롤판

    python3 docs/intro/build_intro.py
"""
import base64
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
src = (HERE / "src" / "wave-intro.src.html").read_text(encoding="utf-8")


def _img(m: re.Match) -> str:
    data = (HERE / "src" / "img" / f"{m.group(1)}.webp").read_bytes()
    return "data:image/webp;base64," + base64.b64encode(data).decode()


out = re.sub(r"\{\{img:([\w-]+)\}\}", _img, src)
scroll = out.replace("<body>", '<body class="scroll-mode">', 1).replace("<title>WAVE 소개</title>", "<title>WAVE 소개 (스크롤)</title>", 1)
for name, text in (("wave-intro.html", out), ("wave-intro-scroll.html", scroll)):
    (HERE / name).write_text(text, encoding="utf-8")
    print(f"{name} {len(text.encode()) / 1024:,.0f} KB")
