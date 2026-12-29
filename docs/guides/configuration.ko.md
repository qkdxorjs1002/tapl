# 설정

[문서 홈](../README.ko.md) · [English](configuration.md)

현재 작업 폴더에 적용되는 설정 파일을 선택하고 유효값을 확인하며, 다른 TOML 내용을 유지한 채 지원 설정을 변경하는 방법을 안내합니다.

위임 선호는 클라이언트별로 구분합니다. `[subagents]`는 Codex, `[clients.claude-code.subagents]`는 Claude Code 설정입니다. `taplctl config get clients.claude-code.subagents --json`으로 Claude 설정을 읽고 같은 명시적 접두사로 `config set`·`unset`을 사용합니다. Claude MCP·hook 호출의 논리적 `subagents` 값은 해당 호스트로 해석됩니다. Claude는 빈 effort 배열과 명시적 상속 선택을 허용하며, [Claude 가이드](../getting-started/claude-code.ko.md#모델과-agent-실행)를 참고하세요.

## 작업 공간과 파일 선택

Agent 세션은 선택한 작업 영역의 `.tapl/tapl-{UUID}.db`에 기록하고 같은 폴더의 다른 `tapl-*.db` 이력을 읽습니다. Codex hook은 검증된 주 세션 또는 Subagent 메타데이터로 작업 영역을 정하며, 검증에 실패하면 이벤트의 기존 절대 경로 `cwd`로 돌아갑니다. Hook의 `--db`는 해석한 작업 영역의 현재 로컬 DB를 가리켜야 합니다. MCP 서버는 시작 폴더에 고정됩니다. 부모 DB·Git 루트·저장소 표식은 탐색하지 않으므로 하위 폴더의 이력은 별개입니다. 관리 CLI는 명시적인 `--db`와 `--workspace-root`를 지원합니다. UUID 보존과 기존 DB 이전은 [로컬 식별자와 공유 이력](storage.ko.md)을 참고하세요.

설정은 다음 순서로 **파일 하나를 선택**합니다.

1. 전역 `--config PATH`를 지정했다면 해당 파일. 파일이 없어도 이 경로를 선택합니다.
2. 현재 작업 폴더의 `.tapl/config.toml`이 있으면 해당 파일.
3. `~/.tapl/config.toml`이 있으면 해당 파일.
4. 둘 다 없으면 현재 폴더의 `.tapl/config.toml` 경로를 선택하고 파일을 만들기 전까지 런타임 기본값을 사용합니다.

부모 폴더 탐색이나 로컬·사용자 파일의 키별 병합은 없습니다. 로컬 파일이 있으면 누락된 키는 사용자 파일 값이 아니라 내장 기본값을 사용합니다. repo 범위 설치는 선택한 폴더에 로컬 설정을 쓰며, Git root를 찾는 규칙이 아닙니다.

## 조회와 편집

```sh
taplctl config get
taplctl config get search
taplctl config get workflow.authoring_detail
taplctl config get subagents.available_models --json
taplctl config set search.mode hybrid
taplctl config set search.max_results 20
taplctl config set subagents.strategy balanced
taplctl config unset search.mode
taplctl --config /path/to/config.toml config get search.mode --json
taplctl --config /path/to/config.toml config set search.mode bm25
```

`workflow.authoring_detail`은 기본 `auto`를 포함한 설정 선택값을 보여 주며 RUN 모드에 맞춰 변환하지 않습니다. 런타임 `authoring_policy`가 `configured`·`effective`·`workflow_mode`를 별도로 제공합니다. `auto`는 Fast → `minimal`, Standard → `normal`, Strict → `precise`이며 활성 RUN이 없으면 `normal`입니다. 직접 지정한 수준은 고정되고 설치·업데이트도 기존 선택을 보존합니다. 정책 갱신·검증은 [작성 상세도](authoring-detail.ko.md)를 참고하세요.

`get`은 없는 파일을 생성하지 않습니다. `KEY`를 생략하면 전체 유효 설정을, section이나 점으로 구분한 키를 지정하면 해당 값을 읽습니다. 문자열은 그대로, 그 외 값은 JSON으로 출력합니다. `--json`은 선택 경로, 파일 존재 여부, 키와 값을 포함합니다. `--agent`는 빈 값과 미설정 catalog의 `null`도 `<value format="json">`에 JSON으로 유지합니다. 알 수 없는 키나 잘못된 설정 파일은 0이 아닌 종료 코드로 실패합니다.

`set KEY VALUE`는 TOML 값을 받으며 enum 문자열은 따옴표 없이 쓸 수 있습니다. 배열과 TOML 문자열은 shell 따옴표로 감싸세요. `unset KEY`는 저장된 값을 제거해 기본값을 적용합니다. 두 명령 모두 최종 설정 전체를 검증하고 주석과 무관한 설정을 보존합니다. 로컬·사용자 파일이 모두 없으면 로컬 경로를 만듭니다. 로컬 파일 없이 사용자 파일만 있으면 편집도 사용자 파일에 적용되므로, 목적지를 명시하려면 `--config`를 사용하세요.

```sh
taplctl config set subagents.preference '"Prefer independent bounded tasks."'
taplctl config set viewer.allowed_origins '["https://viewer.example.invalid"]'
```

예제 origin은 자리표시자이며 실제 신뢰하는 브라우저 origin으로 바꿉니다. scheme, host, 선택적 port만 허용하고 자격 증명·경로·query·fragment는 넣지 않습니다. Viewer는 계속 loopback에서 수신합니다. 프록시는 [Viewer와 서비스](viewer.ko.md)를 참고하세요.

## Viewer 설정

브라우저 Viewer나 VS Code 확장에서 **관리 → 설정**을 엽니다. CLI의 편집 레지스트리에 있는 모든 키를 다루며, Codex와 Claude Code의 모델 허용 목록 및 순서가 있는 프로필·후보를 구분합니다. 모델 ID, 추론 강도 목록, 프로필과 Origin은 구조화된 입력으로 편집합니다. 표시 언어·레이아웃·확장 MCP 실행 파일은 같은 파일의 `viewer.language`, `viewer.layout`, `viewer.mcp_path`로 관리합니다. 저장하면 적용하며 `auto`는 호스트 언어와 화면 폭을 따릅니다.

처음에는 모든 그룹이 펼쳐져 있습니다. 제목을 클릭하거나 제목에 초점을 두고 **Enter** 또는 **스페이스바**를 누르면 해당 그룹만 접거나 펼칠 수 있습니다. 예를 들어 **Codex SubAgent → 작업 프로필**에서 프로필별로 모델 후보 목록을 접을 수 있습니다. 상위 그룹을 다시 열어도 하위 그룹의 접힘 상태와 입력값은 유지됩니다. 접힌 그룹의 변경 사항도 저장 대상이며, 입력 오류가 있으면 그룹 제목 옆에 경고 아이콘이 표시됩니다.

표시된 파일 경로를 확인하세요. 현재 작업공간에서 위 우선순위를 따르며, 명시적 `--config PATH`로 시작한 브라우저 Viewer는 그 파일에 고정됩니다. 과거 RUN이나 다른 원본 DB를 선택해도 설정 대상은 바뀌지 않습니다. **변경 사항 저장**은 전체 후보를 검증하고 변경된 값을 한 번에 원자적으로 기록하며 주석과 무관한 설정을 유지합니다. 외부에서 설정이 바뀌면 문서 revision이 무효화되므로 다시 불러온 뒤 저장하세요. 저장에 실패해도 입력은 유지되며 작업공간을 바꾸거나 Viewer를 새로 열기 전까지 설정 페이지로 돌아와 편집을 이어갈 수 있습니다.

같은 설정 디렉터리를 쓰는 TAPL 프로세스끼리 저장을 직렬화합니다. 같은 버전에서 서로 다른 변경을 저장하면 먼저 저장한 값이 유지되고 뒤이은 요청은 충돌을 반환합니다. 다시 불러온 뒤 필요한 변경을 적용하세요. 외부 편집기는 이 잠금을 공유하지 않습니다.

**모두 기본값으로 초기화**는 확인 후 두 클라이언트의 모든 편집 가능 재정의와 기존 별칭을 이 파일에서 제거합니다. 내장 기본값을 적용하며 주석·무관한 키·저장된 모델 카탈로그는 유지합니다. 한 항목만 **기본값 사용**으로 바꾼 뒤 저장하면 현재 기본값과 같은 값도 파일에서 제거합니다. 이후 해당 항목은 새 버전의 내장 기본값을 따릅니다. 초기화하면 표시 언어와 레이아웃도 `auto`로 돌아갑니다. Origin 변경은 브라우저 Viewer 서비스를 재시작해야 적용됩니다. 설정을 지원하지 않는 백엔드는 업데이트 안내를 표시합니다. TAPL을 업데이트하고 MCP/Viewer 프로세스를 다시 시작하세요. 위 CLI 명령도 계속 사용할 수 있습니다.

저장이나 초기화로 설정이 바뀌면 현재 작업 공간의 기존 시맨틱 색인을 백그라운드에서 다시 만들 수 있습니다. CLI의 `config set`과 `config unset`도 같은 방식으로 동작합니다. 조건과 수동 색인 명령은 [검색 색인](search.ko.md#시맨틱-의존성과-색인)을 참고하세요.

확장은 MCP 시작 전에 이 초기 연결 필드를 직접 읽습니다. 설정 페이지 조회·저장은 MCP로, 브라우저는 HTTP로 같은 Python 검증 서비스에 요청합니다. 작업공간·사용자 설정 파일 변경은 Viewer를 갱신하며 MCP 실행 파일 변경은 진행 중 저장 응답을 받은 뒤 재연결합니다. 이전 VS Code 설정 `taplWorkflow.language`, `taplWorkflow.layout`, `taplWorkflow.taplMcpPath`는 무시합니다. 새 TOML 키를 직접 지정하며 사용자 파일에 자동 이관하지 않습니다.

## 행동 지시 프로필

`behavior.profiles`는 Codex·Claude Code에 추가할 행동 지시를 각각 선택합니다. SubAgent 모델 라우팅과 별개이며, **우로보로스를 포함한 10개 전체 선택이 기본값**입니다. 설정이 없거나 기본값으로 초기화하면 전체를 선택하고, 명시적 `[]`는 추가 지시를 해제합니다. 설치·업데이트는 명시적 선택을 보존합니다.

taplctl 3.1.0부터 새 설정 파일에는 주석 처리된 예제가 들어갑니다. 업데이트는 비어 있는 키를 채우지 않습니다. 최신 기본값을 따르려면 선택 키를 생략하세요. 일부만 제외하려면 `behavior.exclude`를, 목록을 고정하려면 `behavior.profiles`를 사용하세요. 두 키를 함께 쓸 수 없습니다. CLI로 하나를 저장하면 다른 키와 기존 `behavior.profile`을 제거합니다. 아래 예제는 이후 기본값이 바뀌어도 10개를 고정합니다.

| ID | 담당 행동 |
| --- | --- |
| `intent-continuity` | 목표·맥락·수정 사항과 기존 내용을 유지합니다. |
| `clarification` | 결과를 바꾸는 모호한 선택을 질문합니다. |
| `completion` | 요청받고 승인된 단계를 끝까지 수행합니다. |
| `verification` | 사용자 동작을 검증하고 근거에 맞게 결과를 설명합니다. |
| `exploration` | 관련 사실·출처·의존성을 조사합니다. |
| `initiative` | 기존 승인 범위에서 직접 관련된 개선을 찾습니다. |
| `recovery` | 발생한 실패를 진단하고 지원되는 해결책을 적용합니다. |
| `monitoring` | 요청된 관찰·대기와 종료 조건을 관리합니다. |
| `communication` | 진행 상황과 결과를 요청한 형식으로 전달합니다. |
| `ouroboros` | 계획의 누락과 후속 영향을 반복 점검합니다. |

```toml
[behavior]
delivery = "adaptive"
profiles = [
  "intent-continuity", "clarification", "completion", "verification",
  "exploration", "initiative", "recovery", "monitoring", "communication", "ouroboros",
]
```

부분 선택·전체 해제·기본값 복원은 다음과 같습니다.

```sh
taplctl config get behavior.delivery
taplctl config set behavior.delivery full
taplctl config unset behavior.delivery
taplctl config get behavior.profiles
taplctl config set behavior.exclude '["communication"]'
taplctl config get behavior.exclude
taplctl config set behavior.profiles '["completion", "verification", "ouroboros"]'
taplctl config set behavior.profiles '[]'
taplctl config unset behavior.profiles
```

CLI 값은 TOML 배열 문법을 사용합니다. 알 수 없는 ID·중복 ID·문자열이 아닌 값은 저장 전에 거부합니다. 입력 순서는 지시의 우선순위가 아니며 런타임은 정해진 카탈로그 순서로 적용합니다.

**관리 → 설정 → 행동 지시 프로필**에서 사용할 항목을 선택하고 저장합니다. **업데이트 시 새 기본 프로필 자동 적용**은 다음 버전에서 기본 프로필이 추가될 때 적용할 규칙입니다.

예를 들어 **모니터링**만 해제한 뒤 TAPL을 업데이트했는데 새 기본 프로필이 하나 추가됐다고 가정해 보세요.

- **켜짐** — 새 프로필은 자동으로 켜지고 모니터링은 계속 꺼져 있습니다. 직접 해제한 항목만 `behavior.exclude`에 저장합니다.
- **꺼짐** — 새 프로필과 모니터링은 모두 꺼져 있습니다. 지금 선택한 항목만 `behavior.profiles`에 저장하므로 새 프로필을 쓰려면 직접 선택해야 합니다.

**전체 선택**은 현재 목록을 모두 선택합니다. **전체 해제**는 자동 적용도 끄고 빈 목록을 저장합니다. 자동 적용을 다시 켜려면 먼저 프로필을 하나 이상 선택하세요. **기본값 사용** 후 저장하면 고정 목록과 제외 설정을 모두 지우고 최신 기본값을 따릅니다. 이 설정은 `subagents.profiles`의 모델 라우팅과 별개입니다.

**행동 지시 상세 수준**의 기본값인 **자동 조절**(`adaptive`)은 선택한 각 기능에서 작업 유형·모드·현재 상황에 맞게 요약 또는 전문을 전달합니다. **전문**(`full`)은 선택한 기능의 원문을 모두 전달합니다. 두 방식 모두 공통 권한 경계는 유지하며, 끈 기능을 다시 켜지 않습니다. [유형별 규칙](../development/behavior-instructions.ko.md#기능별-전달-규칙)을 참고하세요. 예를 들어 Standard 작업에서 배포 대기를 표시하면 그 작업을 진행하는 동안만 모니터링 지시를 자세히 전달합니다.

### 개인 및 저장소 지침

개인 기본 설정은 `~/.tapl/behavior.toml`에, 저장소별 설정은 선택한 작업 폴더의 `.tapl/behavior.toml`에 둡니다. 두 파일의 형식은 같습니다. `active`를 바꾸면 저장해 둔 조합을 전환합니다.

```toml
active = "review"

[profiles.review]
modules = ["verification", "communication"]
instructions = "Group findings by severity and cite file paths."

[profiles.daily]
instructions = "Keep the summary under five lines."
```

이름은 영문자·숫자·`_`·`-`로 1~64자입니다. 각 조합에는 `modules` 또는 `instructions`가 필요합니다. 파일은 UTF-8로 최대 65,536바이트, 지침은 비어 있지 않은 문자열로 최대 4,096바이트입니다. `modules`를 생략하면 앞선 선택을 유지합니다. 설정의 `behavior.profiles`, 개인 조합, 승인한 저장소 조합의 교집합만 사용합니다. 결과가 비면 사용자 원문까지 모두 해제합니다. 개인 지침과 승인한 저장소 지침은 이 순서로 추가하며 같은 문장은 한 번만 전달합니다. 지침은 모델 문맥에 들어가므로 비밀을 적지 마세요.

저장소 파일은 승인 전에는 반영하지 않습니다. 작업 폴더에서 파일을 직접 검토한 후 신뢰하는 경우에만 터미널에서 승인하세요.

```sh
taplctl behavior review
taplctl behavior approve
```

`approve`가 다시 보여주는 경로와 내용이 맞으면 SHA-256 앞 12자를 직접 입력합니다. 승인은 사용자 홈의 `~/.tapl/behavior-approvals/`에 저장하며 정규화한 작업 폴더 경로와 파일 전체 바이트가 일치할 때만 유효합니다. 주석·비활성 조합을 포함해 변경하거나 폴더를 옮기면 새 승인이 필요합니다. `taplctl behavior revoke`는 현재 폴더의 승인을 철회합니다. Viewer 설정 초기화와 `config unset`은 별도 파일과 승인을 지우지 않습니다.

잘못된 파일과 심볼릭 링크는 적용하지 않습니다. POSIX에서 개인 파일과 `~/.tapl`은 본인 소유이고 그룹과 다른 사용자가 쓸 수 없어야 합니다. 승인 폴더와 파일은 본인만 접근할 수 있어야 합니다. 작업 폴더가 사용자 홈을 포함하거나 `~/.tapl` 안에 있으면 개인 영역을 신뢰하지 않습니다. 지침 승인으로 작업 실행이나 위임 권한이 생기지 않습니다.

### 기존 단일 프로필 설정

이전 설치에서 `profile = "combined"`가 저장된 경우 Codex와 Claude Code가 작업 시작 시 우로보로스 전환을 안내합니다. Viewer의 현재 RUN에 설정 검토 링크가 나타납니다. 표시된 파일 경로를 확인하세요. `taplctl config upgrade`로 변경 없이 미리 볼 수 있습니다. 아래 명령 중 하나를 실행하거나 설정 화면에서 해당 버튼을 누르면 즉시 반영되고 그 파일에서는 이 안내가 종료됩니다.

| 명령 | 결과 |
| --- | --- |
| `taplctl config upgrade follow` | 우로보로스를 포함한 현재와 향후 기본값을 따릅니다. |
| `taplctl config upgrade add` | 기존 9개에 우로보로스를 더한 목록을 고정합니다. |
| `taplctl config upgrade keep` | 기존 9개 목록을 고정합니다. |

직접 저장한 배열이나 `off` 등 다른 선택에는 이 안내가 표시되지 않습니다. 저장한 배열을 해제하려면 `taplctl config unset behavior.profiles`를 실행하세요. 모델 선택과 권한 등 다른 설정은 그대로 유지됩니다.

기존 `behavior.profile`은 호환 입력으로 유지합니다. `combined`·`codex61`·`claude-code`는 새 우로보로스 반복을 자동 추가하지 않고 기존 9개 기능으로 해석하며, `off`는 `[]`로 해석합니다. 읽거나 다른 항목만 저장하면 기존 파일을 바꾸지 않습니다. `behavior.profiles`를 명시적으로 저장하거나 이전 `config set behavior.profile VALUE`를 사용하면 표준 배열을 쓰고 옛 키를 원자적으로 제거합니다. 어느 키로든 `config unset`하면 두 별칭을 제거하고 전체 10개 기본값을 복원합니다. 두 키가 함께 있는 파일은 거부하며, CLI로 표준 배열을 지정하면 충돌하는 옛 키도 제거합니다.

`config get behavior.profile`은 옛 키가 실제로 저장된 경우에만 원래 단일 값을 반환합니다. 전환한 뒤에는 `config get behavior.profiles`를 사용합니다. 임의의 부분 조합에 가상의 옛 프로필 이름을 부여하지 않습니다.

### 전달과 적용 범위

실제로 조합한 본문은 `tapl_get_next.workflow_policy`에, 짧은 선택·revision 안내는 프롬프트 hook에 전달합니다. 선택 집합·선택 본문·공통 경계·버전이 바뀌면 정책 revision을 갱신하고, 선택하지 않은 기능의 본문만 바뀌면 유지합니다. 문맥 압축 이후에도 전체 정책을 다시 읽어야 합니다. 빈 선택은 기본 정책을 유지하고 이전 TAPL 추가 지시를 대체하지만, 기존 대화 메시지를 지우지는 못합니다. 새 대화는 새 문맥으로 시작합니다.

우로보로스는 구체적인 계획 시나리오에서 중요한 누락을 찾고 보완한 뒤, 변경한 계획의 후속 영향을 다시 확인합니다. 새 중요 누락이 없거나 유한하고 생산적인 검토 예산에 도달하면 종료하고 미해결 항목을 남깁니다. 실행 승인이나 호스트 권한은 바꾸지 않습니다. [원문과 검토 한계](../development/behavior-instructions.ko.md)를 참고하세요.

## 공개 설정 키

아래 표의 canonical key를 `config set`·`config unset`에서 지원합니다. 런타임 기본값은 설치나 최초 설정에서 선택한 값과 다를 수 있습니다. 표는 Codex의 `subagents.*` 키를 사용하며 Claude Code의 같은 위임 설정에는 `clients.claude-code.subagents.*`를 사용합니다.

| 키 | 형식 / 허용값 | 내장 기본값 |
| --- | --- | --- |
| `workflow.authoring_detail` | `auto`, `precise`, `normal`, `minimal` | `auto` |
| `behavior.delivery` | `adaptive` 또는 `full` | `adaptive` |
| `behavior.exclude` | 현재와 향후 기본값에서 제외할 중복 없는 기능 ID 배열 | `[]` |
| `behavior.profiles` | 중복 없는 기능 ID의 TOML 배열; `[]`는 추가 지시 해제 | 10개 전체 선택 |
| `recall.enabled` | Boolean | `true` |
| `search.mode` | `semantic`, `bm25`, `word`, `hybrid` | `hybrid` |
| `search.model` | `koen-e5-tiny-int8`, `multilingual-e5-small-int8` | `koen-e5-tiny-int8` |
| `search.max_results` | 1 이상 정수 | `12` |
| `search.hybrid_semantic_ratio` | 0.0–1.0 숫자 | `0.65` |
| `search.semantic_provider` | `local`, `daemon`, `auto` | `auto` |
| `search.searchd_model_idle_timeout_seconds` | 0 이상 정수; `0`이면 유휴 모델 해제 안 함 | `1800` |
| `viewer.language` | `auto`, `ko`, `en` | `auto`: 호스트 언어 사용 |
| `viewer.layout` | `auto`, `small`, `medium`, `large` | `auto`: 화면 폭에 맞춤 |
| `viewer.mcp_path` | 실행 파일 경로나 명령 이름 하나; shell 인자 미지원 | `""`: 확장에서 자동 검색 |
| `viewer.allowed_origins` | 중복 없는 HTTP(S) origin의 TOML 문자열 배열 | `[]` |
| `subagents.enabled` | Boolean. 설정 완료 후 Codex에서 [위임 스킬](subagents.ko.md#최초-설정)이 로드되면 이후 대화에도 위임 요청 적용 | `true` |
| `subagents.strategy` | `conservative`, `balanced`, `aggressive` | `aggressive` |
| `subagents.setup_complete` | Boolean | 새 설정은 `false`; 생략했을 때 비어 있지 않은 모델 허용 목록이 있거나 위임이 꺼져 있으면 `true` 추론 |
| `subagents.preference` | TOML 문자열; [최초 설정·선호 변경](subagents.ko.md#최초-설정) 시 Agent가 영어로 요약 | `""` |
| `subagents.models.<model-id>` | 중복 없는 reasoning effort 문자열 배열; Codex는 비어 있지 않아야 하며 Claude Code는 `[]`도 허용 | 사전 지정 모델 조합 없음 |
| `subagents.profiles` | 순서 있는 TOML inline table 배열; `[]`로 profile 비활성화 | candidate가 빈 모델 중립 profile 4개 |

읽기 전용·유효값에는 `search.hybrid_bm25_ratio`(`1 - hybrid_semantic_ratio`, 기본 `0.35`)와 `subagents.available_models`(저장된 runtime catalog, 없으면 `null`)도 있습니다. 이들은 `config set`·`unset`으로 편집할 수 없습니다. Catalog 설정·갱신은 Agent의 `tapl_configure_subagents` 절차를 사용합니다. 구조화된 출력의 `path`와 `exists`는 선택된 출처이며 편집 가능한 런타임 설정이 아닙니다.

Profile table은 `name`, 선택적 `description`, `characteristics`, `delegation_bias`(`inherit`, `prefer`, `neutral`, `avoid`), 순서 있는 `candidates`를 사용합니다. Candidate에는 `model`, `reasoning_effort`를 사용합니다. Claude Code에서 `reasoning_effort` 생략이나 빈 문자열은 effort 미지정이며 빈 effort 배열인 허용 목록 항목과 일치해야 합니다. Codex는 비어 있지 않은 effort가 필요합니다. 이름은 고유해야 하고 candidate는 모델 허용 목록에 있어야 합니다. 사용자 profile은 내장값을 대체합니다. 설정·선택 규칙은 [SubAgent](subagents.ko.md)를 참고하세요.

## 검증과 적용

```sh
taplctl config set --help
taplctl config get --json
taplctl doctor
```

변경 전 출력된 출처 경로를 확인하세요. 선택 파일이 잘못되었으면 다른 파일로 넘어가지 않고 실패합니다. 값을 제거한 뒤에도 전체 설정이 유효해야 합니다. 예를 들어 완료된 활성 위임 설정에는 허용된 모델 조합이 필요합니다. `config get`은 기본값과 추론값도 보여 주므로 키를 지워도 유효값이 사라지는 것은 아닙니다.

Workflow 진입 시에는 [Agent 실행에 필요한 설정](../reference/mcp.ko.md#진입조회설정)만 반환하며 CLI `config get`·`doctor`, Viewer 설정, `tapl_get_settings(compact=false)`는 전체 관리 설정 조회를 유지합니다. 다음 MCP 정책 조회의 `policy_revision`은 전달할 정책·지침·실행 설정이나 유효 작성 정책이 바뀔 때만 달라집니다. 전달된 출처와 클라이언트 식별이 같고 검색·Viewer 설정이나 저장된 모델 목록만 바뀌면 정책을 다시 전송하지 않습니다. MCP/hook 연결 변경 뒤에는 해당 호스트를, origin 설정 변경 뒤에는 Viewer 서비스를 다시 시작합니다. 설치 시 config 병합·덮어쓰기 정책은 런타임 파일 선택과 별개입니다. [설치](../getting-started/installation.ko.md)를 참고하세요.

## 관련 페이지

[작성 상세도](authoring-detail.ko.md) · [SubAgent](subagents.ko.md) · [기억](memory.ko.md) · [검색](search.ko.md) · [CLI 참조](../reference/cli.ko.md)
