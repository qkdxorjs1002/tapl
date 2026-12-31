# CLI 참조

[문서 홈](../README.ko.md) · [English](cli.md)

`taplctl`은 설치·설정·런타임 확인·인덱싱·로컬 서비스를 관리합니다. Agent는 [MCP 도구](mcp.ko.md)로 워크플로 기록을 생성·실행·검색·조회합니다. 워크플로 명령은 공개 관리 CLI에 포함되지 않습니다.

`install`·`uninstall`은 `--client {codex,claude-code}`를 지원하며 기본값은 `codex`입니다. `user` 형식은 Claude 설정용 `--claude-home PATH`(기본 `~/.claude`)를 받고, `--codex-home`은 Codex 전용입니다. 예: `taplctl install repo --client claude-code --mode enforce`. 공유 purge 보호와 독립 설정은 [Claude 가이드](../getting-started/claude-code.ko.md#연결과-제거)를 참고하세요.

## 호출과 출력

```text
taplctl [--session-id ID] [--db PATH] [--config PATH] COMMAND ...
```

전역 옵션은 명령 앞에 둡니다. `taplctl --help`, `taplctl COMMAND --help`, `taplctl install repo --help` 같은 하위 도움말로 설치 버전의 정확한 인터페이스를 확인하세요.

| 전역 옵션 | 의미 |
| --- | --- |
| `--session-id ID` | Codex 세션 식별자. 기본값은 `TAPL_SESSION_ID`, 없으면 격리된 legacy 범위 |
| `--db PATH` | DB를 사용하는 명령의 명시적 SQLite 경로 |
| `--config PATH` | 명시적 TOML 설정 파일 |
| `--version` | 설치 버전을 출력하고 종료 |
| `-h`, `--help` | 도움말을 출력하고 종료 |

DB를 명시하지 않으면 DB 사용 명령은 현재 작업 폴더의 `.tapl/tapl-{UUID}.db`를 선택하며 상위 DB를 찾지 않습니다. 설정은 정확한 작업 폴더의 `.tapl/config.toml`, 다음으로 `~/.tapl/config.toml`을 선택합니다. [설정](../guides/configuration.ko.md)을 참고하세요. Codex hook은 별도로 검증한 세션 메타데이터에서 Codex가 선택한 작업 영역을 정하며 관리 명령의 폴더 선택은 바뀌지 않습니다. Hook의 `--db`는 해석한 작업 영역의 DB를 가리켜야 합니다. [작업 영역 해석과 저장](../guides/storage.ko.md)을 참고하세요.

`init`, `doctor`, `compact-events`, `export-archive`, `update`, `upgrade`, 두 `install`·`uninstall` 범위, 모든 `config` 하위 명령, `reindex`, 공개 `searchd` 하위 명령은 `--json`(구조화 JSON)과 `--agent`(간결한 XML 유사 Agent 출력) 중 **하나**를 받습니다. `viewer`에는 두 출력 옵션이 없습니다. `--dry-run`은 `compact-events`, `install`, `uninstall`, `reindex`가 수행할 변경을 미리 보여 줍니다.

일부 DB·서비스 명령은 명시적 `--db`나 `--config`가 없으면 실행 전에 기존 설치를 갱신할 수 있습니다. 도움말과 버전은 handler 실행 전에 종료합니다. `doctor`는 DB 상태를 초기화할 수 있고 `config get`은 파일을 쓰지 않습니다.

## 명령 목록

| 명령 | 목적 |
| --- | --- |
| `init` | 작업 공간 DB 초기화 |
| `doctor` | 런타임·설정·DB·의존성 정보 출력 |
| `install user` / `install repo` | 선택한 클라이언트 연결·갱신 |
| `uninstall user` / `uninstall repo` | 연결 해제. 기본적으로 설정·데이터 보존 |
| `behavior review` / `approve` / `revoke` | 현재 폴더의 행동 지침 검토·개인 승인·철회 |
| `config get` / `set` / `unset` / `upgrade` | 지원 설정 읽기·수정 |
| `viewer` | Loopback에서 브라우저 Viewer 제공 |
| `update` | 공식 독립 설치의 신버전 확인 |
| `upgrade` | 공식 독립 설치의 신버전 설치 |
| `reindex` | 선택적 시맨틱 인덱스 생성 |
| `export-archive` | 지정한 아카이브가 포함된 로컬 DB 전체를 새 파일로 복사 |
| `compact-events` | 로컬 DB의 아카이브 훅 JSON 정리 |
| `searchd start` / `status` / `stop` | 선택적 Unix 소켓 시맨틱 데몬 관리 |

## init

```sh
taplctl init
taplctl init --workspace-root /path/to/workspace --json
taplctl --db /path/to/history.db init
```

`--workspace-root PATH`는 해당 폴더의 작업 공간을 명시적으로 초기화합니다. 전역 `--db`와 함께 사용할 수 없습니다. 생략하면 선택한 DB를 열거나 초기화합니다. 초기화는 클라이언트 연결을 설치하지 않습니다.

## doctor

```sh
taplctl doctor
taplctl --db /path/to/history.db doctor --json
```

TAPL·SQLite 버전, 설정, 선택 DB, 확장 로딩 기능, 스키마와 선택 의존성 상태를 출력합니다. 이 출력은 진단 정보이며 시맨틱 의존성이 없다고 전문 검색까지 사용할 수 없는 것은 아닙니다. 의도한 작업 공간에서 실행하거나 DB를 지정하세요. `--db`나 `--config`를 지정하지 않으면 활성 독립 설치에 연결된 사용자 범위와 현재 작업 폴더의 Codex·Claude Code MCP 및 훅 실행 경로도 갱신할 수 있습니다.

## install

```sh
taplctl install user --dry-run
taplctl install user
taplctl install repo --repo /path/to/repository --mode enforce
```

| 범위 옵션 | 기본값 |
| --- | --- |
| `user --codex-home PATH` | `~/.codex` |
| `user --claude-home PATH` | `~/.claude` (`--client claude-code` 사용) |
| `repo --repo PATH` | 현재 작업 디렉터리 |

두 범위의 공통 옵션입니다.

| 옵션 | 의미 |
| --- | --- |
| `--client {codex,claude-code}` | 연결 대상. 기본값 `codex` |
| `--taplctl-command COMMAND` | 같은 위치의 `tapl-mcp`·`tapl-hook`을 찾는 기준 실행 파일 |
| `--mode {observe,enforce}` | Hook 동작. 기본값 `observe` |
| `--tapl-config-policy {prompt,overwrite,merge}` | 기존 런타임 설정 정책. 기본값 `prompt` |
| `--force` | 관리 템플릿·설정 값이 기존 관리 값을 덮어쓰도록 허용 |
| `--dry-run` | 관리 파일 쓰기 미리 보기 |
| `--json` / `--agent` | 출력 형식 선택 |

`prompt`는 버전 변경 시 기존 런타임 설정 처리를 묻고 같은 버전의 설정은 보존합니다. 명시적 `merge`는 기존 값을 유지하고 생략된 키는 기본값을 상속하며 `overwrite`는 기본값으로 교체합니다. 두 명시적 정책은 같은 버전에서도 적용됩니다. `--force`는 관리 템플릿에도 영향을 주며 런타임 설정 처리는 명시적 정책으로 선택할 수 있습니다.

클라이언트와 사용자 또는 저장소 연결 범위를 선택하고 해당 호스트를 재시작한 뒤 hook·MCP 신뢰 단계를 완료하세요. 패키지 설치는 별개입니다. 독립 설치의 실제 실행 경로·자동 갱신·보존 규칙은 [Agent 연결](../getting-started/integrations.ko.md)에 있습니다.

## uninstall

```sh
taplctl uninstall user --dry-run
taplctl uninstall repo --repo /path/to/repository
taplctl uninstall user --purge-config --purge-db --dry-run
```

`user`는 Codex용 `--codex-home PATH` 또는 Claude Code용 `--claude-home PATH`를, `repo`는 `--repo PATH`를 받으며 기본값은 설치와 같습니다. 두 범위 모두 `--client {codex,claude-code}`(기본 `codex`)를 지원합니다. 두 범위 모두 `--dry-run`, `--json`, `--agent`와 다음 옵션을 받습니다.

| 옵션 | 연결 외 추가 삭제 대상 |
| --- | --- |
| `--purge-config` | 선택 범위의 `.tapl/config.toml` |
| `--purge-db` | 선택 범위의 현재 로컬 `.tapl/tapl-{UUID}.db`, 기존 `tapl.db`와 해당 `-wal`·`-shm`·`-journal` 보조 파일 |

기본 uninstall은 TAPL MCP 항목·인식되는 hook·설치 버전 표시를 제거합니다. Codex에서는 설치 후 수정되지 않은 [TAPL 위임 스킬](../getting-started/integrations.ko.md#연결-범위-선택)도 제거합니다. 무관한 클라이언트 설정·hook, TAPL 설정·DB·백업과 다른 작업 공간은 보존합니다. Purge 옵션은 독립적이므로 두 종류를 모두 지우려는 경우에만 조합하세요. DB 삭제 전 대상 DB를 사용하는 세션을 닫으세요.

`user` 대상은 선택한 클라이언트 설정(`--codex-home`, 기본 `~/.codex`, 또는 `--claude-home`, 기본 `~/.claude`)을 포함한 홈 디렉터리이며 모든 프로젝트 DB를 지우지 않습니다. 실행 파일과 서비스는 남습니다. 제거하려면 [설치 방법](../getting-started/installation.ko.md)을 따르세요. 보존된 설정만으로 해제한 연결이 다시 활성화되지는 않습니다.

모든 제거 옵션은 `~/.tapl/installation_id`와 다른 환경의 DB를 보존합니다. 다른 클라이언트의 설치 표시·설정한 위임 선호·세션 소유권이 있으면 purge도 공통 설정·데이터를 보존하며 JSON의 `preserved_shared`로 알립니다. UUID와 기존 DB 이전은 [로컬 식별자와 공유 이력](../guides/storage.ko.md)을 참고하세요.

## config

```text
taplctl [--config PATH] config get [KEY]
taplctl [--config PATH] config set KEY VALUE
taplctl [--config PATH] config unset KEY
taplctl [--config PATH] config upgrade [follow|add|keep]
```

`get`은 기본값을 포함한 실제 적용값을 읽습니다. `KEY`를 생략하면 전체 설정, `search` 같은 값을 지정하면 해당 절을 읽습니다. `set`은 TOML 값 문법으로 지원 키를 쓰며 `hybrid` 같은 enum 문자열은 따옴표를 생략할 수 있습니다. `unset`은 명시적 값을 지워 내장 기본값이 적용되게 합니다. 수정 시 주석과 무관한 설정을 보존하고 변경 후 전체 설정도 유효해야 합니다.

`config upgrade`는 적용 대기 중인 [프로필 전환](../guides/configuration.ko.md#행동-지시-프로필)을 미리 보여 줍니다. 전환 대상이 있을 때만 선택을 적용할 수 있습니다.

`set`이나 `unset`으로 설정을 바꾸면 현재 작업 공간의 시맨틱 색인을 백그라운드에서 다시 만들 수 있습니다. [검색 색인](../guides/search.ko.md#시맨틱-의존성과-색인)을 참고하세요.

```sh
taplctl config get
taplctl config get search.mode --json
taplctl config set search.mode hybrid
taplctl config set workflow.authoring_detail normal
taplctl config set viewer.allowed_origins '["https://tapl.example.com"]'
taplctl config unset workflow.authoring_detail
```

`workflow.authoring_detail`의 기본값은 `auto`이며 `get`은 이 설정 선택값을 반환합니다. 런타임 유효 상세도는 별도이며 직접 지정한 수준은 모드가 바뀌어도 고정됩니다. `unset`은 `auto`를 복원합니다. 활성 RUN이 없을 때의 동작·정책 갱신은 [작성 상세도](../guides/authoring-detail.ko.md)를 참고하세요.

지원 키는 다음과 같습니다.

| 키 | 값 |
| --- | --- |
| `workflow.authoring_detail` | `auto` (Fast → `minimal`, Standard → `normal`, Strict → `precise`), `precise`, `normal`, `minimal` |
| `behavior.delivery` | `adaptive`(기본값) 또는 `full` |
| `behavior.profiles` | 중복 없는 기능 ID 배열. [기본 6개](../guides/configuration.ko.md#행동-지시-프로필). `[]`는 추가 지시 해제. |
| `behavior.exclude` | 상속하는 기본값에서 제외할 ID 배열. 기본값은 `[]`. |
| `recall.enabled` | Boolean |
| `search.mode` | `semantic`, `bm25`, `word`, `hybrid` |
| `search.max_results` | 1 이상 정수 |
| `search.hybrid_semantic_ratio` | 0 이상 1 이하 숫자 |
| `search.semantic_provider` | `local`, `daemon`, `auto` |
| `search.searchd_model_idle_timeout_seconds` | 0 이상 정수 |
| `viewer.allowed_origins` | 중복 없는 HTTP(S) origin 문자열의 TOML 배열 |
| `subagents.enabled`, `subagents.setup_complete` | Boolean |
| `subagents.strategy` | `conservative`, `balanced`, `aggressive` |
| `subagents.preference` | 문자열 |
| `subagents.models.<model-id>` | 중복 없는 추론 수준 문자열의 TOML 배열. Codex는 하나 이상, Claude Code는 `[]`도 허용 |
| `subagents.profiles` | Profile inline table의 TOML 배열. 후보 모델·추론 수준 쌍은 허용 목록에 있어야 함 |

위임 행은 Codex의 `subagents.*` 키이며 Claude Code에는 `clients.claude-code.subagents.*`를 사용합니다. 추측한 모델 ID를 설정에 복사하지 마세요. 호스트의 실제 위임 도구 목록과 [SubAgent 설정](../guides/subagents.ko.md)을 사용합니다. 파일 범위·기본값·예제는 [설정](../guides/configuration.ko.md)을 참고하세요.

## behavior

현재 작업 폴더의 `.tapl/behavior.toml`을 관리합니다. `review`는 이스케이프한 파일 내용과 해시를 표시합니다. `approve`는 대화형 터미널에서 직접 확인해야 합니다. `revoke`는 파일이 없어도 해당 폴더의 승인을 지웁니다. 자동 설치를 실행하지 않으며 `--config`, `--db`, `--agent`, `--json`은 받지 않습니다. [파일 형식과 승인 절차](../guides/configuration.ko.md#개인-및-저장소-지침)를 참고하세요.

## viewer

```sh
taplctl viewer
taplctl viewer --port 9000
taplctl viewer --allowed-origin https://tapl.example.com
taplctl --db /path/to/history.db viewer
taplctl viewer status
taplctl viewer stop
```

Viewer를 새로 시작할 때 `--port PORT` 기본값은 `8000`입니다. `--allowed-origin ORIGIN`을 반복해 HTTP(S) 브라우저 origin을 추가할 수 있으며 CLI 값은 `viewer.allowed_origins`와 합칩니다. 경로 없이 스킴·호스트·선택 포트만 사용합니다.

`taplctl viewer`는 `127.0.0.1`에서 Viewer를 포그라운드로 시작하거나 기존 주소를 출력합니다. `status`는 주소와 시작 경로를 표시합니다. `stop`은 같은 사용자가 CLI로 시작한 Viewer에만 적용됩니다. 워크스페이스 선택·서비스 시작·프록시 접속·RUN 폐기는 [Viewer와 서비스](../guides/viewer.ko.md)를 참고하세요.

## update

```sh
taplctl update
taplctl update --json
```

`update`는 신버전만 확인합니다. 기존 `update --check`도 그대로 사용할 수 있습니다. `--json`으로 `current_version`, `latest_version`, `update_available`, `manifest_url`을 확인할 수 있습니다.

## upgrade

```sh
taplctl upgrade
taplctl upgrade --json
```

`upgrade`는 신버전을 다시 확인하고 검증을 거쳐 설치합니다. 스크립트에서는 `updated` 필드로 실제 버전 변경 여부를 확인하세요. 두 명령 모두 공식 독립 설치에서 사용할 수 있습니다. 채널과 버전 고정은 [설치](../getting-started/installation.ko.md#업데이트)를 참고하세요. 10.x 업데이터는 새 버전을 활성화한 뒤 연결된 실행 경로를 갱신합니다. 3.7.0에서 업데이트했다면 연결된 작업 폴더에서 `taplctl doctor`를 실행하고 클라이언트를 다시 시작하세요.

새 릴리스를 활성화하면 시맨틱 색인을 백그라운드에서 다시 만들 수 있습니다. `upgrade`, `config set`, `config unset`의 구조화된 출력에 선택적으로 포함되는 `reindex`는 백그라운드 확인이 예약되면 `status="scheduled"`, 예약에 실패하면 `status="failed"`와 `error`를 반환합니다. 색인 상태는 `taplctl reindex --dry-run --json`으로 확인하세요. [검색 색인](../guides/search.ko.md#시맨틱-의존성과-색인)을 참고하세요.

## reindex

```sh
taplctl reindex --dry-run --json
taplctl reindex --json
```

작업 공간 또는 `--db`로 선택한 DB의 시맨틱 색인을 갱신합니다. `--dry-run`은 모델 다운로드 없이 `needs_reindex`, `reusable`, `pending`, `stale`을 보여 줍니다. 실제 실행하면 `encoded`와 `removed`를 반환합니다. 첫 색인 자동 생성, 증분 갱신과 BM25 대체 동작은 [검색 색인](../guides/search.ko.md#시맨틱-의존성과-색인)을 참고하세요.

## export-archive

```sh
taplctl export-archive --run-id "RUN_ID" --output /path/to/private-backups/history.bak --json
```

현재 설치의 DB에서 `--run-id`에 해당하는 보관 기록을 확인하고 커밋된 WAL 내용을 포함해 **전체 DB**를 복사합니다. 다른 세션과 기억도 포함되므로 비공개 경로를 사용하세요. `--db`는 같은 로컬 DB만 받습니다. `--output`은 하드 링크를 지원하는 기존 디렉터리의 새 파일이어야 합니다. 기존 파일, SQLite 보조 파일과 충돌하는 경로, `.tapl/*.db`는 거절합니다. 설치 갱신과 Git 작업은 실행하지 않습니다. [저장 범위](../guides/storage.ko.md)를 참고하세요.

## compact-events

```sh
taplctl compact-events --dry-run --json
taplctl compact-events --apply --backup /path/to/private-backups/tapl-events.bak --json
```

기본 동작은 미리보기입니다. `--apply`에는 `--backup PATH`가 필요합니다. 전역 옵션 `--db PATH`는 현재 작업 영역의 설치 로컬 UUID DB를 가리킬 때만 받습니다. JSON은 이벤트 JSON의 논리 바이트와 `files_before`, `files_after`의 실제 DB·WAL 파일 크기를 구분해 표시합니다. JSON 변경을 커밋한 뒤 공간 회수를 마치지 못하면 종료 코드 1을 반환하고, JSON에 `status: committed-maintenance-pending`와 `maintenance_error`를 표시합니다. [정리 범위, 백업, 재시도](../guides/storage.ko.md#훅-이벤트-정리)를 참고하세요.

## searchd

```sh
taplctl searchd start
taplctl searchd status --json
taplctl searchd stop
```

| 하위 명령 | 출력 형식 외 옵션 |
| --- | --- |
| `start` | `--socket PATH`, `--idle-timeout SECONDS`, `--timeout-ms MS`, `--no-wait` |
| `status` | `--socket PATH`, `--timeout-ms MS` |
| `stop` | `--socket PATH`, `--timeout-ms MS` |

`--socket`은 `TAPL_SEARCHD_SOCKET`보다 우선하며 둘 다 없으면 `~/.tapl/searchd.sock`을 사용합니다. `--idle-timeout`은 0 이상이고 기본값은 `search.searchd_model_idle_timeout_seconds`(1800초)입니다. 데몬을 종료하지 않고 유휴 모델을 해제하며 `0`은 유휴 해제를 끕니다. `--timeout-ms`는 양수이며 기본값은 시작 준비 15000ms, 상태·중지 요청 250ms입니다. `--no-wait`는 준비를 기다리지 않고 반환합니다.

데몬은 Unix domain socket이 필요해 Windows에서는 사용할 수 없습니다. Windows는 로컬 시맨틱 검색이나 전문 검색 fallback을 사용할 수 있습니다. `searchd` 시작·중지는 Viewer나 호스트 MCP 프로세스를 시작·중지하지 않습니다. [검색](../guides/search.ko.md)을 참고하세요.
