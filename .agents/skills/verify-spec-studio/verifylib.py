"""Shared runtime helpers for the verify-spec-studio skill.

Nothing in this module touches the user's normal daemon port, database or web
build. All mutable files stay below the repository's `.verify/` directory.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SKILL_DIR = Path(__file__).resolve().parent
ROOT = SKILL_DIR.parents[2]
VERIFY_DIR = ROOT / ".verify"
RUNS_DIR = VERIFY_DIR / "runs"
VENV_DIR = VERIFY_DIR / "venv"
WEB_DIST = VERIFY_DIR / "web-dist"
STATE_FILE = VERIFY_DIR / "state.json"
PORTS_FILE = VERIFY_DIR / "ports.json"
WEB_BUILD_META = VERIFY_DIR / "web-build.json"
DAEMON = ROOT / "apps" / "daemon" / "dist" / "daemon.mjs"
EXPECTED_SCHEMA_VERSION = 17

STATUS_EXIT = {
    "healthy": 0,
    "no_instance": 1,
    "foreign_instance": 2,
    "degraded": 3,
    "prerequisites_missing": 4,
}


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def utc_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{os.getpid()}"


def pick_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def run_capture(command: list[str], timeout: float = 8) -> tuple[int, str]:
    try:
        done = subprocess.run(command, text=True, capture_output=True, timeout=timeout)
        return done.returncode, (done.stdout + done.stderr).strip()
    except Exception as exc:  # diagnostic only
        return 127, str(exc)


def port_owner(port: int) -> int | None:
    code, out = run_capture(["lsof", "-nP", f"-tiTCP:{port}", "-sTCP:LISTEN"], timeout=3)
    if code != 0 or out.strip() == "":
        return None
    try:
        return int(out.splitlines()[0].strip())
    except ValueError:
        return None


def process_command(pid: int) -> str:
    code, out = run_capture(["ps", "-p", str(pid), "-o", "command="], timeout=3)
    return "" if code != 0 else out.strip()


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def http_request(url: str, origin: str | None = None, timeout: float = 2.0) -> dict[str, Any]:
    headers = {} if origin is None else {"Origin": origin}
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            return {"status": response.status, "body": body.decode("utf-8", "replace"), "headers": dict(response.headers)}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return {"status": exc.code, "body": body, "headers": dict(exc.headers)}
    except Exception as exc:
        return {"status": 0, "body": "", "error": str(exc), "headers": {}}


def http_json(url: str, origin: str | None = None, timeout: float = 2.0) -> tuple[int, Any]:
    result = http_request(url, origin=origin, timeout=timeout)
    try:
        return int(result["status"]), json.loads(result["body"])
    except Exception:
        return int(result["status"]), None


def load_state() -> dict[str, Any] | None:
    state = read_json(STATE_FILE)
    return state if isinstance(state, dict) else None


def save_state(state: dict[str, Any]) -> None:
    write_json(STATE_FILE, state)


def clear_state() -> None:
    try:
        STATE_FILE.unlink()
    except FileNotFoundError:
        pass


def state_urls(state: dict[str, Any]) -> tuple[str, str]:
    return (
        f"http://127.0.0.1:{int(state['daemon_port'])}",
        f"http://127.0.0.1:{int(state['web_port'])}",
    )


def sqlite_rows(db_path: str | Path, sql: str, params: tuple = ()) -> list[tuple]:
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def chromium_probe() -> tuple[bool, str]:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return False, f"playwright import 실패: {exc}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True,
                chromium_sandbox=False,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
            )
            browser.close()
        return True, "chromium headless 실행 확인"
    except Exception as exc:
        return False, f"chromium 실행 실패: {exc}"


def prerequisite_report() -> dict[str, Any]:
    checks: dict[str, dict[str, Any]] = {}
    node = shutil.which("node")
    code, out = run_capture([node, "--version"] if node else ["node", "--version"])
    checks["node"] = {
        "ok": bool(node and code == 0),
        "detail": out.splitlines()[0] if out else "node 없음",
        "fix": "Node 22.14 이상을 설치하세요. macOS Homebrew: brew install node",
    }
    pnpm = shutil.which("pnpm")
    code, out = run_capture([pnpm, "--version"] if pnpm else ["pnpm", "--version"])
    checks["pnpm"] = {
        "ok": bool(pnpm and code == 0),
        "detail": out.splitlines()[0] if out else "pnpm 없음",
        "fix": "pnpm 9을 설치하세요: npm install -g pnpm@9.15.4",
    }
    missing_node_modules = [str(path.relative_to(ROOT)) for path in (ROOT / "node_modules", ROOT / "apps" / "web" / "node_modules") if not path.exists()]
    checks["dependencies"] = {
        "ok": not missing_node_modules,
        "detail": "root·apps/web node_modules 존재" if not missing_node_modules else "없음: " + ", ".join(missing_node_modules),
        "fix": "pnpm install --frozen-lockfile",
    }
    checks["daemon_build"] = {
        "ok": DAEMON.exists(),
        "detail": str(DAEMON) if DAEMON.exists() else f"{DAEMON} 없음",
        "fix": "pnpm daemon:build",
    }
    python311 = shutil.which("python3.11") or ("/opt/homebrew/bin/python3.11" if Path("/opt/homebrew/bin/python3.11").exists() else None)
    code, out = run_capture([python311, "--version"] if python311 else ["python3.11", "--version"])
    checks["python3.11+"] = {
        "ok": bool(python311 and code == 0),
        "detail": out.splitlines()[0] if out else "python3.11 없음",
        "fix": "Python 3.11 이상을 설치하세요. macOS Homebrew: brew install python@3.11",
    }
    venv_python = VENV_DIR / "bin" / "python"
    if venv_python.exists():
        code, out = run_capture([str(venv_python), "-c", "import playwright; print(playwright.__version__ if hasattr(playwright, '__version__') else 'installed')"])
        playwright_ok = code == 0
        detail = out.splitlines()[0] if out else "playwright 설치됨"
    else:
        playwright_ok = False
        detail = "가상환경 없음"
    checks["playwright"] = {
        "ok": playwright_ok,
        "detail": detail,
        "fix": "python3 .agents/skills/verify-spec-studio/verify.py bootstrap 실행",
    }
    if playwright_ok:
        chromium_ok, chromium_detail = chromium_probe()
    else:
        chromium_ok, chromium_detail = False, "playwright가 없어 확인 불가"
    checks["chromium"] = {
        "ok": chromium_ok,
        "detail": chromium_detail,
        "fix": ".verify/venv/bin/python -m playwright install chromium 실행 후 bootstrap 재실행",
    }
    return {
        "ok": all(item["ok"] for item in checks.values()),
        "checks": checks,
    }


def foreign_or_owner_report(state: dict[str, Any]) -> dict[str, Any]:
    rows = []
    foreign = []
    for role in ("daemon", "web"):
        port = int(state[f"{role}_port"])
        expected = int(state[f"{role}_pid"])
        owner = port_owner(port)
        command = process_command(owner) if owner is not None else ""
        rows.append({"role": role, "port": port, "expected_pid": expected, "owner_pid": owner, "command": command})
        if expected == 0:
            continue
        if owner is not None and owner != expected:
            foreign.append(f"{role} 포트 {port}는 pid {owner}({command or '명령 확인 불가'})가 듣고 있음")
    return {"ports": rows, "foreign": foreign}


def doctor_report(include_prereqs: bool = True) -> dict[str, Any]:
    prereqs = prerequisite_report() if include_prereqs else {"ok": True, "checks": {}}
    base: dict[str, Any] = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "prerequisites": prereqs,
        "state_file": str(STATE_FILE),
        "state": None,
        "reasons": [],
    }
    if not prereqs["ok"]:
        missing = [name for name, item in prereqs["checks"].items() if not item["ok"]]
        base.update(status="prerequisites_missing", exit_code=4, missing=missing)
        base["reasons"] = [f"{name}: {prereqs['checks'][name]['detail']} — {prereqs['checks'][name]['fix']}" for name in missing]
        return base

    state = load_state()
    base["state"] = state
    ports_saved = read_json(PORTS_FILE, {}) or {}
    if state is None:
        notices = []
        for role in ("daemon", "web"):
            port = ports_saved.get(f"{role}_port")
            if isinstance(port, int):
                owner = port_owner(port)
                if owner is not None:
                    notices.append(f"예약 포트 {port}({role})가 pid {owner}에 점유됨 — launch가 새 포트로 진행")
        reasons = ["상태 파일이 없습니다."] if notices else ["상태 파일이 없고 예약 포트도 비어 있습니다."]
        base.update(status="no_instance", exit_code=1, reasons=[*reasons, *notices])
        return base

    ownership = foreign_or_owner_report(state)
    base["ownership"] = ownership["ports"]
    if ownership["foreign"]:
        base.update(status="foreign_instance", exit_code=2, reasons=ownership["foreign"])
        return base

    daemon_owner = next(row["owner_pid"] for row in ownership["ports"] if row["role"] == "daemon")
    web_owner = next(row["owner_pid"] for row in ownership["ports"] if row["role"] == "web")
    if daemon_owner is None and web_owner is None:
        base.update(status="no_instance", exit_code=1, reasons=["상태 파일은 있으나 데몬·웹 프로세스가 모두 없습니다."])
        return base

    reasons: list[str] = []
    daemon_url, web_url = state_urls(state)
    expected_daemon_pid = int(state["daemon_pid"])
    expected_web_pid = int(state["web_pid"])
    if daemon_owner != expected_daemon_pid:
        reasons.append(f"데몬 포트 {state['daemon_port']}를 내 pid {expected_daemon_pid}가 듣지 않음(owner={daemon_owner})")
    if web_owner != expected_web_pid:
        reasons.append(f"웹 포트 {state['web_port']}를 내 pid {expected_web_pid}가 듣지 않음(owner={web_owner})")

    health_status, health = http_json(f"{daemon_url}/api/health", origin=web_url)
    base["health"] = health
    if health_status != 200 or not isinstance(health, dict) or health.get("ok") is not True:
        reasons.append(f"데몬 health 비정상(status={health_status})")
    else:
        expected_schema = int(state.get("schema_version", EXPECTED_SCHEMA_VERSION))
        if int(health.get("schemaVersion", -1)) != expected_schema:
            reasons.append(f"health schemaVersion 불일치(expected={expected_schema}, actual={health.get('schemaVersion')})")

    forbidden_status, forbidden = http_json(f"{daemon_url}/api/health", origin="http://evil.example:1")
    if forbidden_status != 403 or not isinstance(forbidden, dict) or forbidden.get("error", {}).get("code") != "origin_not_allowed":
        reasons.append(f"허용되지 않은 Origin 차단 비정상(status={forbidden_status})")

    web = http_request(web_url)
    base["web_status"] = web.get("status")
    if int(web.get("status", 0)) != 200 or "<div id=\"root\">" not in str(web.get("body", "")):
        reasons.append(f"웹 응답 비정상(status={web.get('status')})")

    if reasons:
        base.update(status="degraded", exit_code=3, reasons=reasons)
    else:
        base.update(status="healthy", exit_code=0, reasons=["고립 데몬·웹·DB·빌드가 모두 상태 파일과 일치합니다."])
    return base


def human_doctor_line(report: dict[str, Any]) -> str:
    status = report["status"]
    reason = "; ".join(report.get("reasons") or [])
    return f"doctor: {status} (exit {report['exit_code']}) — {reason}"


def print_result(payload: dict[str, Any], as_json: bool, human_line: str) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(human_line)


@contextmanager
def playwright_page(width: int = 1440, height: int = 900) -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True,
            chromium_sandbox=False,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        context = browser.new_context(viewport={"width": width, "height": height}, accept_downloads=True)
        page = context.new_page()
        page.on("dialog", lambda dialog: dialog.accept())
        try:
            yield page
        finally:
            context.close()
            browser.close()


def wait_connected(page: Any, web_url: str) -> None:
    page.goto(web_url, wait_until="networkidle")
    page.wait_for_selector("[data-testid=daemon-status][data-status=connected]", timeout=20000)


def prepare_sample_project(page: Any, web_url: str) -> str:
    """Open a fresh project through the visible UI, then load the sample screen."""
    wait_connected(page, web_url)
    if page.locator("[data-testid=entry-sample]").count() == 0:
        page.get_by_role("button", name="새 화면", exact=True).click()
        page.wait_for_selector("[data-testid=entry-sample]", timeout=8000)
    page.locator("[data-testid=entry-sample]").click()
    page.wait_for_selector("[data-testid=stage]", timeout=10000)
    page.wait_for_selector("[data-testid=project-switcher][data-project-id]", timeout=8000)
    project_id = page.locator("[data-testid=project-switcher]").get_attribute("data-project-id")
    if not project_id:
        raise RuntimeError("프로젝트 id를 읽지 못했습니다.")
    return project_id


def create_pin(page: Any, fx: float, fy: float, kind: str, title: str, body: str) -> None:
    stage = page.locator("[data-testid=stage]").bounding_box()
    if stage is None:
        raise RuntimeError("stage가 배치되지 않았습니다.")
    page.mouse.click(stage["x"] + stage["width"] * fx, stage["y"] + stage["height"] * fy)
    page.locator("[data-testid=pin-title]").fill(title)
    page.locator("[data-testid=pin-body]").fill(body)
    page.locator(f"[data-testid=type-{kind}]").click()
    page.locator("[data-testid=pin-save]").click()
    page.wait_for_timeout(300)


def project_api(state: dict[str, Any], project_id: str) -> dict[str, Any]:
    daemon_url, _ = state_urls(state)
    status, payload = http_json(f"{daemon_url}/api/projects/{project_id}", timeout=5)
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"프로젝트 API 읽기 실패: HTTP {status}")
    return payload


def live_pin_numbers(project_payload: dict[str, Any]) -> list[int]:
    pins = project_payload.get("project", {}).get("pins", [])
    return sorted(int(pin["number"]) for pin in pins if pin.get("deletedAt") is None and pin.get("number") is not None)


def feature_result(run_dir: Path, feature: str, checks: list[dict[str, Any]], extra: dict[str, Any]) -> dict[str, Any]:
    result = {
        "feature": feature,
        "ok": all(item["ok"] for item in checks),
        "checks": checks,
        **extra,
    }
    write_json(run_dir / f"{feature}-result.json", result)
    return result


def check_item(label: str, ok: bool, detail: Any = "") -> dict[str, Any]:
    return {"label": label, "ok": bool(ok), "detail": detail}


def terminate_owned_pid(pid: int, port: int, expected_fragment: str) -> str:
    owner = port_owner(port)
    if owner is None:
        return f"port {port}: 이미 비어 있음"
    if owner != pid:
        return f"port {port}: foreign pid {owner} — 종료하지 않음"
    command = process_command(pid)
    if expected_fragment not in command:
        return f"pid {pid}: 기대 명령({expected_fragment})과 다름 — 종료하지 않음: {command}"
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return f"pid {pid}: SIGTERM 종료"
        time.sleep(0.1)
    if not pid_alive(pid):
        return f"pid {pid}: SIGTERM 종료"
    if port_owner(port) != pid or expected_fragment not in process_command(pid):
        return f"pid {pid}: SIGTERM 후 생존하지만 소유권 재확인 실패 — SIGKILL하지 않음"
    os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return f"pid {pid}: SIGKILL 종료"
        time.sleep(0.1)
    return f"pid {pid}: SIGKILL 후에도 생존"
