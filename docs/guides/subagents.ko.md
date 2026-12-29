# SubAgent 위임

[문서 홈](../README.ko.md) · [English](subagents.md)

TAPL은 실행 manifest를 조율하며 호스트/root runtime이 SubAgent를 생성하고 관리합니다. 실행할 TASK는 의존성이 완료되고 파일·디렉터리 소유 범위가 겹치지 않아야 합니다. 순차 작업, 공유 상태, TASK 사이의 결정은 root가 맡습니다. strategy와 profile은 판단을 돕는 선호이며 위임을 강제하지 않습니다.

같은 선택 설정 파일에서 Codex는 `[subagents]`, Claude Code는 `[clients.claude-code.subagents]`를 사용합니다. 아래 예제는 Codex 키를 사용합니다. Claude는 native `Agent`와 호스트별 모델·effort 선택을 사용합니다. [Claude Code 모델과 실행](../getting-started/claude-code.ko.md#모델과-agent-실행)

Claude Code에서 관찰한 alias의 `[]`는 `Agent.effort`를 생략한다는 뜻입니다. 확인받은 `models.inherit = []` 선택은 `Agent.model`과 `Agent.effort`를 모두 생략하며 `inherit`는 `available_models`에서 제외합니다. 관찰한 호스트 기능을 확인하고 선택 제약을 기록하며 상속을 검증된 모델·effort 조합처럼 취급하지 않습니다. Claude dispatch 메타데이터의 미지정 effort에는 `reasoning_effort=""`를 사용합니다.

## 최초 설정

Codex에서 위임을 켜고 설정을 완료하면 **이번 대화와 이후 대화에서 적합한 작업을 위임해 달라는 요청**으로 저장됩니다. 대화마다 다시 요청할 필요가 없습니다. 현재 요청에서 위임을 금지하거나 `subagents.enabled = false`로 끄면 이 요청은 적용되지 않습니다.

두 설정 `setup_complete`와 `enabled`가 모두 참이면 `UserPromptSubmit` 훅과 `tapl_get_next`가 Codex에 `tapl-subagents` 스킬을 읽도록 안내합니다. 처음 설정을 저장한 직후에도 같은 안내가 제공됩니다. Codex가 스킬을 로드하면 에이전트가 작업별로 위임 여부를 판단합니다. 스킬을 사용할 수 없거나 읽지 않은 경우 다른 명시적 위임 요청이 없으면 메인 에이전트가 처리합니다. 호스트 제한과 작업 실행 승인 절차는 그대로 적용됩니다.

```toml
[subagents]
# 첫 구체적인 TAPL 요청에서 사용자 선호를 묻습니다.
setup_complete = false
enabled = true
# strategy는 판단 bias이며 각 task를 agent가 평가합니다.
strategy = "aggressive"
preference = ""

[subagents.models]
# first-use setup이 현재 runtime에서 model을 기록합니다.
```

첫 번째 구체적인 TAPL 요청 시 agent는 현재 runtime이 제공하는 model ID와 reasoning
effort를 확인한 뒤 현재 세션의 도구 설명과 스키마를 보고 질문 도구를 골라 SubAgent 사용 여부와 preference를 묻습니다. 확인된 설정은 현재 적용되는
설정 파일에 저장되고 setup이 완료됩니다. 이 과정에서 TAPL은 provider API를
호출하거나 외부 model 목록을 포함하지 않습니다. `enabled = true`는 setup 완료 후에만
효력이 있습니다. Codex에서 runtime catalog를 확인할 수 없으면 setup은 pending으로 남고 work는
root agent가 처리합니다. Claude Code는 관찰한 기능과 catalog 제약을 명시하고 확인받은 상속 선택을 사용할 수 있습니다. 전체 live 목록 없이 `catalog_complete=true`로 주장하지 마세요. 답변을 받은 뒤 agent는 `tapl_configure_subagents`로 저장하며,
그 답변 자체가 user confirmation입니다. 명시적 model allowlist가 있거나
`enabled = false`인 기존 configuration은 완료 상태를 유지하고 user가 업데이트할 때까지
선택을 보존합니다. 새 model 설정은 user가 요청할 때에만 적용됩니다.

최초 설정이 끝나기 전에는 `tapl_get_next`의 전체 응답에서 `subagent_guidance`가 호스트별 설정 절차를 안내합니다.
캐시를 재사용한 응답과 쓰기 결과를 포함해 `configure-subagents` 권고에는 짧은 안내만 표시됩니다.
에이전트는 같은 질문을 반복하지 않고 사용자의 답변을 기다립니다.

최초 설정과 사용자가 요청한 선호 변경에서 에이전트는 우선순위와 제약을 간결한 영어로 요약해 `subagents.preference`에 저장하고 정확한 모델 ID를 보존합니다. 답변을 원문 그대로 복사하거나 밝히지 않은 선호를 추가하지 않으며 대화는 사용자 언어로 유지합니다. TAPL은 번역 서비스를 호출하지 않고 에이전트가 전달한 요약을 저장합니다. 기존 문구도 읽을 수 있고 모델 목록만 갱신하는 **유지** 선택은 해당 문구를 보존합니다. 저장 키는 [설정](configuration.ko.md)을 보세요.

사용자 답변 뒤에는 관찰한 런타임 모델 목록도 `subagents.available_models`에 저장하며 Claude Code에는 Claude 접두사를 사용합니다. Live 도구가 노출한 기능을 넘어 완전성을 주장하지 마세요.
일반 `tapl_get_next` 진입에서는 모델 목록 인자를 생략하고 저장된 선호를 사용합니다.
매 세션 시작마다 새 모델을 점검하지 않습니다. 위임 직전에는 요청한 선택이
현재 도구와 해당 클라이언트 허용 목록에 맞는지 확인하고, 가능한 선택이 없으면 메인에서 진행합니다. Claude에서 확인받은 상속은 호스트 제어 선택이며 catalog 모델이 아닙니다.
저장된 모델 목록은 현재 가용성의 근거로 사용하지 않습니다.

최초 설정이나 사용자가 요청한 설정 점검에서만
`tapl_get_next(available_models=..., catalog_complete=true)`로 전체 live 목록을 비교합니다.
선택 가능한 모델뿐 아니라 agent 역할에 고정된 모델도 포함해야 합니다. 목록은 전달했지만
완전성을 명시하지 않으면 `comparison_status="incomplete"`이며 변경 추론·설정 질문 없이 작업을 계속합니다.
목록 보완을 위한 재호출도 필요하지 않습니다. 완전한 비교는 `"compared"`, 기존 기준 목록이
없으면 `"no_baseline"`입니다. 완전한 빈 목록은 제거를 확인할 수 있지만 불완전·미전달
목록은 그렇지 않습니다. 확인된 추가·제거·effort 변경에는 설정 변경/유지를 제안하고 실제
답변 뒤에만 `tapl_configure_subagents`로 저장합니다. 유지를 선택하면 허용 목록은 그대로
두고 확인한 전체 목록을 갱신합니다. 기준 목록이 없는 기존 설정도 계속 사용할 수 있으며
설정 점검 시점에 기준을 기록합니다. 간결한 `model_changes` 응답은 변경된 모델별 실제 변경 전·후 effort 배열을 제공하며 [MCP 응답 계약](../reference/mcp.ko.md#진입조회설정)을 참고하세요.

## Profile과 모델 선택

설치 템플릿은 다음 model-neutral advisory profile을 안전 우선 순서로 포함합니다.

| Profile | 적용 task | Bias |
| --- | --- | --- |
| `high-risk-cross-cutting` | risk가 높고 범위가 넓거나 shared context·coordination이 큰 작업 | `avoid` |
| `deep-reasoning` | 복잡하거나 불확실하고 많은 context가 필요한 판단 | `neutral` |
| `general-implementation` | 일반적인 범위의 구현 작업 | `inherit` |
| `bounded-routine` | 작고 local하며 예측 가능하고 risk가 낮은 작업 | `prefer` |

`inherit`는 전역 strategy를 따르고, `prefer`는 위임, `neutral`은 방향성 없는 판단, `avoid`는 root 실행을 선호합니다. 모두 판단을 돕는 bias입니다.

기본 프로필 4개의 모델 후보는 최초 설정을 마쳐도 비어 있을 수 있습니다. 후보가 비었거나 모두 사용할 수 없으면 허용 목록과 현재 호스트가 모두 지원하는 모델·추론 수준에서 선택합니다. 선택할 조합이 없으면 메인 에이전트가 처리합니다.

명시적 `profiles = []`는 profile을 비활성화합니다. 비어 있지 않은 사용자
`subagents.profiles` 배열은 template profile을 완전히 대체하며 candidate는
`subagents.models`에 있어야 합니다.

설정이 완료되고 위임이 활성화되면 `tapl_get_next`는 승인된 선호·전략·활성 profile·model/reasoning allowlist를 실행 설정에 한 번만 전달합니다. 정책·지침은 공통 위임 규칙과 절차를 제공하며 저장된 runtime catalog는 생략합니다. 설정 저장 응답은 확인된 전체 설정과 현재 지침을 유지합니다. matching은 advisory입니다. agent는 모든 task 특성을 평가하고
가장 구체적인 profile을 우선하며 설정 순서는 동률일 때만 사용합니다. 필요한 경우 이유를
기록해 profile/candidate를 override하고, 사용할 수 없는 candidate는 건너뛰며, 필요하면
다른 allowlisted pair 또는 root로 fallback합니다. 설치된 `.tapl/config.toml`은 선택한
model과 preference를 기록하고 모든 runtime option의 type과 허용값을 주석으로 설명합니다.

예를 들어 아래 배열은 template profile을 하나의 model-neutral preference로 대체합니다.

```toml
[[subagents.profiles]]
name = "release-automation"
characteristics = "bounded deployment steps with a known rollback"
delegation_bias = "prefer"
candidates = []
```

## Strategy와 실행 경계

`strategy`는 위임 방향의 bias를 결정합니다.

- `aggressive`(기본값)는 task가 독립적이고 필요한 context가 충분히 전달되며 risk가
  관리 가능하고 parallel value나 root context 절감 효과가 클 때 위임을 선호합니다.
  context 공유나 coordination cost 때문에 root가 더 나으면 위임하지 않습니다.
- `balanced`는 같은 판단 기준을 방향성 없이 적용합니다.
- `conservative`는 root 실행을 선호하며 parallel value나 root context 절감 효과가
  context 전달, coordination, risk 비용을 명확히 넘어설 때만 위임합니다.

병렬 batch는 같은 PLAN, 같은 `parallel_group`, `execution_mode="parallel"`, `executor_kind="subagent"`인 TASK를 원자적 `tapl_dispatch_tasks`로 시작합니다. Root는 각 `SubAgent Model` 기록과 manifest를 확인한 뒤 소유 범위 안에서 하나씩 SubAgent를 생성하고, 반환된 정확한 `execution_id`로 완료·차단·건너뛰기를 정산합니다. Spawn 실패나 중단이 있으면 재시도 전에 batch를 복구하거나 취소하며 부분 batch를 남겨 새 batch로 우회하지 않습니다.

각 작업에 워크스페이스 아래의 상대 경로를 하나 이상 지정하세요. 빈 목록, `.`, 절대 경로, 상위 디렉터리로 벗어나는 경로와 다른 작업의 경로를 포함하는 범위는 거부됩니다. 새 배치마다 각 작업의 모델과 추론 수준을 설정의 허용 목록과 대조합니다. 호스트의 실제 가용성과 위임 권한은 루트가 확인합니다. 복구하면 이전 실행의 모델은 실행 이력에 남고 현재 작업의 선택값은 지워집니다. 새 배치에는 새 선택값과 실행 ID가 필요합니다.

저장되거나 실행 가능한 task에는 어떤 strategy에서도 execution approval, dependency
readiness, 배타적이고 겹치지 않는 `owned_paths`, 원자적 dispatch, 정확한 `execution_id`를
사용한 정산이 필요합니다. TAPL write와 task 간 결정은 root만 담당합니다.
dispatch는 runtime이 SubAgent를 spawn하기 전에 manifest의 model과 reasoning effort를
legacy `SubAgent Model` custom field에
기록합니다. bias를 바꾸려면 `strategy = "balanced"` 또는 `"conservative"`로, TAPL의
delegation guidance를 비활성화하려면 `enabled = false`로 설정하세요. 다른 source(예:
`AGENTS.md`)의 delegation instruction까지 제거하지는 않습니다.

유효 상세도가 `precise`이면(직접 지정하거나 Strict 모드의 `auto`로 결정되면) executable task의 lifecycle 전체에서 다음 canonical custom field로 결정을 기록합니다.

- `Task Profile`: 선택한 profile(또는 match 없음)과 match 이유를 기록합니다.
- `Task Characteristics`: independence, 필요한 context, risk, coordination cost,
  parallel value를 기록합니다.
- `Execution Decision`: root 또는 SubAgent, model/effort, rationale, profile/model
  override를 기록합니다. task 설계 시, dispatch 전, decision이 바뀐 settlement 후에
  생성하거나 갱신합니다.
- `User Notes`: 조건부 field입니다. standard field에 없는 durable user-relevant fact만
  간결한 category/content/impact entry로 기록합니다.

`normal`·`minimal`의 일반 root 작업은 advisory filler를 생략할 수 있습니다. 모델 선택이나 profile override에는 `Task Profile`, 관련 `Task Characteristics`, `Execution Decision`에 model·effort·이유를 유지하고 override를 설명합니다. [작성 상세도](authoring-detail.ko.md)를 참고하세요.

legacy `SubAgent Model`은 호환성을 위해 atomic dispatch에서 계속 기록하고 SubAgent가
실행되지 않으면 생략합니다. 설정은 preference input이며 실제 runtime 지원, safety gate,
기록된 decision이 최종 기준입니다.

실행 작업은 사용자가 승인한 범위를 따릅니다. 명시적인 수정·테스트·구현·검증 요청은 해당 작업의 실행 승인으로 인정되지만, 조사만 요청한 경우 수정까지 승인한 것은 아닙니다. 적용되는 승인과 실행 상태를 기록하며 이미 받은 승인을 다시 묻지 않습니다.

## 읽기 전용 탐색

범위가 정해진 읽기 전용 파일 탐색이나 조사는 계획 전후에 host SubAgent에 위임할 수
있으며, 이를 위해 task, batch, `owned_paths`를 별도로 만들 필요는 없습니다. workflow
mode 분류 전, 요청 자체로 충분하거나 이미 파악한 범위가 충분하면 scout를 생략합니다.
알려진 대상의 확인 한 번이면 충분할 때는 root가 조회합니다. 저장소의 대상, dependency,
검증 범위가 불명확하면 **자격을 충족하는 읽기 전용 SubAgent 하나**를 우선하며,
중첩 helper는 허용하지 않습니다. root는 요청과 기존 context로 위임 여부를 판단하며,
이를 결정하려고 전체 scout를 먼저 수행하지 않습니다.
이 TAPL 지침은 setup이 완료되고 위임이 활성화된 경우에 적용됩니다.
사용자 선호와 기존 strategy 및 profile을 따르며, Codex는 설정된 allowlist와
현재 runtime catalog에 모두 있는 model/effort 조합만 선택합니다. Claude Code는 자체 허용 목록과 관찰한 Agent 기능을 확인하며 위에서 설명한 확인받은 상속·effort 미지정 의미를 적용합니다.
setup이 pending이거나 위임이 비활성화되었거나 적절한 runtime candidate가 없으면
root가 조회합니다.

helper에게는 요청, 읽기·검색 범위, 남은 조회 한도, 응답 분량 제한, 제약, 중단 조건만 전달하며,
기본적으로 전체 대화 이력을 fork하지 않습니다. source, 설정, 테스트를 우선 살피고
생성 파일, dependency, minified 파일의 대량 출력을 피합니다. `file:line` 근거,
dependency, 필요한 검증, risk와 미확인 사항, 사용한 조회 횟수를 간결하게 보고합니다.

요청 분류 전에는 **root와 helper를 합쳐 대상을 좁힌 local 읽기 전용 조회를 최대 3회**까지
할 수 있습니다. root는 검색을 반복하지 않고 보고를 활용하며, 미해결 모순이나 필수 질문에만
남은 조회 한도를 씁니다. 실패해도 한도는 복구되지 않으며, 사용량이 보고되지 않으면
helper에게 배정한 한도를 모두 사용한 것으로 처리합니다. scout 중에는 root와 helper 모두
수정, 테스트 실행, 외부 조사, history 검색, TAPL 상태 변경을 할 수 없습니다. helper는
부수 효과가 있는 작업이나 workflow 기록 쓰기를 할 수 없으며, 최종 workflow mode 결정,
계획 수립, scout 이후 TAPL 상태 쓰기는 root만 담당합니다. 분류 후 조사는 해당 source와
history 규칙을 따릅니다. 저장되거나 실행 가능한 task에는 아래의 승인, dependency,
소유 범위, dispatch, 정산 요건이 그대로 적용되며, scout는 실행 승인을 우회하지 않습니다.
이는 새 설정이나 database field를 추가하지 않는 지침 정책이며, 지연 시간이나 전체 token
사용량 절감을 보장하지 않습니다.

## 설정 확인과 변경

```sh
taplctl config get subagents --json
taplctl config set subagents.strategy balanced
taplctl config set subagents.enabled false
```

위임이 발생하지 않으면 적용된 설정의 `setup_complete`, `enabled`, 모델 허용 목록과 기록된 판단을 확인하세요. Codex에서는 [설치 범위](../getting-started/integrations.ko.md#연결-범위-선택)에 맞는 `tapl-subagents`가 스킬 목록에서 활성화되어 있는지 확인하세요. 업데이트 직후 목록에 없으면 Codex를 재시작하세요. TAPL은 DB의 실행 상태를 조율하며 실제 에이전트 시작과 종료는 호스트가 담당합니다.

## 관련 페이지

[설정](configuration.ko.md) · [작성 상세도](authoring-detail.ko.md) · [워크플로](../concepts/workflow.ko.md) · [MCP 도구](../reference/mcp.ko.md)
