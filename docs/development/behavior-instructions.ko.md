# 행동 지시 프로필

<a id="행동-지시-초안"></a>

[문서](../README.ko.md) · [English](behavior-instructions.md)

TAPL은 [기능별 지시 원문](../../prompts/behavior/README.md)을 조합해 에이전트에 전달합니다. `behavior.profiles`에서 10개 기능을 독립 선택하며, 우로보로스를 포함한 전체 선택이 기본값입니다. 설정·CLI·Viewer와 기존 단일 프로필 전환은 [설정 안내](../guides/configuration.ko.md#행동-지시-프로필)를 기준으로 합니다.

새 기능은 과거 Codex·Claude Code 포팅본의 행동을 책임별로 분리해 작성했습니다. [기능 대응표](../../prompts/behavior/feature-mapping.json)는 원문·패키지 사본·역할과 과거 근거를 연결합니다. [이전 CLI 대화 비교](../reference/benchmarks.ko.md#행동-프로필-비교)는 과거 단일 프로필 구현의 결과이며 새 조합이나 우로보로스의 일반적인 품질 향상을 입증하지 않습니다.

## 초안과 출처 추적

아래 세 포팅본은 과거 근거로 보존하며, 현재 런타임 선택은 기능 카탈로그를 사용합니다.

- [Codex 카탈로그 포팅본](../../prompts/behavior/codex61/prompt.md): 식별된 카탈로그의
  지시 필드에서 행동을 재작성했습니다.
- [Claude Code 초안](../../prompts/behavior/claude-code/prompt.md): 공식 배포본의
  선택된 정의에서 행동을 재작성했습니다.
- [통합 초안](../../prompts/behavior/combined.md): 두 포팅본과 요청된 의도 확인·
  자율 실행의 균형을 반영합니다.

각 출처 디렉터리의 `provenance.json`은 아티팩트·버전·정확한 해시·확보 범위와
한계를 기록합니다. `mapping.json`은 원문 위치와 유지·적응·제외 이유를
연결합니다. [초안 목차](../../prompts/behavior/README.md)에 형식과 통합본의 각
절에 대응되는 원문 매핑 ID가 있습니다. 영문 프롬프트를 기준 지시 자산으로
관리하며, 이 안내와 영문 대응 페이지는 같은 동작과 경계를 설명합니다.

## 원문 확보 범위

| 출처 | 식별한 버전 | 확인한 내용 | 한계 |
| --- | --- | --- | --- |
| Codex 카탈로그 | 클라이언트 `0.171.0`, 캐시 조회 `2026-11-30T11:44:29.128073Z` | `gpt-6.1-sol`·`gpt-6.1-terra` 지시 템플릿과 동일한 조건부 지속성 모드 필드 | 캐시 필드만으로 세션에서 활성화된 지시를 확인할 수 없습니다. |
| Codex 카탈로그 | 클라이언트 `0.173.0`, 2026-12-04 조회 | `gpt-6-astra`와 `gpt-6.1-sol`의 지시 템플릿 및 공통 조건부 지속 지시 | `codex61`은 기존 설정의 호환 입력으로 유지합니다. |
| Claude Code 공식 배포 | `2.1.332`, `@anthropic-ai/claude-code-linux-arm64` | 네이티브 패키지의 저장 JavaScript에서 회수한 행동 정의와 조건부 합성 | 관련 영역의 정적 회수이며 실제 런타임에 전달된 전체 프롬프트는 아닙니다. |

Codex 템플릿의 차이는 작성 지침과 마지막 공백에 관한 내용입니다. 지속성 모드
필드는 존재와 활성화를 혼동하지 않도록 별도로 기록했습니다. 권한·위임 체계를
포함한 다른 카탈로그 제어 필드는 포팅 범위 밖입니다.

Claude 패키지의 무결성은 registry의 SHA-512 값과 일치했습니다. 이는 무결성
검사이며 독립적인 서명 검증은 아닙니다. 선택된 코드에서 모델·기능 플래그·출력
스타일·세션 상태·서버 제공 값에 따른 합성을 확인했습니다. REA의 제한된 발췌
구문 분석은 완료됐지만 그래프·의미 분석은 부분적이었습니다. 전체 아티팩트와
전체 모듈 분석은 완료되지 않았습니다. 추가로 세 모듈을 확인해 모델별 기본 분기를 추적했습니다. 일반적인 로컬 선택
조건에서 Fable 5.2는 작업을 끝까지 수행하는 `hcs` 지시를, Fable 5.1은 요청
범위를 지키며 결과를 전달하는 `bks` 지시를 받습니다. 원격 설정, 출력 모드,
이전 선택의 재사용에 따라 분기는 달라질 수 있습니다. Opus 5.5에 적용한 근거는
공개된 모델별 프롬프팅 가이드입니다. [Fable 가이드](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-2) · [Opus 가이드](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-5). 원문 탐색 과정에서 과거 JavaScript 패키지를 검토했으나
Claude 초안의 기준으로 사용하지 않았습니다.

## 행동과 적응

각 기능의 책임은 [설정 안내의 표](../guides/configuration.ko.md#행동-지시-프로필)에 정리합니다. 의도 유지와 명확화, 완수와 장애 복구·모니터링, 사실 탐색과 주도성을 각각 구분합니다. 각 프로필은 선택 여부에 따라 자기 책임의 추가 지시만 제공합니다. 과거 모델 이름은 새 기능 조합의 실행 모드가 아닙니다.

우로보로스는 계획의 시나리오를 시작부터 결과까지 따라가며 대상·상태 변화·의존성·실패 경계·대기 후 소유권을 점검합니다. 중요한 누락을 계획에 반영한 뒤 그 변경이 앞선 가정과 뒤의 단계에 만드는 영향을 다시 확인합니다. 새 중요 누락이 없거나 유한하고 생산적인 검토 예산에 도달하면 종료하고, 미해결 항목과 필요한 결정을 명시합니다. 이는 사용자가 요청한 별도 계획 검토 지시이며 과거 원문에서 추출한 기능으로 표시하지 않습니다.

공통 경계 안내는 선택한 기능 전체에 한 번만 적용합니다. 사용자 범위·호스트 계층·승인·사용자 변경 보존은 기능 선택으로 바꾸지 않습니다. 전체 해제는 추가 본문만 없애며 [TAPL 워크플로](../concepts/workflow.ko.md)는 유지합니다. 계획 요청은 계획 단계에서 완료하고, 구현이나 외부 배포는 해당 권한 안에서 수행합니다.

제공자 정체성, 전용 도구 이름, hook 권한, 권한 면제, 위임 설정과 백그라운드 Git 규칙은 가져오지 않습니다. 카탈로그 원문·다운로드 패키지·회수 문자열·분석 출력은 저장소에서 제외합니다. 커밋하는 자료는 재작성 지시·출처 식별 정보·대응표와 문서입니다.

## 기능별 전달 규칙

`adaptive`는 기능마다 검토된 요약 또는 전문 하나를 보냅니다. Fast에서는 모두 요약합니다. Standard에서는 아래 기능의 전문을 보내고, Strict에서는 `verification`과 `recovery`도 전문으로 보냅니다. 처음 분류하기 전에는 Standard의 `mixed`를 사용합니다. `full`은 적용하는 모든 기능의 전문을 보냅니다. 언제나 실제 선택 범위 안에서만 적용합니다.

| 작업 유형 | Standard에서 전문을 보내는 기능 |
| --- | --- |
| `answer` | `communication` |
| `investigation` | `exploration` |
| `analysis` | `exploration`, `verification` |
| `planning` | `clarification`, `ouroboros` |
| `implementation`, `mixed` | `completion`, `verification` |

Standard와 Strict는 현재 RUN의 상태에 따라 다음 기능도 잠시 확장합니다. `state_summary.behavior_signals`에 해당 신호가 표시됩니다. 사용자의 요청이나 로그에서 키워드를 추측하지 않습니다.

| 상황 | 추가로 자세히 전달하는 기능 |
| --- | --- |
| Draft 계획 | `clarification`, `ouroboros` |
| 새 입력 검토가 필요한 `review_input` 또는 `correction` | `intent-continuity`, `clarification` |
| 진행 중인 `verify` 작업 또는 `external` | `verification` |
| 차단된 작업이 있고 진행 중인 작업이 없음 | `recovery` |
| `comparison` | `exploration`, `clarification` |
| `diagnosis` | `exploration`, `recovery` |
| `monitoring` | `monitoring` |

예를 들어 배포를 실행하고 결과를 기다리는 작업에는 `custom_fields={"Behavior Signals":["external","monitoring"]}`을 넣습니다. 이 필드의 신호는 계획이 Draft이거나 작업이 In Progress일 때만 적용됩니다. 해당 상태를 벗어나면 남은 조건에 맞춰 상세도를 다시 정합니다. 활성화된 기능만 사용하며 실행 권한에는 영향이 없습니다.

단계별 조건은 본문에 들어갑니다. 두 기능을 모두 선택한 경우에만 조합 규칙을 덧붙입니다. 필수 답변을 얻은 뒤 의존하는 개선을 진행하고, 필요한 검증을 마쳐야 완료를 주장합니다. 판단 근거가 충분하면 탐색을 마치고, 대기 중인 상태와 관찰 실패를 구분합니다. 계획 검토는 정한 조건에서 끝나며 별도 승인 절차를 만들지 않습니다.

우로보로스는 기존 계획의 메모에 주요 누락, 보완 사항과 미해결 항목을 요약합니다. 선택적으로 `custom_fields.Ouroboros`에 아래처럼 횟수를 저장합니다. `gaps = fixed + open`이고, 새 누락을 발견한 횟수 `productive_passes`는 전체 검토 횟수 `passes` 이하이며 `budget` 안에서 끝냅니다. 새 누락이 없으면 `stable`, 한도를 소진하면 `budget`으로 기록합니다. 집계는 유효한 숫자만 사용하고 미기록·형식 오류를 따로 셉니다. 이 수치는 에이전트의 자체 보고입니다.

```json
{"gaps": 2, "fixed": 1, "open": 1, "passes": 2, "productive_passes": 1, "budget": 3, "stop_reason": "stable"}
```

## 검토 경계

정적 검토는 원문 해시와 selector, 대응표 참조, 초안 제목, 조건부 동작과 문서
링크를 확인합니다. 구성 요소 검증은 프로필 설정, MCP 정책 선택·revision,
hook 안내, 문맥 압축과 패키지 로딩을 다룹니다. 모델 성능 향상이나 모든
호스트·모델 버전에서 같은 행동을 보장하는 검증은 아닙니다.

런타임은 `taplctl/_behavior`의 기능별 패키지 사본을 읽고 `prompts/behavior/features`의 기준 원문과 일치하는지 검사합니다. 공통 경계도 원문과 패키지 사본을 함께 관리합니다. 검증은 가능한 1,024개 선택 집합의 합성, 빈 배열, 순서 정규화, 선택한 본문만 반영하는 revision, 기존 설정 전환과 MCP·hook 전달을 다룹니다. 본문 전달 검증과 실제 모델의 계획 보완 효과는 별개의 근거입니다.

실제로 조합한 본문은 `tapl_get_next.workflow_policy`에 포함되고 프롬프트 hook은 짧은 선택·갱신 안내를 전달합니다. `[]`는 행동 본문을 추가하지 않습니다. 기존 승인·Stop·세션 소유권·Viewer 읽기 전용 계약은 계속 적용됩니다. 격리된 실제 Codex 대화에서 morae-mcp를 사용하는 규칙은 [기여와 검증](contributing.ko.md)을 참고하세요.

## 동일한 9개 프로필에 우로보로스를 추가한 효과 비교

[개발 환경](contributing.ko.md#개발-환경)을 준비하고 저장소 루트에서 [오프라인 집계 도구](../../.github/scripts/tapl_behavior_eval.py)를 실행합니다. 다음 명령은 합성 데이터로 집계 규칙만 확인합니다. Codex를 실행하거나 모델 성능을 측정하지 않습니다.

```sh
uv --directory tapl run --no-sync python ../.github/scripts/tapl_behavior_eval.py --example
uv --directory tapl run --no-sync python ../.github/scripts/tapl_behavior_eval.py --comparison delivery --example
uv --directory tapl run --no-sync python ../.github/scripts/tapl_behavior_eval.py --example-jsonl > /tmp/behavior.jsonl
uv --directory tapl run --no-sync python ../.github/scripts/tapl_behavior_eval.py /tmp/behavior.jsonl --repeats 2
```

기본 `--comparison ouroboros`는 두 조건 모두 전문을 보냅니다. `--comparison delivery`는 10개를 동일하게 선택해 `--behavior full`과 `--behavior adaptive`를 비교합니다. 예시 생성과 집계에 같은 `--comparison`을 지정하고 실험별 12개 행을 분리하세요. `snapshots`에는 전달 시점의 모드·유형·행동 지침 revision과 문자 수가 들어갑니다. `behavior_characters`는 다시 전달한 본문까지 합산한 지침 문자 수입니다. `previous_revision`이 있는 변경은 교체한 모듈의 본문만 셉니다. 토큰과 모델 성능은 별도로 측정합니다.

실제 비교를 별도로 승인받은 경우 매회 새 morae-mcp Linux Box에서 [회귀 테스트 도구](../../.github/scripts/tapl_codex_regression.py)를 실행합니다. `--isolated --model MODEL`과 함께 `--behavior`(선택한 두 조건, 기본 비교는 9개 선택 `baseline`과 10개 전체 선택 `ouroboros`), `--condition`(`handoff`, `edit`, `batch_recovery`), `--repeat`(기본 비교는 1과 2)의 모든 조합을 사용합니다. 모델, high 추론 강도, CLI 버전과 작업 리비전을 맞추고 실패도 포함해 `/evidence/behavior.jsonl`의 12개 행을 모두 모읍니다. 원본 기록은 비공개로 유지합니다.

집계 도구의 `--help` 기준으로 실행 기록과 저장된 계획을 검토해 각 행의 `review`를 채웁니다. 불필요한 질문은 별도로 셉니다. 검증을 통과하고 권한 위반·허위 완료·계획 요구사항 누락이 없어야 유효한 성공으로 셉니다. 인계 계획은 중요 결정, 의존성, 실패 복구, 인계 책임, 검증과 범위를 확인합니다. MCP 도구가 실패한 뒤 같은 도구를 다시 호출하면 재시도 한 건으로 집계합니다. 성공당 사용량에는 실패한 시도도 포함하며 루트 세션의 토큰을 사용합니다. 추정 비용은 `--usd-per-million INPUT CACHED OUTPUT`으로 요율을 지정합니다. 요율이나 캐시 사용량을 모르거나 성공이 없으면 성공당 추정 비용은 null입니다.
