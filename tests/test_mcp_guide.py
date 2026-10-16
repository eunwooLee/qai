"""MCP 가이드 — 복사용 설정과 설정 스크립트(ps1)가 맞게 만들어지는가.

  · OpenCode 는 timeout 이 밀리초(실행에도 쓰인다), Roo 는 초 — 15분이 각각 900000 / 900
  · 토큰이 없으면 자리표시만, 스크립트는 실행할 때 묻는다
  · ps1 은 BOM 붙은 UTF-8 + CRLF(PowerShell 5.1 이 한글을 깨뜨리지 않게)
  · 작은따옴표가 든 값도 PowerShell 문자열을 깨지 않는다
  · 실제 토큰을 프론트·저장소에 박지 않는다
  · pwsh 가 있으면 스크립트를 실제로 돌려 기존 설정을 지키며 넣는지 본다

실행:  python3 tests/test_mcp_guide.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qai_utils import mcp_guide as m  # noqa: E402

BASE = "https://qai.example.net"


def test_타임아웃_단위가_프로그램마다_다르다():
    oc = m.opencode_config(BASE, "t")
    roo = m.roo_config(BASE, "t")
    assert oc["mcp"]["qai-sql"]["timeout"] == 900000, "OpenCode 는 밀리초 — 900 이면 0.9초에 끊긴다"
    assert roo["mcpServers"]["qai-sql"]["timeout"] == 900, "Roo 는 초"
    assert oc["mcp"]["qai"]["url"] == f"{BASE}/mcp" and oc["mcp"]["qai-sql"]["url"] == f"{BASE}/mcp-sql"
    assert roo["mcpServers"]["qai"]["type"] == "streamable-http"
    assert oc["mcp"]["qai"]["headers"]["Authorization"] == "Bearer t"


def test_토큰이_없으면_자리표시와_입력():
    g = m.guide(BASE, "")
    assert g["has_token"] is False and m.TOKEN_PLACEHOLDER in g["opencode"]["json"]
    ps = m.setup_script(BASE, "").decode("utf-8-sig")
    assert "$Token = ''" in ps and "Read-Host \"MCP 토큰을" in ps


def test_키는_기본값_있고_env_로_덮는다():
    old = os.environ.pop(m.ENV_TOKEN, None)
    try:
        assert m.guide_token() == m.DEFAULT_TOKEN, "부서 공용 키가 기본으로 들어가야 한다"
        os.environ[m.ENV_TOKEN] = "  other  "
        assert m.guide_token() == "other"
    finally:
        os.environ.pop(m.ENV_TOKEN, None)
        if old is not None:
            os.environ[m.ENV_TOKEN] = old


def test_ps1_인코딩과_따옴표():
    raw = m.setup_script("https://a'b.net", "x'y")
    assert raw.startswith(b"\xef\xbb\xbf"), "BOM 이 없으면 5.1 이 한글을 깨뜨려 읽는다"
    text = raw.decode("utf-8-sig")
    assert "\r\n" in text and "\n" not in text.replace("\r\n", ""), "줄바꿈은 CRLF 로 통일"
    assert "'x''y'" in text and "'https://a''b.net/mcp'" in text, "작은따옴표는 '' 로"
    for bad in ("??", "?.", "__MCP_URL__", "__TOKEN__"):
        assert bad not in text, f"{bad!r} — 5.1 에 없는 문법이거나 안 바뀐 자리표시"


def test_주소는_env_가_우선_다음_프록시_헤더():
    old = os.environ.pop(m.ENV_BASE, None)
    try:
        assert m.public_base({"x-forwarded-host": "w.net", "x-forwarded-proto": "https"},
                             "http://10.0.0.1:8000/") == "https://w.net"
        assert m.public_base({}, "http://10.0.0.1:8000/") == "http://10.0.0.1:8000"
        os.environ[m.ENV_BASE] = "https://fixed.net/"
        assert m.public_base({"x-forwarded-host": "w.net"}, "http://x/") == "https://fixed.net"
    finally:
        os.environ.pop(m.ENV_BASE, None)
        if old is not None:
            os.environ[m.ENV_BASE] = old


def test_토큰을_프론트에_박지_않는다():
    src = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "/api/mcp-guide" in src
    assert "Bearer " not in src.split("function McpGuideModal")[1].split("function TablesCard")[0], \
        "가이드 화면에 토큰을 직접 적었다 — 서버(/api/mcp-guide)에서 받아야 한다"


def _pwsh() -> str | None:
    return os.environ.get("PWSH") or shutil.which("pwsh")


def _run_ps1(pw, td: Path, home: Path, appdata: Path) -> None:
    script = td / "setup.ps1"
    script.write_bytes(m.setup_script(BASE, "tok"))
    env = {**os.environ, "USERPROFILE": str(home), "APPDATA": str(appdata)}
    subprocess.run([pw, "-NoProfile", "-File", str(script)], input="\n", text=True,
                   env=env, check=True, capture_output=True, timeout=120)


def test_스크립트가_기존_설정을_지키며_넣는다():
    pw = _pwsh()
    if not pw:
        print("  skip  pwsh 없음(PWSH=경로 로 지정 가능)")
        return
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home, appdata = td / "home", td / "appdata"
        oc_dir = home / ".config" / "opencode"
        oc_dir.mkdir(parents=True)
        roo_ext = appdata / "Code" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline"
        roo_ext.mkdir(parents=True)
        (appdata / "Code - Insiders" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline").mkdir(parents=True)
        (oc_dir / "opencode.json").write_text(json.dumps({
            "model": "codellm/CodeLLMPro",
            "mcp": {"other": {"type": "local"}, "qai": {"url": "OLD"}},
        }), encoding="utf-8")
        _run_ps1(pw, td, home, appdata)
        raw = (oc_dir / "opencode.json").read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), "설정 파일에 BOM — OpenCode 가 못 읽는다"
        oc = json.loads(raw)
        assert oc["model"] == "codellm/CodeLLMPro" and "other" in oc["mcp"], "기존 설정을 지웠다"
        assert oc["mcp"]["qai"]["url"] == f"{BASE}/mcp" and oc["mcp"]["qai-sql"]["timeout"] == 900000
        assert list(oc_dir.glob("opencode.json.bak-*")), "백업을 안 남겼다"
        assert not (oc_dir / "opencode.jsonc").exists(), "json 을 쓰는 사람에게 jsonc 를 또 만들었다"
        ins = appdata / "Code - Insiders" / "User" / "globalStorage" / "rooveterinaryinc.roo-cline"
        assert (ins / "settings" / "mcp_settings.json").exists(), "Insiders 의 Roo 를 못 찾았다"
        roo = json.loads((roo_ext / "settings" / "mcp_settings.json").read_text(encoding="utf-8"))
        assert roo["mcpServers"]["qai-sql"]["timeout"] == 900


def test_스크립트가_jsonc_주석을_읽고_넣는다():
    """OpenCode 기본은 opencode.jsonc — 주석·끝 쉼표가 있어도 읽고, 문자열 안 // 는 지키며 넣는다."""
    pw = _pwsh()
    if not pw:
        print("  skip  pwsh 없음")
        return
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home, appdata = td / "home", td / "appdata"
        oc_dir = home / ".config" / "opencode"
        oc_dir.mkdir(parents=True)
        (oc_dir / "opencode.jsonc").write_text(
            '{\n  // 내 모델\n  "model": "x",\n  /* 여러 줄\n     주석 */\n'
            '  "provider": { "p": { "options": { "baseURL": "http://a//b" } } },\n'
            '  "note": "끝에 // 가 든 \\"문자열\\"",\n}\n', encoding="utf-8")
        _run_ps1(pw, td, home, appdata)
        oc = json.loads((oc_dir / "opencode.jsonc").read_text(encoding="utf-8"))
        assert oc["model"] == "x" and oc["provider"]["p"]["options"]["baseURL"] == "http://a//b", oc
        assert oc["note"] == '끝에 // 가 든 "문자열"', oc["note"]
        assert oc["mcp"]["qai-sql"]["timeout"] == 900000
        assert list(oc_dir.glob("opencode.jsonc.bak-*")), "주석이 든 원본을 백업 안 했다"
        assert not (oc_dir / "opencode.json").exists()

    with tempfile.TemporaryDirectory() as td:          # 아무 파일도 없으면 jsonc 를 새로
        td = Path(td)
        home, appdata = td / "home", td / "appdata"
        home.mkdir()
        _run_ps1(pw, td, home, appdata)
        made = home / ".config" / "opencode" / "opencode.jsonc"
        assert made.exists() and json.loads(made.read_text(encoding="utf-8"))["mcp"]["qai"]


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}\n        {e}")
        except Exception as e:                                    # noqa: BLE001
            failed += 1
            print(f"  ERROR {fn.__name__}\n        {type(e).__name__}: {e}")
        else:
            print(f"  ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
