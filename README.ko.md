# Agent Auto Approve

[English](README.md) · **한국어**

**코딩 에이전트가 같은 도구를 쓸 때마다 승인을 요청해 작업이 자주 끊기나요?**

`agent-auto-approve`는 사용자가 정한 범위 안에서 Codex CLI, Claude Code, Antigravity CLI의 도구 사용 요청을 자동으로 승인합니다.

- **작업 폴더로 제한** — 대상 경로가 작업 폴더 안에 있을 때만 자동 승인합니다. 경로를 확인할 수 없으면 에이전트의 기본 승인 절차를 따릅니다.
- **프로젝트별 또는 전역 설정** — 한 프로젝트에만 적용하거나 사용자 계정 전체에 적용할 수 있습니다.
- **한 세션만 자동 승인** — Codex나 Claude Code에서 세션이 끝나면 사라지는 임시 훅을 사용합니다.
- **일시정지와 재개** — 터미널 앱이나 CLI에서 설정을 유지한 채 훅을 잠시 끄고 다시 켤 수 있습니다.
- **승인 내역** — 훅별로 자동 승인한 요청과 에이전트에 처리를 맡긴 요청을 확인할 수 있습니다.

![Codex, Claude Code, Antigravity CLI의 활성·일시정지된 훅 목록에서 design-system 프로젝트의 Codex 훅을 선택한 화면](docs/images/hooks.png)

## 설치

CLI는 Python 3.8 이상에서 실행됩니다. 아래 두 설치 방법은 모두 `uv`를 사용합니다. [`uv` 설치 방법](https://docs.astral.sh/uv/getting-started/installation/)

### PyPI에서 설치

패키지 이름으로 설치합니다. [PyPI 패키지](https://pypi.org/project/agent-auto-approve/)

```sh
uv tool install agent-auto-approve
```

### GitHub Releases에서 설치

릴리스의 **Assets**에서 wheel 파일(`.whl`)을 다운로드합니다. 다운로드한 폴더에서 아래 명령을 실행하고, 다른 버전을 받았다면 파일명을 바꿉니다. [GitHub Releases](https://github.com/jiind/agent-auto-approve/releases/latest)

```sh
uv tool install ./agent_auto_approve-0.2.1-py3-none-any.whl
```

설치가 끝나면 명령이 실행되는지 확인합니다.

```sh
agent-auto-approve --help
```

## 빠른 시작

### 터미널 앱

프로젝트 폴더에서 `agent-auto-approve`를 실행합니다. 등록한 훅이 없으면 `↑`·`↓`로 원하는 동작을 고르고 `Enter`를 누릅니다.

- **Run once**는 한 세션만 자동 승인합니다. 단축키는 `l`(소문자 L)입니다.
- **Add a hook**은 일시정지하거나 제거할 때까지 자동 승인을 유지합니다. 단축키는 `a`입니다.

기본값인 **Workspace only**는 작업 폴더 안으로 확인된 경로만 자동 승인합니다. **All requests**는 작업 폴더 밖의 요청도 승인합니다. 같은 에이전트에 전역 훅이 있으면 그 설정도 함께 적용될 수 있습니다.

**Run once**는 실행 설정으로 바로 열립니다. **Add a hook**은 먼저 프로젝트나 전역 범위를 선택합니다. 두 화면 모두 `Tab`으로 에이전트와 승인 모드 사이를 이동하고 `↑`·`↓`로 값을 고릅니다. `Enter`를 누르면 설정을 검토할 수 있습니다. 이미 등록된 훅을 고르면 관리 메뉴가 열립니다.

확인창은 오른쪽 **Cancel**에서 시작합니다. 실행하려면 `Tab`으로 왼쪽 **Start** 또는 **Apply**를 선택한 뒤 `Enter`를 누릅니다. 하단에 **Esc Back**이 표시되면 `Esc`로 이전 단계에 돌아가 선택을 수정할 수 있습니다. 긴 확인 문구와 도움말은 `↑`·`↓`로 스크롤합니다.

| 키 | 동작 |
| --- | --- |
| `a` | 훅을 등록합니다. **Global**은 모든 프로젝트에 적용됩니다. 폴더 하나에만 적용하려면 Current, 최근 프로젝트, 발견한 프로젝트 또는 Browse directory를 선택합니다. 프로젝트 이름이나 에이전트 설정 폴더 이름으로 검색할 수 있습니다. |
| `h` | 선택한 훅의 승인 내역을 바로 엽니다. |
| `↑` / `↓`, `Enter` | 훅 관리 메뉴에서 내역 조회, 모드 변경, 일시정지·재개 또는 제거를 선택합니다. **Switch to**에 표시된 모드를 선택하면 변경 전후를 바로 확인할 수 있습니다. |
| `l` | 선택한 프로젝트에서 Codex 또는 Claude Code를 한 번 실행합니다. 전역 행이나 빈 목록에서는 앱을 실행한 폴더가 기본값입니다. `p`로 폴더를 바꿀 수 있습니다. |
| `/` | 에이전트, 범위, 승인 모드 또는 경로로 검색합니다. 상태는 `active` 또는 `paused`로, 모드는 `Workspace` 또는 `All`로 검색합니다. 기존 `Yes`와 `No`도 지원합니다. `Enter`로 필터를 유지하고 `Esc`로 해제합니다. |
| `b` | 표시한 훅이 없으면 **현재 행 하나만** 제거 대상으로 엽니다. 표시한 훅이 있으면 해당 훅만 대상으로 합니다. 확인창에서 `↑` / `↓`로 경로를 검토한 뒤 `Tab`, `Enter`로 제거합니다. |
| `Space`, `A` | `Space`로 현재 행에 별표를 붙이거나 해제합니다. 별표가 없을 때 대문자 `A`를 누르면 전역 훅을 포함해 현재 목록에서 제거 가능한 행을 모두 표시합니다. 별표가 있으면 `A`로 모두 해제합니다. |
| `,` | 탐색 폴더, 시작 동작과 승인 기록을 설정합니다. 변경하면 **Save**와 **Cancel**이 나타납니다. `Tab`, `Enter` 순서로 저장합니다. |
| `r`, `Esc` | 모든 에이전트를 다시 탐색하거나 진행 중인 탐색을 취소하고 이전 결과를 유지합니다. |
| `?`, `q` | 도움말을 열거나 종료합니다. |

앱은 저장된 결과를 먼저 보여 주고 기본적으로 홈 폴더를 백그라운드에서 탐색합니다. 전역 훅은 탐색 범위 밖에 있는 설정도 따로 확인합니다. 앱을 실행한 위치는 프로젝트 선택 창의 Current로 표시됩니다.

Browse directory에서 방향키로 폴더를 찾거나 화면에 표시된 폴더를 기준으로 상대 경로를 입력할 수 있습니다. 탐색 범위 밖의 프로젝트에 등록하면 확인 후 해당 프로젝트도 탐색 범위에 추가됩니다. 설정에서 폴더를 제외해도 훅은 유지됩니다.

앱은 설정, 최근 프로젝트 최대 10개, 발견한 경로, 훅 상태와 복원 옵션에 따른 필터 및 선택 행을 `~/.agent-auto-approve/tui.json`에 저장합니다. 변경 직전에는 실제 훅 설정을 다시 확인합니다. 자동 탐색을 끄면 시작할 때 전역 훅과 이전 목록의 훅만 확인합니다. 새 프로젝트는 `r`로 찾을 수 있습니다.

### CLI

CLI에서 새 훅이나 세션의 자동 승인 범위를 작업 디렉터리로 제한하려면 `--workspace-only`를 지정합니다. 생략하면 처음에는 `all requests` 모드가 적용됩니다. 기존 훅을 재설치할 때는 등록된 모드를 유지하며 `--workspace-only` 또는 `--all-requests`로 변경할 수 있습니다.

설정할 프로젝트의 루트로 이동합니다. 다음 명령으로 작업 범위 제한을 켜고 훅을 등록한 뒤 확인할 수 있습니다. `.codex` 디렉터리가 없으면 설치할 때 생성합니다.

```sh
agent-auto-approve install . --workspace-only
agent-auto-approve hooks --current
```

설치 완료 메시지에는 에이전트, 등록 범위, 승인 모드, 설정 파일 경로가 표시됩니다.

프로젝트 설정 파일이 전역 설정 파일과 같은 경로라면 프로젝트 등록과 제거를 중단합니다. 예를 들어 기본 Codex 설정에서 홈 폴더를 프로젝트로 지정하면 두 경로 모두 `~/.codex/hooks.json`입니다. 전역 설정을 변경하려면 `DIR`을 생략합니다.

업데이트한 CLI로 기존 훅을 한 번 재등록하면 이후 실행 시 현재 등록을 확인합니다. 승인 범위를 바꾸거나 훅을 제거한 뒤 다시 등록하면 이전 명령은 자동 승인하지 않습니다. 열린 세션에서 새 설정을 불러오지 못하면 새 세션을 시작합니다. 같은 설정 파일에 중복된 등록이 있으면 재등록할 때 하나로 정리합니다. 승인 범위가 섞여 있으면 원하는 옵션을 명시합니다.

Codex 훅을 등록한 뒤 공유 로컬 앱 서버에 연결할 수 있으면 `install`이 설정을 다시 읽도록 요청합니다. 그 서버에 연결된 대화에서는 재시작 없이 새 훅을 불러올 수 있습니다. 별도로 실행 중인 세션에서는 새 Codex 대화를 열면 등록이 적용됩니다. 처음 등록하거나 변경한 훅은 CLI의 `/hooks` 또는 데스크톱 앱의 설정 → 훅에서 검토합니다. [Codex 훅 검토 문서](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)

새 Codex 세션 하나에서 써보려면 해당 프로젝트에서 다음 명령을 실행합니다.

```sh
agent-auto-approve launch --workspace-only
```

`launch`는 대상 에이전트의 CLI를 PATH에서 찾습니다. Windows에서 Claude Code 세션을 시작하려면 네이티브 `claude.exe`가 필요합니다. Claude Code 훅은 [`args`를 지원하는 2.1.139 이상](https://code.claude.com/docs/en/changelog)을 사용합니다.

Claude Code는 `--claude`로 선택합니다. `.claude`가 있는 프로젝트 루트에서 아래 명령을 실행하면 작업 범위를 제한한 훅을 등록하고 확인할 수 있습니다.

```sh
agent-auto-approve install --claude . --workspace-only
agent-auto-approve hooks --claude --current
```

Claude Code는 설정 파일 변경을 감시하므로 열린 세션에서도 재시작 없이 훅 변경을 읽습니다. 새 세션 하나에만 적용하려면 `agent-auto-approve launch --claude --workspace-only`를 실행합니다. [Claude Code 설정 갱신](https://code.claude.com/docs/en/settings#when-edits-take-effect)

Antigravity CLI는 `--agy`로 선택합니다. `.agents`가 있는 프로젝트 루트에서 훅을 등록하고 확인한 뒤 `agy`를 실행합니다. 세션이 불러온 훅은 `/hooks`에서 확인할 수 있습니다. [Antigravity 훅 문서](https://antigravity.google/docs/hooks)

```sh
agent-auto-approve install --agy . --workspace-only
agent-auto-approve hooks --agy --current
agy
```

## 일시정지와 승인 내역

이전 버전으로 등록한 훅은 같은 대상에 `install`을 한 번 더 실행해 스크립트를 업데이트합니다. 모드를 생략하면 기존 승인 모드가 유지됩니다. 아래 예시는 현재 프로젝트의 Codex 훅에 적용됩니다. 프로젝트 경로를 생략하면 전역 훅이 대상입니다. Claude Code는 `--claude`, Antigravity는 `--agy`를 추가합니다.

```sh
agent-auto-approve pause .
agent-auto-approve hooks --current --status
agent-auto-approve history . --today
agent-auto-approve resume .
```

`pause`는 해당 훅의 다음 호출부터 자동 승인을 멈추고 에이전트의 일반 승인 절차에 맡깁니다. 다른 전역·프로젝트 훅이나 `launch`로 실행한 임시 훅은 별도로 동작합니다. 모드 변경과 재설치 후에도 일시정지 상태와 내역은 유지됩니다. 제거 후 새로 등록하면 활성 상태로 시작하고 이전 내역은 표시되지 않습니다.

터미널 앱에서 `●`는 활성, `Ⅱ`는 일시정지, `!`는 점검이 필요한 훅입니다. 선택한 훅에서 `Enter`를 누르면 관리 메뉴가 열립니다. **Pause hook**, **Resume hook** 또는 **View approval history**를 선택합니다.

승인 내역에서 `↑`·`↓`로 이동하고 `Enter`로 요청 당시의 승인 모드 등 상세 내용을 확인합니다. `/`로 검색하고 `x`로 검색을 해제합니다. `r`로 새로고침하고 `PgUp`·`PgDn`으로 페이지를 이동합니다. 검색을 해제하면 `c`로 해당 훅의 내역 전체를 지울 수 있습니다. 삭제 전 확인창이 열립니다.

### 내역 조회와 보관

```sh
agent-auto-approve history .
agent-auto-approve history . --summary
agent-auto-approve history . --passed --filter Bash --limit 20
agent-auto-approve history . --detail 42
agent-auto-approve config
agent-auto-approve config set retention-days 30
agent-auto-approve config set history off
```

`--detail`에는 목록의 ID를 넣습니다. `Approved`는 이 훅이 자동 승인한 요청, `Passed`는 일반 절차에 맡긴 요청, `Error`는 요청 해석이나 검사 중 오류가 발생한 경우입니다. 최종 사용자 응답이나 명령 실행 결과는 기록하지 않습니다. 전역 훅은 요청에서 확인할 수 있는 프로젝트 경로나 작업 폴더를 표시합니다.

기본값은 기록 켜짐, 상세 기록 꺼짐, 7일 보관입니다. CLI와 앱의 **Settings**가 `~/.agent-auto-approve/` 아래의 `settings.json`, `state/`, `history.db`를 공유합니다. 기록에는 시각, 프로젝트, 모드, 도구 이름, 판단 결과와 사유가 포함됩니다. `config set details on`을 사용하면 이후 요청에서 명령어와 대상 경로도 최대 4,096자까지 저장합니다. 민감한 정보가 포함될 수 있습니다. `details off` 또는 `history off`는 이미 저장된 내역을 지우지 않습니다.

보관 기간은 1·7·30·90일 중 선택하며 기록하거나 조회할 때 만료된 내역을 정리합니다. `history . --clear`는 현재 프로젝트의 해당 훅 내역만, `history --clear-all`은 제거된 훅을 포함한 모든 에이전트의 내역을 확인 후 삭제합니다. 내역 저장에 실패해도 승인 판단은 유지되므로 기록이 누락될 수 있습니다. 임시 세션 훅에는 내역과 일시정지가 적용되지 않습니다.

## 명령

| 명령 | 동작 |
| --- | --- |
| `agent-auto-approve install [DIR] [--workspace-only | --all-requests]` | 기존 디렉터리 `DIR`을 지정하면 프로젝트에, 생략하면 사용자 전역에 훅을 등록합니다. Codex는 `DIR/.codex`가 없으면 생성합니다. Claude Code는 `DIR/.claude`가, Antigravity는 `DIR/.agents`가 있어야 합니다. |
| `agent-auto-approve launch [--claude] [--workspace-only]` | 운영체제를 감지하고 훅을 적용한 새 세션을 시작합니다. Codex는 임시 훅 스크립트를, Claude Code는 임시 설정 파일을 사용하며 세션이 끝나면 해당 파일을 제거합니다. |
| `agent-auto-approve find [DIR] [--agy] [--claude] [--codex]` | `.agents`, `.claude`, `.codex` 디렉터리의 절대 경로를 한 줄에 하나씩 출력합니다. 옵션을 조합하면 선택한 디렉터리를, 생략하면 지원하는 디렉터리를 모두 찾습니다. |
| `agent-auto-approve hooks [DIR] [--current] [--status]` | 등록 범위, 승인 모드, 설정 파일 경로를 출력합니다. `--status`는 상태 열을 추가합니다. `--current`를 붙이면 프로젝트 루트와 선택한 에이전트의 전역 등록을 확인합니다. |
| `agent-auto-approve pause [DIR]` | 한 훅의 자동 승인을 일시정지합니다. |
| `agent-auto-approve resume [DIR]` | 기존 모드로 자동 승인을 재개합니다. |
| `agent-auto-approve history [DIR] [OPTIONS]` | 해당 훅의 최신 내역 50개를 표시합니다. `--limit`, `--offset`, `--today`, `--approved`, `--passed`, `--error`로 범위를 조정할 수 있습니다. |
| `agent-auto-approve config [set KEY VALUE]` | 공통 설정을 조회하거나 `history`, `details` 또는 `retention-days`를 변경합니다. |
| `agent-auto-approve uninstall [DIR] [--all]` | `DIR`을 지정하면 프로젝트의 훅을, 생략하면 전역 훅을 제거합니다. `--all`은 지정한 `DIR` 아래를 재귀 탐색하며, 이때 `DIR`을 생략하면 홈 아래를 탐색합니다. |

`install`, `hooks`, `pause`, `resume`, `history`, `uninstall`에는 `--agy`, `--claude`, `--codex` 중 하나를 지정할 수 있습니다. `launch`에는 `--claude` 또는 `--codex`를 지정할 수 있습니다. 이 명령들의 기본 대상은 Codex입니다.

| 대상 | 전역 등록 파일 | 프로젝트 등록 파일 |
| --- | --- | --- |
| Codex | `CODEX_HOME/hooks.json`, 기본 `~/.codex/hooks.json` | `DIR/.codex/hooks.json` |
| Claude Code | `CLAUDE_CONFIG_DIR/settings.json`, 기본 `~/.claude/settings.json` | `DIR/.claude/settings.local.json` |
| Antigravity CLI | `~/.gemini/config/hooks.json` | `DIR/.agents/hooks.json` |

Antigravity는 이 훅 설정 파일을 CLI, 앱, IDE에서 공통으로 읽습니다. [Antigravity 훅 설정 위치](https://antigravity.google/docs/hooks)

`hooks --current`는 현재 디렉터리를 프로젝트 루트로 봅니다. 다른 프로젝트를 확인하려면 `DIR`에 해당 루트를 지정합니다. 이 옵션은 프로젝트와 전역 설정 파일을 직접 확인합니다.

`hooks`와 `uninstall --all`은 읽지 못한 설정을 보고하고 조회 실패가 있으면 0이 아닌 종료 코드를 반환합니다. 읽을 수 있는 등록은 계속 처리합니다.

`find`와 `--current`를 생략한 `hooks`는 지정한 디렉터리와 그 하위를 탐색합니다. `DIR`을 생략하면 사용자 홈에서 시작합니다. 인자 없는 `hooks`는 홈 밖에 지정한 대상 에이전트의 전역 설정 디렉터리도 확인합니다. 접근할 수 없는 디렉터리는 건너뜁니다.

터미널에서는 진행 줄을 `디렉터리명...`으로 갱신하다가 대상을 찾으면 `디렉터리명... found`로 표시합니다. 색상을 지원하는 터미널에서는 `found`만 초록색입니다. 탐색이 끝나면 그 줄을 지우고 결과를 출력합니다.

`agent-auto-approve --help`로 명령 목록을 확인하고, `agent-auto-approve find --help`처럼 명령 뒤에 `--help`를 붙여 해당 명령의 인자와 옵션을 확인할 수 있습니다. `-h`도 사용할 수 있습니다.

## 자동 승인 범위

기본 모드는 훅에 전달된 도구 승인 요청을 자동 승인합니다. 사용자의 답변이 필요한 Claude Code와 Antigravity의 질문은 기존 흐름을 따릅니다. `--workspace-only`를 붙이면 대상 경로와 해당하는 경우 명령 실행 위치가 아래 기준 안에 있다고 확인된 경우에만 자동 승인합니다.

| 설정 방법 | 기준 디렉터리 |
| --- | --- |
| `agent-auto-approve install --workspace-only` | Codex는 세션의 작업 디렉터리, Claude Code는 세션이 시작된 프로젝트 루트, Antigravity는 훅의 `workspacePaths`에 전달된 작업 디렉터리를 사용합니다. |
| `agent-auto-approve install DIR --workspace-only` | 지정한 프로젝트 루트 `DIR` |
| `agent-auto-approve launch --workspace-only` | `launch`를 실행한 디렉터리 |

경로 판별은 단순한 POSIX `touch`·`mkdir` 명령, Codex의 명시적인 파일시스템 권한 요청, Claude Code와 Antigravity의 절대 경로를 지정한 기본 파일 도구를 지원합니다. Antigravity는 파일 읽기·생성·편집과 디렉터리 목록의 명시적 경로를 확인합니다. Antigravity 명령 요청에 실행 디렉터리(`Cwd`)가 없으면 명령의 대상 경로가 절대 경로일 때만 확인합니다. 작업 범위 밖의 경로나 확인하기 어려운 요청은 각 에이전트의 기존 승인 절차로 넘어갑니다. 예를 들어 `~/work/test`가 기준일 때 `touch ~/note.txt`는 홈 디렉터리에 파일을 생성하므로 기존 승인 절차를 따릅니다.

Claude Code의 명시적인 거부 규칙, 관리형 훅 설정, 작업 공간 신뢰 정책은 계속 적용됩니다. 네트워크 샌드박스 승인 창은 별도 경로로 처리됩니다. 전역 훅과 프로젝트 훅을 함께 설치하면 두 등록이 함께 적용될 수 있으므로, 작업 범위 제한이 필요하면 적용되는 등록의 모드를 확인합니다. [Claude Code 훅 문서](https://code.claude.com/docs/en/hooks#permissionrequest)

같은 에이전트에 이 도구의 전역 훅이 활성화돼 있으면 프로젝트 `install DIR` 또는 `launch` 전에 전역 설정 경로와 승인 모드를 경고하고 계속할지 묻습니다. `y`를 입력하면 진행하고, `n`이나 빈 입력이면 중단합니다.

`launch --workspace-only`를 실행할 때 현재 프로젝트에 `all requests` 훅이 있으면 CLI에 경고가 표시됩니다. 터미널 앱의 실행 확인창에서는 활성화된 전역·프로젝트 등록을 함께 확인할 수 있습니다. 긴 내용은 `↑` / `↓`로 검토합니다.

## 제거

프로젝트 루트에서 `agent-auto-approve uninstall .`을 실행하면 해당 프로젝트의 등록을 제거합니다. 전역 등록은 `agent-auto-approve uninstall`로 제거할 수 있으며, 홈 밖에 설정한 전역 등록도 이 명령에 해당합니다. Claude Code는 `--claude`, Antigravity는 `--agy`를 붙입니다. 이 도구가 제거하는 범위는 자신이 등록한 훅입니다.

설정을 갱신한 뒤 정리가 중단되면 `hooks`에 `cleanup pending`으로 표시됩니다. 같은 `uninstall` 명령을 다시 실행하면 정리를 완료합니다.

제거된 훅을 이미 불러온 세션도 일반 승인 흐름을 계속 사용할 수 있습니다. Codex의 공유 로컬 앱 서버는 제거도 즉시 반영할 수 있습니다. 이전 버전에서 등록한 훅을 `uninstall`하면 열린 세션을 위해 호환용 스크립트를 남깁니다. 해당 세션이 기억한 훅 명령에는 CLI의 Python 경로가 들어 있으므로 CLI까지 제거할 때는 세션을 먼저 종료합니다.

등록된 훅을 제거한 뒤 다음 명령으로 CLI를 제거할 수 있습니다.

```sh
uv tool uninstall agent-auto-approve
```

## 패키지 빌드

소스에서 설치하려면 저장소를 복제하고 `pyproject.toml`이 있는 루트에서 `uv tool install .`을 실행합니다.

저장소 루트에서 `uv build`를 실행하면 `dist/`에 wheel과 소스 배포 파일이 생성됩니다.

## 기여 및 보안 제보

- [기여 안내](CONTRIBUTING.ko.md)
- [보안 문제 제보](SECURITY.ko.md)
