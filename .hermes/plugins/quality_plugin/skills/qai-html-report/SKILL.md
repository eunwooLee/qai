---
name: qai-html-report
description: 메일 본문 HTML을 만들 때의 규칙과 템플릿. 메일 발송 요청 시 qai_prepare_mail 앞에서 사용한다.
---

## When to Use
사용자가 결과를 **메일로 보내달라고** 할 때. `execute_code` 로 본문 HTML 을 만들기
**전에** 이 절차를 연다.

## 왜 웹 HTML 처럼 쓰면 안 되나
메일 클라이언트는 브라우저가 아니다. Outlook 데스크톱은 **Word 렌더링 엔진**을 쓴다.
웹에서 멀쩡한 HTML 이 메일에서 무너지는 이유가 여기 있다:

| 웹에서 쓰던 것 | 메일에서 | 대신 |
|---|---|---|
| `<style>` 블록 | **통째로 잘림** | 모든 스타일을 `style="..."` 인라인으로 |
| flex / grid | 무시됨 | `<table>` 로 배치 |
| `margin` | Outlook 이 자주 무시 | `<td>` 의 `padding` |
| 웹폰트 | 안 불러와짐 | 시스템 폰트 스택 |
| `background-image` | Outlook 에서 안 나옴 | 단색 `bgcolor` |
| `rem` / `vw` | 불안정 | `px` 고정 |
| 외부 CSS/JS | 차단 | 없이 만든다 |
| `<script>`(탭 전환 등) | **실행 안 됨** | 본문은 스크립트 없이 읽히게. 탭은 첨부 .html 에서만 돈다 |

## Procedure
1. **본문에 넣을 것을 고른다.** 표 전체를 넣지 않는다 — 결론과 핵심 수치, 그리고
   상위 5~10행까지다. 전체 데이터는 `qai_prepare_mail` 의 `attachments` 로 붙는다.
2. `execute_code` 에서 아래 템플릿을 바탕으로 HTML 을 만들고 `QAI_OUTPUT_DIR` 에
   `.html` 로 저장한다. 파일명(확장자 제외)이 카드 제목이 된다.
3. 결과에 나온 `body_id` 를 `qai_prepare_mail` 에 넘긴다. **여기서 멈추지 말고
   이어서 부른다** — 화면의 HTML 미리보기는 중간 산출물이지 확인 지점이 아니다.
   사용자 확인은 그다음에 뜨는 메일 카드에서 받는다.
4. 첨부는 `attachments` 에 `result_id` 를 넣는다. 조회 툴 결과든 `execute_code` 가
   내보낸 표(`[QAI_EXECUTE_CODE_OUTPUT_RESULT]` 의 `result_id=...`)든 **똑같이 쓴다** —
   출처를 가리지 않는다. 붙일지 말지 되묻지 않는다.
   본문 HTML 은 따로 넣지 않아도 **항상 `.html` 파일로도 첨부된다**(이름은 제목에서 만든다).

## 템플릿
그대로 복사해 값만 바꾼다. **인라인 스타일과 table 구조를 유지할 것.**

```python
import os, html

def esc(v):
    return html.escape(str(v if v is not None else ""))

# ── 값 채우기 ──────────────────────────────────────────────────────────────
TITLE    = "8월 부적합 현황"
SUBTITLE = "2026-08-01 ~ 2026-08-31 · P3 라인"
KPIS     = [("총 부적합", "324", "건"), ("영향 LOT", "27", "개"), ("최다 항목", "PARTICLE", "")]
COLUMNS  = ["LOT ID", "공정", "항목", "건수"]
ROWS     = [["H2K391", "PHOTO", "PARTICLE", 42], ["H2K402", "ETCH", "CD", 31]]
ALIGN    = ["left", "left", "left", "right"]      # 숫자는 right
NOTE     = "전체 324행은 첨부 엑셀을 참고하세요."

FONT = ("-apple-system,BlinkMacSystemFont,'Malgun Gothic','맑은 고딕',"
        "'Apple SD Gothic Neo',sans-serif")
INK, MUTED, LINE, BRAND = "#1a1a1a", "#6b7280", "#e5e7eb", "#004cca"

# 값이 길면 글자를 줄인다 — 'PARTICLE' 같은 텍스트를 숫자와 같은 24px 로 두면
# 그 칸만 뚱뚱해져서 숫자 KPI 가 묻힌다.
kpi_cells = "".join(
    f'<td width="33%" style="padding:0 8px 0 0;vertical-align:top">'
    f'<div style="font:600 11px {FONT};color:{MUTED};letter-spacing:.02em">{esc(label)}</div>'
    f'<div style="font:700 {24 if len(str(value)) <= 6 else 16}px {FONT};color:{INK};'
    f'padding-top:2px">{esc(value)}'
    f'<span style="font:400 12px {FONT};color:{MUTED}"> {esc(unit)}</span></div></td>'
    for label, value, unit in KPIS
)

head = "".join(
    f'<th align="{a}" style="font:600 12px {FONT};color:#ffffff;background:{BRAND};'
    f'padding:9px 12px;border:0">{esc(c)}</th>'
    for c, a in zip(COLUMNS, ALIGN)
)

body_rows = "".join(
    "<tr>" + "".join(
        f'<td align="{a}" style="font:400 13px {FONT};color:{INK};padding:8px 12px;'
        f'border-bottom:1px solid {LINE};background:{"#ffffff" if i % 2 == 0 else "#f9fafb"}">'
        f'{esc(v)}</td>'
        for v, a in zip(row, ALIGN)
    ) + "</tr>"
    for i, row in enumerate(ROWS)
)

# ⚠️ 바깥 table 이 배치의 뼈대다. div 로 바꾸면 Outlook 에서 가운데 정렬이 깨진다.
doc = f"""<table width="100%" cellpadding="0" cellspacing="0" border="0"
 style="background:#f4f5f7;margin:0;padding:24px 0">
<tr><td align="center">
<table width="600" cellpadding="0" cellspacing="0" border="0"
 style="width:600px;max-width:600px;background:#ffffff;border:1px solid {LINE};border-radius:10px">

  <tr><td style="height:4px;background:{BRAND};border-radius:10px 10px 0 0;font-size:0">&nbsp;</td></tr>

  <tr><td style="padding:22px 26px 6px">
    <div style="font:700 19px {FONT};color:{INK}">{esc(TITLE)}</div>
    <div style="font:400 13px {FONT};color:{MUTED};padding-top:4px">{esc(SUBTITLE)}</div>
  </td></tr>

  <tr><td style="padding:14px 26px 6px">
    <table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>{kpi_cells}</tr></table>
  </td></tr>

  <tr><td style="padding:14px 26px 0">
    <table width="100%" cellpadding="0" cellspacing="0" border="0"
     style="border-collapse:collapse;border:1px solid {LINE}">
      <tr>{head}</tr>
      {body_rows}
    </table>
  </td></tr>

  <tr><td style="padding:12px 26px 0">
    <div style="font:400 12px {FONT};color:{MUTED};background:#f9fafb;
     border-left:3px solid {BRAND};padding:9px 12px">{esc(NOTE)}</div>
  </td></tr>

  <tr><td style="padding:18px 26px 22px">
    <div style="font:400 11px {FONT};color:{MUTED};border-top:1px solid {LINE};padding-top:12px">
      Q:AI 가 자동으로 작성한 메일입니다.
    </div>
  </td></tr>

</table>
</td></tr></table>"""

out = os.environ.get("QAI_OUTPUT_DIR")
if not out:
    # 조용히 넘어가면 body_id 가 안 나오는 이유를 아무도 모른다.
    print("⚠️ QAI_OUTPUT_DIR 이 없어 본문을 저장하지 못했습니다 — 메일을 준비할 수 "
          "없습니다. 이 사실을 그대로 사용자에게 알리세요.")
else:
    path = os.path.join(out, "메일본문.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    print("본문 저장 완료:", path, len(doc.encode("utf-8")), "bytes")
```

## Pitfalls
- **반드시 `QAI_OUTPUT_DIR` 에 저장한다.** `/work`·`/tmp` 에 쓰거나 `write_file` 도구로
  쓰면 수거되지 않아 `body_id` 가 안 나온다(실행이 끝나면 그 폴더는 사라진다).
- **`body_id` 는 결과에 나온 값을 그대로 복사한다.** 파일명(`메일본문.html`)이나 경로를
  넣지 않는다. 틀렸으면 `qai_prepare_mail` 이 이 대화의 본문 목록을 돌려주니, 거기서
  골라 다시 부르면 된다 — **본문을 다시 만들 필요는 없다.**
- **표를 통째로 넣지 않는다.** 본문 상한은 1MB 이고, 넘으면 `qai_prepare_mail` 이
  거절한다. 수백 행이면 상위 몇 행만 넣고 나머지는 첨부로 보낸다.
- **값을 반드시 이스케이프한다**(`esc`). LOT ID·항목명에 `<`, `&` 가 들어오면
  본문이 깨진다.
- 숫자 컬럼은 `align="right"` 로 둔다. 왼쪽 정렬된 숫자는 자릿수 비교가 안 된다.
- 색만으로 상태를 표시하지 않는다 — "초과"/"정상" 처럼 글자를 같이 쓴다.
- 흰 배경·검은 글씨를 **명시**한다. 안 쓰면 다크모드에서 뒤집혀 읽기 어려워진다.
- 이미지·차트를 넣지 않는다. 사내 메일은 외부 이미지를 자주 차단하고, 차단되면
  빈 칸만 남는다. 수치는 표와 KPI 로 보여준다.
- 제목(`subject`)은 300 bytes 까지다. 한글은 글자당 3 bytes 로 계산한다.

## Verification
- `<style>` 태그와 class 속성이 하나도 없는가(전부 인라인인가).
- 배치가 `<table>` 로 돼 있는가(flex/grid 를 안 썼는가).
- 본문 크기가 1MB 아래인가 — 수거 결과에 바이트 수가 찍힌다.
- 화면 미리보기 카드에서 실제로 보고 판단했는가. 카드에 보이는 그대로 나간다.
