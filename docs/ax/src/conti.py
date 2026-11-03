"""카툰·카드뉴스 콘티 — 8컷. 장면 설명/대사/자막 + 뒤 4컷은 실제 WAVE 화면."""
import sys
from pathlib import Path
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.oxml.ns import qn
from lxml import etree
from PIL import Image

HERE = Path(__file__).resolve().parent
FONT = "맑은 고딕"
NAVY, BLUE, AMBER, INK, SUB, MUTE, LINE, WHITE = "0A1A40", "1E40AF", "F59E0B", "0F172A", "475569", "94A3B8", "CBD5E1", "FFFFFF"
SOFT, TINT, CREAM, RED = "EFF5FF", "F4F7FC", "FFFBEB", "B91C1C"
rgb = RGBColor.from_string

prs = Presentation()
prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)


def text(s, x, y, w, h, paras, anchor=MSO_ANCHOR.TOP, align=PP_ALIGN.LEFT):
    tb = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    for i, para in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        p.space_after = Pt(4)
        for t, o in para:
            r = p.add_run()
            r.text = t
            f = r.font
            f.name = FONT
            f.size = Pt(o.get("size", 14))
            f.bold = o.get("bold", False)
            f.color.rgb = rgb(o.get("color", INK))
            rpr = r._r.get_or_add_rPr()
            for tag in ("a:ea", "a:cs"):
                el = rpr.find(qn(tag))
                if el is None:
                    el = etree.SubElement(rpr, qn(tag))
                el.set("typeface", FONT)
    return tb


def box(s, x, y, w, h, fill=WHITE, border=LINE, bw=1.0, dash=False, radius=0.06, shape=MSO_SHAPE.ROUNDED_RECTANGLE):
    sh = s.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        sh.adjustments[0] = radius
    sh.fill.solid()
    sh.fill.fore_color.rgb = rgb(fill)
    sh.line.color.rgb = rgb(border)
    sh.line.width = Pt(bw)
    if dash:
        sh.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    sh.shadow.inherit = False
    return sh


def picture(s, path, x, y, w, h):
    """(x,y,w,h) 칸에 비율을 지켜 위쪽 기준으로 채운다(넘치면 아래를 자른다)."""
    im = Image.open(path)
    iw, ih = im.size
    pic = s.shapes.add_picture(str(path), Inches(x), Inches(y), width=Inches(w))
    shown_h = w * ih / iw
    if shown_h > h:                                   # 아래를 잘라 칸에 맞춘다
        pic.crop_bottom = 1 - h / shown_h
        pic.height = Inches(h)
    return pic


CUTS = [
    dict(title="금요일 오후 5시 40분", tone="as-is",
         scene="사무실. 벽시계 5:40. 김품질의 모니터에 메신저 알림이 뜬다.",
         sketch=["벽시계 5:40", "모니터 위 메신저 팝업", "가방을 챙기려던 김품질, 손이 멈춤"],
         lines=[("팀장 (메신저)", "SNOWMAN 최근 한 달 CPK 낮은 스텝, 오늘 중으로 메일 부탁해요"), ("김품질", "네… (식은땀)")],
         caption="퇴근 20분 전에 온 '간단한' 요청"),
    dict(title="데이터는 있는데, 꺼낼 사람이 없다", tone="as-is",
         scene="모니터에 창이 가득 — BigDataQuery, YMS, FDC, 엑셀, 메모장의 SQL 조각.",
         sketch=["창 7개가 겹친 모니터", "머리를 감싼 김품질", "옆자리 동료가 고개를 내밈"],
         lines=[("김품질", "CPK 데이터가 어느 테이블이더라…"), ("동료", "그거 뽑는 스크립트, 박책임님 PC에만 있어요. 오늘 휴가세요")],
         caption="노하우가 사람과 PC에 묶여 있었다"),
    dict(title="밤 9시, 아직도 옮겨 적는 중", tone="as-is",
         scene="빈 사무실. 김품질 혼자. 화면에는 엑셀 피벗과 쓰다 만 메일 본문.",
         sketch=["창밖은 깜깜", "엑셀 피벗 + 메일 작성 창", "식은 커피"],
         lines=[("김품질 (독백)", "분석은 금방인데… 옮기고, 붙이고, 쓰는 게 더 오래 걸리네"), ("김품질 (독백)", "다음 주에 또 오면 처음부터…")],
         caption="분석보다 '찾고 · 뽑고 · 옮기고 · 쓰는' 일이 더 길었다"),
    dict(title="AI를 붙이기 전에, 일부터 다시 설계했다", tone="turn",
         scene="전환 컷. 흩어진 파일 아이콘들이 정리된 상자와 책장으로 빨려 들어간다.",
         sketch=["왼쪽: 흩어진 스크립트 30개 → 오른쪽: '표준 품질 툴 32' 상자",
                 "머릿속 말풍선의 노하우 → '스킬 28' 책장",
                 "방패 아이콘: '모르면 모른다고 말하기'"],
         lines=[("나레이션", "데이터 꺼내는 길은 툴로, 잘 된 절차는 스킬로, 믿을 수 있는 규칙은 먼저")],
         caption="재설계 → 표준 툴 32 · 스킬 28 · 신뢰 규칙"),
    dict(title="질문 한 줄이면 표와 해석까지", tone="to-be", image="cpk.png",
         scene="WAVE 화면. 입력창에 한 줄을 치자 표 카드와 해석이 뜬다. (실제 화면)",
         lines=[("김품질", "SNOWMAN 최근 한 달 CPK 낮은 스텝 상위 10개 보여줘"), ("WAVE", "CPK 가 가장 낮은 스텝은 … 기준 미달 조합은 36개 중 11개입니다")],
         caption="툴 고르기 · SQL · 계산은 AI가 — 잘린 데이터면 먼저 경고"),
    dict(title="보고 메일도 같은 화면에서", tone="to-be", image="mail.png",
         scene="같은 대화에서 '/첨부메일발송'. 요약 본문과 엑셀 첨부가 든 메일 카드가 뜬다. (실제 화면)",
         lines=[("김품질", "/첨부메일발송 제목은 SNOWMAN CPK 점검"), ("김품질", "내용 확인했고… [보내기]")],
         caption="AI는 준비까지, 발송은 사람이 확인 후"),
    dict(title="잘 된 절차는 스킬로 남긴다", tone="to-be", image="draft-card.png", image2="slash.png",
         scene="'/개인스킬생성' 으로 초안 카드 → [저장]. 다음 주엔 입력창에 '/' 만 치면 목록이 뜬다. (실제 화면)",
         lines=[("김품질", "/개인스킬생성"), ("동료 (다음 주)", "스킬 공유에서 가져왔어요. 저도 이제 한 줄이면 돼요")],
         caption="노하우가 사람이 아니라 팀에 남는다"),
    dict(title="다시, 금요일 오후 5시 40분", tone="end",
         scene="1컷과 같은 구도. 같은 요청이 오지만 김품질은 웃으며 노트북을 덮는다.",
         sketch=["벽시계 5:40 → 5:55", "모니터: 메일 발송 완료", "가방을 메는 김품질, 놀란 팀장"],
         lines=[("팀장", "벌써 보냈어요?"), ("김품질", "WAVE 한테 물어봤어요. /스킬명 한 줄이면 돼요")],
         caption="물어보면, 품질 데이터가 답합니다 — 접속 go/wavee"),
]
TONES = {"as-is": ("AS-IS", "FEE2E2", RED), "turn": ("재설계", "FEF3C7", "B45309"),
         "to-be": ("TO-BE", "DBEAFE", BLUE), "end": ("엔딩", "D1FAE5", "047857")}

# ── 표지 ──
s = prs.slides.add_slide(prs.slide_layouts[6])
box(s, 0, 0, 13.333, 7.5, fill=NAVY, border=NAVY, radius=0, shape=MSO_SHAPE.RECTANGLE)
text(s, 0.9, 1.6, 11, 0.5, [[("카툰 · 카드뉴스 콘티 · 8컷", {"size": 16, "bold": True, "color": AMBER})]])
text(s, 0.9, 2.2, 11.5, 2.2, [[("금요일 5시 40분의 요청", {"size": 44, "bold": True, "color": WHITE})],
                               [("— 질문 한 줄로 끝나는 품질 데이터 분석 · 보고", {"size": 22, "color": "C7D4F2"})]])
text(s, 0.9, 5.0, 11.5, 1.4, [[("등장인물  ", {"size": 14, "bold": True, "color": AMBER}),
                                ("김품질(품질 엔지니어, 주인공) · 팀장 · 옆자리 동료", {"size": 14, "color": "C7D4F2"})],
                               [("구성  ", {"size": 14, "bold": True, "color": AMBER}),
                                ("1~3컷 AS-IS(문제) → 4컷 재설계 → 5~7컷 TO-BE(실제 WAVE 화면) → 8컷 엔딩", {"size": 14, "color": "C7D4F2"})],
                               [("형식  ", {"size": 14, "bold": True, "color": AMBER}),
                                ("컷마다 '그림 · 대사 · 자막' — 카툰은 컷 그대로, 카드뉴스는 한 컷 = 카드 한 장", {"size": 14, "color": "C7D4F2"})]])

# ── 컷 ──
for i, c in enumerate(CUTS, 1):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    tag, tfill, tcol = TONES[c["tone"]]
    box(s, 0.5, 0.42, 1.25, 0.42, fill=tfill, border=tfill, radius=0.3)
    text(s, 0.5, 0.42, 1.25, 0.42, [[(tag, {"size": 12, "bold": True, "color": tcol})]], anchor=MSO_ANCHOR.MIDDLE, align=PP_ALIGN.CENTER)
    text(s, 1.95, 0.36, 9, 0.55, [[(f"CUT {i} / {len(CUTS)}   ", {"size": 14, "bold": True, "color": MUTE}),
                                    (c["title"], {"size": 22, "bold": True, "color": NAVY})]], anchor=MSO_ANCHOR.MIDDLE)
    # 왼쪽: 그림 칸
    fx, fy, fw, fh = 0.5, 1.15, 7.7, 5.85
    if c.get("image"):
        box(s, fx, fy, fw, fh, fill="E9EEF6", border=LINE)
        if c.get("image2"):
            picture(s, HERE / c["image"], fx + 0.2, fy + 0.2, fw - 0.4, 2.55)
            picture(s, HERE / c["image2"], fx + 0.2, fy + 2.95, fw - 0.4, fh - 3.15)
        else:
            picture(s, HERE / c["image"], fx + 0.2, fy + 0.2, fw - 0.4, fh - 0.4)
    else:
        box(s, fx, fy, fw, fh, fill=TINT, border=MUTE, bw=1.5, dash=True)
        text(s, fx + 0.4, fy + 0.35, fw - 0.8, 0.4, [[("그림 설명", {"size": 13, "bold": True, "color": MUTE})]])
        paras = [[("• " + t, {"size": 17, "color": SUB})] for t in c["sketch"]]
        text(s, fx + 0.4, fy + 0.95, fw - 0.8, fh - 1.4, paras)
    # 오른쪽: 장면 · 대사 · 자막
    rx, rw = 8.55, 4.3
    text(s, rx, 1.15, rw, 0.3, [[("장면", {"size": 12, "bold": True, "color": MUTE})]])
    text(s, rx, 1.48, rw, 1.2, [[(c["scene"], {"size": 13.5, "color": SUB})]])
    y = 2.75
    text(s, rx, y, rw, 0.3, [[("대사", {"size": 12, "bold": True, "color": MUTE})]])
    y += 0.35
    for who, line in c["lines"]:
        h = 0.62 + 0.27 * (len(line) // 24)
        box(s, rx, y, rw, h, fill=CREAM if who.startswith("김품질") else SOFT,
            border="FCD34D" if who.startswith("김품질") else "BFDBFE", radius=0.18)
        text(s, rx + 0.18, y + 0.1, rw - 0.36, h - 0.15, [[(who, {"size": 11, "bold": True, "color": "B45309" if who.startswith("김품질") else BLUE})],
                                                          [(line, {"size": 13.5, "color": INK})]])
        y += h + 0.15
    box(s, rx, 6.15, rw, 0.85, fill=NAVY, border=NAVY, radius=0.12)
    text(s, rx + 0.2, 6.15, rw - 0.4, 0.85, [[("자막  ", {"size": 11, "bold": True, "color": AMBER}),
                                               (c["caption"], {"size": 13.5, "bold": True, "color": WHITE})]], anchor=MSO_ANCHOR.MIDDLE)

# ── 한눈에 (카드뉴스 순서) ──
s = prs.slides.add_slide(prs.slide_layouts[6])
text(s, 0.5, 0.4, 12, 0.6, [[("한눈에 — 8컷 흐름 (카드뉴스는 한 컷 = 카드 한 장)", {"size": 22, "bold": True, "color": NAVY})]])
for i, c in enumerate(CUTS):
    col, row = i % 4, i // 4
    x, y = 0.5 + col * 3.15, 1.25 + row * 3.05
    tag, tfill, tcol = TONES[c["tone"]]
    box(s, x, y, 2.95, 2.8, fill=WHITE, border=LINE)
    box(s, x, y, 2.95, 0.5, fill=tfill, border=tfill, radius=0.1)
    text(s, x + 0.15, y, 2.65, 0.5, [[(f"{i + 1}  {tag}", {"size": 12, "bold": True, "color": tcol})]], anchor=MSO_ANCHOR.MIDDLE)
    text(s, x + 0.15, y + 0.62, 2.65, 2.1, [[(c["title"], {"size": 14, "bold": True, "color": INK})],
                                              [(c["caption"], {"size": 11.5, "color": SUB})]])

out = sys.argv[1] if len(sys.argv) > 1 else str(HERE / "콘티.pptx")
prs.save(out)
print("saved", out)
