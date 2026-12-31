# 설치

[문서 홈](../README.ko.md) · [English](installation.md)

플랫폼에 맞는 TAPL 실행 파일을 설치한 뒤 [Codex 또는 Claude Code에 연결](integrations.ko.md)합니다. 패키지 채널·클라이언트·사용자/저장소 연결 범위는 별개의 선택이며 두 클라이언트는 같은 실행 파일을 사용합니다. [Agent에게 설치와 연결을 맡길 수도 있습니다](integrations.ko.md#agent에게-tapl-설치-맡기기).

Codex와 Claude Code 모두 **10.x로 업데이트하는 것을 권장합니다.** GitHub Latest와 독립형 설치 프로그램, Homebrew의 `taplctl` formula는 현재 안정 버전을 따릅니다. 기존 설치는 [업데이트](#업데이트)를 참고하세요.

<a id="release-lines"></a>

### 3.x 유지

기존 작업 방식이 필요할 때만 [`maintenance/3.x`](https://github.com/qkdxorjs1002/tapl/tree/maintenance/3.x)를 사용하세요. [3.7.0](https://github.com/qkdxorjs1002/tapl/releases/tag/3.7.0)은 [Linux](#linux) 버전 고정 예제의 `TAG`에 `3.7.0`을 넣거나 [Windows 진입 스크립트](#windows)에 `-Version 3.7.0`을 붙여 설치합니다. Linux 설치 프로그램은 더 높은 버전을 유지하므로 10.x가 이미 있다면 `TAPL_INSTALL_ROOT`와 `TAPL_BIN_DIR`을 모두 별도 경로로 지정하세요.

**버전 고정은 설치할 버전을 지정합니다.** 별도 지정이 없으면 `taplctl update`는 계속 Latest를 확인하며 `taplctl upgrade`는 3.7.0에서 10.x로 이동할 수 있습니다. 3.x를 유지하려면 매번 출시된 3.x 태그를 지정하세요. Windows에서는 `-Version`으로 진입 스크립트를 다시 실행합니다. Linux에서는 확인이나 업그레이드 한 번에만 사용할 manifest를 지정할 수도 있습니다.

```sh
TAPL_INSTALL_MANIFEST_URL="https://github.com/qkdxorjs1002/tapl/releases/download/3.7.0/taplctl-install-manifest.json" taplctl upgrade
```

## 요구사항

- `venv`를 포함한 Python 3.11 이상. Homebrew formula는 `python@3.12`를 사용합니다.
- FTS5를 지원하는 SQLite. 로컬 의미 검색에는 확장 로딩도 필요합니다.
- Formula 설치에는 Homebrew, Linux 설치에는 `curl`.
- Windows 설치에는 Windows 10/11과 PowerShell 5.1 이상 또는 PowerShell 7.
- 선택 사항인 Viewer에는 브라우저, 확장에는 VS Code.

TAPL wheel은 플랫폼 독립적이지만 의존성에는 호환 wheel이 필요합니다. 드문 아키텍처, 아주 새로운 Python 버전, Alpine 같은 musl 기반 Linux는 로컬 빌드 도구가 필요할 수 있습니다. 소스 개발은 `uv`를 사용합니다. [기여 안내](../development/contributing.ko.md)를 참고하세요.

### 검색 자동 설정

공식 설치 프로그램은 누락된 로컬 검색 의존성을 설치하고 SQLite 벡터 확장 로딩을 확인합니다. 선택한 `search.model`(기본값 `koen-e5-tiny-int8`)과 토크나이저를 Hugging Face의 고정 리비전에서 준비합니다. 없거나 손상된 파일만 받으며 두 파일의 SHA-256이 일치해야 사용합니다. 설치 시와 실행 시 같은 `TAPL_MODEL_CACHE`를 지정하면 캐시 위치를 변경할 수 있습니다.

호환 패키지가 없거나 검색 설정이 실패하면 경고 후 기본 CLI와 전문 검색을 사용할 수 있습니다. 필수 파일 다운로드, wheel 무결성 검사와 기본 설치는 성공해야 합니다. 다시 시도하려면 설치 프로그램을 재실행하세요. 자동 색인과 수동 복구 방법은 [검색](../guides/search.ko.md)을 참고하세요.

<a id="macos와-homebrew"></a>

## macOS·Linux에서 Homebrew 사용

Tap을 추가한 뒤 formula **하나만** 선택합니다.

```sh
brew tap qkdxorjs1002/tap

# 안정판
brew trust --formula qkdxorjs1002/tap/taplctl
brew install taplctl

# 선택 사항. 프리릴리스를 포함한 채널
brew trust --formula qkdxorjs1002/tap/taplctl-pre
brew install taplctl-pre
```

`taplctl`은 현재 안정 버전을 따릅니다. `taplctl-pre`는 프리릴리스도 받습니다. 3.x 유지보수 태그는 두 formula 모두 갱신하지 않습니다. `taplctl@pre`는 별칭입니다. 신뢰 설정과 prefix 조회에는 정식 formula 이름을 사용하세요.

두 formula 모두 `taplctl`, `tapl-mcp`, `tapl-hook`을 제공하므로 함께 설치할 수 없습니다. 전환 전에는 `brew uninstall taplctl`처럼 현재 formula를 제거하세요. Formula는 설치 시 PyPI에서 패키지를 해석하지 않고 릴리스에 고정된 wheel 묶음을 사용합니다.

두 formula는 macOS 14 이상 Apple Silicon과 glibc 2.28 이상 Linux x64·ARM64에서 의미 검색 패키지를 제공합니다. Intel Mac과 그보다 오래된 Linux에서는 전문 검색을 사용합니다. Homebrew가 설치 전에 선언된 리소스를 받는 단계에서 다운로드나 체크섬 검증에 실패하면 설치가 중단될 수 있습니다.

모델은 업그레이드 후에도 `$(brew --prefix)/var/tapl/models`에 유지됩니다. Homebrew의 임시 홈에서 사용자 설정을 읽을 수 없으면 설치 직후 기본 모델을 준비합니다. `taplctl install user` 또는 `taplctl install repo`를 직접 실행하면 대상 설정으로 모델을 다시 확인합니다. 미리보기에서는 이 단계를 건너뜁니다.

Homebrew에서 `taplctl-semantic`을 `taplctl`로 이전했습니다. 기존 Viewer 서비스가 실행 중이면 이전 전에 `brew services stop taplctl-semantic`으로 중지하세요.

```sh
brew update
# Homebrew에 taplctl-semantic이 여전히 설치된 것으로 표시될 때만 실행합니다.
brew migrate taplctl-semantic
brew upgrade taplctl
```

Homebrew 이전은 TAPL 설정과 워크스페이스 DB를 보존합니다. Viewer 서비스를 사용했다면 `brew services start taplctl`로 다시 실행하세요. [클라이언트 연결 갱신](integrations.ko.md) 시 `taplctl` 경로를 사용하세요.

## Linux

Linux 독립형 설치 스크립트는 Codex와 Claude Code 모두 기본적으로 최신 안정판을 선택합니다.

```sh
curl -fsSL https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.sh | sh
```

독립형 설치 프로그램은 실행할 때마다 관리 환경을 검사합니다. 패키지가 빠져 있으면 새 환경에 설치를 시도합니다. 선택 의존성과 모델 준비를 건너뛰려면 다음 명령을 사용하세요. 재설치와 업데이트에도 이 선택이 유지됩니다. 다시 켜려면 `TAPL_INSTALL_SEMANTIC=1`로 실행하세요.

```sh
curl -fsSL https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.sh | TAPL_INSTALL_SEMANTIC=0 sh
```

설치 스크립트에는 `curl`, `venv`를 포함한 Python 3.11 이상, 설치 디렉터리 쓰기 권한이 필요합니다. 기본 설치 위치는 `${XDG_DATA_HOME:-$HOME/.local/share}/tapl`, 명령 링크 위치는 `${XDG_BIN_HOME:-$HOME/.local/bin}`입니다.

`TAPL_INSTALL_ROOT`와 `TAPL_BIN_DIR`로 위치를 지정할 수 있으며, 지정하지 않으면 해당 XDG 변수가 적용됩니다. 스크립트는 필요한 `PATH` export를 출력하지만 셸 시작 파일을 수정하거나 클라이언트를 연결하지 않습니다. 출력된 설정을 적용하고 필요하면 영구 설정한 뒤 [사용할 클라이언트를 연결](integrations.ko.md#연결-범위-선택)하세요.

### 릴리스 고정과 안정 채널 복귀

Linux 설치 스크립트에는 `-Pre` 옵션이 없습니다. 특정 릴리스에 고정하려는 경우에만 `TAG`를 공개된 taplctl 릴리스 태그로 바꾸고 해당 manifest URL을 `sh`에 전달하세요.

```sh
curl -fsSL https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.sh | TAPL_INSTALL_MANIFEST_URL="https://github.com/qkdxorjs1002/tapl/releases/download/TAG/taplctl-install-manifest.json" sh
```

고정 버전을 올리려면 [업데이트](#업데이트)를 참고하세요. 안정 채널로 돌아가려면 `unset TAPL_INSTALL_MANIFEST_URL`을 실행한 뒤 같은 설치 경로로 위의 Linux 기본 설치 명령을 다시 실행하세요. 설치된 버전이 안정판보다 최신이면 설치 스크립트가 버전과 고정 설정을 그대로 유지합니다. 안정판이 설치된 버전과 같거나 더 높아졌을 때 다시 실행하세요.

## Windows

두 클라이언트 모두 `main`에서 진입 스크립트를 내려받아 안정 버전을 설치합니다.

```powershell
Invoke-WebRequest -UseBasicParsing https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.ps1 -OutFile install.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

명령 프롬프트에서도 설치할 수 있습니다.

```bat
curl.exe -fL https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.cmd -o install.cmd
install.cmd
```

관리자 권한 없이 사용자 범위로 설치합니다. 기본 루트는 `%LOCALAPPDATA%\tapl`, 실행 launcher는 `%LOCALAPPDATA%\tapl\bin\taplctl.cmd`입니다. 사용자 `PATH`를 반영하도록 터미널을 다시 연 뒤 [사용할 클라이언트를 연결](integrations.ko.md#독립-설치의-실행-파일-경로)하세요.

### 채널과 시맨틱 의존성

`main`의 진입 스크립트는 릴리스를 선택하고 해당 릴리스의 설치 asset을 내려받습니다. 릴리스 설치 asset은 자기 버전만 설치하며 채널을 선택하는 진입 스크립트가 아닙니다.

| 진입 스크립트 옵션 | 선택 대상 |
| --- | --- |
| 없음 | 최신 안정 릴리스 |
| `-Pre` | 프리릴리즈를 포함한 가장 최근 공개 릴리스. 더 최근 안정 릴리스가 선택될 수도 있음 |
| `-Version TAG` | 정확히 지정한 릴리스 태그 |

`-Pre`와 `-Version`은 함께 사용할 수 없습니다. 태그는 `x.y.z` 또는 `x.y.z-(alpha|beta|rc)N` 형식이며 예로 `2.14.0-beta1`이 있습니다. 아래 `TAG`를 실제 릴리스 태그로 바꾸세요.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Pre
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Version TAG
```

```bat
install.cmd -Pre
install.cmd -Version TAG
```

현재 Windows 설치 프로그램은 로컬 검색을 자동으로 설정합니다. `-Semantic`은 이전 릴리스 설치 프로그램과의 호환을 위해 유지합니다. Windows ARM64용 네이티브 `sqlite-vec` wheel은 아직 제공되지 않습니다. Unix 소켓을 쓰는 `searchd` 데몬은 Windows에서 사용할 수 없습니다. x64의 로컬 검색과 전문 검색은 데몬 없이 동작합니다.

### Windows 실행 파일 재설치·제거

내려받은 진입 스크립트에 유지하려는 릴리스·채널 옵션을 지정해 사용합니다.

| 작업 | PowerShell | CMD |
| --- | --- | --- |
| 재설치 | `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Reinstall` | `install.cmd -Reinstall` |
| 실행 파일 제거 | `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall` | `install.cmd -Uninstall` |

`-Reinstall`과 `-Uninstall`은 함께 사용할 수 없습니다. 이전 버전으로의 전환을 포함해 릴리스를 바꾸려면 진입 스크립트에 `-Version TAG`를 사용하세요. 같은 릴리스를 다시 설치할 때는 `-Reinstall`을 추가합니다. 채널 옵션이 없는 재설치 예제는 기본값인 안정 채널을 사용합니다.

실행 파일을 제거하기 전에 [설치한 클라이언트와 연결 범위를 각각 해제](integrations.ko.md#연결-해제와-재연결)하고 TAPL을 사용하는 앱과 Viewer를 닫으세요. Windows에서 파일을 사용 중이라고 나오면 [공유 데몬](../reference/mcp.ko.md#shared-daemon)이 종료된 뒤 `-Uninstall`을 다시 실행하세요. 마지막 연결이 끊기고 60초가 지나도 백그라운드 작업이 남아 있으면 데몬은 작업이 끝날 때까지 기다립니다.

제거 시 TAPL 설정, 워크플로 DB와 무관한 파일은 보존합니다. 파일 목록이 없는 구형 설치는 먼저 `-Reinstall`이 필요하며, 관리 파일이 수정되어 있으면 점검을 위해 제거를 중단합니다.

`TAPL_INSTALL_ROOT`와 `TAPL_BIN_DIR`로 설치·launcher 위치를 바꿀 수 있습니다. `TAPL_INSTALL_MANIFEST_URL`은 사용자 지정 manifest를 선택하지만, 릴리스 설치 스크립트에는 여전히 자기 버전의 manifest가 필요합니다. 설치 스크립트는 사용 전에 manifest와 wheel SHA-256을 검증합니다.

TAPL 전용 UUID는 `~/.tapl/installation_id`에 보관하며 실행 파일 제거와 `--purge-config`·`--purge-db`에서도 보존합니다. 재설치와 기존 DB 이전은 [로컬 식별자와 공유 이력](../guides/storage.ko.md)을 참고하세요.

## 업데이트

Linux·Windows 독립 설치에서는 `taplctl update`로 신버전을 확인하고, 설치하려면 `taplctl upgrade`를 실행하세요.

**3.7.0에서 10.x로 전환할 때는** 연결한 작업 폴더에서 아래 명령을 실행하세요. 기존 업데이터는 CLI와 관리 스킬을 갱신합니다. 클라이언트를 다시 시작하기 전에 새 CLI로 `taplctl doctor`를 실행해 MCP와 훅 경로도 새 가상환경으로 바꾸세요. 저장소별로 따로 연결했다면 각 저장소에서 마지막 명령을 실행합니다.

```sh
taplctl update
taplctl upgrade
taplctl doctor
```

`update`는 설치 상태와 색인을 변경하지 않습니다. `update --check`도 같은 동작을 합니다. 기존 스크립트에서 `taplctl update`로 새 버전을 설치했다면 해당 단계를 `taplctl upgrade`로 바꾸세요.

두 명령 모두 안정 채널과 버전 고정 설치에서 최신 안정판을 확인합니다. Windows의 `-Pre` 채널에서는 프리릴리스를 포함해 가장 최근에 공개된 릴리스를 확인합니다. `TAPL_INSTALL_MANIFEST_URL`을 설정하면 해당 URL이 우선합니다. 채널을 변경하려면 Windows 진입 스크립트를 사용하세요. Windows `-Pre`에서는 최근 게시된 3.x 유지보수 버전이 선택될 수도 있습니다. 10.x 안정판을 사용하려면 기본 채널을 유지하세요.

`upgrade`는 버전을 다시 확인하고 현재보다 높은 버전만 설치합니다. Windows에서 `-Version`으로 설치했거나 Linux에서 공식 릴리스 URL로 버전을 고정했다면 업그레이드 성공 시 새로 설치한 버전에 다시 고정됩니다. 이후에도 `update`로 신버전을 확인할 수 있습니다.

업그레이드 전에 설치 메타데이터와 manifest, wheel의 SHA-256을 검증합니다. Linux에서 명시적으로 제외한 경우를 빼고 과거에 기본 기능만 설치한 환경에서도 검색 설정을 다시 시도합니다. 검색 설정 실패 시 업그레이드 결과에 `warning`이 표시됩니다.

Windows의 `taplctl upgrade`는 미리 빌드한 릴리스 wheel을 받아 새 가상환경에 의존성과 함께 설치하고 검증한 뒤 실행 경로를 바꿉니다. TAPL 자체를 소스에서 빌드하는 단계는 없습니다. 의존성 설치와 검색 준비가 wheel 다운로드보다 오래 걸릴 수 있습니다.

Codex용 `tapl-subagents` 스킬은 TAPL과 함께 배포됩니다. `taplctl upgrade`가 새 버전을 활성화하면 이미 연결한 사용자 범위와 현재 저장소의 관리 스킬을 새 패키지에서 갱신합니다. 직접 수정한 파일은 보존합니다. 스킬 갱신에 실패하면 업그레이드 결과에 `warning`이 표시되고 다음 자동 갱신에서 다시 시도합니다.

10.x 업데이터부터는 새 버전 활성화 후 해당 독립 설치에 연결된 Codex와 Claude Code의 사용자 범위와 현재 작업 폴더도 갱신합니다. 훅 모드를 유지하며 다른 저장소를 검색하지 않습니다. 연결 갱신 경고가 표시되면 해당 작업 폴더에서 `taplctl doctor`를 실행하세요. Homebrew와 그 밖의 연결된 작업 폴더는 새 MCP나 훅이 실행될 때 갱신됩니다. [자동 갱신](integrations.ko.md#자동-갱신)을 참고하세요.

Homebrew는 설치한 formula를 갱신합니다.

```sh
brew update
brew upgrade taplctl
# 설치한 formula가 taplctl-pre라면 그 이름을 사용합니다.
```

소스 체크아웃은 원래 설치 방법으로 갱신하세요. Homebrew 업그레이드·재설치 중 Viewer 서비스가 이미 실행 중인 경우에만 재시작을 시도합니다. 신규 설치나 중지된 서비스는 중지 상태를 유지하며, 수동으로 시작한 MCP stdio와 `searchd` 프로세스는 재시작하지 않습니다. `taplctl viewer status`를 지원하지 않는 버전에서 업그레이드할 때는 [Viewer 서비스 전환 절차](../guides/viewer.ko.md#homebrew-서비스로-실행)를 참고하세요.

첫 색인 자동 생성, 증분 갱신과 수동 확인 방법은 [검색 색인](../guides/search.ko.md#시맨틱-의존성과-색인)을 참고하세요.

기존에 연결한 Codex·Claude Code 범위는 Agent 백엔드가 작업 영역을 열 때와 hook 진입 시 버전이나 배포 템플릿 변경을 감지해 자동 갱신합니다. 설정과 hook 모드를 보존하고 누락된 키는 비워 두며 알려진 구형 키를 정리합니다. 업데이트 뒤 보통 `taplctl install`을 다시 실행할 필요는 없습니다. 호스트 설정을 다시 읽도록 사용 중인 코딩 클라이언트를 재시작하세요. [자동 갱신 범위](integrations.ko.md#자동-갱신)를 참고하세요.

`taplctl config upgrade`로 이전 설정에 대한 [행동 프로필 전환 안내](../guides/configuration.ko.md#행동-지시-프로필)를 확인하세요. 전체 설정을 초기화할 필요는 없습니다.

## 설치 확인과 다음 단계

```sh
taplctl --version
taplctl doctor
```

`doctor`는 런타임, SQLite 기능, 선택 의존성, 설정과 선택 DB를 출력합니다. 시맨틱 의존성이 없어도 전문 검색은 사용할 수 있습니다. 의도한 작업 폴더에서 실행하세요. 작업 공간 상태를 초기화하거나 기존 연결을 갱신할 수 있습니다.

- [빠른 시작](quickstart.ko.md): 연결과 첫 작업 완료.
- [Agent 연결](integrations.ko.md): 범위·실행 경로·hook 신뢰·연결 해제.
- [CLI 참조](../reference/cli.ko.md): 관리 옵션.
- [문제 해결](../guides/troubleshooting.ko.md): 설치·연결 진단.
