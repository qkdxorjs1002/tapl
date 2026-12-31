# 아키텍처

[문서 홈](../README.ko.md) · [English](architecture.md)

TAPL은 선택한 작업 영역의 `.tapl/tapl-{UUID}.db`에 워크플로 상태를 보관합니다. CLI 관리 명령, MCP 워크플로 도구, 호스트 수명주기 hook, Viewer는 Python 애플리케이션·DB 경계를 통해 로컬 상태를 사용합니다. 에이전트가 저장소 작업을 수행하고 TAPL은 그 전후의 워크플로를 기록·검증합니다.

`clients.py`는 컨텍스트별 호스트 식별과 소유자 검증을 담당합니다. `claude_install.py`는 Claude JSON 연결과 독립 갱신 표식을 관리하며 기존 Codex의 TOML·hook 경로는 유지합니다. Hook·MCP 진입부는 설정과 정책을 클라이언트별로 한정합니다. 공통 DB schema는 변경하지 않고 새 Claude 소유자에 예약 접두사를 사용합니다. [Claude 연결 경계](../getting-started/claude-code.ko.md)를 참고하세요.

환경 식별자는 사용자 전역 `~/.tapl/installation_id`에 독립적으로 남습니다. DB 계층이 로컬 쓰기 경로와 기존 이름 이전을 담당하고, `history.py`가 여러 원본의 읽기 전용 조회와 `source_db` 전달을 담당합니다. 자세한 동작은 [저장과 공유 이력](../guides/storage.ko.md)을 참고하세요.

## 저장소 구성

| 위치 | 책임 |
| --- | --- |
| `tapl/taplctl/cli.py` | 설치·설정·진단·인덱싱·업데이트·로컬 서비스 명령. |
| `application.py` | 프로세스 내 워크플로 유스케이스, 호출별 연결, 구조화된 기록 병합, 쓰기 검증·응답. |
| `mcp_proxy.py`, `mcp_catalog.py` | 경량 stdio 프록시와 도구 목록 생성기. |
| `daemon_ipc.py`, `daemon.py`, `viewer_runtime.py` | 로컬 연결 인증, 중복 기동 방지, SDK 세션과 자동 Viewer 수명 관리. |
| `mcp_server.py`, `mcp_tools.py` | MCP schema·annotation, 세션 라우팅, 비동기 facade, 축약 응답. |
| `db.py`, `storage_core.py` | SQLite 연결과 소유권, 기록, 작업 의존성, 배치, 시간, 아카이브, FTS 및 공통 조회. |
| `schema.py`, `record_fields.py` | 초기화·마이그레이션과 저장·표시에 공통으로 쓰는 필드 정의. |
| `workflow_rules.py`, `execution_evidence.py`, `batch_selection.py` | 실행 가능 여부, 승인·시작 근거, 배치별 모델 선택. |
| `validation.py`, `recommendations.py` | 워크플로 계약 검증과 다음 행동 선택. |
| `clients.py` | 컨텍스트별 클라이언트 선택과 클라이언트 간 소유자 검증. |
| `behavior.py`, `behavior_runtime.py`, `custom_behavior.py` | 모듈·버전·요약 조합, 세션의 작업 분류 적용, 개인 지침과 경로·내용별 승인 확인. [전달 규칙](behavior-instructions.ko.md#기능별-전달-규칙) |
| `prompt.py`, `context.py`, `.codex/`, `.claude/` | 클라이언트별 정책·bootstrap 문구, 이벤트 지침, 설치용 hook 템플릿. |
| `hook_cli.py`, `hooks.py`, `sessions.py`, `session_workspace.py` | 클라이언트 수명주기 어댑터, 이벤트 검사, 대화 식별자 범위, Codex 작업 영역 메타데이터 해석. |
| `config.py`, `config_editor.py` | 적용 설정과 검증된 설정 수정. |
| `embeddings.py`, `searchd.py` | 선택적 의미 검색과 Unix 소켓 임베딩 데몬. |
| `recall.py`, `memory_search.py` | 연상 메모리·원본 연결·revision·검토·캡처·검색. |
| `viewer.py`, `_viewer/` | 브라우저 HTTP 어댑터와 컴파일한 공유 UI. |
| `install.py`, `claude_install.py`, `updater.py`, `uninstall.py`, `command_runtime.py` | 클라이언트 연결 수명주기와 플랫폼 명령·stdio 처리. |
| `vscode-extension/src/` | VS Code 워크스페이스·MCP 어댑터와 공유 React webview. |
| `tapl/tests/`, `vscode-extension/tests/`, `.github/` | 회귀 검증과 빌드·릴리스 자동화. |

접두 경로가 없는 Python 파일은 `tapl/taplctl/` 아래에 있습니다. Python 패키지는 `taplctl`, `tapl-mcp`, `tapl-hook` 진입점을 선언합니다. 공개 인터페이스는 [CLI](../reference/cli.ko.md)와 [MCP](../reference/mcp.ko.md)를 보세요.

## 애플리케이션과 저장 흐름

```mermaid
flowchart LR
  Agent[Codex / Claude Code] --> Proxy[tapl-mcp stdio]
  Proxy --> MCP[공유 데몬]
  Agent --> Hook[수명주기 hook]
  MCP --> App[WorkflowApplication]
  Browser[브라우저] --> HTTP[자동 Viewer] --> MCP
  Browser --> Manual[CLI 또는 Homebrew Viewer] --> App
  Editor[VS Code] -->|Viewer 전용 연결| MCP
  App --> DB[(워크스페이스 SQLite)]
  Hook --> DB
  CLI[관리 CLI] --> DB
```

[공유 데몬](../reference/mcp.ko.md#shared-daemon)은 작업 폴더의 절대 경로와 호스트·역할 조합별로 MCP 애플리케이션을 재사용합니다. 각 연결은 독립된 SDK 세션을 갖습니다. `WorkflowApplication`은 공개 호출마다 SQLite 연결을 열고 닫습니다. 자동 Viewer의 HTTP 요청은 같은 프로세스에서 처리합니다.

실행 정보는 사용자 홈의 `.tapl/run/` 아래 설치별 디렉터리에 저장합니다. Unix 소켓 경로가 너무 길면 `/tmp` 아래의 사용자 전용 디렉터리를 사용합니다. Windows에서는 프록시와 데몬이 디렉터리 해시를 계산할 때 프로세스 토큰의 사용자 SID를 포함합니다. 같은 `USERPROFILE`을 상속한 계정도 `start.lock`, `server.lock`, `endpoint.json`을 따로 사용합니다. 클라이언트는 Windows에서 임시 루프백 포트에 연결해 서버를 확인합니다. [VS Code](../guides/vscode.ko.md) 연결에는 유효 기간이 15초이고 해당 작업 영역의 Viewer 역할만 허용하는 일회용 티켓을 발급합니다.

프록시는 `start.lock`을 보유한 상태에서 운영체제의 `server.lock` 잠금을 확인하고 연결 정보 게시를 기다립니다. 새 서버는 실행 중에 `server.lock`을 보유하고 기동 프로세스가 지정한 식별자를 `endpoint.json`에 원자적으로 게시합니다. PID나 포트가 재사용돼도 이전 연결 정보를 새 서버의 것으로 오인하지 않습니다. Unix에서는 데몬이 `mcp.sock`의 유형과 소유자, 수신 여부를 확인한 뒤 사용이 끝난 소켓만 정리합니다. 두 통신 방식 모두 인증 정보를 보내기 전에 서버를 검증합니다.

도구 스키마, 설명, 초기화 정보나 MCP SDK 버전이 바뀌면 `tapl/`에서 `python -m taplctl.mcp_catalog`로 `mcp_catalog.json`을 다시 생성합니다. `tests/test_shared_daemon.py`에서 설치된 SDK와 목록이 일치하는지 검사합니다.

일반 쓰기는 워크스페이스·세션을 정하고 필요한 활성 RUN·실행 승인을 확인한 뒤 구조화된 필드를 병합합니다. 원자적 DB 변경 후 현재 다음 행동을 반환합니다. 계획·작업 Markdown은 표준 필드와 사용자 메타데이터로 생성하며 기록 변경 시 검색 텍스트를 갱신합니다. 모델·출처가 제공한 텍스트는 데이터이며 워크플로 정책을 대신하지 않습니다.

SQLite는 외래 키, WAL, busy timeout을 사용합니다. 소유권에 민감한 생성·dispatch·정리·복구·폐기는 트랜잭션 경계를 사용하고 dispatch는 `BEGIN IMMEDIATE`로 부분 배치를 방지합니다. `status_payload`는 일관된 스냅샷 하나를 읽으며 검증·권고도 서로 다른 조회를 모으지 않고 그 스냅샷을 사용합니다.

현재 버전의 WAL DB를 열 때는 마이그레이션 쓰기를 생략합니다. 작업 저장은 쓰기 잠금을 확보한 뒤 상태 전이를 검사합니다. MCP 권고와 hook도 같은 작업 준비 조건을 사용합니다. 설정은 `config_lock.py`가 POSIX 디렉터리 잠금 또는 Windows 뮤텍스로 보호합니다.

Schema는 RUN, 공통 항목, 계획·작업·발견 필드, 승인, 아카이브, 이벤트, 의존성, 실행 배치, 작업 실행, 시간, 임베딩 작업, 메모리를 저장합니다. FTS5는 기록 텍스트와 메모리 cue·note를 인덱싱합니다. 숫자 item ID는 저장된 항목을, 안정된 PLAN·TASK ID는 RUN 안의 항목을 가리킵니다. 아카이브는 이후 검색·조회할 근거를 보존합니다.

## 세션과 실행 소유권

DB는 선택한 작업 영역에 속하며 `find_repo_root`는 Git 상위를 탐색하지 않고 전달된 폴더나 현재 폴더만 해석합니다. Codex hook에서는 `session_workspace.py`가 대화 기록의 첫 세션 메타데이터 레코드를 검증해 선택한 작업 영역을 복원한 뒤 DB·설정·설치 갱신을 선택합니다. 메타데이터가 잘못됐거나 없으면 이벤트 `cwd`로 돌아갑니다. Claude hook·CLI·MCP 시작 폴더 선택은 기존 계약을 유지합니다. 명시적으로 선택한 하위 디렉터리 작업 영역은 독립된 이력을 가집니다. 검증과 fallback 범위는 [작업 영역 해석과 저장](../guides/storage.ko.md)을 참고하세요.

`sessions.py`는 hook `session_id`를 정규화하고 문맥 범위를 제공합니다. `clients.py`는 클라이언트 경계를 검증하고 `WorkflowConnection`은 연결별 소유자를 유지합니다. 고유 인덱스는 세션마다 활성 RUN을 하나만 허용합니다. Codex는 기존 소유자와 식별자 생략 시 legacy `""` 범위를 유지합니다. Claude Code는 읽기를 포함한 모든 Agent MCP 호출에 정확한 `claude-code:<native-session-id>` hook 소유자가 필요합니다. Viewer는 저장된 소유자 전체에서 원본 DB와 RUN ID로 RUN을 선택합니다. 확인된 폐기는 로컬 DB에서 그 원본 정보와 기록된 소유자를 검증합니다.

실행 소유권은 영속 배치·실행 기록과 정확한 `execution_id` 검사를 사용합니다. 이 토큰은 취소·복구 후 오래된 에이전트의 정리를 방지합니다. 시간 기반 lease는 아니며 별도 lease 데몬·heartbeat·자동 TTL 만료는 없습니다. Root는 dispatch 선택을 기록하고 에이전트를 생성하며 TAPL 상태 정리를 혼자 담당합니다. `owned_paths`와 완료된 의존성은 배치 계약이며 OS 파일 잠금은 아닙니다.

일반 완료는 결과 저장, 해당 메모리 검토 해결, 별도 아카이브 순서입니다. 확인된 Viewer 폐기는 별도 원자적 경로로 보존할 기록을 남기고 정말 빈 RUN만 삭제하며 DB 실행을 취소합니다. 외부 프로세스는 유지합니다. [워크플로](../concepts/workflow.ko.md), [SubAgent](../guides/subagents.ko.md), [Viewer](../guides/viewer.ko.md)를 참고하세요.

## 정책 전달과 hook 경계

MCP 초기화는 짧은 bootstrap을 전달합니다. `tapl_get_next`는 일반 진입 한 번으로 권위 있는 정책·위임 지침·실행 설정과 최신 `state_summary`·권고를 제공합니다. 승인된 선택값은 구조화된 설정에 한 번만 전달하며 저장된 모델 목록과 검색·Viewer 관리 설정은 전체 설정 인터페이스에서 확인합니다. 단일 정책 revision은 실제 전달한 정책 묶음으로 계산하므로 전달된 출처와 클라이언트 식별이 같을 때 무관한 관리 설정 변경은 재전송을 요구하지 않습니다. 호출자가 전체 내용을 보존할 때만 일치하는 `known_policy_revision`으로 정책을 생략할 수 있습니다. 상태를 캐시하거나 승인을 대체하지 않습니다. 모델 목록 완전성 확인은 명시적 설정 작업입니다. 축약 item 응답도 복원할 수 없는 내용을 보존하며 축약 검증도 차단 오류를 모두 유지합니다. 정확한 인자와 내용 보존 규칙은 [MCP 진입 계약](../reference/mcp.ko.md#진입조회설정)에 있습니다.

Hook은 `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop`을 처리합니다. UserPromptSubmit은 세션 소유 RUN을 보장합니다. PreToolUse는 모든 도구 호출을 관찰해 바로 답한 것으로 처리할 자격을 해제하고, 영구 변경에는 계획·작업·승인을 검사합니다. PostToolUse는 외부 조사 후 판단에 필요한 발견 기록을 안내합니다. Stop은 미완료 작업·배치·검증·아카이브 가능 여부를 확인합니다. `observe`은 안내하고 `enforce`는 관련 경계를 차단할 수 있습니다. Hook은 이벤트를 기록하고 참조한 지침만 렌더링하며 설정을 캐시하지 않습니다. Stop 이벤트 때문에 진입 조회를 반복할 필요는 없습니다. [도구 없이 답한 턴](../concepts/workflow.ko.md#direct-answers)을 확인하면 하나의 쓰기 트랜잭션에서 임시 RUN을 정리하고 요청을 원문 없는 이벤트로 교체합니다.

Codex의 [중지 처리](../concepts/workflow.ko.md#interrupt-cleanup)는 `Interrupt` 수신 시 기존 로컬 DB만 엽니다. 주 세션의 최신 턴 확인, 빈 RUN 검사, 삭제와 이벤트 기록을 하나의 쓰기 트랜잭션으로 처리합니다. 훅 제한은 3초입니다.

Hook은 호스트 수명주기 경계이고 MCP는 구조화된 워크플로 인터페이스입니다. 둘 다 임의의 외부 에이전트를 종료하거나 OS 파일시스템 sandbox를 강제하지 않습니다. 호스트 권한 제어는 별도입니다.

Hook payload와 응답은 각 클라이언트의 계약을 따릅니다. Claude는 이벤트별 `additionalContext`, 쓰기 거부와 Stop 응답을 사용하며 helper 이벤트는 부모의 TAPL 소유자를 유지하고 root RUN을 시작하거나 종료하지 않습니다. 공통 워크플로 검사는 두 어댑터 뒤에서 동일하게 적용됩니다.

## 검색과 메모리 경계

BM25/전문 검색에는 선택적 의미 검색 의존성이 필요하지 않습니다. `embeddings.py`는 설정된 BM25·semantic·hybrid 검색을 지원하며 의미 검색을 사용할 수 없으면 fallback 사유와 함께 BM25를 반환할 수 있습니다. Semantic extra에는 ONNX Runtime, Tokenizers, NumPy, sqlite-vec가 있습니다. `searchd`는 Unix 소켓 뒤에 임베딩 모델을 유지하며 Windows에서는 사용할 수 없습니다. Windows도 로컬 의미 검색은 선택할 수 있습니다.

연상 메모리는 짧은 검증된 교훈, 구체적 단서, 원본 기록 링크를 보관합니다. 자동 회상·캡처·검토 제어와 수동 조회는 구분합니다. 메모리 편집은 `expected_revision`, 종료 시 메모리 처리는 활성 `expected_run_id`를 확인합니다. 원본 근거 검증은 에이전트가 담당합니다. [검색](../guides/search.ko.md)과 [연상 메모리](../guides/memory.ko.md)를 보세요.

명시적 참조 사용은 조회 관찰·기억 강화와 별개입니다. `tapl_use_references`는 활성 소유 RUN과 정확한 세션의 보존된 원문 조회 근거를 검증한 뒤 로컬 사용 상태 이벤트만 기록합니다. 출처별 키로 그래프 항목을 중복 제거합니다. 세션·이벤트 인덱스가 과거 근거 조회를 돕고 보존된 관찰을 순회할 수 있지만, 현재 RUN projection은 인덱스의 상태 이벤트 최대 3행과 참조 ID 200개로 제한합니다. 자세한 동작은 [Agent 조회 기록](../guides/memory.ko.md#agent-조회-기록)과 [MCP 사용 계약](../reference/mcp.ko.md#이력과-메모리)을 참고하세요.

## Viewer 경계와 검증

브라우저와 VS Code는 React 구성 요소, CSS, 프로토콜 타입을 공유합니다. 브라우저 HTTP는 origin·콘텐츠·워크스페이스를 검사합니다. VS Code 호스트는 워크스페이스별 MCP 클라이언트로 설치된 ctl의 번들을 찾고, webview 리소스의 범위를 해당 자산 폴더로 제한하며, 오래된 워크스페이스·화면 이동 결과를 거부합니다. webview는 네이티브 테마를 적용하고 같은 MCP 연결로 Viewer 명령을 전달합니다. 설치된 ctl이 지원하는 번들을 제공할 수 없으면 VSIX의 호환용 번들을 사용합니다. 메모리와 확인된 폐기는 서버가 지원할 때 제공하며 메모리 화면은 읽기 전용입니다.

공유 `src/webview/workbench/`는 화면 구조·원본을 포함한 이동·RUN별 설정·탐색 목록·RUN/TASK 화면·기록 검색을 맡습니다. `App.tsx`는 호스트 상태와 확인 후 RUN 폐기를 유지하며 `RecordDetail.tsx`·`MemoryView.tsx`·`SecondaryViews.tsx`가 읽기·보조 페이지를 구성합니다. `ValueTree.tsx`가 중첩 필드를 표시합니다. 브라우저 폴더 검증은 성공 후에만 식별자를 변경하며, 모달 아래의 페이지는 마운트 상태를 유지하므로 취소·잘못된 경로가 화면 문맥을 지우지 않습니다. 두 호스트는 읽기 전용 `tapl_get_run`·`tapl_list_records` 어댑터를 사용하며 목록은 페이지 분할 전 필터와 원본 오류를 제공합니다. 브라우저 내부 run/records 경로는 새 공개 CLI 명령이 아닙니다.

지도 모션은 문서 표시 상태와 `IntersectionObserver`의 뷰포트 교차 여부를 사용하며, 창 포커스로 렌더링·자동 추적을 제한하지 않습니다. 브라우저 revision 폴링도 문서 표시 상태를 따릅니다. VS Code 스냅샷 조회는 `WebviewPanel.visible`을 기준으로 하며 숨겨진 패널이 다시 표시되면 밀린 변경을 한 번의 갱신으로 모아 반영합니다. 호스트가 보고하는 이 신호들은 화면의 정확한 물리적 노출을 측정하지 않습니다. [Page Visibility API](https://developer.mozilla.org/en-US/docs/Web/API/Page_Visibility_API#concepts_and_usage)는 표시 여부와 포커스를, [VS Code API](https://code.visualstudio.com/api/references/vscode-api#WebviewPanel)는 패널 표시 여부와 활성 포커스를 구분합니다. `WindowState.active`는 표시 여부가 아닌 최근 입력 활동을 나타냅니다. 추적 대상 선택과 입력 규칙은 [Viewer 탐색](../guides/viewer.ko.md#viewer-탐색)을 참고하세요.

이 경계를 바꿀 때는 세션 격리, 트랜잭션 상태, 구조화된 schema, 정확한 실행 정리, 공유 UI 동작을 보존해야 합니다. `test_session_mcp.py`, `test_application.py`, `test_context_optimization.py`, `test_search.py`, 메모리·폐기 테스트와 확장 호스트 테스트가 계약을 다룹니다. 명령은 [기여와 검증](contributing.ko.md), 패키징 경계는 [릴리스](releases.ko.md)를 보세요.
