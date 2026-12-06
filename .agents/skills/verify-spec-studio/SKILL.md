---
name: verify-spec-studio
description: "Use when verifying the spec-studio web app locally: launch an isolated daemon/web instance, check its health, drive the three top user workflows, capture evidence, and clean up only that instance."
---

# verify-spec-studio

이 스킬은 **한 번 실제로 돌려 증명하기 전에는 초안**으로 취급한다. 또한 사용자의 실제 인스턴스 — `127.0.0.1:8787`, `.data/spec-studio.db`, `apps/web/dist` — 는 어떤 단계에서도 조작하지 않는다.

핵심 사실: 이 스킬이 띄우는 인스턴스는 임시 포트 + `.verify/runs/<run-id>/graph.db` + `.verify/web-dist` 만 사용한다. `doctor`는 상태 파일의 pid와 다른 프로세스가 포트를 듣고 있으면 `foreign_instance`로 보고하고 조작·cleanup을 거부한다.

## Launch

```bash
pnpm install --frozen-lockfile && pnpm daemon:build   # Node 22/24 사용 — Node 25는 dep:check 미지원
python3 .agents/skills/verify-spec-studio/verify.py bootstrap
python3 .agents/skills/verify-spec-studio/verify.py launch
```

- 앱 의존성과 데몬 빌드가 없으면 `doctor`가 `dependencies`·`daemon_build` 항목으로 `prerequisites_missing`을 보고한다.
- `bootstrap`은 `.verify/venv`를 만들고 `requirements.txt`의 Playwright를 설치한 뒤 chromium headless 실행까지 확인한다. 멱등이다.
- `launch`는 빈 포트 2개를 골라 데몬과 정적 웹 서버를 띄운다. 포트는 `.verify/ports.json`에 저장해 다음 실행에서 재사용하고, 점유돼 있으면 새 포트로 다시 빌드한다.
- 준비 신호: `GET /api/health`가 HTTP 200이고 `schemaVersion`이 상태 파일과 같으며, 웹 루트가 HTTP 200이다.
- 데몬 환경에서 `ANTHROPIC_API_KEY`와 `OPENAI_API_KEY`를 제거한다. AI 키는 입력하지 않는다.

## Doctor

```bash
python3 .agents/skills/verify-spec-studio/verify.py doctor --json
python3 .agents/skills/verify-spec-studio/verify.py status
```

| 상태 | 종료코드 | 의미 | 고정 방법 |
| --- | ---: | --- | --- |
| `healthy` | 0 | 고립 데몬·웹·DB·빌드가 상태 파일과 일치 | 없음 |
| `no_instance` | 1 | 검증 인스턴스가 없음. state가 없을 때 예약 포트가 점유돼 있으면 알림만 남긴다 | `launch` 실행(점유 포트는 건너뛰고 새 포트 선택) |
| `foreign_instance` | 2 | state가 있는데 포트 owner가 내 pid가 아님 | 그 프로세스를 수동 확인까지. 스킬은 조작하지 않음 |
| `degraded` | 3 | 웹/데몬 일부 다운, CORS 403, schemaVersion 불일치 | 사유를 보고 인스턴스를 정리한 뒤 `launch` |
| `prerequisites_missing` | 4 | node·pnpm·python3.11+·playwright·chromium·dependencies·daemon_build 부족 | JSON의 항목별 `fix` 한 줄 실행 |

## Drive

```bash
python3 .agents/skills/verify-spec-studio/verify.py drive f1
python3 .agents/skills/verify-spec-studio/verify.py drive f2
python3 .agents/skills/verify-spec-studio/verify.py drive f3
python3 .agents/skills/verify-spec-studio/verify.py drive all
```

브라우저 조작은 Playwright chromium headless다. 화면 좌표 대신 버튼 텍스트·역할과 저장소의 안정적인 automation hook을 사용한다. 각 기능의 사람용 절차와 주의점은 `features/` 아래 feature map을 따른다.

## Evidence

```bash
python3 .agents/skills/verify-spec-studio/verify.py snapshot --name final
python3 .agents/skills/verify-spec-studio/verify.py evidence --json
```

증거는 `.verify/runs/<run-id>/`에 남는다. 기능별 `f*-result.json`, 스크린샷, API/SQLite 덤프, 다운로드 파일, `daemon.log`, `web.log`, `web-build.log`를 지우지 않는다. `evidence`는 파일 목록과 비밀값 패턴 검사 결과를 `evidence-index.json`에 쓴다.

## Cleanup

```bash
python3 .agents/skills/verify-spec-studio/verify.py cleanup
```

`cleanup`은 `.verify/state.json`에 기록된 pid가 해당 포트의 owner인 경우에만 종료한다. pid가 다르거나 명령이 기대값(`daemon.mjs`, `http.server`)과 다르면 종료하지 않는다. 소유권이 확인된 pid는 SIGTERM 후 8초가 지나도 살아 있으면 소유권을 다시 확인한 뒤 SIGKILL로 에스컬레이션한다. 자기 프로세스가 남거나 종료를 거부한 경우 cleanup은 실패하고 state를 유지한다. 증거 디렉터리와 `.verify/venv`, `.verify/web-dist`, `.verify/ports.json`은 보존한다.

## Feature map

| id | 기능 | map | 검증 스크립트 |
| --- | --- | --- | --- |
| f1 | 핀 찍기 · 번호 불변 | `features/f1-pins.md` | `features/f1_pins.py` |
| f2 | 문서 문단 ↔ 핀 참조 · stale | `features/f2-doc-stale.md` | `features/f2_doc_stale.py` |
| f3 | 출력 3종 | `features/f3-outputs.md` | `features/f3_outputs.py` |

## Maintenance

앱이 바뀌면 먼저 `doctor`와 영향받는 feature를 재실행한다. 라벨이나 automation hook이 드리프트하면 feature map과 `.py`의 같은 이름 단계를 함께 고친다. 제품 결함을 문서나 선택자 우회로 숨기지 않는다. 성공 증거가 나오지 않으면 feature는 실패로 보고한다.
