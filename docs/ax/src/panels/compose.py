"""Canva 일러스트(canva/cut-N.*) 위에 실제 WAVE 화면과 짧은 꼬리표를 합성해 cut-N.jpg 를 만든다.

- 모니터 화면: 그림 속 '빈 흰 화면' 영역을 찾아(밝은 픽셀의 가장 큰 덩어리) 네 모서리에 맞춰 원근 변형해 끼운다.
- 그림이 바뀌어도(고해상도로 교체) 같은 스크립트로 다시 돌리면 된다.
실행: python3 compose.py  (이 폴더 기준)
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import numpy as np

HERE = Path(__file__).resolve().parent
SRC = HERE / "canva"
OUT_W = 1456
FONT = "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"
for cand in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"):
    if Path(cand).exists():
        FONT = cand


def base(n):
    for ext in ("jpg", "png", "jpeg", "webp"):
        p = SRC / f"cut-{n}.{ext}"
        if p.exists():
            im = Image.open(p).convert("RGB")
            return im.resize((OUT_W, round(OUT_W * im.size[1] / im.size[0])), Image.LANCZOS)
    raise FileNotFoundError(f"canva/cut-{n}.*")


def screen_quad(im, region=None):
    """밝은(거의 흰) 픽셀의 가장 큰 연결 덩어리 → 네 모서리(TL, TR, BR, BL)."""
    from scipy import ndimage
    a = np.asarray(im.convert("L")).astype(int)
    m = a > 238
    if region:                                   # (x0,y0,x1,y1) 비율 — 이 안에서만 찾는다
        h, w = a.shape
        x0, y0, x1, y1 = region
        mask = np.zeros_like(m)
        mask[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)] = True
        m &= mask
    m = ndimage.binary_opening(m, iterations=2)
    lab, n = ndimage.label(m)
    if not n:
        raise RuntimeError("흰 화면을 못 찾음")
    big = 1 + int(np.argmax(ndimage.sum(m, lab, range(1, n + 1))))
    ys, xs = np.nonzero(lab == big)
    s, d = xs + ys, xs - ys
    tl = (xs[s.argmin()], ys[s.argmin()]); br = (xs[s.argmax()], ys[s.argmax()])
    tr = (xs[d.argmax()], ys[d.argmax()]); bl = (xs[d.argmin()], ys[d.argmin()])
    return [tl, tr, br, bl]


def shrink(q, k):
    cx = sum(p[0] for p in q) / 4; cy = sum(p[1] for p in q) / 4
    return [(cx + (x - cx) * k, cy + (y - cy) * k) for x, y in q]


def coeffs(dst, src):
    """dst 사각형 좌표 → src 좌표 로 보내는 원근 계수(PIL PERSPECTIVE 용)."""
    A, B = [], []
    for (x, y), (u, v) in zip(dst, src):
        A += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
        B += [u, v]
    return np.linalg.solve(np.array(A, float), np.array(B, float)).tolist()


def warp_into(im, content, quad):
    w, h = content.size
    c = coeffs(quad, [(0, 0), (w, 0), (w, h), (0, h)])
    layer = content.convert("RGBA").transform(im.size, Image.PERSPECTIVE, c, Image.BICUBIC)
    im.paste(layer, (0, 0), layer)


def fit(content, ratio, bg=(241, 245, 249)):
    """content 전체가 보이게 가로:세로 = ratio 인 판 가운데에 놓는다(남는 곳은 배경색)."""
    w, h = content.size
    if w / h > ratio:
        W, H = w, round(w / ratio)
    else:
        W, H = round(h * ratio), h
    canvas = Image.new("RGB", (W, H), bg)
    canvas.paste(content, ((W - w) // 2, (H - h) // 2))
    return canvas


def stack(parts, gap=24, bg=(241, 245, 249)):
    W = max(p.size[0] for p in parts)
    parts = [p.resize((W, round(W * p.size[1] / p.size[0]))) for p in parts]
    out = Image.new("RGB", (W, sum(p.size[1] for p in parts) + gap * (len(parts) + 1)), bg)
    y = gap
    for p in parts:
        out.paste(p, (0, y)); y += p.size[1] + gap
    return out


def pill(im, xy, text, fill=(30, 64, 175), size=34):
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(FONT, size)
    x, y = xy
    tw = d.textlength(text, font=f)
    pad = size * .6
    box = (x, y, x + tw + pad * 2, y + size + pad * 1.1)
    sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((box[0] + 4, box[1] + 6, box[2] + 4, box[3] + 6), radius=(box[3] - box[1]) / 2, fill=(0, 0, 0, 70))
    im.paste(sh.filter(ImageFilter.GaussianBlur(6)), (0, 0), sh.filter(ImageFilter.GaussianBlur(6)))
    d.rounded_rectangle(box, radius=(box[3] - box[1]) / 2, fill=fill)
    d.text((x + pad, y + pad * .45), text, font=f, fill="white")


def quad_ratio(q):
    w = ((q[1][0] - q[0][0]) + (q[2][0] - q[3][0])) / 2
    h = ((q[3][1] - q[0][1]) + (q[2][1] - q[1][1])) / 2
    return w / h


P = lambda n: Image.open(HERE / n).convert("RGB")

CUTS = {
    1: dict(),
    2: dict(),
    3: dict(),
    4: dict(region=(0, 0, .62, .8), screen=lambda r: fit(stack([P("ia-extract.png"), P("ia-format.png")]), r),
            tags=[((.03, .04), "① 데이터 추출 → ② LLM 양식화", (30, 64, 175))]),
    5: dict(region=(0, 0, .55, .8), screen=lambda r: fit(P("ia-mail.png"), r),
            tags=[((.03, .04), "③ 보고서 · 메일 준비", (30, 64, 175))]),
    6: dict(region=(0, 0, .62, .8), screen=lambda r: fit(stack([P("ia-skill.png"), P("ia-slash.png")]), r),
            tags=[((.03, .04), "④ 스킬 등록 → 다음 Audit 도 한 줄로", (4, 120, 87))]),
}

if __name__ == "__main__":
    import sys
    only = [int(a) for a in sys.argv[1:]] or list(CUTS)
    for n in only:
        try:
            im = base(n)
        except FileNotFoundError as e:
            print("skip", e); continue
        c = CUTS[n]
        if "screen" in c:
            q = shrink(screen_quad(im, c.get("region")), .965)
            warp_into(im, c["screen"](quad_ratio(q)), q)
            print(n, "screen quad", [tuple(map(int, p)) for p in q])
        for (fx, fy), t, col in c.get("tags", []):
            pill(im, (fx * im.size[0], fy * im.size[1]), t, col, size=round(im.size[0] / 42))
        im.save(HERE / f"cut-{n}.jpg", quality=90)
        print("saved", f"cut-{n}.jpg", im.size)
