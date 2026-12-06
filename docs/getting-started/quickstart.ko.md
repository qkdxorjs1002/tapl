# 빠른 시작

[문서 홈](../README.ko.md) · [English](quickstart.md)

TAPL을 설치하고 Codex 또는 Claude Code에 연결한 뒤 평소처럼 작업을 요청하세요. 코딩 Agent가 워크플로 기록을 관리하므로 PLAN이나 TASK를 직접 작성할 필요가 없습니다.

## 1. TAPL 설치

macOS의 Homebrew에서는 클라이언트에 맞는 formula 하나를 선택합니다.

```sh
brew tap qkdxorjs1002/tap
# Codex:
brew trust --formula qkdxorjs1002/tap/taplctl
brew install taplctl
# 또는 Claude Code:
brew trust --formula qkdxorjs1002/tap/taplctl-pre
brew install taplctl-pre
```

Linux·Windows·시맨틱 검색·채널 선택은 [설치 안내](installation.ko.md)를 따르세요. 설치를 맡기려면 [Agent 설치 프롬프트](integrations.ko.md#agent에게-tapl-설치-맡기기)를 복사합니다.

## 2. 연결 범위 하나 선택

| 클라이언트 | 범위 | 명령 |
| --- | --- | --- |
| Codex | User: 내 프로젝트 전체 | `taplctl install user` |
| Codex | Repository: 대상 저장소만 | `taplctl install repo` |
| Claude Code | User: 내 프로젝트 전체 | `taplctl install user --client claude-code` |
| Claude Code | Repository: 대상 저장소만 | `taplctl install repo --client claude-code` |

한 행을 선택합니다. `--client`를 생략하면 CLI는 Codex를 선택합니다. `repo`는 대상 저장소에서 실행하거나 `--repo /path/to/repository`를 추가하세요. 독립 설치는 [실제 실행 파일 경로](integrations.ko.md#독립-설치의-실행-파일-경로)가 필요할 수 있습니다.

선택한 클라이언트를 재시작하고 신뢰 절차를 완료하세요. Codex는 hook 신뢰, Claude Code는 MCP·작업 공간 신뢰와 `/mcp` 확인이 필요합니다. [연결 설정](integrations.ko.md#연결-범위-선택)을 참고하세요. 원하는 작업 폴더를 엽니다. TAPL은 그 정확한 폴더의 `.tapl/tapl-{UUID}.db`를 사용하며 하위 폴더의 이력은 별개입니다.

## 3. 설치 확인

의도한 작업 폴더에서 실행합니다.

```sh
taplctl --version
taplctl doctor
```

출력된 버전, DB 경로, SQLite 기능과 의존성을 확인하세요. 시맨틱 의존성은 선택 사항입니다. `doctor`는 작업 공간 상태를 초기화하거나 기존 연결을 갱신할 수 있습니다.

## 4. 원하는 결과 요청

예를 들어 다음과 같이 요청합니다.

> 테스트 명령이 실패하는 이유를 조사하고 원인을 수정한 뒤 관련 검사를 실행해 줘.

코딩 Agent는 현재 TAPL 정책과 세션 상태를 읽고 요청을 분류하며 관련 이력을 확인하고 필요한 작업을 계획합니다. 수정·테스트를 명시적으로 요청하면 그 범위의 실행 승인으로 취급합니다. 중요한 범위나 선택지가 미정이면 추가 확인이 필요할 수 있습니다.

**Implementation · Standard · Planned** 같은 RUN 분류와 간결한 계획·실행·검증 안내가 표시됩니다. 실제 분류는 작업에 따라 달라집니다. 보안·권한 변경에는 Strict 엄격도가 필요하고 Fast의 비영구 답변에는 PLAN·TASK가 필요 없을 수 있습니다.

계획형 작업에서는 Agent가 계획과 Task를 기록하고 승인된 작업을 실행·검증하며 의사결정에 영향을 주는 발견 사항을 남깁니다. 완료 시 유용한 기억 후보를 검토하고 결과를 기록한 뒤 남은 작업과 기억 오류를 해결하고 아카이브합니다. 계획만 요청한 경우 실행이나 종료를 선택할 때까지 활성 상태를 유지합니다.

## 5. 결과 확인

같은 폴더에서 Viewer를 시작합니다.

```sh
taplctl viewer
# tapl viewer: http://127.0.0.1:8000
```

출력된 주소를 브라우저에서 열어 선택한 RUN, 계획, 작업, 발견 사항, 아카이브와 기억을 확인합니다. 이 명령으로 Viewer를 시작했다면 `Ctrl+C`로 종료할 수 있습니다. Agent의 RUN 안내에서도 로컬 Viewer 링크를 열 수 있습니다. 종료 권한과 포트 옵션은 [Viewer와 서비스](../guides/viewer.ko.md)를 참고하세요.

다음 작업에서는 코딩 Agent에 관련 이전 작업을 찾거나 현재 세션의 작업을 이어 달라고 요청할 수 있습니다. 같은 폴더에서도 세션 소유 RUN은 격리되지만 작업 파일은 공유합니다. [워크플로 경계](../concepts/workflow.ko.md#작업-공간과-세션-경계)를 참고하세요.

## 다음 단계와 제약

- [워크플로](../concepts/workflow.ko.md): 모드·승인·검증·종료.
- [기록 구조와 메타데이터](../concepts/records.ko.md): 저장 항목과 읽는 방법.
- [Agent 연결](integrations.ko.md)과 [Claude Code](claude-code.ko.md): 연결 설정·hook·세션 소유자·Claude Agent 선호.
- [설정](../guides/configuration.ko.md): 사용자·작업 공간 설정과 기본값.
- [Viewer](../guides/viewer.ko.md)와 [VS Code](../guides/vscode.ko.md): 두 인터페이스에서 작업 확인.
- [문제 해결](../guides/troubleshooting.ko.md): 도구 누락·hook 신뢰·경로·런타임 문제.

TAPL 업데이트 뒤 기존 연결 범위는 자동 갱신되므로 보통 재연결이 필요 없습니다. 호스트 설정을 다시 읽어야 할 때 사용 중인 코딩 클라이언트를 재시작하세요. TAPL의 워크플로 기록은 동시 파일 편집을 격리하거나 버전 관리 절차를 대신하지 않습니다.
