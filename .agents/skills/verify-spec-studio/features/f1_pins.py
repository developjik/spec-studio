"""f1 — 핀 찍기 · 번호 불변."""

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
    live_pin_numbers,
    playwright_page,
    prepare_sample_project,
    project_api,
    sqlite_rows,
    write_json,
)


def sql_pins(db: str, project_id: str) -> list[dict[str, Any]]:
    rows = sqlite_rows(
        db,
        "SELECT id, title, subtype, props, deleted_at FROM obj "
        "WHERE project_id=? AND kind='pin' ORDER BY CAST(json_extract(props,'$.number') AS INTEGER)",
        (project_id,),
    )
    out = []
    for row in rows:
        props = json.loads(row[3])
        out.append(
            {
                "id": row[0],
                "title": row[1],
                "type": row[2],
                "number": props.get("number"),
                "deleted_at": row[4],
                "tombstone": row[4] is not None,
            }
        )
    return out


def run(state: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    console_errors: list[str] = []
    screenshots: list[str] = []
    project_id = ""
    old_title = "취소 요청"
    new_title = "취소 요청 버튼"

    with playwright_page() as page:
        page.on(
            "console",
            lambda message: console_errors.append(message.text) if message.type == "error" else None,
        )
        page.on("pageerror", lambda error: console_errors.append(str(error)))

        # 단계 1 — 샘플 화면을 연다.
        project_id = prepare_sample_project(page, state["web_url"])
        checks.append(check_item("샘플 화면 로드", page.locator("[data-testid=stage]").count() == 1))

        # 단계 2 — 캔버스 클릭 두 번으로 #1·#2를 만든다.
        create_pin(page, 0.24, 0.34, "function", old_title, "배송 준비 중일 때만 활성")
        create_pin(page, 0.62, 0.55, "policy", "배송 시작 후 취소 불가", "사전조건: 배송 시작")
        page.wait_for_selector("[data-testid=pin-1]", timeout=5000)
        page.wait_for_selector("[data-testid=pin-2]", timeout=5000)
        checks.append(check_item("#1·#2 핀 생성", page.locator("[data-testid=pin-row-1]").count() == 1 and page.locator("[data-testid=pin-row-2]").count() == 1))

        # 단계 3 — #1 제목을 편집해도 번호는 그대로다.
        page.locator("[data-testid=pin-row-1]").click()
        page.locator("[data-testid=edit-title]").fill(new_title)
        page.locator("[data-testid=edit-save]").click()
        page.wait_for_timeout(450)
        row_one_text = page.locator("[data-testid=pin-row-1]").inner_text()
        checks.append(check_item("#1 제목 편집 후 번호 유지", new_title in row_one_text and page.locator("[data-testid=pin-1]").count() == 1, row_one_text))

        # 단계 4 — #2를 삭제하면 결번으로 남는다.
        page.locator("[data-testid=pin-delete-2]").click()
        page.wait_for_selector("[data-testid=gaps]", timeout=5000)
        gaps_text = page.locator("[data-testid=gaps]").inner_text()
        checks.append(check_item("#2 삭제 후 결번 표시", "#2" in gaps_text, gaps_text))

        # 단계 5 — 새 핀은 #2를 재사용하지 않고 #3을 받는다.
        create_pin(page, 0.76, 0.42, "exception", "재고 없음 안내", "재고 0이면 버튼 비활성")
        page.wait_for_selector("[data-testid=pin-3]", timeout=5000)
        next_text = page.locator("[data-testid=next-number]").inner_text()
        checks.append(check_item("새 핀 #3 · 다음 #4", page.locator("[data-testid=pin-row-3]").count() == 1 and "#4" in next_text, next_text))

        shot = run_dir / "f1-before-reload.png"
        page.screenshot(path=str(shot), full_page=True)
        screenshots.append(str(shot))

        # 단계 6 — 새로고침 후에도 같은 번호 집합과 결번이 유지된다.
        page.reload(wait_until="networkidle")
        page.wait_for_selector("[data-testid=daemon-status][data-status=connected]", timeout=20000)
        page.wait_for_selector("[data-testid=pin-1]", timeout=8000)
        page.wait_for_selector("[data-testid=pin-3]", timeout=8000)
        persisted = page.locator("[data-testid=gaps]").inner_text()
        checks.append(check_item("새로고침 후 #1·#3·결번 #2 유지", page.locator("[data-testid=pin-row-2]").count() == 0 and "#2" in persisted, persisted))
        shot = run_dir / "f1-after-reload.png"
        page.screenshot(path=str(shot), full_page=True)
        screenshots.append(str(shot))

    api_payload = project_api(state, project_id)
    write_json(run_dir / "f1-api-project.json", api_payload)
    numbers = live_pin_numbers(api_payload)
    checks.append(check_item("API GET /api/projects/:id 핀 번호 집합 [1,3]", numbers == [1, 3], str(numbers)))

    pins = sql_pins(state["db"], project_id)
    write_json(run_dir / "f1-sqlite-pins.json", pins)
    tombstones = [pin for pin in pins if pin["number"] == 2 and pin["tombstone"]]
    live_numbers = sorted(pin["number"] for pin in pins if not pin["tombstone"])
    checks.append(check_item("SQLite 읽기 전용 조회: #2 tombstone", len(tombstones) == 1, str(pins)))
    checks.append(check_item("SQLite live 번호 집합 [1,3]", live_numbers == [1, 3], str(live_numbers)))
    checks.append(check_item("브라우저 콘솔 오류 0건", console_errors == [], " | ".join(console_errors[:4])))

    return feature_result(
        run_dir,
        "f1",
        checks,
        {
            "project_id": project_id,
            "api_path": str(run_dir / "f1-api-project.json"),
            "sqlite_path": str(run_dir / "f1-sqlite-pins.json"),
            "screenshots": screenshots,
        },
    )
