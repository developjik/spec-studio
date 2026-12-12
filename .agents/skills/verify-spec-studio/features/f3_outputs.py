"""f3 — 출력 3종."""

from __future__ import annotations

import csv
import io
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
    write_json,
)


def png_size(path: Path) -> tuple[int, int] | None:
    data = path.read_bytes()
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def validate_csv(path: Path, expected_rows: int) -> dict[str, Any]:
    raw = path.read_bytes()
    result: dict[str, Any] = {
        "bom": raw.startswith(b"\xef\xbb\xbf"),
        "crlf": b"\r\n" in raw and raw.replace(b"\r\n", b"").find(b"\n") == -1,
        "columns": [],
        "data_rows": 0,
        "expected_rows": expected_rows,
    }
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    if rows and rows[-1] == []:
        rows = rows[:-1]
    result["columns"] = [len(row) for row in rows]
    result["data_rows"] = max(0, len(rows) - 1)
    result["nine_columns"] = bool(rows) and all(len(row) == 9 for row in rows)
    result["row_count_matches"] = result["data_rows"] == expected_rows
    return result


def run(state: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    console_errors: list[str] = []
    screenshots: list[str] = []
    downloads_dir = run_dir / "f3-downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    downloaded: dict[str, dict[str, Any]] = {}
    external_requests: list[str] = []
    project_id = ""

    with playwright_page() as page:
        page.on(
            "console",
            lambda message: console_errors.append(message.text) if message.type == "error" else None,
        )
        page.on("pageerror", lambda error: console_errors.append(str(error)))

        # 단계 1 — 샘플 화면과 출력 대상 핀 2개.
        project_id = prepare_sample_project(page, state["web_url"])
        create_pin(page, 0.24, 0.34, "function", "취소 요청", "배송 준비 중일 때만 활성")
        create_pin(page, 0.62, 0.55, "exception", "재고 없음 안내", "재고 0이면 버튼 비활성")
        page.wait_for_selector("[data-testid=pin-2]", timeout=5000)
        checks.append(check_item("출력 대상 핀 2개 생성", page.locator("[data-testid=pin-row-1]").count() == 1 and page.locator("[data-testid=pin-row-2]").count() == 1))

        # 단계 2 — 출력 탭을 열고 오버레이 PNG를 내려받는다.
        page.locator("[data-testid=open-outputs]").click()
        page.wait_for_selector("[data-testid=output-modal]", timeout=5000)
        page.wait_for_selector("[data-testid=output-overlay-preview]", timeout=15000)
        shot = run_dir / "f3-output-modal.png"
        page.screenshot(path=str(shot), full_page=True)
        screenshots.append(str(shot))

        specs = [
            ("overlay-png", "[data-testid=output-overlay-preview]"),
            ("spec-html", "[data-testid=output-html-preview]"),
            ("qa-csv", "[data-testid=output-csv-preview]"),
        ]
        for kind, ready_selector in specs:
            page.locator(f"[data-testid=output-tab-{kind}]").click()
            page.wait_for_selector(ready_selector, timeout=15000)
            with page.expect_download(timeout=20000) as download_wait:
                page.locator("[data-testid=output-download-active]").click()
            download = download_wait.value
            filename = download.suggested_filename
            target = downloads_dir / filename
            download.save_as(str(target))
            downloaded[kind] = {"path": str(target), "filename": filename, "bytes": target.stat().st_size if target.exists() else 0}
        checks.append(check_item("출력 3종 다운로드 파일 존재", all(item["bytes"] > 0 for item in downloaded.values()), json.dumps(downloaded, ensure_ascii=False)))

        # 단계 3 — 정적 HTML을 실제 브라우저로 열어 외부 네트워크 요청 수를 센다.
        html_path = Path(downloaded["spec-html"]["path"])
        probe = page.context.new_page()
        probe.on("request", lambda request: external_requests.append(request.url) if request.url.startswith(("http://", "https://")) else None)
        probe.goto(html_path.as_uri(), wait_until="networkidle")
        probe.close()

    api_payload = project_api(state, project_id)
    write_json(run_dir / "f3-api-project.json", api_payload)
    pin_count = len(live_pin_numbers(api_payload))

    png_path = Path(downloaded["overlay-png"]["path"])
    size = png_size(png_path)
    checks.append(check_item("PNG 시그니처·치수 1200×800", size == (1200, 800), str(size)))
    checks.append(check_item("정적 HTML 외부 요청 0건", external_requests == [], str(external_requests[:8])))

    csv_path = Path(downloaded["qa-csv"]["path"])
    csv_report = validate_csv(csv_path, pin_count)
    write_json(run_dir / "f3-file-validation.json", {"png_size": size, "html_external_requests": external_requests, "csv": csv_report, "downloads": downloaded})
    checks.append(check_item("CSV UTF-8 BOM", csv_report["bom"]))
    checks.append(check_item("CSV CRLF 줄바꿈", csv_report["crlf"]))
    checks.append(check_item("CSV 9열", csv_report["nine_columns"], str(csv_report["columns"])))
    checks.append(check_item("CSV 행 수 = 핀 수", csv_report["row_count_matches"], f"rows={csv_report['data_rows']}, pins={pin_count}"))
    checks.append(check_item("브라우저 콘솔 오류 0건", console_errors == [], " | ".join(console_errors[:4])))

    return feature_result(
        run_dir,
        "f3",
        checks,
        {
            "project_id": project_id,
            "downloads": downloaded,
            "validation_path": str(run_dir / "f3-file-validation.json"),
            "api_path": str(run_dir / "f3-api-project.json"),
            "screenshots": screenshots,
        },
    )
