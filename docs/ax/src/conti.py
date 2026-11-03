"""카툰·카드뉴스 콘티 — 6컷 Internal Audit 사전 준비. 컷마다 그림(panels/) · 장면 · 대사 · 자막.
그림은 panels/panels.html 을 Playwright 로 찍은 것(4~6컷 화면 안은 실제 WAVE 캡처)."""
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
    dict(title="감사 D-7, 사전자료 요청", tone="as-is", image="panels/cut-1.jpg",
         scene="월요일 아침. 내부감사 일정 공지 메일이 오고, 팀장이 사전자료 정리를 부탁한다. 벽 달력에 D-7.",
         lines=[("팀장", "지난 분기 감사 지적사항 조치 현황이랑 원인·시정·예방 연계성, 금요일까지 정리 부탁해요"),
                ("김품질", "네… 이번엔 또 어디서부터 뒤져야 하나")],
         caption="매 분기 돌아오는 Internal Audit 사전 준비"),
    dict(title="이 시스템, 저 시스템, 또 엑셀", tone="as-is", image="panels/cut-2.jpg",
         scene="내부감사 시스템 · 부적합 시스템 · RACB · SPC · 교육 이력 · 메일함 · 작년 엑셀 양식. 시스템마다 로그인 → 조회 → 다운로드.",
         lines=[("김품질", "지적 번호는 감사 시스템, 조치 결과는 부적합 시스템, 근거는 메일함에…"),
                ("동료", "작년 담당자가 쓰던 양식 파일, 어디 있는지 아무도 몰라요")],
         caption="데이터가 흩어져 있어 찾는 데만 한참"),
    dict(title="밤 11시, 붙여넣고 대조하고", tone="as-is", image="panels/cut-3.jpg",
         scene="빈 사무실. 내려받은 파일을 복사·붙여넣기로 한 표에 모으고, 지적 → 원인 → 시정 → 예방 연계를 한 줄씩 눈으로 대조한다.",
         lines=[("김품질 (독백)", "원인에 현상만 적혀 있네… 이것도 다시 확인"),
                ("김품질 (독백)", "보고서는 아직 시작도 못 했는데")],
         caption="양식 맞추기 · 연계 대조 · 보고서 작성이 전부 수작업"),
    dict(title="질문 한 줄 → 추출 · 양식화", tone="to-be", image="panels/cut-4.jpg",
         scene="WAVE 에 묻자 감사 현황 24건이 표로 추출되고, 연계성 분석 스킬이 지적 → 원인 → 시정 → 예방을 판정해 정리한다. (실제 WAVE 화면)",
         lines=[("김품질", "지난 분기 내부감사 부적합·예방조치 현황 조회하고 연계성 정리해줘"),
                ("WAVE", "18건 중 12건 연계 적정, 6건은 원인 또는 예방조치 보완이 필요합니다")],
         caption="① 데이터 추출 ② LLM 결과 양식화 — 시스템을 돌아다니지 않는다"),
    dict(title="보고서와 메일까지 한 화면에서", tone="to-be", image="panels/cut-5.jpg",
         scene="같은 대화에서 '/첨부메일발송'. 요약 보고 본문과 엑셀 첨부가 든 메일 카드가 뜨고, 내용을 확인한 뒤 [보내기]. (실제 WAVE 화면)",
         lines=[("김품질", "/첨부메일발송 제목은 2026 Q3 내부감사 사전 준비 결과"),
                ("팀장", "벌써 왔네요? 보완 필요 6건부터 보죠")],
         caption="③ 보고서 작성 · 메일 — AI는 준비까지, 발송은 사람이 확인 후"),
    dict(title="스킬로 등록 — 다음 분기엔 한 줄", tone="end", image="panels/cut-6.jpg",
         scene="'/개인스킬생성' 으로 이번 감사 준비 절차를 스킬로 저장. 다음 분기엔 입력창에 '/내부' 만 치면 '내부감사 사전 준비' 가 뜬다. (실제 WAVE 화면)",
         lines=[("김품질", "/개인스킬생성 다음 분기에도 이대로"),
                ("동료 (다음 분기)", "스킬 공유로 가져왔어요. 저도 한 줄이면 끝나요")],
         caption="④ 스킬 등록 — 한 번 만든 감사 준비가 팀 자산으로 계속 쓰인다 · go/wavee"),
]
TONES = {"as-is": ("AS-IS", "FEE2E2", RED), "to-be": ("TO-BE", "DBEAFE", BLUE), "end": ("지속 사용", "D1FAE5", "047857")}

# ── 표지 ──
s = prs.slides.add_slide(prs.slide_layouts[6])
box(s, 0, 0, 13.333, 7.5, fill=NAVY, border=NAVY, radius=0, shape=MSO_SHAPE.RECTANGLE)
text(s, 0.9, 1.5, 11, 0.5, [[("카툰 · 카드뉴스 콘티 · 6컷", {"size": 16, "bold": True, "color": AMBER})]])
text(s, 0.9, 2.1, 11.8, 2.3, [[("Internal Audit 사전 준비, 질문 한 줄로", {"size": 42, "bold": True, "color": WHITE})],
                               [("— 흩어진 데이터 추출부터 결과 양식화 · 보고 메일 · 스킬 등록까지 End-to-End", {"size": 20, "color": "C7D4F2"})]])
text(s, 0.9, 4.9, 11.8, 1.8, [[("등장인물  ", {"size": 14, "bold": True, "color": AMBER}),
                                ("김품질(품질 엔지니어, 주인공) · 팀장 · 옆자리 동료", {"size": 14, "color": "C7D4F2"})],
                               [("구성  ", {"size": 14, "bold": True, "color": AMBER}),
                                ("1~3컷 AS-IS(흩어진 시스템 · 수작업) → 4~5컷 TO-BE(실제 WAVE 화면) → 6컷 스킬 등록 · 지속 사용", {"size": 14, "color": "C7D4F2"})],
                               [("흐름  ", {"size": 14, "bold": True, "color": AMBER}),
                                ("① 질문으로 데이터 추출 → ② LLM 결과 양식화 → ③ 보고서 · 메일 → ④ 스킬 등록", {"size": 14, "color": "C7D4F2"})],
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
    # 왼쪽: 그림 칸 (그림 비율 = 칸 비율 1316:1000)
    fx, fy, fw, fh = 0.5, 1.15, 7.7, 5.85
    box(s, fx - 0.02, fy - 0.02, fw + 0.04, fh + 0.04, fill=LINE, border=LINE, radius=0.02)
    picture(s, HERE / c["image"], fx, fy, fw, fh)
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
text(s, 0.5, 0.35, 12.3, 0.6, [[("한눈에 — 6컷 흐름 (카드뉴스는 한 컷 = 카드 한 장)", {"size": 22, "bold": True, "color": NAVY})]])
for i, c in enumerate(CUTS):
    col, row = i % 3, i // 3
    x, y = 0.5 + col * 4.15, 1.1 + row * 3.2
    tag, tfill, tcol = TONES[c["tone"]]
    box(s, x, y, 3.95, 3.0, fill=WHITE, border=LINE)
    picture(s, HERE / c["image"], x + 0.12, y + 0.12, 2.4, 2.4 * 1000 / 1316)
    box(s, x + 2.62, y + 0.12, 1.21, 0.36, fill=tfill, border=tfill, radius=0.3)
    text(s, x + 2.62, y + 0.12, 1.21, 0.36, [[(f"{i + 1} {tag}", {"size": 10.5, "bold": True, "color": tcol})]], anchor=MSO_ANCHOR.MIDDLE, align=PP_ALIGN.CENTER)
    text(s, x + 2.62, y + 0.58, 1.25, 1.3, [[(c["title"], {"size": 12, "bold": True, "color": INK})]])
    text(s, x + 0.12, y + 2.05, 3.7, 0.9, [[(c["caption"], {"size": 11, "color": SUB})]])

out = sys.argv[1] if len(sys.argv) > 1 else str(HERE / "콘티.pptx")
prs.save(out)
print("saved", out)
