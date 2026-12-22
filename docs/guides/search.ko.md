# 검색

[문서 홈](../README.ko.md) · [English](search.md)

이전 결정, 구현 패턴, 실패나 tradeoff가 필요할 때 활성·보관된 워크플로 원본을 검색합니다. 먼저 제공된 [기억](memory.ko.md) 단서를 탐색에 사용하고 원본 기록을 확인한 뒤 적용하세요.

## 에이전트와 Viewer에서 검색

예를 들어 “이전 SQLite rollback 결정을 찾아 원본 PLAN이나 FINDING을 보여 줘”라고 요청할 수 있습니다. 에이전트는 작업에 맞는 짧은 질의로 `tapl_search_history`를 호출하고, 결과를 `tapl_get_item`이나 `tapl_get_archive`로 읽습니다. 웹·VS Code [Viewer](viewer.ko.md)도 기록 검색을 제공합니다.

현재 hook의 세션 식별자를 사용한 `tapl_search_history` 인자 예제입니다.

```json
{"session_id":"<current-hook-session-id>","query":"SQLite rollback","limit":12}
```

`query`는 1–500자입니다. MCP에 명시하는 `limit`는 1–50이며 생략하면 `search.max_results`를 사용합니다. 검색 요약은 탐색 단서이므로 원본 item/archive에서 근거와 맥락을 확인합니다. 워크플로 검색은 MCP를 사용하며 `taplctl`에는 workflow `search` 명령이 없습니다.

같은 작업 폴더의 여러 `tapl-*.db`를 검색하며 결과의 `source_db`를 상세 조회에도 전달해야 합니다. 통합 순위·원본 오류와 공유 범위는 [로컬 식별자와 공유 이력](storage.ko.md)을 참고하세요.

## Viewer에서 기록 둘러보기

**기록 검색**은 PLAN·TASK·FINDING을 페이지 단위로 읽는 텍스트 기록 목록입니다. 기본 범위는 **전체 기록**이며 빈 검색어도 허용합니다. 검색어가 있으면 제목·본문·고정 ID의 문자열을 검색합니다. 아래 시맨틱·하이브리드 순위 설정은 이 목록이 아닌 `tapl_search_history`에 적용됩니다.

**선택한 RUN**으로 범위를 바꾸면 해당 원본 DB와 RUN의 기록만 검색합니다. RUN 그룹은 기본적으로 접혀 있으며 펼쳐서 기록을 읽거나 원본 RUN을 열 수 있습니다. **기록별 보기**는 평면 목록입니다. 검색어·범위 변경 시 그룹을 접고 첫 페이지로 이동합니다. 전체·RUN별 건수는 필터 적용 후 페이지 분할 전에 계산하므로 다른 페이지에만 결과가 있는 RUN도 나타날 수 있습니다. 한 페이지는 최대 50개입니다. 일부 원본을 읽지 못해도 성공한 원본과 오류를 함께 표시합니다. 상세 이동은 원본 식별자와 돌아가기 경로를 유지합니다.

## 검색 모드 선택

SQLite 전문 검색은 모든 설치에서 사용할 수 있습니다. 선택적 시맨틱 검색은 임베딩과 벡터 색인을 추가합니다.

| `search.mode` | 동작 |
| --- | --- |
| `bm25` | SQLite FTS의 텍스트 일치 순위입니다. |
| `word` | 제목, 본문, raw text, custom JSON과 stable ID의 텍스트를 검색합니다. |
| `semantic` | 사용 가능하면 벡터 유사도로 검색하고, 아니면 사유와 함께 BM25로 대체합니다. |
| `hybrid`(기본) | 시맨틱·BM25 결과 순위를 합칩니다. 시맨틱 검색이 불가능하면 BM25만 사용하고 대체 사유를 표시합니다. |

```sh
taplctl config get search --json
taplctl config set search.mode hybrid
taplctl config set search.max_results 12
taplctl config set search.hybrid_semantic_ratio 0.65
```

Hybrid 가중치는 시맨틱 `0.65`, BM25 `0.35`가 기본입니다. BM25 가중치는 `1 - hybrid_semantic_ratio`로 계산합니다. 벡터 거리와 BM25 점수를 그대로 더하지 않고 가중 역순위를 합칩니다. 가중치 `0`인 출처는 점수에 기여하지 않습니다. `configured_mode`, 반환된 `mode`, 제공되는 경우 `fallback_reason`, 결과의 `search_source`로 설정과 실제 사용 결과를 구분할 수 있습니다. Semantic 대체 시 `mode="bm25"`, hybrid 대체 시에는 `mode="hybrid"`를 유지하고 BM25 결과를 사용합니다.

단일 명령이나 식별자(`export-archive`, `expected_run_id`, `--run-id` 등)를 검색하면 `bm25`, `word`, 텍스트 가중치가 있는 혼합 검색에서 정확히 일치하는 결과(`exact_identifier=true`)를 먼저 표시합니다. 여러 DB의 결과를 합칠 때도 이 순서를 적용한 뒤 개수를 제한합니다. 영문 대소문자를 구분하지 않으며 뒤에 한글 조사가 와도 일치합니다. `expected_run_id_old`처럼 더 긴 이름에는 우선순위를 주지 않습니다. 점수는 기존 순위 계산 방식을 따릅니다.

## 시맨틱 의존성과 색인

[설치 프로그램](../getting-started/installation.ko.md)이 의존성과 선택 모델 준비를 시도합니다. ONNX Runtime은 로컬 CPU에서 모델을 실행합니다.

Viewer **설정 → 검색 → 검색 임베딩 모델**에서 선택하거나 `taplctl config set search.model MODEL`을 사용하세요.

| 모델 | 설정값 | 용도 |
| --- | --- | --- |
| KoEn-E5-Tiny INT8 | `koen-e5-tiny-int8` | 한국어·영어 중심 기본값 |
| multilingual-e5-small INT8 | `multilingual-e5-small-int8` | 여러 언어의 기록을 검색할 때 |

두 모델 모두 최대 128토큰을 처리하고 384차원 벡터를 생성합니다. `semantic` 또는 `hybrid` 모드에서 로컬 기록과 정상 의존성이 있고 캐시의 모델 파일이 검증되면 백그라운드에서 첫 색인을 만들 수 있습니다. 다음 경우에 구형 경로를 포함한 로컬 DB를 확인합니다.

- Agent 백엔드가 작업 영역을 열거나 MCP 또는 Stop 후크에서 RUN을 보관한 경우
- Viewer, VS Code, `taplctl config set` 또는 `taplctl config unset`으로 설정을 변경한 경우
- `taplctl upgrade`로 새 릴리스를 활성화하거나 Homebrew Viewer에서 작업 공간을 처음 연 경우. `taplctl update`는 버전만 확인합니다.

첫 자동 색인과 보관 후 갱신은 모델을 다운로드하지 않습니다. 기존 색인의 모델이나 지문이 다르면 설정 변경이나 업그레이드 후 재색인 과정에서 선택한 모델을 받을 수 있습니다. `--db`를 지정했다면 해당 경로가 로컬 DB일 때만 자동 색인 대상이 됩니다. 다른 설치의 DB는 변경하지 않습니다. 모델에 맞는 색인이 없는 동안에는 BM25로 검색합니다.

작업 폴더에서 다음 명령으로 변경량을 확인하거나 직접 색인을 만드세요. 캐시가 비어 있어도 수동 색인을 실행할 수 있습니다.

```sh
taplctl reindex --dry-run --json
taplctl reindex --json
```

미리보기는 파일을 다운로드하지 않고 갱신 필요 여부(`needs_reindex`), 재사용할 벡터 수(`reusable`), 처리할 기록 수(`pending`), 삭제할 벡터 수(`stale`)를 보여 줍니다. 기존 색인을 검사할 수 없으면 수치가 `null`일 수 있습니다. 실행 시 변경되거나 누락된 벡터만 생성하고 불필요한 벡터를 지운 뒤 한 번에 반영합니다. 실제 생성·삭제 수는 `encoded`와 `removed`로 확인합니다. 모델이나 지문이 바뀌면 모든 기록의 벡터를 다시 만듭니다.

수동 색인에 필요한 모델이나 토크나이저가 없으면 지정된 리비전에서 받아 SHA-256을 확인합니다. 기본 캐시는 `~/.cache/tapl/models`이며 Homebrew formula에서는 `$(brew --prefix)/var/tapl/models`입니다. `TAPL_MODEL_CACHE`로 위치를 변경할 수 있습니다. 기존 MiniLM 색인은 보존됩니다.

## 임베딩 provider와 searchd

`search.semantic_provider`는 원격 모델 사업자가 아니라 질의 임베딩 생성 경로를 선택합니다.

| Provider | 동작 |
| --- | --- |
| `local` | 호출 프로세스에서 임베딩 모델을 로드합니다. |
| `auto`(기본) | 실행 중인 searchd를 먼저 시도하고, 없거나 daemon 오류가 나면 로컬 임베딩을 시도합니다. |
| `daemon` | searchd를 시도합니다. 사용 가능한 daemon이 없으면 로컬 임베딩을 시도하지만 다른 daemon 오류에서는 시맨틱 검색을 사용할 수 없어 텍스트 대체가 가능합니다. |

```sh
taplctl config set search.semantic_provider auto
taplctl searchd start
taplctl searchd status --json
taplctl searchd stop
```

[공유 MCP 데몬](../reference/mcp.ko.md#shared-daemon)은 로컬 질의에 필요한 인코더 하나를 처음 사용할 때 불러오고, 모델이 바뀌면 교체하며, 5분간 사용하지 않으면 해제합니다. 데몬이 자동으로 띄운 Viewer도 이 캐시를 씁니다. 백그라운드 재색인은 임시 작업 프로세스가 처리합니다. 같은 DB에 대한 요청이 겹치면 데몬이 요청을 모아 현재 작업이 끝난 뒤 다시 확인합니다.

검색이나 Homebrew 설치로 별도 `searchd` 서비스가 자동 실행되지는 않습니다. `searchd`는 질의 사이에 모델을 유지하고 기본 1,800초 유휴 후 모델을 해제합니다. `search.searchd_model_idle_timeout_seconds = 0`은 유휴 해제를 끕니다. 모델 해제는 daemon 종료와 다릅니다. `searchd start --idle-timeout SECONDS`로 해당 프로세스 값을 덮어쓸 수 있습니다.

기본 socket은 `~/.tapl/searchd.sock`이며 `TAPL_SEARCHD_SOCKET`으로 다른 경로를 선택합니다. 관리 명령은 `--socket PATH`도 받습니다. 별도 관리 socket은 검색 호출자 환경과 경로를 맞춰야 합니다. Daemon은 Unix domain socket을 사용하므로 Windows에서 지원하지 않습니다. Windows는 의존성이 있으면 로컬 시맨틱 검색을, 없으면 BM25를 사용합니다. 이 로컬 임베딩 모델에 provider API 자격 증명은 필요하지 않습니다.

## 검증과 한계

`taplctl config get search --json`, `taplctl reindex --dry-run --json`, searchd 사용 시 `taplctl searchd status --json`을 확인합니다. 이후 실제 검색 응답의 대체 사유를 확인하고 원본 기록을 여세요. `semantic`·`hybrid` 설정만으로 벡터 검색 사용을 입증하지는 않습니다.

별도 연상 기억 저장소는 SQLite FTS와 자체 단서 규칙을 사용합니다. Semantic provider 설정은 기억 일치 방식을 바꾸거나 recall에 자동 모델 호출을 추가하지 않습니다. 검색 적합도가 과거 결정의 정확성이나 현재 유효성을 입증하지는 않으므로, 원본과 현재 코드를 확인한 뒤 적용하세요.

## 관련 페이지

[설정](configuration.ko.md) · [기억](memory.ko.md) · [Viewer](viewer.ko.md) · [CLI 참조](../reference/cli.ko.md) · [MCP 도구](../reference/mcp.ko.md)
