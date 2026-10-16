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
    assert list(oc["mcp"]) == ["wave", "wave-sql"] and list(roo["mcpServers"]) == ["wave", "wave-sql"]
    assert oc["mcp"]["wave-sql"]["timeout"] == 900000, "OpenCode 는 밀리초 — 900 이면 0.9초에 끊긴다"
    assert roo["mcpServers"]["wave-sql"]["timeout"] == 900, "Roo 는 초"
    assert oc["mcp"]["wave"]["url"] == f"{BASE}/mcp" and oc["mcp"]["wave-sql"]["url"] == f"{BASE}/mcp-sql"
    assert roo["mcpServers"]["wave"]["type"] == "streamable-http"
    assert oc["mcp"]["wave"]["headers"]["Authorization"] == "Bearer t"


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
    for bad in ("??", "?.", "__MCP_URL__", "__TOKEN__", "__OC_ENTRIES__", "__ROO_NEW__", "Zoo"):
        assert bad not in text, f"{bad!r} — 5.1 에 없는 문법이거나 안 바뀐 자리표시"


def test_주소는_운영_MCP_로_고정_env_로_덮는다():
    """접속한 화면 주소로 만들지 않는다 — 다른 도메인으로 들어오면 MCP 가 받지 않는 주소가 나왔다."""
    old = os.environ.pop(m.ENV_BASE, None)
    try:
        assert m.public_base({"x-forwarded-host": "w.net"}, "http://10.0.0.1:8000/") == m.DEFAULT_BASE
        assert m.urls(m.public_base())["wave"] == m.DEFAULT_BASE + "/mcp"
        os.environ[m.ENV_BASE] = "https://fixed.net/"
        assert m.public_base({}, "http://x/") == "https://fixed.net"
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


def _run_ps1(pw, td: Path, home: Path, appdata: Path, token: str = "tok") -> str:
    script = td / "setup.ps1"
    script.write_bytes(m.setup_script(BASE, token))
    env = {**os.environ, "USERPROFILE": str(home), "APPDATA": str(appdata)}
    r = subprocess.run([pw, "-NoProfile", "-File", str(script)], input="\n", text=True,
                       env=env, check=True, capture_output=True, timeout=120)
    return r.stdout


def _need_pwsh():
    pw = _pwsh()
    if not pw:
        print("  skip  pwsh 없음(PWSH=경로 로 지정 가능)")
    return pw


def test_스크립트_끝에_끼워_넣고_나머지는_한_글자도_안_바꾼다():
    pw = _need_pwsh()
    if not pw:
        return
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home, appdata = td / "home", td / "appdata"
        oc_dir = home / ".config" / "opencode"
        oc_dir.mkdir(parents=True)
        orig = ('{\n  // 내 모델\n  "model": "codellm/CodeLLMPro",\n'
                '  "provider": { "p": { "options": { "baseURL": "http://a//b" } } },\n'
                '  "mcp": {\n    "other": { "type": "local", "command": ["x"] }, // 다른 MCP\n  },\n}\n')
        (oc_dir / "opencode.jsonc").write_text(orig, encoding="utf-8")
        _run_ps1(pw, td, home, appdata)
        after = (oc_dir / "opencode.jsonc").read_text(encoding="utf-8")
        # 원래 글자는 전부 그대로 남고(순서도), 사이에 wave 만 끼어든다
        it = iter(after)
        assert all(ch in it for ch in orig), "원래 내용(주석·들여쓰기)이 바뀌었다:\n" + after
        assert "// 내 모델" in after and "// 다른 MCP" in after
        assert after.index('"other"') < after.index('"wave"') < after.index('"wave-sql"'), "맨 끝이 아니다"
        assert list(oc_dir.glob("opencode.jsonc.bak-*")), "백업을 안 남겼다"
        assert not (oc_dir / "opencode.json").exists(), "jsonc 를 쓰는 사람에게 json 을 또 만들었다"

        # 두 번째 실행 — 이미 같은 값이면 손대지 않는다(백업도 안 늘어난다)
        n_bak = len(list(oc_dir.glob("*.bak-*")))
        out = _run_ps1(pw, td, home, appdata)
        assert "이미 설정돼 있습니다" in out and (oc_dir / "opencode.jsonc").read_text(encoding="utf-8") == after
        assert len(list(oc_dir.glob("*.bak-*"))) == n_bak


def test_스크립트_mcp_블록이_없으면_블록째_넣고_없으면_새로_만든다():
    pw = _need_pwsh()
    if not pw:
        return
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home, appdata = td / "home", td / "appdata"
        oc_dir = home / ".config" / "opencode"
        oc_dir.mkdir(parents=True)
        (oc_dir / "opencode.json").write_text('{\r\n  "model": "x"\r\n}\r\n', encoding="utf-8")
        _run_ps1(pw, td, home, appdata)
        raw = (oc_dir / "opencode.json").read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), "설정 파일에 BOM — OpenCode 가 못 읽는다"
        oc = json.loads(raw)
        assert oc["model"] == "x" and oc["mcp"]["wave-sql"]["timeout"] == 900000
        assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), "줄바꿈을 섞어 썼다"
        assert not (oc_dir / "opencode.jsonc").exists()

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home, appdata = td / "home", td / "appdata"
        home.mkdir()
        _run_ps1(pw, td, home, appdata)
        made = home / ".config" / "opencode" / "opencode.jsonc"
        assert json.loads(made.read_text(encoding="utf-8"))["mcp"]["wave"]["headers"]["Authorization"] == "Bearer tok"


def test_스크립트_예전_이름은_지우고_토큰이_바뀌면_고친다():
    pw = _need_pwsh()
    if not pw:
        return
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home, appdata = td / "home", td / "appdata"
        oc_dir = home / ".config" / "opencode"
        oc_dir.mkdir(parents=True)
        (oc_dir / "opencode.jsonc").write_text(json.dumps({"mcp": {
            "qai": {"type": "remote", "url": f"{BASE}/mcp"},
            "qai-sql": {"type": "remote", "url": f"{BASE}/mcp-sql"},
            "keep": {"type": "remote", "url": "https://other/mcp"},
        }}), encoding="utf-8")
        _run_ps1(pw, td, home, appdata)
        mcp = json.loads((oc_dir / "opencode.jsonc").read_text(encoding="utf-8"))["mcp"]
        assert "qai" not in mcp and "qai-sql" not in mcp, "예전 이름이 남아 도구가 두 벌이 된다"
        assert "keep" in mcp and "wave" in mcp
        _run_ps1(pw, td, home, appdata, token="new-tok")
        mcp = json.loads((oc_dir / "opencode.jsonc").read_text(encoding="utf-8"))["mcp"]
        assert mcp["wave"]["headers"]["Authorization"] == "Bearer new-tok" and "keep" in mcp


def test_스크립트_사내_Roo_를_찾는다():
    """사내 Roo(확장 ID codemate.zoo-code) — Code·Code - Insiders 모두. 원본 Roo(roo-cline)는 안 쓰므로 건드리지 않는다."""
    pw = _need_pwsh()
    if not pw:
        return
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home, appdata = td / "home", td / "appdata"
        home.mkdir()
        gs = appdata / "Code" / "User" / "globalStorage"
        zoo = gs / "codemate.zoo-code" / "settings"
        zoo.mkdir(parents=True)
        (zoo / "mcp_settings.json").write_text(json.dumps(
            {"mcpServers": {"mine": {"type": "sse", "url": "https://x"}}}, indent=2), encoding="utf-8")
        (appdata / "Code - Insiders" / "User" / "globalStorage" / "codemate.zoo-code").mkdir(parents=True)
        roo = gs / "rooveterinaryinc.roo-cline" / "settings"
        roo.mkdir(parents=True)
        (roo / "mcp_settings.json").write_text('{"mcpServers": {}}', encoding="utf-8")
        out = _run_ps1(pw, td, home, appdata)
        z = json.loads((zoo / "mcp_settings.json").read_text(encoding="utf-8"))["mcpServers"]
        assert list(z) == ["mine", "wave", "wave-sql"] and z["wave-sql"]["timeout"] == 900, z
        ins = (appdata / "Code - Insiders" / "User" / "globalStorage" / "codemate.zoo-code"
               / "settings" / "mcp_settings.json")
        assert json.loads(ins.read_text(encoding="utf-8"))["mcpServers"]["wave"]["type"] == "streamable-http"
        assert (roo / "mcp_settings.json").read_text(encoding="utf-8") == '{"mcpServers": {}}', "원본 Roo 를 건드렸다"
        assert "완료: OpenCode, Roo" in out, out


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
