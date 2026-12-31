# 문제 해결

[문서 홈](../README.ko.md) · [English](troubleshooting.md)

에이전트가 TAPL을 사용하는 작업 폴더에서 시작하세요. 워크스페이스는 해당 폴더의 `.tapl/tapl-{UUID}.db`를 사용하며 부모 DB를 검색하지 않습니다. 기록이 없어 보인다면 설치 범위, 설정 범위, 활성 세션 식별자도 확인해야 합니다.

Claude의 MCP 설정 원본 선택·이름공간 소유자 누락·hook 재로드·Agent 모델·effort는 [Claude Code 문제 해결](../getting-started/claude-code.ko.md#검증과-문제-해결)을 참고하세요. 설치·제거 명령의 기본 클라이언트는 Codex이며, Claude Code 연결 관리에는 `--client claude-code`를 붙입니다.

## 런타임과 설정 확인

```sh
taplctl --version
taplctl doctor --json
taplctl config get
```

`doctor`는 DB 경로, SQLite·런타임 정보, 적용 설정을 보고합니다. DB를 여는 명령은 누락된 DB를 초기화할 수 있으므로 의도한 워크스페이스에서 실행하세요. 다른 폴더에서 진단한 결과가 원래 워크스페이스를 나타낸다고 가정하지 마세요.

| 증상 | 확인과 해결 |
| --- | --- |
| `tapl-mcp` 프로세스가 여러 개 보임 | Agent stdio 연결마다 경량 프록시 하나가 실행됩니다. [공유 데몬](../reference/mcp.ko.md#shared-daemon) 수를 확인할 때는 설치본, 모델 캐시 경로, 검색 소켓이 같은지 살펴보세요. 업데이트 전부터 실행 중인 클라이언트는 다시 연결하세요. |
| 공유 데몬이 시작되지 않거나 연결이 끊김 | 런타임 디렉터리가 현재 사용자 전용이고 쓰기 가능한지 확인하세요. 독립 실행이 필요하면 호스트 환경에 `TAPL_DAEMON=0`을 설정하고 호스트를 재시작하세요. 변수를 제거하고 다시 연결하면 공유 방식으로 돌아옵니다. 쓰기 응답이 유실됐다면 재시도 전에 RUN이나 설정을 확인하세요. |
| 호스트에 TAPL 도구가 보이지 않음 | `taplctl doctor`를 실행하고 [에이전트 연결](../getting-started/integrations.ko.md) 또는 [Claude Code](../getting-started/claude-code.ko.md#연결과-제거)에서 설치 방식·클라이언트·범위에 맞는 연결 명령을 다시 실행한 뒤 해당 호스트를 재시작합니다. |
| 독립 설치 후 `taplctl`을 찾지 못함 | 설치기가 출력한 `PATH` export를 적용하고 셸 프로필에 저장한 뒤 터미널을 다시 엽니다. Windows도 PATH 갱신 후 셸을 다시 엽니다. |
| 설치 버전이나 채널이 예상과 다름 | `taplctl update --check --json`의 `current_version`, `latest_version`, `manifest_url`을 비교하세요. `taplctl upgrade`로 신버전을 설치합니다. `upgrade` 명령이 없는 구버전에서는 운영체제에 맞는 [독립 설치 프로그램](../getting-started/installation.ko.md)을 다시 실행하세요. Homebrew 설치는 Homebrew로 갱신합니다. |
| Homebrew formula 충돌 | 채널 전환 전에 현재 formula를 제거합니다. 기존 `taplctl-semantic`은 [이전 명령](../getting-started/installation.ko.md#macos와-homebrew)으로 `taplctl`로 이동하세요. |
| 설정 변경이 적용되지 않음 | `taplctl config get`의 적용 값과 경로를 확인합니다. 명시적 설정이나 저장소 설정이 사용자 설정과 다른 파일을 선택할 수 있습니다. [설정](configuration.ko.md)을 보세요. |

### 재시작 후 MCP 연결이 실패할 때

`.tapl/run`은 그대로 두고 클라이언트를 다시 연결하세요. [공유 데몬](../reference/mcp.ko.md#shared-daemon)은 이전 실행의 연결 파일을 자동으로 복구할 수 있습니다. 프로세스가 서버 잠금을 계속 보유하면 TAPL은 해당 파일을 보존합니다. 시간 초과나 서버 검증 실패만으로 다른 데몬을 시작하지 않습니다.

문제가 계속되면 운영체제와 클라이언트, `transport closed` 직전의 첫 `tapl-mcp` 오류를 기록하세요. `endpoint.json` 내용은 공유하지 마세요. 연결 정보 대기 시간 초과는 프록시가 유효한 연결 정보를 얻지 못했다는 뜻입니다. 연결 시간 초과는 제한 시간 내에 연결 협상을 마치지 못했다는 뜻입니다.

<a id="windows-start-lock"></a>

### Windows에서 `start.lock` 접근이 거부될 때

`transport closed` 앞에 `Permission denied`와 `start.lock`이 표시되면 공유 데몬 기동에 필요한 잠금 파일을 열지 못한 것입니다. `TAPL lock busy`는 파일을 열었지만 잠금을 얻지 못한 경우입니다. [공유 데몬의 자동 복구](../reference/mcp.ko.md#shared-daemon)가 작동하면 `tapl-mcp`가 표준 오류에 `Using standalone stdio`를 남깁니다. 이 연결은 독립 프로세스를 사용하므로 메모리 사용량이 늘어날 수 있습니다.

오류에 표시된 전체 파일 경로를 PowerShell 프롬프트에 따옴표 없이 입력하세요. 다음 명령은 현재 셸 계정, 디렉터리와 파일의 접근 제어 목록(ACL), 읽기 전용 속성을 확인합니다.

```powershell
$lock = Read-Host 'Full path to start.lock'
$dir = Split-Path -LiteralPath $lock
[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
Get-Acl -LiteralPath $dir | Format-List Owner, AccessToString
if (Test-Path -LiteralPath $lock) {
    Get-Item -Force -LiteralPath $lock | Select-Object Attributes
    Get-Acl -LiteralPath $lock | Format-List Owner, AccessToString
}
```

VS Code와 `tapl-mcp`의 실제 실행 계정이 이 셸과 같은지 확인하세요. 각 계정에는 `.tapl\run` 아래에 전용 디렉터리를 만들 권한이 필요합니다. 표준 오류에 `Windows account SID`가 표시되면 TAPL이 프로세스의 실행 계정을 확인하지 못해 공유 디렉터리 접근을 건너뛴 것입니다. 업데이트 후에는 다시 연결하고 현재 오류에 표시된 경로를 확인하세요. TAPL은 이전 실행 디렉터리를 그대로 둡니다.

[Windows용 Python의 `0o700`](https://docs.python.org/3/library/os.html#os.mkdir)은 새 실행 디렉터리 접근을 생성 계정과 관리자로 제한할 수 있습니다. 디렉터리에는 데몬 인증 정보가 있으므로 권한을 일괄 변경하거나 잠금 파일을 삭제하지 마세요. `endpoint.json` 내용은 공유하지 마세요.

독립 실행을 강제하려면 작업을 저장하고 VS Code 창을 모두 닫은 뒤 프로젝트 폴더의 외부 PowerShell에서 `$env:TAPL_DAEMON = '0'`을 설정하고 `code .`을 실행하세요. Codex가 변수를 전달하지 않으면 사용 중인 Codex 설정의 `[mcp_servers.tapl.env]`에 `TAPL_DAEMON = "0"`을 추가하고 다시 연결하세요. 공유 모드로 돌아가려면 추가한 설정을 제거하고 새 셸에서 VS Code를 다시 여세요.

## Viewer와 VS Code

| 증상 | 확인과 해결 |
| --- | --- |
| Viewer에서 워크스페이스를 요청함 | `.tapl/tapl-{UUID}.db`가 있는 폴더를 선택하거나 `taplctl init --workspace-root /path/to/workspace`로 의도한 폴더를 초기화합니다. 로그인 서비스는 저장소 밖에서 시작할 수 있습니다. |
| 8000 포트 사용 중 | `taplctl viewer status`로 실행 중인 Viewer를 찾습니다. 다른 프로그램이 8000번 포트를 사용 중이면 `taplctl viewer --port 9000`으로 시작합니다. |
| Agent 안내에 Viewer 링크가 없음 | 링크는 필요한 경우에만 안내합니다. `taplctl viewer status`를 확인하고 `taplctl viewer`를 실행해 시작 오류를 확인합니다. Viewer는 시작을 조정하는 데 루프백 UDP 18080번 포트를 사용합니다. 다른 프로그램이 사용하고 있다면 해당 포트를 비웁니다. |
| Viewer 페이지는 열리지만 데이터 조회 실패 | 워크스페이스의 읽기·탐색 권한과 SQLite WAL/SHM 보조 파일을 확인합니다. 보호된 WAL 디렉터리에도 없는 보조 파일을 생성할 권한이 필요할 수 있습니다. [DB 접근](viewer.ko.md#db-접근과-보호된-서비스)을 보세요. |
| Viewer가 스키마 불일치를 안내함 | 구버전 DB는 Viewer 서비스 밖에서 쓰기 권한으로 마이그레이션하고, 신버전 DB는 TAPL을 업그레이드합니다. [DB 접근](viewer.ko.md#db-접근과-보호된-서비스)을 보세요. |
| 프록시·터널에서 `Origin is not allowed.` 표시 | 공개 HTTP(S) origin을 `--allowed-origin` 또는 `viewer.allowed_origins`로 정확히 허용하고 서비스를 재시작합니다. origin에는 경로가 없습니다. [Viewer](viewer.ko.md#역방향-프록시와-터널)를 보세요. |
| RUN 폐기 확인 버튼이 비활성 | 표시된 전체 RUN ID를 대소문자·공백까지 정확히 입력하거나 붙여 넣습니다. 취소하면 모든 기록이 유지됩니다. |
| VS Code가 MCP를 실행하지 못함 | [확장 호스트의 실행 파일 검색 위치](vscode.ko.md#설치와-열기)를 확인합니다. 검색 범위 밖에 설치했다면 `config.toml`의 `viewer.mcp_path`를 MCP 실행 파일의 절대 경로로 설정합니다. |
| VS Code에 다른 폴더나 RUN이 표시됨 | VS Code에서 사용할 워크스페이스 폴더를 연 뒤 대시보드에서 RUN 탭을 선택합니다. 워크스페이스별로 선택한 원본 DB와 RUN ID를 기억합니다. |
| 메모리 또는 RUN 폐기 UI가 없음 | 확장이 사용하는 `tapl-mcp` 실행 파일의 버전을 확인합니다. 메모리는 서버가 지원해야 합니다. RUN 폐기는 선택한 로컬 RUN을 폐기할 수 있고 서버가 Viewer 폐기 도구를 제공할 때 사용할 수 있습니다. [VS Code 기능 조건](vscode.ko.md#공유-viewer와-기능-조건) |
| VS Code 화면이 갱신되지 않음 | **Developer: Show Running Extensions**로 활성 상태를 확인한 뒤 **TAPL Workflow: Refresh Workflow Views**를 실행합니다. 실행 파일 문제를 고친 뒤 VS Code를 재시작합니다. |

## 검색과 수명주기 확인

| 증상 | 확인과 해결 |
| --- | --- |
| 의미 검색이 BM25로 대체됨 | `taplctl doctor`와 `taplctl reindex --dry-run --json`을 실행합니다. 의존성이 없으면 [설치 프로그램](../getting-started/installation.ko.md)을 다시 실행하세요. 모델 다운로드 연결과 캐시 권한을 확인한 뒤 `taplctl reindex`로 대기 중인 기록을 처리하세요. [검색](search.ko.md)을 참고하세요. |
| Windows에서 `searchd`를 쓸 수 없음 | 선택 의존성을 갖춘 로컬 의미 검색 provider나 BM25를 사용합니다. 데몬은 Unix 소켓이 필요합니다. |
| CLI는 10.x인데 에이전트가 3.x를 실행하거나 `tapl-mcp`를 찾지 못함 | 연결한 작업 폴더에서 `taplctl doctor`를 실행한 후 호스트를 다시 시작하고 훅 신뢰를 확인하세요. 경로를 직접 지정했다면 [활성 설치 경로](../getting-started/integrations.ko.md#독립-설치의-실행-파일-경로)를 확인하세요. |
| MCP에서 현재 작업이 보이지 않음 | 모든 호출에 같은 hook `session_id`를 전달합니다. Codex에서 생략하면 격리된 legacy 범위를 선택합니다. Claude Code는 정확한 `claude-code:` hook 소유자가 필요하며 읽기에서도 생략을 거부합니다. MCP 전송 연결 자체는 대화 식별자가 아닙니다. |
| 간단한 답변이 Viewer에 나타나지 않음 | [도구 없이 끝난 답변](../concepts/workflow.ko.md#direct-answers)은 처리 이벤트만 남을 수 있습니다. 빈 RUN이 남는다면 제출과 Stop 훅에 같은 턴 ID가 전달되는지 확인하세요. |
| 작업 프로필에 모델 후보가 없음 | [허용 목록](subagents.ko.md)에서 선택할 수 있습니다. 설정 완료·위임 활성화·호스트의 모델 지원 여부와 Codex의 `tapl-subagents` 스킬 로드를 확인하세요. |
| 작업 시작·dispatch가 거부됨 | `tapl_get_next` 권고와 `tapl_validate_state` 오류를 확인합니다. 계획, 실행 승인, 완료된 의존 작업, 병렬 작업의 겹치지 않는 소유 경로를 확인합니다. |
| 병렬 작업 완료에서 실행이 거부됨 | 활성 dispatch manifest가 반환한 정확한 `execution_id`를 사용합니다. 중단 후에는 원래 배치를 복구하거나 취소한 뒤 재시도합니다. |
| 종료 시 `review_required` 반환 | 저장 요청이나 중단된 검토가 남았는지 확인합니다. 원래 `expected_run_id`로 재시도합니다. 후보 없는 일반 완료는 자동 생략합니다. [연상 기억](memory.ko.md)을 참고하세요. |
| 완료 또는 보관 시 `stale_run` 반환 | `tapl_get_run`으로 원래 RUN을 조회합니다. 재시도해도 원래 ID를 유지하세요. 이전 MCP 클라이언트는 두 호출에 필수 `expected_run_id`를 추가한 뒤 다시 연결하세요. [MCP 참조](../reference/mcp.ko.md)를 참고하세요. |
| 메모리 수정에서 revision 충돌 | 현재 메모리를 읽고 바뀐 내용을 검토한 뒤 명시적 사용자 요청 범위에서 현재 `expected_revision`을 사용합니다. |

수명주기 오류를 DB 삭제나 다른 세션 식별자 사용으로 우회하지 마세요. 작업에 구체적 차단 사유와 다음 행동을 유지합니다. 유효한 전이는 [워크플로](../concepts/workflow.ko.md)와 [MCP 참조](../reference/mcp.ko.md)를 참고하세요.

TASK 완료 후에도 `requirement_coverage` 경고가 남으면 `tapl_get_status(full=true)` 또는 보관한 PLAN에서 ID·버전·역할·요구한 방식과 실제 근거를 비교하세요. 바뀐 기준은 새 근거가 필요합니다. 빠진 검증은 해당 기준에 연결한 후속 작업에서 보완합니다. 실제 범위 변경만 계획에 반영하세요. 범위가 같은 질문은 계획 갱신이 필요 없습니다. 검증 작업이 차단되면 유효한 결과가 있는 기준을 확인하고 의존성을 해결한 뒤 작업을 재개하세요. 진행을 위해 차단된 작업을 건너뛰면 미완료 항목을 놓칠 수 있습니다. [MCP 레퍼런스](../reference/mcp.ko.md)를 참고하세요.

## 해결되지 않은 문제 보고

[GitHub Issues](https://github.com/qkdxorjs1002/tapl/issues)에 OS, 관련 TAPL·호스트 클라이언트와 버전·VS Code·확장 버전, 설치 방식, 실행 파일 경로, 정확한 재현 절차, 필요한 범위의 `doctor`·오류 출력을 첨부합니다. 비밀과 비공개 워크스페이스 내용은 제거하세요. 보안 취약점은 [비공개 취약점 보고](https://github.com/qkdxorjs1002/tapl/security/advisories/new)를 사용합니다.

이 해결 방법은 CLI·Viewer·확장 지원 계약과 세션·런타임 회귀 테스트를 근거로 합니다. 로컬 검증 명령은 [기여와 검증](../development/contributing.ko.md), 서명·게시 실패는 [릴리스](../development/releases.ko.md)를 보세요.
