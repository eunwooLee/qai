"""기동 스크립트(.ps1)가 Windows PowerShell 에서 파싱되는가 — 인코딩·구조 검사.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
Windows PowerShell 5.1 은 **BOM 이 없는 .ps1 을 ANSI(한국어 로캘이면 cp949)로**
읽는다. 이 저장소의 스크립트는 주석과 메시지가 한글이라 BOM 이 없으면 전부 깨진다.

주석만 깨질 땐 눈에 거슬릴 뿐 동작은 한다. 그런데 **문자열 안의 한글이 깨지면**
닫는 따옴표까지 먹어서 파싱 자체가 무너진다 — 실제로 이렇게 터졌다:

    Write-Host "     2) .hermes\\config.yaml ??platform_toolsets ?먯꽌 c ...
                      ~
    식 또는 문에서 예기치 않은 ')' 토큰입니다.
    문자열에 " 종결자가 없습니다.

게이트웨이가 아예 안 뜬다. 그런데 이 저장소의 개발/CI 환경에는 PowerShell 이 없어
`.ps1` 을 실제로 파싱해 볼 수가 없다. 그래서 그 사고로 이어지는 조건만이라도
여기서 막는다 — 완전한 파서는 아니지만, 실제로 겪은 실패 양상은 전부 잡는다.

실행
───────────────────────────────────────────────────────────────────────────────
    python3 tests/test_powershell_scripts.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BOM = b"\xef\xbb\xbf"


def _scripts() -> list[Path]:
    return sorted(REPO_ROOT.glob("scripts/*.ps1"))


def _body(path: Path) -> str:
    raw = path.read_bytes()
    return raw[len(BOM):].decode("utf-8") if raw.startswith(BOM) else raw.decode("utf-8")


def _code_lines(text: str):
    """주석과 빈 줄을 뺀 (줄번호, 내용). 따옴표 검사에서 주석을 제외하려고 쓴다."""
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            yield number, line


def test_scripts_exist():
    """검사가 조용히 0건이 되면 아래 테스트가 전부 무의미해진다."""
    found = _scripts()
    assert found, "scripts/*.ps1 을 하나도 못 찾았다 — 경로가 바뀌었나?"


def test_utf8_bom_present():
    """한글이 든 .ps1 은 BOM 이 있어야 PowerShell 5.1 이 UTF-8 로 읽는다."""
    missing = []
    for path in _scripts():
        raw = path.read_bytes()
        has_hangul = any("가" <= ch <= "힣" for ch in _body(path))
        if has_hangul and not raw.startswith(BOM):
            missing.append(path.name)
    assert not missing, (
        "한글이 있는데 UTF-8 BOM 이 없다 — PowerShell 5.1 이 cp949 로 읽어 깨진다:\n  "
        + "\n  ".join(missing))


def test_decodes_as_utf8():
    for path in _scripts():
        try:
            _body(path)
        except UnicodeDecodeError as e:
            raise AssertionError(f"{path.name}: UTF-8 로 안 읽힌다 — {e}")


def test_double_quotes_balance_on_each_line():
    """줄마다 큰따옴표 개수가 짝수여야 한다.

    문자열 안 한글이 깨져 종결자를 먹으면 여기서 걸린다. PowerShell 문자열은
    보통 한 줄에 닫히므로(here-string 은 아래에서 따로 뺀다) 이 검사로 충분하다.
    """
    bad = []
    for path in _scripts():
        text = _body(path)
        if '@"' in text or "@'" in text:
            continue          # here-string 이 있으면 줄 단위 가정이 깨진다
        for number, line in _code_lines(text):
            # PowerShell 의 이스케이프는 백틱이다(`" 는 따옴표 리터럴).
            if line.replace('`"', "").count('"') % 2:
                bad.append(f"{path.name}:{number}: {line.strip()[:70]}")
    assert not bad, "큰따옴표가 안 닫힌 줄:\n  " + "\n  ".join(bad)


def test_braces_balance():
    """중괄호 짝이 맞아야 한다 — if/else 블록이 깨지면 여기서 걸린다."""
    bad = []
    for path in _scripts():
        text = _body(path)
        if '@"' in text or "@'" in text:
            continue
        depth = 0
        for number, line in _code_lines(text):
            # 문자열 리터럴 안의 중괄호는 세지 않는다.
            outside = []
            in_string = False
            previous = ""
            for ch in line:
                if ch == '"' and previous != "`":
                    in_string = not in_string
                elif not in_string:
                    outside.append(ch)
                previous = ch
            depth += outside.count("{") - outside.count("}")
            if depth < 0:
                bad.append(f"{path.name}:{number}: 닫는 중괄호가 더 많다")
                break
        else:
            if depth:
                bad.append(f"{path.name}: 중괄호가 {depth}개 안 닫혔다")
    assert not bad, "중괄호 불균형:\n  " + "\n  ".join(bad)


def _launchers() -> list[Path]:
    """두 기동 스크립트 — 정책이 갈리면 로컬에서 시험한 것이 서버와 다르다."""
    return [REPO_ROOT / "scripts" / "start-gateway.ps1",
            REPO_ROOT / "scripts" / "start-gateway.sh"]


def _launcher_text(path: Path) -> str:
    return _body(path) if path.suffix == ".ps1" else path.read_text(encoding="utf-8")


def test_gateway_applies_the_security_patches():
    """두 스크립트 모두 보안 패처를 불러야 한다.

    한쪽에만 걸어두면 그 플랫폼에서는 **한 번도 실행되지 않는다** — 격리가 통째로
    빠진 채 뜨는데 아무도 모른다.
    """
    for path in _launchers():
        text = _launcher_text(path)
        for patcher in ("apply_sandbox_toolgate.py", "apply_sandbox_exec.py"):
            assert patcher in text, f"{path.name} 에 {patcher} 호출이 없다"


def test_gateway_blocks_execute_code_not_the_service():
    """격리가 깨져도 게이트웨이는 뜬다 — 죽는 건 execute_code 하나뿐이어야 한다.

    기동을 멈추면 챗이 통째로 죽는다: SQL 조회도, LOT 이력도, 스펙 조회도 전부.
    정작 위험한 건 execute_code 하나인데 서비스 전체를 끄는 셈이다. require 의
    약속은 "격리 없이는 실행하지 않는다" 이지 "격리 없으면 서비스를 중단한다" 가
    아니다 — 그 하나는 플러그인 훅이 막는다.

    exit 1 은 QAI_GATEWAY_FAIL_CLOSED=1 을 **명시했을 때만** 나와야 한다. 두
    스크립트를 같은 기준으로 본다 — 정책이 갈리면 로컬에서 시험한 것이 서버와
    다른 뜻이 되어, 로컬 테스트가 아무것도 보장하지 못한다.

    ⚠️ 주석은 빼고 본다. 처음엔 앞 몇 줄에 그 이름이 있나만 봤는데, 바로 위에 있던
        **설명 주석**이 그 이름을 담고 있어서 변이 시험이 통과했다. 코드를 지키려는
        검사가 산문에 속으면 아무것도 못 지킨다.
    """
    for path in _launchers():
        code = list(_code_lines(_launcher_text(path)))
        for index, (number, line) in enumerate(code):
            if line.strip() not in ("exit 1", "exit 1;"):
                continue
            window = "\n".join(ln for _, ln in code[max(0, index - 4):index])
            assert "QAI_GATEWAY_FAIL_CLOSED" in window, (
                f"{path.name}:{number} 의 exit 1 이 무조건 실행된다 — "
                "격리가 깨졌다고 서비스를 통째로 멈추면 안 된다:\n" + window)


def test_launchers_agree_on_the_escape_hatch():
    """두 스크립트가 같은 환경변수를 본다 — 이름이 갈리면 한쪽에서만 먹는다."""
    for path in _launchers():
        text = _launcher_text(path)
        assert "QAI_GATEWAY_FAIL_CLOSED" in text, f"{path.name} 에 강제 중단 옵션이 없다"
        # 옛 이름은 남아 있으면 안 된다 — 두 개가 공존하면 어느 쪽이 먹는지 헷갈린다.
        assert "QAI_ALLOW_UNSANDBOXED_EXEC" not in text, (
            f"{path.name} 에 옛 옵션(QAI_ALLOW_UNSANDBOXED_EXEC)이 남아 있다")


def test_linux_launcher_mirrors_the_windows_one():
    """.ps1 은 Windows 전용이라 개발/운영(Linux)에서는 돌지 않는다.

    패처를 .ps1 에만 걸어두면 리눅스 배포에서는 **한 번도 실행되지 않는다** —
    격리가 통째로 빠진 채 뜨는데 아무도 모른다. 두 벌이 같은 것을 하는지 지킨다.
    """
    sh = REPO_ROOT / "scripts" / "start-gateway.sh"
    assert sh.is_file(), "리눅스용 기동 스크립트가 없다"
    text = sh.read_text(encoding="utf-8")
    for needed in ("apply_sandbox_toolgate.py", "apply_sandbox_exec.py",
                   "QAI_GATEWAY_FAIL_CLOSED", "QAI_SANDBOX_EXEC"):
        assert needed in text, f"start-gateway.sh 에 {needed!r} 가 없다"
    # Windows 에는 실행 비트가 없어 os.access(X_OK) 가 항상 참이다 — 그쪽에서는
    # 이 검사가 무의미하므로 아예 건너뛴다(통과했다고 착각하지 않게).
    if os.name == "posix":
        assert os.access(sh, os.X_OK), "실행 권한이 없다(chmod +x)"


def test_deploy_notes_cover_the_image_build():
    """이미지 빌드 쪽은 이 저장소에 Dockerfile 이 없어 문서로 남긴다."""
    doc = REPO_ROOT / "patches" / "DEPLOY.md"
    assert doc.is_file(), "patches/DEPLOY.md 가 없다"
    text = doc.read_text(encoding="utf-8")
    for needed in ("bubblewrap", "apply_sandbox_exec.py", "QAI_SANDBOX_EXEC=require"):
        assert needed in text, f"DEPLOY.md 에 {needed!r} 안내가 없다"


def test_deploy_notes_point_at_the_http_check():
    """서버에 셸이 없다 — 확인 경로가 HTTP 뿐이라 문서가 그걸 가리켜야 한다."""
    text = (REPO_ROOT / "patches" / "DEPLOY.md").read_text(encoding="utf-8")
    for needed in ("/api/diag/patches", "gateway-blocked", "QAI_SANDBOX_EXEC=auto"):
        assert needed in text, f"DEPLOY.md 에 {needed!r} 안내가 없다"


def test_gateway_reports_why_it_refused_to_start():
    """fail-closed 로 멈추면 셸 없는 서버에서는 증상이 '챗이 무응답' 하나뿐이다.

    그래서 이유를 app_server 로 보낸다. 보내는 것 자체가 기동을 막으면 안 되므로
    (서버가 아직 안 떴을 수 있다) 실패해도 0 으로 끝나야 한다 — 그걸 실측한다.
    """
    text = (REPO_ROOT / "scripts" / "start-gateway.sh").read_text(encoding="utf-8")
    assert "notify()" in text, "기동 결과를 알리는 함수가 없다"
    for event in ("gateway-blocked", "gateway-starting"):
        assert event in text, f"start-gateway.sh 가 {event!r} 를 안 보낸다"

    if os.name != "posix":
        return                       # bash 가 없는 곳에서는 실행 검증을 건너뛴다

    import subprocess
    # notify 정의만 떼어내 **서버가 없는 상태로** 부른다. 여기서 0 이 아니면
    # `set -uo pipefail` 아래에서 기동이 진단 때문에 죽는다.
    body = text.split("notify() {", 1)[1].split("\n}\n", 1)[0]
    script = f'PYTHON={sys.executable}\nnotify() {{\n{body}\n}}\nnotify "e" "d"\n'
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    assert out.returncode == 0, f"서버가 없을 때 notify 가 실패했다:\n{out.stderr[-400:]}"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:
            failed += 1
            # ⚠️ 예상 못 한 예외는 **어디서** 났는지가 곧 원인이다. 종류와 메시지만
            #    찍으면 "AttributeError: module 'os' has no attribute 'geteuid'" 를
            #    보고도 어느 파일 몇 번째 줄인지 몰라 한참 헤맨다(실제로 그랬다).
            import traceback as _tb
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
            # 첫 프레임은 항상 이 main() 의 fn() 호출이라 정보가 없다 — 뺀다.
            for _frame in _tb.format_tb(e.__traceback__)[1:][-2:]:
                for _line in _frame.rstrip().splitlines():
                    print(f"        {_line.strip()}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
