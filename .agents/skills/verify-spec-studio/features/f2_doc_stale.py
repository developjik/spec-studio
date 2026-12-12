"""f2 — 문서 문단 ↔ 핀 참조 · stale."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verifylib import (  # noqa: E402
    check_item,
    create_pin,
    feature_result,
    playwright_page,
    prepare_sample_project,
    sqlite_rows,
    write_json,
)

PROSE = "배송이 시작되기 전까지만 취소할 수 있다."
OLD_TITLE = "취소 요청"
NEW_TITLE = "취소 요청 버튼"


def block_rows(db: str, project_id: str) -> list[dict[str, Any]]:
    rows = sqlite_rows(
        db,
        "SELECT b.id, b.text, b.attrs, b.state FROM block b "
        "JOIN doc d ON d.id=b.doc_id WHERE d.project_id=? AND b.state='live' ORDER BY b.rowid",
        (project_id,),
    )
    result = []
    for row in rows:
        attrs = json.loads(row[2])
        result.append({"id": row[0], "text": row[1], "pinRefs": attrs.get("pinRefs", []), "state": row[3]})
    return result


def first_fingerprint(db: str, project_id: str) -> str | None:
    rows = block_rows(db, project_id)
    for row in rows:
        refs = row.get("pinRefs") or []
        if refs:
            return refs[0].get("fingerprint")
    return None


def op_rows(db: str) -> list[dict[str, Any]]:
    rows = sqlite_rows(db, "SELECT seq, kind, target, payload FROM op_log ORDER BY seq")
    return [{"seq": row[0], "kind": row[1], "target": row[2], "payload": json.loads(row[3] or "{}")} for row in rows]


def run(state: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    console_errors: list[str] = []
    screenshots: list[str] = []
    fingerprints: dict[str, Any] = {}
    project_id = ""

    with playwright_page() as page:
        page.on(
            "console",
            lambda message: console_errors.append(message.text) if message.type == "error" else None,
        )
        page.on("pageerror", lambda error: console_errors.append(str(error)))

        # 단계 1 — 샘플 화면 + 기준 핀 #1.
        project_id = prepare_sample_project(page, state["web_url"])
        create_pin(page, 0.24, 0.34, "function", OLD_TITLE, "배송 준비 중일 때만 활성")
        page.wait_for_selector("[data-testid=pin-1]", timeout=5000)
        checks.append(check_item("기준 핀 #1 생성", page.locator("[data-testid=pin-row-1]").count() == 1))

        # 단계 2 — 문서 탭의 문단에 #1 칩을 연결한다.
        page.locator("[data-testid=doc-add]").click()
        page.wait_for_selector("[data-testid=doc-block-1]", timeout=5000)
        page.locator("[data-testid=doc-text-1]").fill(PROSE)
        page.locator("[data-testid=doc-text-1]").press("Tab")
        page.wait_for_timeout(400)
        page.locator("[data-testid=link-select-1]").select_option(label=f"#1 {OLD_TITLE}")
        page.wait_for_selector("[data-testid=chip-1-1]", timeout=5000)
        checks.append(check_item("문단에 #1 핀 칩 참조", page.locator("[data-testid=chip-1-1]").count() == 1))
        fingerprints["linked"] = first_fingerprint(state["db"], project_id)
        checks.append(check_item("pinRefs fingerprint 최초 기록", isinstance(fingerprints["linked"], str) and fingerprints["linked"] != "", str(fingerprints["linked"])))

        # 단계 3 — 칩 → 핀 선택/하이라이트, 핀 패널 참조 문단 → 문단 점프.
        page.locator("[data-testid=chip-1-1]").click()
        page.wait_for_selector("[data-testid=pin-row-1][data-selected=true]", timeout=5000)
        pin_class = page.locator("[data-testid=pin-1]").get_attribute("class") or ""
        checks.append(check_item("칩 클릭 → 핀 선택·하이라이트", "is-selected" in pin_class, pin_class))
        page.wait_for_selector("[data-testid=pin-ref-list]", timeout=5000)
        checks.append(check_item("핀 패널 '이 핀을 참조하는 문단' 1건", page.locator("[data-testid=pin-ref-list] li").count() == 1))
        page.locator("[data-testid=pin-ref-1]").click()
        page.wait_for_timeout(350)
        block_class = page.locator("[data-testid=doc-block-1]").get_attribute("class") or ""
        checks.append(check_item("참조 문단 점프 → 문단 포커스", "is-focused" in block_class, block_class))
        shot = run_dir / "f2-linked.png"
        page.screenshot(path=str(shot), full_page=True)
        screenshots.append(str(shot))

        # 단계 4 — 핀 #1 제목을 바꾸면 문단이 stale이 된다.
        page.locator("[data-testid=pin-row-1]").click()
        page.locator("[data-testid=edit-title]").fill(NEW_TITLE)
        page.locator("[data-testid=edit-save]").click()
        page.wait_for_selector("[data-testid=block-stale-1]", timeout=5000)
        stale_text = page.locator("[data-testid=block-stale-1]").inner_text()
        checks.append(check_item("핀 제목 편집 → stale 배지", "#1" in stale_text and "바뀜" in stale_text, stale_text))
        fingerprints["after_pin_edit"] = first_fingerprint(state["db"], project_id)
        checks.append(check_item("stale 동안 fingerprint는 이전 기준 유지", fingerprints["after_pin_edit"] == fingerprints["linked"], str(fingerprints)))
        shot = run_dir / "f2-stale.png"
        page.screenshot(path=str(shot), full_page=True)
        screenshots.append(str(shot))

        # 단계 5 — '확인 · 해제'는 배지를 없애고 기준 fingerprint를 새 핀으로 옮긴다.
        page.locator("[data-testid=stale-clear-1]").click()
        page.wait_for_timeout(650)
        checks.append(check_item("확인 · 해제 → 배지 소멸", page.locator("[data-testid=block-stale-1]").count() == 0))
        fingerprints["after_clear"] = first_fingerprint(state["db"], project_id)
        checks.append(check_item("해제 후 fingerprint 변화", bool(fingerprints["after_clear"]) and fingerprints["after_clear"] != fingerprints["linked"], str(fingerprints)))
        shot = run_dir / "f2-cleared.png"
        page.screenshot(path=str(shot), full_page=True)
        screenshots.append(str(shot))

    blocks = block_rows(state["db"], project_id)
    ops = op_rows(state["db"])
    write_json(run_dir / "f2-sqlite-blocks.json", {"blocks": blocks, "fingerprints": fingerprints})
    write_json(run_dir / "f2-op-log.json", ops)
    block_ids = {row["id"] for row in blocks}
    stale_clear_ops = [row for row in ops if row["kind"] == "block.stale.clear" and row["target"] in block_ids]
    checks.append(check_item("op_log block.stale.clear 1행(현재 프로젝트 문단)", len(stale_clear_ops) == 1, str(stale_clear_ops)))
    checks.append(check_item("브라우저 콘솔 오류 0건", console_errors == [], " | ".join(console_errors[:4])))

    return feature_result(
        run_dir,
        "f2",
        checks,
        {
            "project_id": project_id,
            "sqlite_path": str(run_dir / "f2-sqlite-blocks.json"),
            "op_log_path": str(run_dir / "f2-op-log.json"),
            "screenshots": screenshots,
            "fingerprints": fingerprints,
        },
    )
