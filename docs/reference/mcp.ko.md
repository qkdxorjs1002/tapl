# MCP 도구 참조

[문서 홈](../README.ko.md) · [English](mcp.md)

`tapl-mcp`는 MCP stdio로 워크플로 애플리케이션을 제공합니다. 이 페이지는 [`mcp_server.py`](../../tapl/taplctl/mcp_server.py)에 등록된 **Agent 도구 37개**와 별도의 [Viewer stdio 도구](#viewer-stdio)를 다룹니다. 정확한 입력 검증은 연결된 서버의 JSON schema가 기준입니다. 관리 명령은 [CLI](cli.ko.md)를 사용합니다.

Claude Code는 읽기를 포함해 모든 호출에 정확한 hook 소유자 `claude-code:<native-session-id>`가 필요합니다. 생략·원본 ID·다른 클라이언트 ID를 거부하며, 아래 legacy 생략 동작은 Codex에만 적용됩니다. 승인 source `request_user_input`은 호스트 질문 도구로 답을 확인했을 때 사용하는 TAPL 출처 값입니다. 호스트별 정책·모델 설정은 [Claude 가이드](../getting-started/claude-code.ko.md)를 참고하세요.

<a id="shared-daemon"></a>

## 공유 데몬

Agent는 stdio 연결마다 경량 `tapl-mcp` 프록시를 실행합니다. 초기화, 연결 확인, 도구 목록 조회는 패키지에 포함된 정보로 처리합니다. 첫 도구 호출에서 로컬 데몬에 연결하고, 실행 중인 데몬이 없으면 시작합니다. 같은 OS 사용자와 설치본을 쓰는 여러 작업 영역이 데몬을 공유합니다. 버전, Python 환경, `TAPL_MODEL_CACHE` 또는 `TAPL_SEARCHD_SOCKET` 경로 설정이 다르면 별도 데몬을 사용할 수 있습니다.

연결할 때 시작 폴더, 호스트, Agent 또는 Viewer 역할을 고정합니다. 각 호출에는 해당 작업 영역의 DB와 세션 규칙을 적용합니다. 한 연결을 닫아도 다른 작업 영역은 계속 사용할 수 있습니다. 데몬이 계속 실행 중이면 연결이 끊긴 작업 영역의 캐시를 10분 후 정리합니다. 마지막 연결이 닫힌 지 60초가 지나고 대기 중인 Viewer 연결, [자동 브라우저 Viewer](../guides/viewer.ko.md), 백그라운드 재색인 작업까지 끝나면 데몬이 종료됩니다. Hook은 이벤트마다 실행합니다.

Windows에서는 `tapl-mcp`를 실행한 계정의 보안 식별자(SID)를 확인합니다. 홈 디렉터리와 설치본이 같아도 계정이 다르면 별도 데몬을 사용합니다. 같은 계정에서 실행한 Agent와 Viewer는 여러 작업 영역에서 데몬 하나를 공유할 수 있습니다.

재부팅하거나 강제 종료한 뒤에는 평소처럼 다시 연결하세요. Windows·macOS·Linux에서 프록시는 데몬이 실행 잠금을 보유하는지 확인합니다. 잠금이 풀려 있으면 이전 연결 파일이 손상됐더라도 한 프로세스만 데몬을 시작하고 새 연결 정보를 기다립니다. 잠금 획득부터 기동과 연결 협상까지 총 8초의 대기 한도를 적용합니다. 도구 실행 시간에는 이 한도가 적용되지 않습니다.

Windows에서 SID를 확인할 수 없으면 데몬 탐색을 건너뜁니다. 데몬 전용 디렉터리 준비, `endpoint.json` 읽기 또는 `start.lock`·`server.lock` 열기 중 접근이 거부되면 해당 파일 작업만 최대 약 1초 동안 재시도합니다. 첫 연결에서 SID 조회에 실패하거나 파일 접근이 계속 거부되면 프록시가 같은 프로세스에서 독립 stdio 서버로 전환합니다. Agent는 이미 응답한 초기화 과정을 내부에서 복원하며 Viewer는 기존 Viewer 전용 도구로 연결합니다. 아직 전송하지 않은 요청만 한 번 처리합니다. 다음에 새 프로세스로 연결하면 다시 공유 데몬을 시도합니다.

이 복구는 다른 프로세스와의 잠금 경합, 데몬 인증 실패, 연결 후의 장애에는 적용하지 않습니다. 권한은 바꾸지 않습니다. [Windows 권한 확인](../guides/troubleshooting.ko.md#windows-start-lock)에서 진단과 수동 우회 방법을 확인하세요.

응답을 받기 전에 연결이 끊겼다면 쓰기를 반복하기 전에 현재 RUN을 확인하세요. 프록시는 이후 요청에서 재연결하며 도구 호출을 자동 재전송하지 않습니다. 독립 실행 방법은 [문제 해결](../guides/troubleshooting.ko.md)을 참고하세요.

## 공통 계약

Agent 연결에서는 읽기를 포함해 **모든 호출에 현재 호스트 hook `session_id`**를 전달합니다. 대부분의 schema에서 호환성을 위해 선택 인자로 표시합니다. Codex에서만 생략을 허용하며 이 경우 격리된 legacy 범위(`""`)를 선택합니다. Claude Code는 정확한 이름공간 소유자가 필요합니다. 식별자는 최대 256자이며 앞뒤 공백과 제어 문자를 허용하지 않습니다. `tapl_discard_run`은 legacy RUN의 `""`까지 포함해 소유자를 명시해야 합니다.

응답은 구조화된 객체입니다. 호스트가 코드 모드를 제공한다면 필요한 TAPL 도구를 정확한 이름으로 함께 탐색하고 전체 도구 목록은 출력하지 않습니다. `structuredContent`를 한 번 출력하고 필요할 때만 텍스트를 파싱해 대체합니다. 쓰기 응답은 현재 권고와 축약 검증을 제공합니다. 호스트 질문 권고는 `reason`을 제공하고 `tool`은 생략하므로 Agent가 현재 세션의 도구 설명과 스키마를 보고 선택합니다. 차단 오류는 모두 남깁니다. 생략한 경고 수는 `omitted_issue_count`로 알립니다.

런타임 상태·진입·context·검증과 해당 쓰기 응답은 선택한 세션의 `authoring_policy={configured,effective,workflow_mode}`를 제공합니다. `config.workflow.authoring_detail`은 기본 `auto`를 포함한 설정 선택값을 유지합니다. 자동 상세도는 Fast → `minimal`, Standard → `normal`, Strict → `precise`이며 활성 RUN이 없으면 `workflow_mode=null`과 `normal`을 사용합니다. 직접 지정한 수준은 고정됩니다. [작성 상세도](../guides/authoring-detail.ko.md)를 참고하세요.

PLAN ID는 `PLAN-001` 또는 legacy `SPEC-001`, TASK ID는 `TASK-001` 형태로 세 자리 이상의 숫자를 사용합니다. 작업의 `spec_id`는 해당 주제의 기존 계획을 가리킵니다. 구조화된 계획·작업 필드를 전달하면 애플리케이션이 병합하고 Markdown으로 렌더링합니다. 생략한 계획 필드는 유지합니다.

`custom_fields`는 검색 가능한 영속 메타데이터용 JSON 객체입니다. 키와 값 타입을 보존합니다. 기존 키는 병합하며 최상위 값 `null`은 해당 키를 삭제합니다. 유효 상세도가 `precise`이면(직접 지정하거나 Strict 모드의 `auto`로 결정되면) 모든 실행 작업에 아래 표준 객체를 사용합니다. `normal`·`minimal`의 일반 root 작업은 형식적인 판단 메타데이터를 생략할 수 있지만, 모델 선택·프로필 예외의 선택 근거와 표준 필드에 없는 지속적 사실은 기록합니다.

```json
{
  "Task Profile": {"name": "none", "match_reason": "적용할 권고 프로필이 없습니다."},
  "Task Characteristics": {
    "independence": "문서 파일 하나를 소유합니다.",
    "context": "현재 CLI 도움말입니다.",
    "risk": "되돌릴 수 있는 낮은 위험의 텍스트 변경입니다.",
    "coordination_cost": "작습니다.",
    "parallel_value": "동시 편집의 이점이 없습니다."
  },
  "Execution Decision": {
    "executor": "main",
    "delegation_reason": "범위가 작은 편집은 주 에이전트가 수행합니다.",
    "override": false
  }
}
```

모델을 선택하면 `Execution Decision`에 `model`, `reasoning_effort`, `model_reason`을 추가합니다. Dispatch는 manifest를 반환하기 전에 legacy `SubAgent Model`을 기록합니다. 메타데이터도 기록이므로 읽을 수 있는 문장으로 작성합니다. [기록](../concepts/records.ko.md)과 [SubAgent](../guides/subagents.ko.md)를 참고하세요.

## 진입·조회·설정

공통 `session_id`는 schema상 필수인 경우 외에는 표에서 생략하지만 Claude Code의 모든 호출에는 반드시 필요합니다.

| 도구 | 필수 인자 | 선택 인자와 동작 |
| --- | --- | --- |
| `tapl_get_next` | 없음 | `known_policy_revision`; 명시적 설정 확인용 `available_models`, `catalog_complete=false`. 정책·실행 설정·상태 요약·다음 행동을 반환합니다. |
| `tapl_get_status` | 없음 | 선택적 `source_db` (정확한 원본 파일명, 생략 시 로컬). `full=false`, `include_events=false`, `events_limit=12` (0–100). 조회·재개·복구용 상세이며 `full=true`는 구조화된 본문과 원문을 포함합니다. |
| `tapl_validate_state` | 없음 | 계획 상세, 작업 계약, 의존성, 실행 순서, 승인을 검증합니다. |
| `tapl_get_context` | 없음 | `event="Manual"`로 수명주기 지침을 선택합니다. |
| `tapl_configure_subagents` | `user_confirmed`, `enabled`, `strategy`, `models`, `available_models` | `preference=""`, `profiles`. 확인받은 설정을 적용 설정 경로에 저장하며 에이전트가 [영문 선호 요약](../guides/subagents.ko.md#최초-설정)을 전달합니다. `strategy`: `conservative`, `balanced`, `aggressive`. |

MCP 초기화는 짧은 진입 안내를 제공합니다. 단순하지 않거나 불확실한 작업을 시작하기 전에 `tapl_get_next`를 **한 번** 호출해 전체 `workflow_policy`, `subagent_guidance`, `config`를 유지합니다. SessionStart bootstrap과 hook 진입은 같은 호출을 공유합니다. 일반 진입에서는 모델 목록 인자를 생략합니다. `state_summary`에는 RUN 식별·분류, 결과 기록 여부, 작업·대기·배치 수, 실행 승인이 들어 있습니다. 부족한 상세나 조회 권고가 있을 때만 `tapl_get_status`를 사용합니다.

에이전트의 상태·이력 조회와 설정 읽기·저장은 `compact=true`가 기본입니다. Viewer는 기존 상세 응답을 유지합니다. `tapl_get_status`는 스키마 버전만 남기고 `tapl_get_run`과 함께 참조를 단계별 `reference_counts`로 집계합니다. 현재 RUN과 같은 단일 목록, 중복 요구사항, 표준 필드로 정확히 복원되는 생성 본문을 생략합니다. `tapl_get_status(full=true, compact=false)`로 설정·모델 진단·전체 참조와 렌더링한 본문을 확인할 수 있습니다. `tapl_validate_state`, `tapl_get_context`, `tapl_search_history`도 `compact=false`일 때 설정을 포함합니다. 쓰기 응답의 작업별 건수에서 빠진 상태는 0건입니다.

`config`에는 현재 실행에 필요한 설정만 포함합니다. 출처 경로·존재 여부, 해당 클라이언트 식별, `workflow.authoring_detail`, `behavior.profiles`, `recall.enabled`, 현재 SubAgent 설정 완료·활성화 상태를 제공합니다. 설정이 완료되고 위임이 활성화됐으면 승인된 선호·전략·모델/effort 허용 목록·프로필과 해당 Claude 선택 의미도 포함합니다. 비활성·설정 대기 상태에는 그 상태에 필요한 플래그·식별·지침만 반환합니다. 저장된 `available_models` 목록, 검색·Viewer 설정은 생략합니다. 실제 선택값과 선호는 구조화된 설정에 한 번만 두고 정책·지침은 공통 규칙과 절차를 제공합니다. 설정 상세도 선택 인자는 없습니다. 전체 관리 설정은 [사용자 설정](#사용자-설정), `taplctl config get`, `taplctl doctor`로 확인하세요.

`config.behavior`의 `profiles`는 적용하는 기능, `delivery`는 `adaptive` 또는 `full`, `expanded`는 전문을 보낸 기능, `versions`는 적용한 기능별 버전, `revision`은 hook과 공유하는 행동 지침 식별값입니다. `custom`이 있으면 개인 파일(`personal`)은 `active` 또는 `invalid`, 저장소 파일(`repository`)은 `approved`, `unapproved` 또는 `invalid`로 표시합니다. 사용자 지침 원문은 `workflow_policy`에만 들어갑니다. 같은 RUN과 모드에서 작업 유형이나 현재 상황에 따라 내장 지침이 바뀌면 쓰기 응답의 `behavior_update`가 달라진 모듈만 보냅니다. 전체 정책을 보존하고 `config.behavior.revision`이 `previous_revision`과 일치할 때만 `modules`의 해당 본문과 `expanded`, `revision`을 교체하세요. 변경된 문장을 모두 읽고 적용한 뒤 이전 `policy_revision`을 폐기합니다. 문맥이 불완전하거나 식별값이 다르거나 `policy_refresh_required`가 참이면 `known_policy_revision` 없이 다시 조회하세요. [설정과 지침 승인](../guides/configuration.ko.md#개인-및-저장소-지침)을 참고하세요.

`policy_revision`은 실제 전달한 정책·위임 지침·실행 설정과 `authoring_policy`의 정확한 내용을 나타냅니다. RUN 모드를 포함해 이 묶음이 바뀌면 revision이 달라지지만 전달된 출처 경로·존재 여부와 클라이언트 식별이 같고 무관한 검색·Viewer 설정이나 저장된 모델 목록만 바뀌면 유지합니다. 해당 revision의 전체 묶음이 현재 문맥에 남아 있을 때만 `known_policy_revision`을 전달합니다. 쓰기 응답에서 새 revision만 받았다고 전체 정책을 조회한 것은 아닙니다. 일치하면 바뀌지 않은 정책 필드를 생략하지만 상태·권고와 요청된 모델 목록 비교는 새로 반환합니다. 완전한 비교에서 모델 변경이 확인되면 선호 검토에 필요한 현재 묶음과 차이를 함께 다시 전달합니다. 모르는 revision이나 내용 변경 시 전체 실행 정책 묶음을 반환합니다. Codex `PostCompact` 이벤트가 기록되면 해당 세션의 이전 revision이 무효화됩니다. 새 세션, 문맥 압축 후, 내용 보존이 불확실할 때는 revision을 생략합니다. 상태 캐시나 승인 근거가 아닙니다.

사용자가 요청한 설정 비교에서는 고정 역할 모델까지 포함한 **현재 위임 도구의 전체 모델 목록**과 `catalog_complete=true`를 전달합니다. 검증된 빈 목록은 제거를 확인할 수 있습니다. 기본값 `false`에서는 전달된 목록을 불완전하게 취급하고(`comparison_status="incomplete"`) 변경을 추론하거나 재설정을 요청하지 않습니다. 부족한 live 항목을 저장 설정으로 채우지 마세요. 설정 확인은 실제 사용자 답변이나 정확한 변경 요청이어야 하며 시간 초과는 확인이 아닙니다. 모델은 provider API 목록이 아닌 현재 위임 도구가 노출한 값이어야 합니다. Claude Code는 확인받은 `models={inherit: []}` 선택도 지원하며 `available_models`에는 넣지 않습니다. Alias의 `[]`는 effort 미지정입니다. [Claude 모델 선택](../getting-started/claude-code.ko.md#모델과-agent-실행)을 참고하세요. 빈 `models`는 비활성일 때만 허용하며 `profiles=[]`는 권고 프로필을 끕니다.

`model_changes`는 `baseline_recorded`, `comparison_status`, `changed`, `changes`를 제공합니다. `changes`의 각 항목은 실제 effort 배열을 담은 `{model, before, after}`입니다. `null`은 해당 쪽에 모델이 없음을 뜻하며 `[]`는 Claude의 effort 미지정 의미를 유지합니다. 불완전한 입력에서는 변경을 추론하지 않습니다. 저장된 기준 목록이 없는 기존 설정에 완전한 목록을 전달하면 `"no_baseline"`이며 현재 목록을 추가된 모델로 취급하지 않습니다. 변경/유지 확인 절차는 [SubAgent 최초 설정](../guides/subagents.ko.md#최초-설정)을 참고하세요.

`tapl_configure_subagents` 성공 응답은 저장된 모델 목록을 포함한 확인된 `subagents` 설정 전체와 즉시 적용할 현재 지침을 반환합니다. 확인된 설정을 사용하기 위해서만 진입 조회를 반복할 필요는 없습니다.

Codex에서 설정을 완료하고 위임을 켜면 저장 응답과 `tapl_get_next`의 `subagent_guidance`가 [위임 스킬](../guides/subagents.ko.md#최초-설정)을 안내합니다. 스킬 본문은 Codex가 읽습니다.

분류 직전의 전체 정책을 유지한 경우 `tapl_summarize_run`에 `known_policy_revision`을 전달할 수 있습니다. 서버는 같은 세션과 압축 시점, 현재 설정으로 이전 정책을 재구성해 확인합니다. `policy_update.previous_revision`이 일치하면 `rules`를 역순으로 적용합니다. 기존 정책을 줄바꿈으로 나눈 뒤 0부터 세어 `start` 이상 `stop` 미만을 `lines`로 바꿉니다. `authoring_policy`와 함께 반환된 `behavior_update`까지 모두 반영한 후에만 새 `policy_revision`을 사용하세요. 일부가 누락되면 전체를 다시 조회합니다.

검증할 수 없거나 분할·후속 RUN 전환으로 재조회가 필요하면 `policy_refresh_required=true`와 `tapl_get_next` 권고를 따릅니다. 보관·폐기 후 후속 RUN이 없으면 다음 요청까지 조회를 미룹니다. 정책이 바뀌면 현재 PLAN·미완료 TASK의 근거를 새 엄격도에 맞게 보완합니다. 완료·보관 기록은 자동으로 다시 쓰지 않습니다. 필수 근거와 Strict typed 필드 경고는 [작성 상세도](../guides/authoring-detail.ko.md#선택-예시와-검증)를 참고하세요.

상태 검증은 트랜잭션상 일관된 스냅샷 하나를 사용합니다. 성공한 쓰기 응답의 권고를 바로 따르세요. 쓰기·읽기 전용 상태 조회·Stop hook 때문에 진입 호출을 반복할 필요는 없습니다. 실패·잘린 응답, 정책·문맥 유실, 다른 주체에 의한 워크플로 변경 가능성이 있으면 새로 읽습니다.

## 사용자 설정

`tapl_get_settings`는 현재 설정 경로·유효값·저장된 재정의·revision을 읽습니다. 읽기와 저장 응답에서 편집 필드와 기본값이 필요하면 `compact=false`를 지정합니다. 설정 조회는 워크플로 DB를 초기화하거나 변경하지 않습니다.

`supports_inherit=true`이면 `values`에 `"$inherit": ["viewer.language"]`를 포함해 개별 재정의를 제거할 수 있습니다. 같은 요청에서 해당 키에 값을 지정하지 마세요. `tapl_get_next.settings_upgrade`가 있으면 한 번 질문하고 사용자가 [프로필 전환 방식](../guides/configuration.ko.md#행동-지시-프로필)을 선택할 때까지 기다리세요. 제공된 revision과 함께 `values={"$upgrade":"follow"}` 또는 `add`, `keep` 중 하나만 보내고 `known_policy_revision` 없이 `tapl_get_next`를 다시 읽으세요.

`tapl_save_settings`는 canonical 편집 키를 사용하는 `values` 객체와 해당 문서의 `expected_revision`이 필수입니다. 사용자가 명시적으로 요청한 변경에만 사용하세요. 모델 맵과 프로필을 구조화된 값으로 함께 검증한 뒤 한 번에 원자적으로 기록합니다. 선택 인자 `reset_all=true`는 `values={}`와 사용자의 명시적 초기화 확인이 필요하며 무관한 내용과 카탈로그를 유지한 채 두 클라이언트의 지원 재정의를 제거합니다. 오래된 revision은 덮어쓰기 없이 실패합니다. 저장 응답이 유실되어도 자동 재시도하지 말고 먼저 다시 읽으세요. 임의 파일 경로 인자는 없습니다. 두 도구는 공통 클라이언트/세션 식별 규칙을 유지하며 선택 RUN·원본 소유권과 독립적입니다. [Viewer 설정](../guides/configuration.ko.md#viewer-설정)을 참고하세요.

저장이나 초기화로 설정이 바뀌면 현재 작업 공간의 시맨틱 색인을 백그라운드에서 갱신할 수 있습니다. 선택 응답 필드 `reindex`는 백그라운드 확인이 예약되면 `status="scheduled"`, 예약에 실패하면 `status="failed"`와 `error`를 반환합니다. 색인 상태는 `taplctl reindex --dry-run --json`으로 확인하세요. [검색 색인](../guides/search.ko.md#시맨틱-의존성과-색인)을 참고하세요.

## 이력과 메모리

검색·목록·회상은 작업 폴더의 여러 DB를 읽으며 결과의 `source_db`를 상세 조회와 `memory_uses`에도 전달해야 합니다. 다른 DB의 변경·삭제·RUN 폐기는 거절하며, 다른 DB 메모리 사용은 읽기 전용 skip으로 보고합니다. 같은 메모리 ID가 다른 DB에도 있으면 사용 기록에 원본을 명시해야 합니다. 원본별 읽기 실패는 `source_errors`에 표시합니다. [로컬 식별자와 공유 이력](../guides/storage.ko.md)을 참고하세요.

| 도구 | 필수 인자 | 선택 인자와 동작 |
| --- | --- | --- |
| `tapl_get_run` | `run_id` (1–256자) | 선택 `source_db`. 지정한 활성·아카이브 RUN, 항목, TASK 건수와 실행 메타데이터를 읽습니다. 같은 소유자의 새 RUN으로 따라가지 않습니다. `readonly`와 원본 정보를 포함합니다. |
| `tapl_list_records` | 없음 | `query=""` (0–500자), `scope="all"` 또는 `"run"`, 선택 `run_id`, `source_db`, `offset=0` (0–1,000,000), `limit=50` (1–50). RUN 범위는 정확한 RUN ID가 필요하고 전체 범위는 원본을 통합합니다. 제목·본문·고정 ID 문자열 결과, 전체 필터 건수, RUN별 건수와 원본 오류를 반환합니다. 기본값인 `compact=true`는 현재 페이지 또는 지정한 RUN만 `runs`에 남기고 `request_summary`를 160자로 제한하며 `result_summary`와 별도 `active_runs` 목록을 생략합니다. |
| `tapl_search_history` | `query` (1–500자) | `limit` (1–50, 생략 시 설정 기본값). 활성·아카이브 원본을 검색합니다. |
| `tapl_get_item` | `item_id` (양의 정수) | 선택적 `source_db` (정확한 원본 파일명, 생략 시 로컬). `compact=true`. 계획·작업·발견 사항을 읽습니다. 축약 모드는 표준 필드로 정확히 복원할 수 있는 생성 본문만 생략하며 사용자 지정·raw 본문과 발견 사항은 보존합니다. |
| `tapl_list_archives` | 없음 | `offset=0`, `limit=10` (1–100). 요약 160자와 `has_more`를 반환합니다. `compact=false`는 전체 행을 반환하며 `limit`을 생략하면 남은 모든 행을 읽습니다. |
| `tapl_get_archive` | `archive_id` | 선택적 `source_db` (정확한 원본 파일명, 생략 시 로컬). 문자열 형태의 숫자 ID 또는 안정된 slug. 항목과 `event_count`를 반환합니다. `include_events=true` 또는 `compact=false`로 이벤트를 읽습니다. |
| `tapl_recall` | 없음 | `query=""` (최대 500자), `limit=3` (1–50), `offset=0` (0 이상). 빈 쿼리는 목록 조회이며 캡처·강화하지 않습니다. |
| `tapl_list_memory_cues` | 없음 | `query=""` (최대 200자), `limit=20` (1–50), `offset=0` (0 이상), 선택적 정확한 `source_db`. 읽기 전용 표현·사용 건수 목록이며 기본값은 로컬 쓰기 DB입니다. 저장·키워드 수정 전에 같은 의미의 표현을 재사용합니다. |
| `tapl_merge_memory_cues` | `target_cue` (기존 표현, 1–80자), `cues` (흡수할 기존 표현 1–20개, 각 1–80자) | 선택적 정확한 `source_db` (생략 시 로컬). 로컬 쓰기 DB에서만 목록 정의·연결을 병합하고 기존 표현은 별칭으로 보존합니다. 별칭 입력은 대표 표현으로 해석하며 다른 DB는 거절합니다. 기억 내용·색인은 그대로 유지하고 반복 호출은 중복되지 않습니다. |
| `tapl_get_memory` | `memory_id` | 선택적 `source_db` (정확한 원본 파일명, 생략 시 로컬). 메모리와 원본을 반환하며 없거나 삭제된 메모리는 null입니다. |
| `tapl_use_references` | `expected_run_id`, `references`, `session_id` | 같은 대화 세션에서 이미 원문을 확인한 자료의 현재 RUN 사용을 기록합니다. 배치 1–50개이며 각 항목은 출처별 정확한 식별자와 공백 제거 후 1–500자의 `usage`를 가집니다. 전체 검증 후 반영하며 반복 호출은 중복되지 않고 기억 강화와 별개입니다. |
| `tapl_update_memory` | `memory_id`, `expected_revision` (양의 정수) | 선택적 `source_db` (정확한 원본 파일명, 생략 시 로컬). `note` (1–240자), `cue` (3–5개), `state` (`active` 또는 `superseded`). 명시적 사용자 요청이 필요합니다. |
| `tapl_delete_memory` | `memory_id`, `expected_revision` (양의 정수) | 선택적 `source_db` (정확한 원본 파일명, 생략 시 로컬). 명시적 사용자 요청이 필요하며 tombstone 처리해 회상·강화에서 제외합니다. |

목록 조회는 별칭도 검색하지만 대표 표현과 `usage_count`만 반환하며 별칭 배열은
포함하지 않습니다. 사용 건수는 대표 표현별로 삭제되지 않은 기억을 한 번씩 셉니다.
에이전트는 조회한 개념이 같음을 확인하면 저장·키워드 선택 작업 중 별도 재확인 없이
`tapl_merge_memory_cues`를 사용할 수 있습니다. 유사도 자동 병합은 하지 않습니다.
응답은 `target_cue`, `merged_cues`, `affected_memories`,
`status="merged"|"unchanged"`입니다. 이후 저장·키워드 수정은 별칭을 대표 표현으로
해석하고 중복되거나 고유 키워드가 3개 미만이면 거절합니다. 병합 범위와 예시는
[저장할 때 키워드 재사용](../guides/memory.ko.md#저장할-때-키워드-재사용)을 참고하세요.

`tapl_summarize_run`의 자동 회상은 상태·진단·원본 오류를 포함한 전체 `recall`
객체에 최종 3,600 UTF-8 바이트 상한을 한 번 적용합니다. 짧은 힌트도 노트 전체와
정확한 원본 포인터를 보존하며, 예산이나 적격성에 따라 3개보다 적게 반환할 수
있습니다. 수동 회상·상세 필드, 페이지네이션, Viewer 응답은 그대로 유지합니다.
질의 범위·후보 상한·진단은 [회상 기준과 한계](../guides/memory.ko.md#회상-기준과-한계)를 참고하세요.

Agent의 성공한 조회는 현재 소유 RUN의 마인드맵을 위해 기존 DB에 간결한 포인터를 기록할 수 있습니다. 기억을 캡처·강화하거나 다른 DB에 쓰지 않으며 Viewer 조회는 기록하지 않습니다. [Agent 조회 기록](../guides/memory.ko.md#agent-조회-기록)을 참고하세요.

`tapl_use_references`는 `session_id`를 명시해야 하며 빈 값이나 생략한 legacy 식별자는 지원하지 않습니다. 각 항목은 `kind`, 정확한 `source_db` 파일명, `usage`와 다음 대상 중 정확히 하나를 받습니다: `kind="memory", target_type="memory", memory_id`; `kind="history", target_type="item", item_id`(양의 정수); `kind="history", target_type="run", run_id`. 문자열 ID와 원본 이름은 1–256자입니다. 정의되지 않은 필드는 거절합니다. 제목과 출처 포인터는 호출자 입력이 아닌 실제 반환된 기억 노트·상세와 원문 조회 기록에서 가져옵니다. 완전한 회상 노트가 있으면 기억 상세를 다시 조회하지 않아도 되며, 정확한 원문에는 여전히 원문 확인 기록이 필요합니다.

예시의 ID와 `source_db`는 같은 hook 세션에서 이전 원문 조회가 반환한 정확한 값으로 바꾸세요:

```json
{
  "expected_run_id": "current-run-id",
  "session_id": "current-hook-session-id",
  "references": [
    {
      "kind": "history",
      "source_db": "tapl-source.db",
      "target_type": "item",
      "item_id": 123,
      "usage": "검증한 롤백 제약을 이번 구현 선택에 적용했다."
    },
    {
      "kind": "memory",
      "source_db": "tapl-source.db",
      "target_type": "memory",
      "memory_id": "memory-id",
      "usage": "원문 확인을 마친 인덱싱 교훈을 적용했다."
    }
  ]
}
```

배치 전체를 검증한 뒤 기록합니다. 응답은 입력 `index`와 `status="recorded"|"unchanged"`를 가진 간결한 `outcomes`, 요약 `counts`를 반환합니다. 반복 ID는 첫 사용 설명을 유지합니다. 기억의 일치하는 원문도 포함하되 기존 카드나 선을 중복하지 않으며, 고유 사용 ID 200개 상한에는 이 원문도 포함합니다. 진단 값은 `invalid_reference`, `session_required`, `stale_run`, `invalid_proof`, `reference_limit`이며 schema 오류는 application 처리 전에 거절될 수 있습니다. 근거가 없거나 폐기됐으면 빠진 기억 노트나 원문을 다시 확인해야 하며 사용 주장을 임의로 만들지 않습니다. 무관한 과거 조회는 가져오지 않습니다.

회상한 단서를 사용하기 전에 `tapl_get_item` 또는 `tapl_get_archive`로 원본 근거를 확인합니다. 메모리 revision 충돌은 새 내용을 검토한 뒤 재시도해야 합니다. `recall.enabled=false`는 자동 회상·캡처·검토·강화를 끄지만 수동 조회는 유지합니다. 순위와 관리 절차는 [연상 메모리](../guides/memory.ko.md)를 보세요.

## RUN·계획·발견 사항·승인

브라우저 Viewer가 준비되면 성공한 `tapl_summarize_run` 응답에 RUN 분류 안내용 `viewer_url`이 포함됩니다. 반환된 주소 그대로 [로컬 Viewer 링크](../guides/viewer.ko.md#워크스페이스-열기)에 사용합니다. Viewer를 사용할 수 없는 경우에도 RUN은 기록할 수 있습니다.

| 도구 | 필수 인자 | 선택 인자와 동작 |
| --- | --- | --- |
| `tapl_summarize_run` | `summary` (1–2000자), `work_type`, `workflow_mode` | `known_policy_revision`(정책을 온전히 유지한 경우), `recall_query` (최대 500자, 핵심 용어 3–8개 권장). 생략하거나 비어 있으면 요약의 앞 토큰을 최대 8개 사용합니다. RUN당 한 번 관련 자동 힌트를 최대 3개 제공합니다. |
| `tapl_split_run` | `requests` (객체 2–20개) | 객체마다 `key`, `summary`, `work_type`, `workflow_mode`, 선택 `depends_on=[]`가 있으며 앞선 키만 참조합니다. 계획 전 명시적으로 분리한 RUN 수명주기에 사용합니다. |
| `tapl_apply_plan` | schema상 없음 | `requirements`, `change`, `inherit_from`, `plan_id="PLAN-001"`, `title`, `summary`, `objective`, `requirements_trace`, `selected_approach`, `affected_files`, `execution_order`, `risks`, `validation`, `approval_needs`, `notes`, `custom_fields`, `status`. 워크플로 검증에는 충분한 계획이 필요합니다. |
| `tapl_add_finding` | `title` | `source=""`, `finding=""`, `impact=""`, `related_ids=""`. 판단에 필요한 근거와 출처를 기록합니다. |
| `tapl_approve_execution` | `prompt` | `source="explicit_user"` 또는 `"request_user_input"`. `request_user_input`은 질문 전에 받은 `approval_scope`를 전달합니다. |
| `tapl_reject_execution` | `prompt` | 같은 `source` 값. 명시적 거절을 보존합니다. |
| `tapl_finish_run` | `result`, `expected_run_id` | `memory_candidates`, `memory_uses`, `memory_review`. 아래 완료 절차 참고. |
| `tapl_finish_archive` | `expected_run_id`, `slug` (1–120자) | `summary=""` (최대 2000자). 작업·배치 정리와 완료 검토 후 호출합니다. |
| `tapl_discard_run` | `run_id`, `confirmed`, `confirmation_run_id`, `session_id` | 선택적 `source_db` (정확한 원본 파일명, 생략 시 로컬). 모두 필수이며 아래 확인된 폐기 참고. |

`work_type`: `answer`, `investigation`, `analysis`, `planning`, `implementation`, `mixed`. `workflow_mode`: `fast`, `standard`, `strict`. TAPL이 `record_mode`를 계산합니다. Fast의 비영속 답변·조사·분석·계획만 lightweight가 될 수 있으며 영속 작업과 Standard/Strict 작업은 계획·작업을 사용합니다. 다른 주제는 보통 RUN을 나누지 않고 하나의 RUN 안에서 별도 PLAN을 만듭니다.

`tapl_split_run`의 키는 1–100자이며 영문·숫자로 시작하고 이후 영문·숫자·`.`·`_`·`-`를 허용합니다. 뒤의 키를 의존 대상으로 지정할 수 없습니다. 하나의 결과에 대한 요구 사항은 같은 주제 계획에 유지합니다.

대화에서 사용자의 지시와 범위가 분명하면 계획을 확정한 뒤 `source="explicit_user"`와 승인 범위를 담은 `prompt`로 `tapl_approve_execution`을 호출합니다. 예를 들어 특정 배포를 논의하다가 ‘배포해줘’라고 하면 충분합니다. Agent는 승인을 기록하고 별도 재확인 없이 진행합니다.

실행 여부가 정해지지 않았으면 `tapl_get_next` 또는 쓰기 응답의 `state_summary.execution_confirmation`을 확인합니다. `finalize_plan`에서는 실행할 계획을 확정합니다. `awaiting_user`에서는 `scope`를 확보한 뒤 질문합니다. 자동 답변은 끕니다. 호스트 도구로 긍정 답변을 받으면 범위를 `prompt`에 요약하고 `source="request_user_input"`과 질문 전에 받은 `approval_scope`로 `tapl_approve_execution`을 호출합니다. TAPL은 현재 세션·RUN·계획에 해당하는 범위인지 확인합니다. 계획이 바뀌거나 실행이 거절되면 현재 범위에 대한 승인이 필요합니다. 전송 확인, 취소, 시간 초과 또는 미응답 시에는 실행을 보류합니다.

## 작업과 병렬 배치

| 도구 | 필수 인자 | 선택 인자와 동작 |
| --- | --- | --- |
| `tapl_create_task` | `task_id`, `title`, `spec_id`, `goal`, `action`, `verification` | `requirement_ids`, `requirement_role`, `execution_mode="sequential"`, `executor_kind="main"`, `parallel_group`, `owned_paths`, `depends_on`, `custom_fields`. Pending 작업 생성. |
| `tapl_start_task` | `task_id` | `custom_fields`. 의존성이 준비된 순차 작업 시작. |
| `tapl_dispatch_tasks` | `task_ids` (최소 2개), 새 배치마다 `execution_metadata` | `batch_id`, `failure_policy="continue"`. 원자적 병렬 dispatch 후 실행 manifest 반환. |
| `tapl_complete_task` | `task_id`, `verification`, `result` | `checks`, `execution_id`, `custom_fields`. 구현과 검증 후 완료. |
| `tapl_block_task` | `task_id`, `blocker`, `next_action` | `checks`, `execution_id`, `verification`, `custom_fields`. 구체적 차단 사유와 다음 행동 보존. |
| `tapl_skip_task` | `task_id`, `result` | `execution_id`, `custom_fields`. 의도적 제외 사유 기록. |
| `tapl_cancel_batch` | `batch_id`, `reason` | `block_tasks=true`; false이면 Pending으로 반환. 활성 실행 취소. |
| `tapl_recover_batch` | `batch_id`, `reason` | 중단된 활성 작업을 안전한 재시도를 위해 Pending으로 반환. |

작업 본문·검색 색인·시간·의존성은 함께 저장됩니다. 없는 작업을 참조하거나 순환 의존성을 만들면 전체 변경이 취소됩니다. `tapl_create_task`로 재설계할 수 있는 상태는 Pending과 Blocked입니다. 순차 작업은 앞선 작업을 마치고 시작하세요. Blocked 상태라면 원인을 해결한 뒤 `tapl_start_task`로 재개합니다. 완료하려면 현재 승인으로 시작한 In Progress 작업에 비어 있지 않은 검증 내용과 결과를 보내세요.

병렬 작업은 `execution_mode="parallel"`, `executor_kind="subagent"`, 같은 계획과 비어 있지 않은 `parallel_group`, 완료된 의존 작업, 겹치지 않는 독점 `owned_paths`, 실행 승인이 필요합니다. Root가 원자적으로 dispatch하고 기록된 `SubAgent Model`을 확인한 뒤 실제 에이전트를 생성합니다. `execution_metadata`는 작업 ID별 런타임 선택 객체이며 각 작업에 허용된 `model`/`reasoning_effort` 쌍과 선택 근거를 포함합니다. Claude Code의 미지정 effort는 `reasoning_effort=""`, 확인받은 호스트 제어 선택은 `model="inherit"`로 기록하고 해당 native Agent 인자는 생략합니다. TAPL 상태 쓰기는 root만 담당하며 각 작업은 manifest의 정확한 **`execution_id`**로 정리합니다. 중단·생성 실패 시 기존 배치를 복구하거나 취소한 뒤 재시도합니다. 안정된 `batch_id`는 같은 RUN·작업 집합의 멱등 재시도에 사용하며 다른 배치를 재사용하는 수단이 아닙니다.

시작 또는 dispatch에 성공한 뒤 실행과 검증에 들어갈 때 Agent가 단계별로 사용자 언어로 TASK 알림을 한 번씩 표시합니다. 같은 시작 또는 dispatch를 재시도해도 알림은 반복하지 않습니다.

### 요구사항별 검증과 후속 요청

기존 클라이언트는 새 필드를 생략해도 됩니다. 목록마다 한 번에 최대 200개를 보낼 수 있습니다.

- `tapl_apply_plan`의 `requirements`에는 PLAN 안에서 고유한 `id` (예: `REQ-1`), `text`, `required=true`, `verification_only=false`, `method=""`를 사용합니다. 방식을 지정하면 실제 검증 방식과 정확히 일치해야 합니다. TAPL이 이 목록으로 `requirements_trace`를 만듭니다. 기존 텍스트도 지원합니다. `REQ-1: 패널 열기`처럼 줄마다 고유한 ID를 붙이면 추적할 수 있습니다. 자유 서술만으로 통과를 추정하지 않습니다.
- `change` 없이 목록을 보내면 전체 기준으로 대조합니다. 빠진 ID는 유지하고 `omitted` 경고를 표시합니다. 스티어링은 변경분과 `change={run_id,id,kind,summary,exclude?}`를 함께 보냅니다. 같은 턴에서도 지시마다 고유한 변경 ID를 사용합니다. 같은 내용을 재전송해도 중복 적용하지 않습니다. 추가는 `add`, 정정은 `revise`, 대체·취소는 `replace` 또는 `cancel`과 함께 `exclude`에 대상 ID, `summary`에 사유를 적습니다. 문의는 `inquiry`, 최근 지시를 대조한 결과 범위가 그대로라면 `confirm`을 씁니다. 두 경우 모두 변경과 라우팅 필드만 보냅니다. 실행 승인은 별도로 기록합니다. `inherit_from={source_db,run_id,item_id}`로 보관된 PLAN의 기준을 새 PLAN에 가져올 수 있습니다. 원본과 비교한 뒤 진행하세요. 승인과 근거는 원래 RUN에 남습니다.
- `tapl_create_task`의 `requirement_ids`는 `spec_id`에 속한 현재 버전과 연결합니다. `requirement_role`은 `implement`, `verify`, `both` (기본값) 중에서 선택합니다. `planned_verification`에 최초 `verification`을 보존합니다. 완료·차단 시 `checks`에 ID마다 `id`, `status`, `evidence`와 선택 항목인 `method`, `environment`를 기록합니다. 상태는 `implemented`, `partial`, `passed`, `failed`, `not_run`입니다. 차단 직전 현재 승인으로 실행 중이던 작업의 개별 근거도 평가합니다. 시작하지 않은 작업이나 승인이 만료된 실행의 차단 기록, 실행 자격 정보가 없는 기존 차단 기록은 통과 근거로 쓸 수 없습니다. `eligible`은 평가 대상 여부를 나타내며 ID·버전·역할·방식도 일치해야 합니다. 검증 전용 작업은 구현 근거로 쓰지 않습니다. `verification_only` 기준은 검증 통과만 필요합니다. 구현이나 기준 버전이 바뀌면 다시 검증합니다.
- `state_summary.coverage`에 남은 기준과 경고를 각각 최대 4개 표시합니다. 최근 입력이 있으면 작업 생성 전에도 `review_input` 경고와 `guidance`가 표시됩니다. 메모 수정이나 기존 변경의 재전송으로는 해제되지 않습니다. 범위 변경이나 대조 결과를 기록하세요. 요약의 `pending_verification_tasks`에는 대기 중인 검증 작업이 최대 4개 표시됩니다. 적합한 작업은 기존 ID를 유지한 채 `tapl_create_task`로 갱신하세요. 상세 정보는 `tapl_get_status(full=true)` 또는 `tapl_get_item`에서 확인합니다. `tapl_finish_run`과 `tapl_finish_archive`는 집계가 있으면 원래 RUN의 결과를 반환합니다. 누락은 모든 모드에서 경고로 표시하며 보관 후에도 `tapl_get_archive`에서 조회할 수 있습니다.

## 순차 수명주기 예제

다음은 `taplctl config set workflow.authoring_detail precise`로 `precise`를 직접 선택한 MCP 호출 순서 개요이며 무조건 실행하는 셸 명령이나 스크립트가 아닙니다. `call(name, arguments)`는 호스트의 MCP 호출을 뜻합니다. `sid`는 실제 hook 식별자로 바꿉니다. 정책·관련 이력을 확인하고 중요한 설계 결정을 확인한 뒤 계획을 확정하세요. 실제 실행 승인이 있을 때만 승인을 기록하고 완료 필드에는 구체적 검증 근거를 넣습니다.

```javascript
const sid = "<hook session_id>";
const call = (name, args) => host.callTool(name, { ...args, session_id: sid });
await call("tapl_get_next", {});
const run = await call("tapl_summarize_run", {
  summary: "오래된 CLI 예제를 수정하고 문서를 검증합니다.",
  work_type: "implementation", workflow_mode: "standard"
});
// 분류 응답이 권고하면 전체 정책을 다시 조회합니다.
if (run.policy_refresh_required) await call("tapl_get_next", {});
await call("tapl_search_history", { query: "CLI documentation example" });
// 사용자가 계획을 확인한 뒤:
await call("tapl_apply_plan", {
  plan_id: "PLAN-001", title: "CLI 문서 수정", status: "Finalized",
  summary: "현재 명령 도움말에 예제를 맞춥니다.",
  objective: "독자가 문서의 명령을 실행할 수 있게 합니다.",
  requirements: [{ id: "REQ-001", text: "현재 명령과 양언어 예제 일치.", method: "cli-help" }],
  selected_approach: "해당 주제의 영문·국문 예제를 수정합니다.",
  affected_files: "docs/reference/cli.md; docs/reference/cli.ko.md",
  execution_order: "TASK-001 편집 후 TASK-002 검증.",
  risks: "복사한 예제가 오래될 수 있습니다.",
  validation: "명령 도움말, 번역, 링크, git diff --check를 확인합니다.",
  approval_needs: "저장소 편집 전 명시적 사용자 승인이 필요합니다."
});
// precise를 직접 선택한 이 예제에서는 실행 작업마다 앞의 표준 custom_fields를 포함합니다.
await call("tapl_create_task", {
  task_id: "TASK-001", title: "예제 갱신", spec_id: "PLAN-001",
  requirement_ids: ["REQ-001"], requirement_role: "implement",
  goal: "현재 CLI 인자를 사용합니다.", action: "양언어 예제를 편집합니다.",
  verification: "두 예제를 명령 도움말과 비교합니다.", custom_fields: metadata
});
await call("tapl_create_task", {
  task_id: "TASK-002", title: "문서 검증", spec_id: "PLAN-001",
  requirement_ids: ["REQ-001"], requirement_role: "verify",
  goal: "공개 안내의 일관성을 확인합니다.", action: "링크와 양언어 대응을 확인합니다.",
  verification: "링크 검사와 git diff --check를 실행합니다.",
  depends_on: ["TASK-001"], custom_fields: metadata
});
// 실제 실행 지시나 확인을 받은 뒤에만:
await call("tapl_approve_execution", {
  source: "explicit_user", prompt: "CLI 예제를 수정하고 검증해 주세요."
});
await call("tapl_start_task", { task_id: "TASK-001" });
// 승인된 편집과 검증을 수행한 뒤 완료:
await call("tapl_complete_task", {
  task_id: "TASK-001", verification: "양언어 예제가 현재 CLI 도움말과 일치합니다.",
  checks: [{ id: "REQ-001", status: "implemented", evidence: "양언어 예제 수정" }],
  result: "영문·국문 명령 예제를 갱신했습니다."
});
await call("tapl_start_task", { task_id: "TASK-002" });
// 선언한 검사를 수행한 뒤 완료:
await call("tapl_complete_task", {
  task_id: "TASK-002", verification: "링크·양언어 대응 확인 및 diff 검사 통과.",
  checks: [{ id: "REQ-001", status: "passed", evidence: "두 예제를 CLI 도움말과 대조", method: "cli-help" }],
  result: "문서 검증을 통과했습니다."
});
await call("tapl_finish_run", {
  result: "예제를 수정하고 검증했습니다.", expected_run_id: run.active_run.id,
  memory_review: { decision: "skip", reason: "원본 문서 외에 반복적으로 재사용할 교훈이 없습니다." }
});
// 반환된 메모리 검토를 확인하고 남은 실패를 먼저 해결합니다.
await call("tapl_finish_archive", {
  expected_run_id: run.active_run.id,
  slug: "2026-10-30-cli-example", summary: "CLI 예제를 현재 동작에 맞추고 검증했습니다."
});
```

`metadata`는 앞의 표준 객체, `host`는 도구의 구조화된 결과를 파싱해 반환하는 MCP 클라이언트 어댑터를 뜻합니다. 설명용 이름이며 TAPL이 export하는 API가 아닙니다. 쓰기 후에는 정기적인 상태·진입 폴링 없이 응답 권고를 사용합니다. 검증 상세가 필요하면 `tapl_validate_state`를 호출합니다. 계획 전용 작업은 사용자가 종료·아카이브를 명시적으로 선택할 때까지 활성 상태로 둡니다.

## 완료와 메모리 인자

`tapl_finish_run`은 검증한 결과를 저장하며 아카이브는 별도 호출입니다. 실행할 작업과 활성 배치를 모두 정리해야 합니다. 두 호출 모두 처음 작업한 RUN의 `expected_run_id`가 필수입니다. 메모리 설정과 무관합니다. 기존 클라이언트는 두 요청에 이 필드를 추가하고 MCP 서버를 다시 연결해 스키마를 갱신하세요. 재시도에도 원래 ID를 유지합니다. 이미 보관됐거나 다른 세션의 RUN이면 `stale_run`으로 거절됩니다. 원래 ID로 `tapl_get_run`을 조회해 결과를 확인하세요. 보관 응답의 `archive.run_id`와 `next_active_run.id`는 서로 다른 대상을 가리킵니다.

- `memory_candidates`: 최대 두 객체. `slot` (1 또는 2), `cue` (서로 다른 3–5개), `note` (1–240자), `source_run_id`, 선택적 양의 `source_item_id`, 선택적 `replaces_memory_id`를 가집니다. 반복 단서가 있고 향후 탐색을 줄이는 검증된 교훈만 캡처합니다. 후보가 있으면 capture로 간주합니다.
- `memory_uses`: 최대 50개. `memory_id`, 선택적 `source_db`, 양의 `revision`, Boolean `source_checked`, `usage` (1–500자)를 가집니다. 원본을 확인한 뒤 실제 사용한 경우만 넣습니다.
- `memory_review`: `{ "decision": "capture" | "skip", "reason": "..." }`. skip에는 1–240자의 사유가 필요합니다. 후보와 검토를 모두 생략하면 검토 대상 RUN은 `review_required`로 남습니다.

캡처가 실패해도 작업 결과는 보존합니다. 응답을 확인해 실패한 slot만 입력을 고쳐 한 번 재시도하고, 해결하지 못한 실패는 사유와 함께 명시적으로 skip한 뒤 아카이브합니다. [연상 메모리](../guides/memory.ko.md)를 참고하세요.

<a id="confirmed-discard"></a>

## 확인된 폐기

`tapl_discard_run`은 literal `confirmed=true`, 선택한 전체 `run_id`와 대소문자·공백까지 일치하는 `confirmation_run_id`, 명시적 소유 세션이 필요합니다. 선택한 RUN과 같은 소유자·split group의 모든 대기 RUN을 의존성 연결 여부와 무관하게 함께 처리합니다. 각 RUN은 정말 비어 있으면 삭제하고 보존할 기록이 있으면 강제 아카이브합니다. 활성 DB 실행·배치를 취소하며 다른 RUN을 시작하지 않습니다. 외부 에이전트 프로세스는 계속 실행됩니다. Viewer에서 실행하는 방법은 [RUN 폐기](../guides/viewer.ko.md#run-폐기)를 참고하세요.

<a id="viewer-stdio"></a>

## Viewer 전용 stdio

[VS Code 확장](../guides/vscode.ko.md)은 `TAPL_MCP_MODE=viewer`로 `tapl-mcp`를 실행하고 `tools/list`로 지원 여부를 확인합니다. 지원하는 데몬에는 직접 연결하고 구버전과는 stdio 연결을 유지합니다. Viewer 프로필은 이력과 메모리 조회, 워크스페이스 설정, 아래 Viewer 전용 도구를 제공합니다. Viewer 조회에는 hook 세션 ID가 필요하지 않습니다. Agent 호출에는 [공통 계약](#공통-계약)을 적용합니다.

| 도구 | 필수 인자 | 옵션과 동작 |
| --- | --- | --- |
| `tapl_viewer_get_bundle` | 없음 | `protocol`, `ctl_version`, 설치된 Viewer의 로컬 절대 경로 `asset_root`를 반환합니다. 확장은 프로토콜과 자산 파일을 확인한 뒤 로드합니다. |
| `tapl_viewer_dispatch` | `protocol`, `message` | 프로토콜 `1`과 Viewer 명령 객체를 받습니다. MCP 연결별로 워크스페이스를 고정합니다. 브라우저 전용 폴더 명령은 사용할 수 없습니다. 설정 변경과 RUN 폐기에는 기존 확인 요구 사항을 적용합니다. |
| `tapl_viewer_get_status` | 없음 | `run_id`와 `source_db`는 선택 인자입니다. `run_id`를 생략하면 워크스페이스 개요를 반환합니다. Viewer에서 RUN을 선택하면 정확한 RUN ID와 원본 파일명을 전달합니다. `full=true`로 설정하면 기록 본문을 포함합니다(기본값 `false`). 최근 이벤트 옵션은 `include_events`(기본값 `false`)와 `events_limit`(기본값 12, 범위 0–100)입니다. |
| `tapl_viewer_discard_run` | `source_db`, `run_id`, `target_session_id`, `confirmed`, `confirmation_run_id` | 정확한 로컬 원본 파일명, 활성 RUN ID, 저장된 소유자가 필요합니다. 기존 RUN의 소유자는 `""`일 수 있습니다. `confirmed=true`를 전달하고 `confirmation_run_id`에 정확한 전체 RUN ID를 넣습니다. |

## 가용성과 검증

연결 프로필에 따라 사용 가능한 도구가 달라집니다. 선택적 의미 검색 의존성은 도구 등록이 아닌 검색 실행에 영향을 줍니다. `searchd`는 Unix 전용입니다. 자동 회상을 꺼도 수동 메모리 조회는 유지합니다. 메모리 변경에는 여전히 명시적 사용자 요청과 현재 revision이 필요합니다. 구버전 서버 호환성은 [VS Code 기능 조건](../guides/vscode.ko.md#공유-viewer와-기능-조건)을 참고하세요.

Schema·세션·수명주기는 `tapl/tests`의 `test_mcp_native.py`, `test_session_mcp.py`, `test_application.py`, `test_context_optimization.py`, 메모리·폐기 테스트에서 검증합니다. [아키텍처](../development/architecture.ko.md), [기여와 검증](../development/contributing.ko.md), [워크플로](../concepts/workflow.ko.md)를 참고하세요.
