# 로컬 식별자와 공유 이력

[문서 홈](../README.ko.md) · [English](storage.md)

TAPL은 선택한 작업 영역의 `.tapl/tapl-{UUID}.db`에 각 로컬 환경의 기록을 저장합니다. 이력 검색·아카이브·메모리 회상·Viewer는 같은 폴더의 다른 `tapl-*.db`도 읽습니다. 워크플로 변경은 로컬 DB에만 기록합니다.

클라이언트 연결만으로 워크플로 DB를 하나 더 만들지는 않습니다. Codex와 Claude Code는 폴더의 설치 UUID·DB·이력 조회를 공유하며 Claude 소유자 ID는 별도 이름공간을 사용합니다. [클라이언트 제거 보호](../getting-started/claude-code.ko.md#연결과-제거)는 공통 설정과 이력을 보존합니다.

Codex hook은 도구가 다른 폴더에서 실행되어도 Codex에서 선택한 폴더를 작업 영역으로 사용합니다. Hook 이벤트에는 여전히 존재하는 절대 경로 `cwd`가 필요합니다. TAPL은 일반 파일을 가리키는 절대 경로 `transcript_path`에서 1 MiB 이내의 첫 JSONL 레코드만 읽으며 해당 경로의 symlink는 거부합니다. 레코드 유형은 `session_meta`, `payload.cwd`는 존재하는 절대 디렉터리여야 하며 다음 중 하나의 신원 검증을 통과해야 합니다.

- 주 세션: 메타데이터 ID가 hook의 `session_id`와 정확히 일치합니다.
- Subagent: hook의 비어 있지 않은 별도 `agent_id`가 메타데이터 ID와 일치하고, `source.subagent.thread_spawn.parent_thread_id`가 hook의 `session_id`와 일치합니다. 메타데이터 최상위에도 `parent_thread_id`가 있으면 같은 값이어야 합니다.

Subagent의 hook 이벤트는 계속 부모 세션 소유로 기록하며 작업 영역 해석으로 실행 승인을 부여하지 않습니다. 이후 원문 대화 레코드를 검색하거나 조상 관계를 추론하지 않습니다. Codex는 부모 hook ID 동작을 명시하고 transcript 형식이 안정된 hook 인터페이스가 아니라고 안내하므로, 알 수 없는 메타데이터는 아래 fallback을 유지합니다. [Codex hook 입력](https://learn.chatgpt.com/docs/hooks#common-input-fields)을 참고하세요.

해석한 폴더를 기준으로 hook의 DB·설정·자동 설치 갱신을 선택합니다. Hook의 `--db` 재정의도 해당 폴더의 DB를 가리켜야 합니다. 메타데이터가 없거나 읽을 수 없거나 크기 제한을 넘거나 형식·검증이 잘못되면 이벤트의 기존 절대 경로 `cwd`로 돌아갑니다. 따라서 사용 가능한 메타데이터가 없는 호스트에서는 이벤트마다 폴더를 선택하는 동작이 유지됩니다. Claude Code hook은 이벤트 `cwd`를 계속 사용하고, 관리 CLI는 선택한 폴더나 현재 폴더를 사용하며, MCP 서버는 시작 폴더에 고정됩니다.

`repo/packages/app`을 작업 영역으로 선택하면 독립된 이력을 가집니다. 선택한 작업 영역이 `repo`인 Codex 세션에서 도구만 그 하위 폴더에서 실행하면 hook은 `repo`를 계속 사용합니다. 작업 영역 해석은 Git 상위를 탐색하거나 기존 DB를 이동·삭제·병합하지 않습니다.

## 영속 설치 식별자

기본 쓰기 DB가 처음 필요한 작업에서 임의의 UUID v4를 `~/.tapl/installation_id`에 생성합니다. 동시에 시작해도 하나의 완성된 값을 재사용합니다. 같은 로컬 사용자 환경의 모든 워크스페이스는 같은 UUID 접미사를 사용하며, 기록 자체는 각 워크스페이스에 남습니다. 이 식별자는 호스트 계정·대화 세션·클라이언트 설치 ID와 독립적입니다.

식별자 파일은 `config.toml`과 분리되어 있습니다. `--purge-config`와 `--purge-db`를 포함한 TAPL 제거에서도 보존합니다. 따라서 재설치하면 같은 DB 이름을 선택합니다. 실행 파일만 제거할 때도 이 파일은 남습니다.

UUID는 로컬 사용자의 홈 디렉터리를 따릅니다. 홈을 다른 환경에 복사하면 식별자도 복사됩니다. 식별자가 잘못됐으면 임의로 재발급하지 않고 오류를 표시합니다. 백업이나 본인의 로컬 DB 파일명에서 원래의 정규 UUID v4를 복원하세요. 읽기 전용 Viewer 탐색은 식별자를 생성하지 않습니다.

## 기존 DB 이전

업그레이드 전에 기존 TAPL MCP 서버·hook과 다른 DB 사용 프로세스를 종료하세요. 다음 기본 쓰기 초기화에서 `.tapl/tapl.db`를 `.tapl/tapl-{UUID}.db`로 이전합니다. 예를 들면 다음과 같습니다.

```sh
taplctl init --workspace-root /path/to/workspace
```

TAPL은 기존 DB를 확인하고 커밋된 WAL 데이터를 반영한 뒤, 독점 접근을 확보하고 SQLite 연결을 닫아 목적 파일을 덮어쓰지 않고 이동합니다. 파일명 이전에 성공하면 기존 `tapl.db` 이름은 없어집니다. DB를 병합하거나 파일명 이전 전용 백업을 별도로 생성하지는 않습니다. 기존 스키마 업그레이드의 버전별 백업 동작은 유지합니다.

사용 중인 DB, 지원하지 않거나 잘못된 원본, 기존 목적 파일 또는 목적 파일의 보조 파일이 있으면 이전을 중단하고 원본을 보존합니다. 표시된 원인을 해결한 뒤 다시 실행하세요. 이전이 중단된 뒤에는 `.tapl/.legacy-migration.lock`을 제거하기 전에 두 파일명을 확인해야 합니다. 실행 중인 프로세스의 잠금은 제거하지 마세요. 파일명 이전을 되돌리려면 모든 TAPL 프로세스를 종료한 뒤 완전한 DB를 이전 이름으로 이동합니다. 스키마 백업을 복원하기 전에는 이후 기록을 별도로 보존하세요.

읽기 전용 Viewer는 이전 전의 기존 DB도 살펴볼 수 있지만 직접 이전하지 않습니다. 이전하면 원본 파일명이 바뀌므로 Viewer를 새로 고치세요. 관리 명령의 명시적 `--db PATH`는 계속 그 파일을 선택합니다.

읽기 전용 조회는 마이그레이션 없이 schema 14·15를 지원합니다. schema 15는 재사용 키워드 목록·별칭·기억 연결을 추가하며 쓰기 업그레이드 전에 `.pre-v15.bak`으로 백업하고 기존 기억 내용·색인을 보존합니다. schema 14의 목록은 읽을 때 기존 키워드에서 도출합니다. 목록 병합은 로컬 DB에만 쓰며 다른 DB의 목록은 읽기 전용입니다. 병합해도 기존 기억 내용·검색 색인은 유지합니다. [기억 설정과 업그레이드](memory.ko.md#설정과-업그레이드)를 참고하세요.

## 여러 DB 조회

선택한 작업 폴더만 탐색하며 부모 폴더나 Git 루트는 찾지 않습니다. 같은 폴더의 `.tapl`에 다른 환경의 `tapl-*.db`를 두면 이력을 참조할 수 있습니다. symlink DB와 디렉터리는 따라가지 않습니다.

검색·아카이브 목록·메모리 회상은 읽을 수 있는 원본을 합칩니다. 결과에는 정확한 DB 파일명인 `source_db`가 포함됩니다. 항목·아카이브·메모리·RUN 상세를 요청할 때 이 값을 전달하세요. DB마다 항목 번호와 아카이브 slug가 같을 수 있으므로 ID만으로 다른 환경의 기록을 구분할 수 없습니다. `source_db`를 생략하면 로컬 이력을 선택합니다.

```json
{"session_id":"<current-hook-session-id>","item_id":42,"source_db":"tapl-123e4567-e89b-42d3-a456-426614174000.db","compact":true}
```

위 예시는 `tapl_get_item` 인자이며 실제 검색 결과의 파일명을 사용해야 합니다. Viewer는 상세 열기와 새로 고침에서 원본 선택을 유지합니다. 다른 환경의 RUN도 보여주지만 확인을 통한 폐기는 로컬 RUN만 지원합니다.

검색은 서로 다른 인덱스의 원점수를 직접 비교하지 않고 DB별 순위를 합친 뒤 전체 결과 제한을 적용합니다. 아카이브와 수동 메모리 페이지 제한도 통합 결과에 적용합니다. 읽을 수 없거나 손상됐거나 호환되지 않는 원본은 `source_errors`에 표시하고 정상 원본은 계속 조회합니다. 읽는 동안 다른 환경의 DB를 마이그레이션하지 않으며 소유자가 업데이트해야 합니다. 자동 회상은 기존 바이트 제한을 유지하며 생략한 원본 오류 수를 `source_errors_omitted`로 요약할 수 있습니다.

다른 환경 메모리의 변경·삭제는 거절합니다. 완료 시 `memory_uses`에도 `source_db`를 포함하세요. 다른 환경의 사용 기록은 읽기 전용 skip으로 보고하며 해당 DB의 기억을 강화하지 않습니다. 다른 DB에 같은 메모리 ID가 있어 원본 생략이 모호하면 원본을 전달할 때까지 사용 기록을 거절합니다. [메모리](memory.ko.md)와 [MCP 참조](../reference/mcp.ko.md)를 참고하세요.

## 훅 이벤트 정리

TAPL은 일반 Codex 및 Claude Code 훅의 이벤트 행, 세션과 RUN ID, 도구명, 시각, 진단 메시지를 저장합니다. `PreToolUse`, `PostToolUse`, `PermissionRequest`, `Stop`, `UserPromptSubmit`, `PostCompact`의 JSON은 빈 객체로 저장합니다. `SessionStart`는 컨텍스트 압축 후 시작을 판별할 수 있도록 제공된 `source`도 보존합니다. 훅 실행 중에는 입력 전체를 사용합니다.

로컬 설치의 DB가 있는 작업 영역에서 기존 아카이브 훅의 정리 대상을 미리 보고 적용할 수 있습니다.

```sh
taplctl compact-events --dry-run --json
taplctl compact-events --apply --backup /path/to/private-backups/tapl-events.bak --json
```

현재 설치의 로컬 UUID DB를 선택합니다. 위 7종 가운데 `observe` 또는 `enforce` 모드이고 아카이브된 RUN과 세션 소유자가 같은 이벤트의 JSON을 정리합니다. 다른 유형의 이벤트, 활성·대기 RUN, 이벤트 행과 메타데이터, 승인, 기억, 참조 증빙은 보존합니다. 유효하지 않거나 객체 형식이 아닌 JSON은 건너뛴 건수로 표시합니다. 미리보기는 DB 내용을 변경하지 않으며 조회 중 SQLite가 [WAL 보조 파일](viewer.ko.md#db-접근과-보호된-서비스)을 만들 수 있습니다.

JSON 변경 대상이 있으면 존재하는 백업 디렉터리와 새 백업 파일명이 필요합니다. 백업에는 정리 전 데이터가 들어 있으므로 비공개로 보관하세요. TAPL은 변경 전에 일관된 SQLite 백업을 만들고 `VACUUM`으로 파일 공간을 회수합니다. 백업과 SQLite 임시 파일에 필요한 여유 공간을 확보하세요. JSON 변경 후 공간 회수가 지연되면 DB를 사용 중인 연결을 닫고 재시도하세요. 미리보기 대상이 0건이면 같은 백업 경로를 사용하고, 새 변경 대상이 있으면 새 경로를 지정하세요. 백업 복원 전에는 DB 사용 프로세스를 종료하고 백업 이후의 기록을 별도로 보존하세요.

[compact-events CLI 참조](../reference/cli.ko.md#compact-events)를 참고하세요.

## 제거와 공유 범위

`--purge-db`는 선택한 범위의 로컬 UUID DB, 기존 DB와 해당 SQLite 보조 파일을 제거합니다. 다른 환경의 DB·백업·`~/.tapl/installation_id`는 보존합니다. `--purge-config`는 설정만 제거합니다. [CLI 제거 옵션](../reference/cli.ko.md#uninstall)을 참고하세요.

탐색은 로컬 파일을 읽으며 Git 추적은 저장소 설정에 따릅니다. 이력을 전달하려면 쓰기 프로세스를 종료하거나 WAL에 남은 커밋 기록까지 포함하는 일관된 SQLite 백업을 만드세요. 여러 clone에서 같은 설치 식별자를 사용하면 동일한 DB 파일에 변경이 생겨 바이너리 병합 충돌이 발생할 수 있습니다.

작업물 커밋이 승인되면 Agent는 작업물을 먼저 커밋합니다. `tapl_finish_run`으로 RUN 결과를 기록하고 `tapl_finish_archive`가 성공할 때까지 기다립니다. `git check-ignore --quiet --no-index -- <db-path>`로 로컬 DB 경로를 확인하고 Git 무시 규칙에 해당하지 않을 때만(종료 코드 1) 진행합니다. Git이 이미 추적 중인 DB에도 같은 검사를 적용합니다. 해당 아카이브가 담긴 새 SQLite 스냅샷을 스테이징하고 변경된 DB 경로만 별도 커밋한 뒤 커밋을 검증합니다. 다른 스테이징 항목은 보존합니다. DB만 커밋하도록 명시적으로 요청한 경우에도 같은 아카이브 확인과 Git 무시 검사를 적용합니다. `enforce` 훅은 RUN이 종료된 뒤 [Git 쓰기를 차단](../concepts/workflow.ko.md#검증과-종료)할 수 있습니다.

## 관련 문서

[설정](configuration.ko.md) · [설치](../getting-started/installation.ko.md) · [검색](search.ko.md) · [Viewer](viewer.ko.md) · [문제 해결](troubleshooting.ko.md)
