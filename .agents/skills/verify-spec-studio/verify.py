#!/usr/bin/env python3
"""verify-spec-studio 조작 CLI.

사용법(저장소 어디서든):
  python3 .agents/skills/verify-spec-studio/verify.py bootstrap
  python3 .agents/skills/verify-spec-studio/verify.py launch
  python3 .agents/skills/verify-spec-studio/verify.py doctor --json
  python3 .agents/skills/verify-spec-studio/verify.py drive all
  python3 .agents/skills/verify-spec-studio/verify.py cleanup
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 이 파일은 bootstrap 전 시스템 python으로도 실행되어야 하므로 playwright는
# 여기서 import하지 않는다. verifylib도 표준 라이브러리만 사용한다.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verifylib import (  # noqa: E402
    DAEMON,
    EXPECTED_SCHEMA_VERSION,
    PORTS_FILE,
    ROOT,
    RUNS_DIR,
    SKILL_DIR,
    STATE_FILE,
    STATUS_EXIT,
    VENV_DIR,
    VERIFY_DIR,
    WEB_BUILD_META,
    WEB_DIST,
    clear_state,
    doctor_report,
    human_doctor_line,
    http_json,
    http_request,
    load_state,
    pick_port,
    pid_alive,
    port_owner,
    process_command,
    print_result,
    read_json,
    save_state,
    state_urls,
    terminate_owned_pid,
    utc_run_id,
    wait_connected,
    write_json,
)


def venv_python() -> Path:
    return VENV_DIR / "bin" / "python"


def python311_path() -> str | None:
    found = shutil.which("python3.11")
    if found:
        return found
    candidate = Path("/opt/homebrew/bin/python3.11")
    return str(candidate) if candidate.exists() else None


def maybe_reexec(argv: list[str]) -> None:
    """playwright가 필요한 명령은 스킬 venv의 python으로 한 번만 재실행한다."""
    command = next((arg for arg in argv if not arg.startswith("-")), "help")
    if command in {"bootstrap", "cleanup", "help", "--help", "-h"}:
        return
    if os.environ.get("VERIFY_SPEC_STUDIO_REEXEC") == "1":
        return
    target = venv_python()
    current = Path(sys.executable).resolve()
    if target.exists() and current != target.resolve():
        env = os.environ.copy()
        env["VERIFY_SPEC_STUDIO_REEXEC"] = "1"
        os.execve(str(target), [str(target), str(Path(__file__).resolve()), *argv], env)
    if command in {"launch", "snapshot", "drive", "evidence", "status"}:
        print(
            "playwright 가상환경이 없습니다. 다음을 먼저 실행하세요: "
            "python3 .agents/skills/verify-spec-studio/verify.py bootstrap",
            file=sys.stderr,
        )
        raise SystemExit(4)


def run_command(command: list[str], cwd: Path, env: dict[str, str] | None = None, timeout: float = 240) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=str(cwd), env=env, text=True, capture_output=True, timeout=timeout)


def bootstrap(as_json: bool) -> int:
    VERIFY_DIR.mkdir(parents=True, exist_ok=True)
    python311 = python311_path()
    checks: list[dict[str, Any]] = []

    def add(label: str, ok: bool, detail: str) -> None:
        checks.append({"label": label, "ok": bool(ok), "detail": detail})

    if python311 is None:
        add("python3.11", False, "없음 — brew install python@3.11")
        payload = {"ok": False, "checks": checks, "next": "python3.11 설치 후 bootstrap 재실행"}
        print_result(payload, as_json, "bootstrap: prerequisites_missing — python3.11이 없습니다.")
        return 4

    if not venv_python().exists():
        done = run_command([python311, "-m", "venv", str(VENV_DIR)], ROOT, timeout=60)
        add("venv 생성", done.returncode == 0, (done.stdout + done.stderr).strip()[-500:] or str(VENV_DIR))
        if done.returncode != 0:
            payload = {"ok": False, "checks": checks, "next": "venv 생성 오류를 해결한 뒤 bootstrap 재실행"}
            print_result(payload, as_json, "bootstrap: FAIL — venv 생성 실패")
            return 1
    else:
        add("venv 생성", True, f"기존 가상환경 재사용: {VENV_DIR}")

    requirements = SKILL_DIR / "requirements.txt"
    done = run_command([str(venv_python()), "-m", "pip", "install", "-r", str(requirements)], ROOT, timeout=240)
    add("requirements 설치", done.returncode == 0, (done.stdout + done.stderr).strip()[-800:])
    if done.returncode != 0:
        payload = {"ok": False, "checks": checks, "next": "pip 오류를 해결한 뒤 bootstrap 재실행"}
        print_result(payload, as_json, "bootstrap: FAIL — playwright 설치 실패")
        return 1

    probe_code = (
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        "    b=p.chromium.launch(headless=True,chromium_sandbox=False,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu'])\n"
        "    b.close()\n"
        "print('chromium-ok')\n"
    )
    done = run_command([str(venv_python()), "-c", probe_code], ROOT, timeout=60)
    if done.returncode != 0:
        install = run_command([str(venv_python()), "-m", "playwright", "install", "chromium"], ROOT, timeout=600)
        add("chromium 설치", install.returncode == 0, (install.stdout + install.stderr).strip()[-800:])
        done = run_command([str(venv_python()), "-c", probe_code], ROOT, timeout=60)
    add("chromium 실행", done.returncode == 0 and "chromium-ok" in done.stdout, (done.stdout + done.stderr).strip()[-800:])

    ok = all(item["ok"] for item in checks)
    payload = {"ok": ok, "checks": checks, "venv": str(VENV_DIR)}
    write_json(VERIFY_DIR / "bootstrap.json", payload)
    print_result(payload, as_json, f"bootstrap: {'OK' if ok else 'FAIL'} — {VENV_DIR}")
    return 0 if ok else 1


def process_alive_command(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_http_ok(url: str, timeout: float = 12, origin: str | None = None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = http_request(url, origin=origin, timeout=1)
        if int(result.get("status", 0)) == 200:
            return True
        time.sleep(0.15)
    return False


def choose_ports() -> tuple[int, int, bool]:
    saved = read_json(PORTS_FILE, {}) or {}
    daemon_port = saved.get("daemon_port")
    web_port = saved.get("web_port")
    if (
        isinstance(daemon_port, int)
        and isinstance(web_port, int)
        and daemon_port != web_port
        and port_owner(daemon_port) is None
        and port_owner(web_port) is None
    ):
        return daemon_port, web_port, False
    while True:
        daemon_port = pick_port()
        web_port = pick_port()
        if daemon_port != web_port and port_owner(daemon_port) is None and port_owner(web_port) is None:
            return daemon_port, web_port, True


def cleanup_processes(state: dict[str, Any]) -> list[str]:
    messages = []
    # 웹부터 닫고 데몬을 닫는다. foreign이면 terminate_owned_pid가 절대 죽이지 않는다.
    for role, fragment in (("web", "http.server"), ("daemon", "daemon.mjs")):
        pid = int(state[f"{role}_pid"])
        if pid == 0:
            messages.append(f"{role}: 시작 전 placeholder — 건너뜀")
            continue
        messages.append(
            terminate_owned_pid(
                pid,
                int(state[f"{role}_port"]),
                fragment,
            )
        )
    return messages


def cleanup_owned_state(state: dict[str, Any]) -> tuple[list[str], bool, list[str], list[str]]:
    messages = cleanup_processes(state)
    time.sleep(0.3)
    leftovers = []
    for role in ("daemon", "web"):
        if int(state[f"{role}_pid"]) == 0:
            continue
        owner = port_owner(int(state[f"{role}_port"]))
        if owner is not None:
            leftovers.append(f"{role} 포트 {state[f'{role}_port']} owner pid {owner}")
    owned_alive = []
    for role, fragment in (("web", "http.server"), ("daemon", "daemon.mjs")):
        pid = int(state[f"{role}_pid"])
        if pid != 0 and pid_alive(pid) and fragment in process_command(pid):
            owned_alive.append(f"{role} pid {pid} 생존")
    refused = any("종료하지 않음" in message or "SIGKILL하지 않음" in message for message in messages)
    ok = not refused and not leftovers and not owned_alive
    return messages, ok, leftovers, owned_alive


def launch(as_json: bool) -> int:
    existing = doctor_report(include_prereqs=True)
    if existing["status"] == "healthy":
        payload = {"ok": True, "already_running": True, "state": load_state(), "doctor": existing}
        print_result(payload, as_json, "launch: OK — 이미 healthy 인스턴스가 실행 중입니다.")
        return 0
    if existing["status"] == "foreign_instance":
        payload = {"ok": False, "doctor": existing}
        print_result(payload, as_json, "launch: FAIL — foreign_instance라 조작을 거부합니다.")
        return 2
    if existing["status"] == "prerequisites_missing":
        payload = {"ok": False, "doctor": existing, "next": "bootstrap 또는 누락 항목 고정 후 재실행"}
        print_result(payload, as_json, "launch: FAIL — prerequisites_missing")
        return 4

    old_state = load_state()
    if old_state is not None:
        messages, cleanup_ok, leftovers, owned_alive = cleanup_owned_state(old_state)
        if not cleanup_ok:
            payload = {
                "ok": False,
                "messages": [*messages, "state 유지 — 다시 cleanup 실행"],
                "leftovers": leftovers,
                "owned_alive": owned_alive,
                "state_retained": True,
            }
            print_result(payload, as_json, "launch: FAIL — 기존 인스턴스 정리 실패, state 유지")
            return 1
        clear_state()

    if not DAEMON.exists():
        payload = {"ok": False, "missing": str(DAEMON), "next": "pnpm daemon:build 실행 후 launch 재실행"}
        print_result(payload, as_json, f"launch: FAIL — 데몬 빌드가 없습니다: {DAEMON}")
        return 4

    daemon_port, web_port, ports_changed = choose_ports()
    run_id = utc_run_id()
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    daemon_db = run_dir / "graph.db"
    daemon_log = open(run_dir / "daemon.log", "a", encoding="utf-8")
    web_log = open(run_dir / "web.log", "a", encoding="utf-8")
    build_log_path = run_dir / "web-build.log"

    meta = read_json(WEB_BUILD_META, {}) or {}
    reusable = (
        not ports_changed
        and meta.get("daemon_port") == daemon_port
        and (WEB_DIST / "index.html").exists()
    )
    if reusable:
        build_log_path.write_text("reused isolated web build\n", encoding="utf-8")
        build_ok = True
        build_output = "reused"
    else:
        env = os.environ.copy()
        env["VITE_SPEC_STUDIO_DAEMON"] = f"http://127.0.0.1:{daemon_port}"
        # 출력 디렉터리만 격리한다. package.json이나 기존 apps/web/dist는 바꾸지 않는다.
        done = run_command(
            ["pnpm", "exec", "vite", "build", "--outDir", str(WEB_DIST), "--emptyOutDir"],
            ROOT / "apps" / "web",
            env=env,
            timeout=240,
        )
        build_output = done.stdout + done.stderr
        build_log_path.write_text(build_output, encoding="utf-8")
        build_ok = done.returncode == 0 and (WEB_DIST / "index.html").exists()
    if not build_ok:
        payload = {"ok": False, "run_dir": str(run_dir), "build_log": str(build_log_path)}
        print_result(payload, as_json, "launch: FAIL — 고립 웹 빌드 실패")
        return 1
    write_json(WEB_BUILD_META, {"daemon_port": daemon_port, "web_port": web_port, "built_at": datetime.now(timezone.utc).isoformat(), "out_dir": str(WEB_DIST)})
    write_json(PORTS_FILE, {"daemon_port": daemon_port, "web_port": web_port})

    daemon_url = f"http://127.0.0.1:{daemon_port}"
    web_url = f"http://127.0.0.1:{web_port}"
    user_db = ROOT / ".data" / "spec-studio.db"
    user_db_info = {
        "path": str(user_db),
        "exists": user_db.exists(),
        "mtime_ns": user_db.stat().st_mtime_ns if user_db.exists() else None,
    }
    state = {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "daemon_pid": 0,
        "web_pid": 0,
        "daemon_port": daemon_port,
        "web_port": web_port,
        "daemon_url": daemon_url,
        "web_url": web_url,
        "db": str(daemon_db),
        "web_dist": str(WEB_DIST),
        "schema_version": EXPECTED_SCHEMA_VERSION,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "phase": "starting",
        "user_db_before": user_db_info,
        "isolation": {
            "daemon_port_default_avoided": daemon_port != 8787,
            "db_under_run_dir": str(daemon_db).startswith(str(run_dir)),
            "web_dist": str(WEB_DIST),
            "api_keys_removed": True,
        },
    }
    daemon_env = os.environ.copy()
    daemon_env["SPEC_STUDIO_PORT"] = str(daemon_port)
    daemon_env["SPEC_STUDIO_DB"] = str(daemon_db)
    daemon_env["SPEC_STUDIO_ORIGINS"] = f"http://127.0.0.1:{web_port}"
    daemon_env.pop("ANTHROPIC_API_KEY", None)
    daemon_env.pop("OPENAI_API_KEY", None)
    daemon_proc = subprocess.Popen(
        ["node", str(DAEMON)],
        cwd=str(ROOT),
        env=daemon_env,
        stdout=daemon_log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    state["daemon_pid"] = daemon_proc.pid
    save_state(state)
    if not wait_http_ok(f"{daemon_url}/api/health", timeout=12, origin=web_url):
        daemon_proc.terminate()
        payload = {"ok": False, "run_dir": str(run_dir), "daemon_log": str(run_dir / "daemon.log")}
        print_result(payload, as_json, "launch: FAIL — 데몬 health 준비 시간 초과")
        return 1

    web_proc = subprocess.Popen(
        [str(venv_python()), "-m", "http.server", str(web_port), "--bind", "127.0.0.1"],
        cwd=str(WEB_DIST),
        stdout=web_log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    state["web_pid"] = web_proc.pid
    save_state(state)
    if not wait_http_ok(web_url, timeout=12):
        web_proc.terminate()
        daemon_proc.terminate()
        payload = {"ok": False, "run_dir": str(run_dir), "web_log": str(run_dir / "web.log")}
        print_result(payload, as_json, "launch: FAIL — 웹 준비 시간 초과")
        return 1

    status, health = http_json(f"{daemon_url}/api/health", origin=web_url)
    state["schema_version"] = int(health.get("schemaVersion", EXPECTED_SCHEMA_VERSION)) if isinstance(health, dict) and status == 200 else EXPECTED_SCHEMA_VERSION
    state["phase"] = "ready"
    save_state(state)
    final = doctor_report(include_prereqs=True)
    ok = final["status"] == "healthy"
    payload = {"ok": ok, "state": state, "doctor": final, "build_log": str(build_log_path)}
    line = f"launch: {'OK' if ok else 'FAIL'} — daemon :{daemon_port}, web :{web_port}, run {run_dir}"
    print_result(payload, as_json, line)
    return 0 if ok else int(final["exit_code"])


def require_healthy() -> tuple[dict[str, Any], dict[str, Any]]:
    report = doctor_report(include_prereqs=True)
    state = load_state()
    if report["status"] != "healthy" or state is None:
        raise RuntimeError(f"healthy 인스턴스가 아닙니다: {human_doctor_line(report)}")
    return report, state


def status_cmd(as_json: bool) -> int:
    report = doctor_report(include_prereqs=True)
    state = load_state()
    payload = {"doctor": report, "state": state, "state_file_exists": STATE_FILE.exists()}
    print_result(payload, as_json, human_doctor_line(report))
    return int(report["exit_code"])


def snapshot_cmd(name: str, as_json: bool) -> int:
    try:
        _, state = require_healthy()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    from verifylib import playwright_page

    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in name).strip("-") or "snapshot"
    run_dir = Path(state["run_dir"])
    target = run_dir / f"snapshot-{safe}.png"
    with playwright_page() as page:
        wait_connected(page, state["web_url"])
        page.screenshot(path=str(target), full_page=True)
    payload = {"ok": True, "path": str(target)}
    print_result(payload, as_json, f"snapshot: OK — {target}")
    return 0


def load_feature(feature: str):
    mapping = {"f1": "f1_pins.py", "f2": "f2_doc_stale.py", "f3": "f3_outputs.py"}
    filename = mapping.get(feature)
    if filename is None:
        raise RuntimeError(f"알 수 없는 기능: {feature} (f1|f2|f3|all)")
    path = SKILL_DIR / "features" / filename
    spec = importlib.util.spec_from_file_location(f"verify_feature_{feature}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"feature 모듈을 열지 못했습니다: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def drive_cmd(feature: str, as_json: bool) -> int:
    try:
        _, state = require_healthy()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    features = ["f1", "f2", "f3"] if feature == "all" else [feature]
    results = []
    failed = False
    for item in features:
        try:
            module = load_feature(item)
            result = module.run(state, Path(state["run_dir"]))
        except Exception as exc:
            failed = True
            result = {"feature": item, "ok": False, "error": str(exc)}
        results.append(result)
    payload = {"ok": not failed and all(result.get("ok") for result in results), "results": results, "run_dir": state["run_dir"]}
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for result in results:
            line = "OK  " if result.get("ok") else "FAIL"
            print(f"{line} drive {result.get('feature')}")
        print(f"drive {feature}: {'OK' if payload['ok'] else 'FAIL'} — 증거 {state['run_dir']}")
    return 0 if payload["ok"] else 1


def evidence_cmd(as_json: bool) -> int:
    state = load_state()
    if state is not None:
        run_dir = Path(state["run_dir"])
    else:
        runs = sorted(RUNS_DIR.glob("*"), key=lambda path: path.stat().st_mtime, reverse=True)
        if not runs:
            print("증거 run이 없습니다. launch 후 drive를 먼저 실행하세요.", file=sys.stderr)
            return 1
        run_dir = runs[0]
    files = []
    secret_hits = []
    for path in sorted(run_dir.rglob("*")):
        if path.is_file():
            files.append({"path": str(path), "bytes": path.stat().st_size})
            if path.stat().st_size < 2_000_000 and path.suffix.lower() in {".log", ".json", ".txt", ".csv", ".html", ".md"}:
                text = path.read_text(encoding="utf-8", errors="replace")
                if "ANTHROPIC_API_KEY" in text or "OPENAI_API_KEY" in text or "sk-ant-" in text or "sk-proj-" in text:
                    secret_hits.append(str(path))
    user_db = ROOT / ".data" / "spec-studio.db"
    before = (state or {}).get("user_db_before", {})
    after = {
        "path": str(user_db),
        "exists": user_db.exists(),
        "mtime_ns": user_db.stat().st_mtime_ns if user_db.exists() else None,
    }
    user_db_untouched = before == after if before else "기준 없음"
    index = {
        "run_dir": str(run_dir),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "state": state,
        "files": files,
        "secret_scan_hits": secret_hits,
        "user_db_untouched": user_db_untouched,
        "user_db_after": after,
    }
    write_json(run_dir / "evidence-index.json", index)
    line = f"evidence: {'OK' if not secret_hits else 'FAIL'} — {run_dir / 'evidence-index.json'}"
    print_result(index, as_json, line)
    return 0 if not secret_hits else 1


def cleanup_cmd(as_json: bool) -> int:
    state = load_state()
    if state is None:
        payload = {"ok": True, "messages": ["상태 파일이 없습니다. 종료할 것이 없습니다."]}
        print_result(payload, as_json, "cleanup: OK — 종료할 인스턴스가 없습니다.")
        return 0
    report = doctor_report(include_prereqs=False)
    if report["status"] == "foreign_instance":
        payload = {"ok": False, "doctor": report, "messages": ["foreign_instance라 cleanup을 거부합니다."]}
        print_result(payload, as_json, "cleanup: FAIL — foreign_instance 거부")
        return 2
    messages, ok, leftovers, owned_alive = cleanup_owned_state(state)
    if ok:
        clear_state()
    else:
        messages.append("state 유지 — 다시 cleanup 실행")
    payload = {
        "ok": ok,
        "messages": messages,
        "leftovers": leftovers,
        "owned_alive": owned_alive,
        "state_retained": not ok,
        "run_dir": state["run_dir"],
    }
    print_result(payload, as_json, f"cleanup: {'OK' if ok else 'FAIL'} — " + "; ".join(messages))
    return 0 if ok else 1


def main() -> int:
    argv = sys.argv[1:]
    maybe_reexec(argv)
    as_json = "--json" in argv
    if as_json:
        argv = [arg for arg in argv if arg != "--json"]

    parser = argparse.ArgumentParser(description="spec-studio 고립 검증 인스턴스 조작 CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("bootstrap")
    sub.add_parser("launch")
    sub.add_parser("doctor")
    sub.add_parser("status")
    snap = sub.add_parser("snapshot")
    snap.add_argument("--name", required=True)
    drive = sub.add_parser("drive")
    drive.add_argument("feature", choices=["f1", "f2", "f3", "all"])
    sub.add_parser("evidence")
    sub.add_parser("cleanup")
    args = parser.parse_args(argv)

    if args.command == "bootstrap":
        return bootstrap(as_json)
    if args.command == "launch":
        return launch(as_json)
    if args.command == "doctor":
        report = doctor_report(include_prereqs=True)
        print_result(report, as_json, human_doctor_line(report))
        return int(report["exit_code"])
    if args.command == "status":
        return status_cmd(as_json)
    if args.command == "snapshot":
        return snapshot_cmd(args.name, as_json)
    if args.command == "drive":
        return drive_cmd(args.feature, as_json)
    if args.command == "evidence":
        return evidence_cmd(as_json)
    if args.command == "cleanup":
        return cleanup_cmd(as_json)
    return 2


if __name__ == "__main__":
    sys.exit(main())
