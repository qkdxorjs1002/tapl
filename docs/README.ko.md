# TAPL 문서

[English](README.md) · **한국어**

TAPL은 Codex와 Claude Code의 계획·승인·실행·검증과 작업 이력을 연결하는 워크플로 도구입니다. 목적에 맞는 페이지에서 시작하고 관련 문서로 이어갈 수 있습니다.

**처음 사용한다면:** [설치](getting-started/installation.ko.md) → [빠른 시작](getting-started/quickstart.ko.md) → [워크플로](concepts/workflow.ko.md).

**기존 작업을 확인한다면:** [Viewer](guides/viewer.ko.md) 또는 [검색](guides/search.ko.md)을 여세요. 명령과 도구의 정확한 사용법은 [CLI](reference/cli.ko.md)·[MCP 참조](reference/mcp.ko.md)에 있습니다.

## 시작하기

| 페이지 | 내용 |
| --- | --- |
| [설치](getting-started/installation.ko.md) | 플랫폼별 설치·업데이트·재설치·제거를 안내합니다. |
| [빠른 시작](getting-started/quickstart.ko.md) | TAPL 설치 후 호스트와 연결 범위를 선택하고 첫 작업을 완료합니다. |
| [Agent 연결](getting-started/integrations.ko.md) | Codex·Claude Code의 MCP·hook을 연결하고 Agent에게 설치를 맡기는 방법을 안내합니다. |
| [Claude Code](getting-started/claude-code.ko.md) | Claude Code의 설정 경로·hook·세션 소유권과 독립적인 Agent 선호를 확인합니다. |

## 핵심 개념

| 페이지 | 내용 |
| --- | --- |
| [워크플로](concepts/workflow.ko.md) | 모드·승인·RUN 수명주기와 실행 흐름을 이해합니다. |
| [기록 구조와 메타데이터](concepts/records.ko.md) | PLAN·TASK·FINDING과 검색 가능한 custom_fields를 사용합니다. |

## 사용 가이드

| 페이지 | 내용 |
| --- | --- |
| [설정](guides/configuration.ko.md) | 설정 파일을 선택하고 CLI·Viewer에서 편집·저장·초기화합니다. |
| [로컬 식별자와 공유 이력](guides/storage.ko.md) | 영속 UUID, 기존 DB 이전과 다른 환경 이력 조회를 안내합니다. |
| [작성 상세도](guides/authoring-detail.ko.md) | 모드에 따른 자동 상세도 또는 고정 수준을 개수·분량 목표 없이 선택합니다. |
| [SubAgent](guides/subagents.ko.md) | 모델 선호를 설정하고 독립 작업을 병렬로 실행합니다. |
| [연상 기억](guides/memory.ko.md) | 작업 간 유용한 교훈을 회상·검증·관리합니다. |
| [검색](guides/search.ko.md) | 기록 검색과 전문·시맨틱 검색을 설정합니다. |
| [Viewer와 서비스](guides/viewer.ko.md) | 작업을 살펴보고 [제품 둘러보기](guides/viewer.ko.md#제품-둘러보기)를 이용하며 서비스를 관리하고 RUN 폐기를 확인합니다. |
| [VS Code 확장](guides/vscode.ko.md) | VS Code에서 작업 공간 보기·검색·공유 Viewer를 사용합니다. |
| [문제 해결](guides/troubleshooting.ko.md) | 설치·연결·서비스·워크플로 문제를 진단합니다. |

## 참조

| 페이지 | 내용 |
| --- | --- |
| [CLI 참조](reference/cli.ko.md) | 관리 명령·옵션·예제를 찾습니다. |
| [MCP 도구 참조](reference/mcp.ko.md) | 워크플로 도구·인자·수명주기 요구사항을 찾습니다. |
| [참고 벤치마크](reference/benchmarks.ko.md) | 작성 방식·행동 프로필 측정값과 해석 한계를 비교합니다. |

## 개발

| 페이지 | 내용 |
| --- | --- |
| [내부 구조](development/architecture.ko.md) | CLI·MCP·hook·DB·Viewer의 경계를 살펴봅니다. |
| [행동 지시 프로필](development/behavior-instructions.ko.md) | Codex 6.1·Claude Code 지시 포팅본의 원문 대응과 정적 근거의 한계를 확인합니다. |
| [Viewer UX 설계](development/viewer-ux-design.ko.md) | Workbench 구성·DaisyUI 5 전환·열 가지 대안과 [마인드맵 시안](development/viewer-ux-design.ko.md#run-mindmap-concept)을 확인합니다. |
| [기여와 검증](development/contributing.ko.md) | 개발 환경을 준비하고 변경과 문서를 검증합니다. |
| [릴리스](development/releases.ko.md) | 배포 채널·설치 스크립트·서명·확장 배포를 이해합니다. |

---

[프로젝트 소개](../README.ko.md) · [이전 가이드 링크](guide.ko.md)
