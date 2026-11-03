"""카툰·카드뉴스 콘티 — 6컷 설비 내부 Audit 사전 준비(품질팀이 Audit 을 하러 가는 쪽).
그림은 panels/compose.py 가 만든다: Canva 일러스트(panels/canva/) + 4~6컷 모니터에 실제 WAVE 화면 합성."""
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
    dict(title="다음 주, ETCH 설비 내부 Audit", tone="as-is", image="panels/cut-1.jpg",
         scene="품질팀 김품질이 다음 주 ETCH 설비 내부 Audit 담당으로 배정된다. Audit 전에 대상 설비의 이력과 지난 Audit 지적 이행 여부를 미리 파악해야 한다.",
         lines=[("팀장", "다음 주 ETCH 설비 내부 Audit, 김품질 님이 맡아 주세요. 사전 준비 자료는 금요일까지요"),
                ("김품질", "네… 대상 설비 이력부터 다 모아야겠네요")],
         caption="품질팀이 '하러 가는' 내부 Audit — 준비가 절반"),
    dict(title="이 시스템, 저 시스템, 또 엑셀", tone="as-is", image="panels/cut-2.jpg",
         scene="인터락은 이상감지 시스템, DOWN 은 설비 시스템, 변경점은 RACB, 지난 Audit 지적은 작년 엑셀과 메일함. 시스템마다 로그인 → 조회 → 다운로드.",
         lines=[("김품질", "설비 12대 이력을 시스템마다 따로 뽑아야 하네…"),
                ("동료", "지난번 Audit 체크리스트 양식은 담당자가 바뀌어서 어디 있는지 몰라요")],
         caption="데이터가 흩어져 있어 모으는 데만 한참"),
    dict(title="밤 11시, 붙여넣고 대조하고", tone="as-is", image="panels/cut-3.jpg",
         scene="내려받은 파일을 한 표로 붙여넣고, 설비별 이력과 지난 지적 이행 여부를 한 줄씩 대조하며 점검 체크리스트를 손으로 만든다.",
         lines=[("김품질 (독백)", "이 설비는 지난번 지적이 아직 미이행이네… 이것도 점검 항목에 넣고"),
                ("김품질 (독백)", "보고서는 아직 시작도 못 했는데")],
         caption="체크리스트 양식화 · 대조 · 보고서 작성이 전부 수작업"),
    dict(title="질문 한 줄 → 추출 · 양식화", tone="to-be", image="panels/cut-4.jpg",
         scene="WAVE 에 대상 설비를 묻자 인터락 · DOWN · 변경점 이력이 설비별 표로 추출되고, 이어서 우선순위 · 근거 데이터 · 확인 방법이 붙은 중점 점검 체크리스트로 정리된다. (실제 WAVE 화면)",
         lines=[("김품질", "다음 주 ETCH 설비 내부 Audit 가요. 대상 설비 최근 3개월 이력이랑 지난 Audit 지적 이행 여부 정리해줘"),
                ("WAVE", "대상 설비 12대 — 인터락은 EETC07 · EETC11 에 몰려 있고, 지난 지적 2건이 미이행입니다")],
         caption="① 데이터 추출 ② LLM 결과 양식화 — 시스템을 돌아다니지 않는다"),
    dict(title="사전 준비 보고 · 메일까지 한 화면에서", tone="to-be", image="panels/cut-5.jpg",
         scene="'/첨부메일발송' 한 줄로 요약 본문과 이력 · 체크리스트 엑셀이 든 메일 카드가 뜬다. 내용을 확인하고 [보내기]. (실제 WAVE 화면)",
         lines=[("김품질", "/첨부메일발송 제목은 ETCH 설비 내부 Audit 사전 준비 결과"),
                ("팀장", "벌써 왔네요? '상' 4개부터 현장에서 보죠")],
         caption="③ 보고서 · 메일 — AI는 준비까지, 발송은 사람이 확인 후"),
    dict(title="스킬로 등록 — 다음 Audit 은 한 줄", tone="end", image="panels/cut-6.jpg",
         scene="'/개인스킬생성' 으로 이번 사전 준비 절차를 스킬로 저장. 다음 Audit 때는 입력창에 '/설비' 만 치면 '설비 내부 Audit 사전 준비' 가 뜬다. (실제 WAVE 화면)",
         lines=[("김품질", "/개인스킬생성 다음 Audit 에도 이대로"),
                ("동료 (다음 Audit)", "스킬 공유로 가져왔어요. 다른 공정 설비도 한 줄이면 돼요")],
         caption="④ 스킬 등록 — 한 번 만든 Audit 준비가 팀 자산으로 계속 쓰인다 · go/wavee"),
]
TONES = {"as-is": ("AS-IS", "FEE2E2", RED), "to-be": ("TO-BE", "DBEAFE", BLUE), "end": ("지속 사용", "D1FAE5", "047857")}

# ── 표지 ──
s = prs.slides.add_slide(prs.slide_layouts[6])
box(s, 0, 0, 13.333, 7.5, fill=NAVY, border=NAVY, radius=0, shape=MSO_SHAPE.RECTANGLE)
text(s, 0.9, 1.5, 11, 0.5, [[("카툰 · 카드뉴스 콘티 · 6컷", {"size": 16, "bold": True, "color": AMBER})]])
text(s, 0.9, 2.1, 11.8, 2.3, [[("설비 내부 Audit 사전 준비, 질문 한 줄로", {"size": 40, "bold": True, "color": WHITE})],
                               [("— 흩어진 설비 이력 추출부터 체크리스트 양식화 · 보고 메일 · 스킬 등록까지 End-to-End", {"size": 20, "color": "C7D4F2"})]])
text(s, 0.9, 4.9, 11.8, 1.8, [[("등장인물  ", {"size": 14, "bold": True, "color": AMBER}),
                                ("김품질(품질팀 엔지니어, 내부 Audit 담당) · 팀장 · 옆자리 동료", {"size": 14, "color": "C7D4F2"})],
                               [("구성  ", {"size": 14, "bold": True, "color": AMBER}),
                                ("1~3컷 AS-IS(흩어진 시스템 · 수작업) → 4~5컷 TO-BE(실제 WAVE 화면) → 6컷 스킬 등록 · 다음 Audit 에도", {"size": 14, "color": "C7D4F2"})],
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
    # 왼쪽: 그림 칸 (Canva 그림 1456:1090)
    fx, fy, fw, fh = 0.5, 1.15, 7.7, 5.76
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
    picture(s, HERE / c["image"], x + 0.12, y + 0.12, 2.4, 2.4 * 1090 / 1456)
    box(s, x + 2.62, y + 0.12, 1.21, 0.36, fill=tfill, border=tfill, radius=0.3)
    text(s, x + 2.62, y + 0.12, 1.21, 0.36, [[(f"{i + 1} {tag}", {"size": 10.5, "bold": True, "color": tcol})]], anchor=MSO_ANCHOR.MIDDLE, align=PP_ALIGN.CENTER)
    text(s, x + 2.62, y + 0.58, 1.25, 1.3, [[(c["title"], {"size": 12, "bold": True, "color": INK})]])
    text(s, x + 0.12, y + 2.05, 3.7, 0.9, [[(c["caption"], {"size": 11, "color": SUB})]])

out = sys.argv[1] if len(sys.argv) > 1 else str(HERE / "콘티.pptx")
prs.save(out)
print("saved", out)
