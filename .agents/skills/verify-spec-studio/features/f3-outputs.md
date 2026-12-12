# f3 — 출력 3종

## 사용자 경로

`샘플 화면` → 핀 2개 생성 → `출력 3종` → `오버레이 PNG`/`정적 HTML`/`QA CSV` 탭 → 각 탭에서 `이 파일 내려받기`.

## 조작 레시피

1. **단계 1 — 샘플 화면과 출력 대상 핀 2개.** 새 프로젝트의 샘플 화면에 `기능`과 `예외` 핀을 하나씩 만든다.
2. **단계 2 — 출력 탭을 열고 오버레이 PNG를 내려받는다.** `출력 3종`을 열고 각 탭의 미리보기가 준비된 뒤 `이 파일 내려받기`를 누른다. 같은 방식으로 정적 HTML과 QA CSV도 내려받는다.
3. **단계 3 — 정적 HTML을 실제 브라우저로 열어 외부 네트워크 요청 수를 센다.** 내려받은 HTML을 file URL로 열고 HTTP(S) 요청을 카운트한다.

## 성공 증거

- `spec-studio-scr-110-overlay.png`가 존재하고 PNG 시그니처와 `1200×800` 치수를 가진다.
- `spec-studio-scr-110.html`을 연 동안 외부 HTTP(S) 요청이 0건이다.
- `spec-studio-scr-110-qa.csv`는 UTF-8 BOM, CRLF, 9열을 가지고 데이터 행 수가 live 핀 수와 같다.
- `f3-downloads/` 아래 실제 파일 3개, `f3-file-validation.json`, `f3-api-project.json`, `f3-output-modal.png`, `f3-result.json`.

## 주의점

- `전달 패키지 (6종)`와 Confluence 발행은 이 feature의 범위가 아니다. 기존 E1/W3 하니스가 담당한다.
- 다운로드 파일명은 화면 코드 `SCR-110`에서 온다. 코드가 바뀌면 파일명 기대값도 함께 바꿔야 한다.
