"""소개 슬라이드 만들기 — src/wave-intro.src.html 의 {{img:이름}} 을 src/img/이름.webp 로 채워
파일 하나짜리 docs/intro/wave-intro.html 을 만든다(업로드할 때 HTML 하나만 올리면 되게).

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
(HERE / "wave-intro.html").write_text(out, encoding="utf-8")
print(f"wave-intro.html {len(out.encode()) / 1024:,.0f} KB")
