# herdr: main 아래 peer는 트리 + 탭, 사이드바는 중복 없이 트리로

적용: herdr(`hc` / `herdr-app`)에서 main 세션이 sub-agent·peer를 띄우거나 정리할 때, 그리고 사이드바·레이아웃·머신 설정을 만질 때.
근거: `~/.config/herdr-app/AGENTS.md:136-160`, `herdr.d.ts:59-75`, 2026-11-06 실측.
원본: oh-my-env `runtimes/claude/rules/`. `setup.sh sync`가 `~/.claude/rules/`로 링크하므로 원본에서 고친다.

## 사용자 목표 (세 조건 모두 동시에)
1. **트리**: peer는 main의 자식(`parent` = main 주소)으로 사이드바 트리에 묶인다.
2. **탭 유지**: 각 peer는 자기 pane(= 탭)을 가진다.
3. **사이드바 중복 없음**: 탭이 있는 peer도 사이드바에서는 **부모 밑 트리에만** 보이고, 최상위 행으로 다시 나오지 않는다.

탭을 없애서 중복을 없애는 것(`park`)도, 탭만 만들고 중복을 방치하는 것도 이 목표를 어긴다. 해석이 갈리면 위 세 줄로 돌아온다.

## 원리
- 트리는 `parent`, 탭은 pane으로 정해지며 둘은 독립이다. `hc run`으로 시작하면 parent가 자동 기록되고, sub-agent는 pane 없이 시작한다(`AGENTS.md:157-160`).
- `terminal.keep`은 pane을 만들고, `terminal.park`은 pane을 없앤다(`herdr.d.ts:62-63`).
- 원본 `agents` mod는 pane이 있는 sub-agent를 최상위에도 그린다. 이 중복이 조건 3을 깨므로 복제 mod `my-agents`와 그것을 쓰는 레이아웃 `my-layout`을 쓴다.

## 1회 설정 (완료)
| 파일 | 내용 |
|---|---|
| `~/.config/herdr-app/mods/my-agents/main.js` | `mods/agents` 복제(`mod.clone`). 클릭 시 pane이 있으면 `pane.focus`, 없으면 `terminal.peek`; `parentOf()`·`tree()`가 대리 부모 사용; main 재시작 시 대리 부모 계산(아래 절); 부모(또는 대리 부모)가 live agent면 최상위에서 제외하고 대리 부모로 대체된 옛 main 행도 제외; `setAgentOrder`는 부모 → 자식 순서 |
| `~/.config/herdr-app/layouts/my-layout.json` | `main` 복제. `agents` 블록의 mod만 `my-agents`로 교체 |

원본 `mods/agents`, `layouts/main.json`은 수정하지 않는다. 출고본은 시작할 때 교체된다(`herdr.d.ts:75`).

적용과 확인:
```sh
herdr-app do layout.switch '{"name":"my-layout"}'
herdr-app do layout.show '{"id":"sidebar"}'     # my-layout에 숨김 상태가 저장돼 있으면 사이드바가 안 보이므로 함께 실행
herdr-app status                                 # layout=my-layout, errors 확인
```
- 숨김 상태는 `layouts/.state/my-layout.json`의 `nodes.sidebar.hidden`에 저장된다. 손으로 고치지 말고 `layout.show`/`layout.hide`로 바꾼다.
- 사이드바를 껐다 켤 때는 `cmd-b`(`layout.toggle:sidebar`)를 쓴다. **`cmd-shift-l`(`layout.switch`, 다음 레이아웃)로 켜면 `main`으로 돌아가 중복이 다시 생긴다.**
- 사용자가 "사이드바 끄지 말라"고 했다. 레이아웃 전환이 필요하면 1회만 하고 곧바로 `layout.show sidebar`를 붙인다.
- 되돌리기: `herdr-app do layout.switch '{"name":"main"}'`.

## 새 peer 띄우기
<!-- shared:peer-start -->
- Start a peer from the Main terminal: `herdr-peer --role <role> -- <cli> --model <id> [args]`. It names the peer `<role>_<alias>` from the model (`_2`, `_3` … when taken), records the parent, which gives the tree, and checks the result. Do not pick the name yourself and do not call `hc run` for a peer.
- An `agy` peer always runs with `--dangerously-skip-permissions` (`herdr-peer` adds it): it runs every tool call without asking. Give it only work that is safe to run unattended.
- After exit 1, run `hc ls` before anything else: the peer may already be running.
- The tab is made on the Mac (`command -v herdr-app` succeeds): `herdr-agent-tree` (dry run), then `herdr-agent-tree --apply` (`--main <addr>` to limit). A remote Main stops after `herdr-peer` and asks the user to run `herdr-agent-tree --apply` on the Mac.
- Use `--switch-layout`, `--adopt --only` and `--move-across-spaces` only when asked.
- Never `terminal.park` while the goal is tree and tab: it removes the tab.
<!-- /shared:peer-start -->

```sh
hc run --bg --name <이름> -- <명령>            # main 터미널에서. parent 자동 = main. claude·codex·agy peer는 위 herdr-peer
herdr-app do terminal.keep --terminal <주소>   # 도구 없이 탭 생성. 주소는 hc ls --json에서 name으로 조회
```
- `--name`: `a-z 0-9 - _`, 1-32자, live 터미널 중 유일. `--bg` 없으면 종료까지 대기.
- main 밖에서 띄우면 `--parent <main 주소>`를 붙인다. `--no-parent`는 쓰지 않는다.

## 탭이 생기는 위치
`keep`은 **현재 활성 space**에 탭을 붙인다. 부모 space에 붙이려면:
```sh
herdr-app do space.select '{"id":"<부모 space id>"}'   # JSON 형식만 동작. --id 플래그는 엉뚱한 space로 감
# herdr-app ls 에서 그 space가 active로 바뀐 것을 확인한 뒤
herdr-app do terminal.keep --terminal <주소>
herdr-app do space.select '{"id":"<원래 space id>"}'
```
- space id는 `herdr-app ls`의 `spaces[].id`다(원격은 `<machine>/` 접두사 포함).
- 원격에서 연속으로 keep하면 두 번째부터 `A terminal's pane must stay on its own machine`로 거부될 수 있다. 터미널마다 space를 다시 선택하고 확인한 뒤 실행한다.
- **라벨로는 탭이 생기지 않는다**(2026-11-11 실측). `--keep --label herdr.tab=<id>`에 새로 지어낸 id를 주든 main 탭 id를 주든 pane이 main 탭에 split으로 몰린다. 탭은 앱 명령(`terminal.keep`, `tab.new`)으로만 생긴다.
- 이미 main 탭에 몰린 sub-agent를 자기 탭으로 옮기는 단일 명령은 없다(`tab.move`는 탭 순서만 바꿈). `terminal.park` 직후 같은 space를 선택하고 `terminal.keep`하면 새 탭(탭 이름 = `--name`)으로 다시 붙으며 `live`·`parent`는 유지된다. park를 남겨 두지 않는, 이동만을 위한 절차다. 아래 도구가 이 일을 한다.

## 일괄 정리 도구: `herdr-agent-tree` (Mac `~/.local/bin`)
소스·시험은 vault `herdr/agent-tree/`, 이 저장소 `runtimes/herdr-app/bin/herdr-agent-tree`는 배포 사본이다. 시험은 `python3 herdr/agent-tree/test_herdr_agent_tree.py`(`HAT_BIN`으로 배포 사본 지정 가능). 수작업보다 이 도구를 먼저 쓴다.

<!-- shared:deploy-parity -->
- Edit the source in vault `herdr/`, copy it byte-identical into oh-my-env `runtimes/herdr-app/`, and check with `cmp`.
- Never edit an installed copy (`~/.local/bin`, `~/.config/herdr-app`).
- `setup.sh sync` installs on one machine; each run and each remote write needs the user's approval.
<!-- /shared:deploy-parity -->

```sh
herdr-agent-tree                       # dry-run: 할 일만 출력
herdr-agent-tree --apply               # 실행 후 전체 재검증, 남은 문제가 있으면 exit 1
herdr-agent-tree --apply --skip oms-panel --only worker_luna   # 주소나 name으로 제외·한정 (반복 가능, 범위 안에서 정확히 1개로 풀려야 하며 아니면 변경 전 exit 2)
herdr-agent-tree --apply --main lcdd-master/t1k                # 그 Main 그룹만 (반복 가능, Main이 아니면 exit 2)
```
- **범위**(2026-12-18 사용자 "모든 Main 각각"): Main = parent 없는 live 터미널 중 live 자식이 있는 것. 그룹 = Main + live 직접 자식. 기본은 모든 Main 그룹을 각각 처리하고 출력은 `[main <주소>]`로 구분한다. 한 그룹의 실패는 다른 그룹에 영향이 없다. 부모가 Main이 아닌 중첩 자식은 처리하지 않는다. 알 수 없는 플래그·약어는 exit 2.
- **옵트인(기본 OFF)**: 레이아웃 전환은 `--switch-layout`일 때만(`my-layout`으로 1회 전환 + `layout.show sidebar`). ADOPT는 `--adopt --only <peer>`일 때만. 다른 space의 pane을 옮기는 MOVE/PANEL은 `--move-across-spaces`일 때만, 아니면 park 전에 `XSKIP`으로 보고만 한다. `--no-adopt`는 호환용 no-op.
- pane 없는 sub-agent → `KEEP`(부모 space 선택 → keep).
- 부모나 형제와 같은 탭에 있거나 다른 space에 있는 sub-agent → `MOVE`(부모 space 선택 → 소속 재확인 → park → keep). park 뒤 keep 전에 부모·대상 space를 다시 확인하고 바뀌었으면 더 변경하지 않는다. park 뒤 어떤 단계든 실패하면 `IT IS PARKED`와 `RECOVER: herdr-agent-tree --main <Main> --only <주소> --apply`를 출력하고 exit 1이다(재실행하면 KEEP 경로로 복구된다).
- **oms-panel은 예외**(2026-11-12 사용자 지시). 이름이 `oms-panel`로 시작하거나 agent가 `oms`인 sub-agent는 자기 탭을 만들지 않고 **부모(main)와 같은 탭에서 좌우 분할로 부모의 왼쪽**에 둔다 → `PANEL`. 순서: 부모 space 선택 → 소속 재확인 → (pane이 있으면 park) → `pane.focus`(부모 pane) → 재확인 → `terminal.keep {terminal, place:"right"}` → `pane.swap {pane:<패널>, target:<부모 pane>}`. 이미 부모 탭에 있으면 건드리지 않는다(좌우 위치는 API로 읽을 수 없어 재실행 시 뒤집히지 않게 하려는 것).
- 부모에 pane이 없으면 space를 알 수 없어 SKIP한다. 끝나면 원래 활성 space·포커스로 되돌리고(복원 실패도 exit 1), swap 실패 시 패널의 좌우는 `UNKNOWN`으로 표시하며 성공으로 단정하지 않는다. exit 0 정상, 1 실패·잔여 문제, 2 인자 오류.

## 이미 떠 있는 peer 정리
- `parent`가 있으면 `herdr-agent-tree`를 실행한다(원격 Main 그룹도 Mac에서 같은 명령, `--main <머신/주소>`로 한정). `park`했던 것도 `keep`으로 복구된다.
- `parent`가 없는 세션을 나중에 main 밑으로 옮기는 명령은 없다. herdr-app의 `tab.new`와 `terminal.open`에도 parent 인자가 없어, 사용자가 herdr-app 새 탭으로 띄운 peer는 항상 `parent: null`이다.
  - 사이드바 트리만 필요하면 `hc label <peer> herdr.parent=<main 주소>`를 붙인다. `my-agents`의 `parentOf()`가 core `parent`가 없을 때 이 라벨을 쓴다.
  - 원격 라벨 값은 접두사 없이 쓴다(`t54`). mod가 peer 주소의 `machine/` 접두사를 붙여 비교한다.
  - 이 라벨은 표시용이다. `hc wait --children`, 부모 종료 시 자식 종료, `herdr-app ls`의 `sub_agents`에는 반영되지 않는다.

## 원격 머신에서 읽을 때 (lcdd-local / lcdd-server / lcdd-master / lcdd-ai-master)
- 원격 네 머신에는 `herdr-app`이 없고 `hc`만 있다. 이 문서의 `herdr-app do …`, `mods/`, `layouts/` 경로는 **Mac**에 있다.
- mod·layout은 Mac 앱 설정이라 원격에 복사할 필요가 없다. 원격에서 띄운 세션도 Mac 사이드바에서 같은 규칙으로 그려진다.
- 원격 main이 할 일: 띄우기까지(트리 = 조건 1). claude·codex·agy peer는 `herdr-peer`, 그 밖의 명령은 `hc run --bg --name <이름> -- <명령>`. `--keep`·`--label herdr.*`는 붙이지 않는다(main 탭에 pane으로 몰림). 탭(조건 2)은 Mac에서 `herdr-agent-tree --apply`로 만든다. 원격 main은 띄운 뒤 사용자에게 이 한 줄을 알리고, 앱 구조 조사나 우회 시도를 하지 않는다.
- **omo(pi) main은 이 파일을 읽지 않는다.** senpi rules 확장은 frontmatter에 `alwaysApply: true`나 `globs`가 있는 규칙만 주입한다(omo 5.1.48 기준). omo가 매 세션 읽는 전역 파일은 `~/.omo/agent/AGENTS.md`이며 원격 main 몫의 요약이 거기에 있다.
- 원격 main은 옛 `herdr` CLI(legacy server)를 쓰지 않는다. 그 pane은 herdr-app에 보이지 않는다.
- `hc keep <t>`는 `herdr-app do terminal.keep`과 다르다(`hc --help`: "replace lost programs with a shell"). 탭 생성 대용으로 쓰지 않는다. 탭을 만드는지는 시험하지 않았다 `[미확인]`.

## omo를 agent로 표시하기
- herdr는 OSC 7501로 상태를 보고하는 터미널만 agent로 그린다. omo는 pi 기반이며 `~/.omo/agent/extensions/herdr-omp-agent-state.ts`가 `app=pi`로 보고한다(herdr-core는 `HC_TERMINAL_ID`·`HC_TERMINAL_SOCKET`이 있을 때만).
- 원본은 이 저장소 `runtimes/omo/extensions/herdr-omp-agent-state.ts`, 배포 함수는 `lib/sync/agent-clis.sh`의 `sync_omo_herdr_extension`이다. `coreEnabled`가 없는 옛 판은 herdr-core에서 표시되지 않는다. 옛 판 백업은 `~/.omo/agent/extensions-backup/`. 실행 중인 omo는 `/reload` 또는 재시작해야 반영된다.
- omo 5.1.66의 내장 herdr 확장은 OSC 7501을 보낸다. 5.1.48은 보내지 않으므로 위 확장이 필요하다.
- 새 머신: 위 파일을 같은 경로에 복사하고 `hc run --on <머신> --bg --no-parent --name omo-probe -- bash -lic 'exec omo'`로 `agent=pi`를 확인한 뒤 `hc kill`·`hc rm`한다(이 일회성 확인만 `--no-parent`).

## main을 재시작했을 때
- 증상: 옛 main의 프로그램이 끝나 keep 셸만 남고 새 main이 다른 pane에 뜨면, sub-agent의 `parent`는 옛 주소라 새 main 밑에 묶이지 않는다.
- `parent`를 바꾸는 명령은 없다. 세션은 건드리지 않고 `my-agents`에서 처리한다. 부모의 프로그램이 끝났으면(코어 `program`이 shell이거나 agent가 아님) 같은 탭에 있는 최상위 live agent를 **대리 부모**로 삼아 트리로 표시하고 옛 main 행은 숨긴다.
- 실제 `parent`는 바뀌지 않는다. `hc ls`/`herdr-app ls`의 `sub_agents`는 옛 주소를 가리킨다. 새 main의 `hc wait --children` 같은 부모 기반 기능에는 잡히지 않는다 `[추정]`.
- `herdr.stand` 라벨이 없으면 옛 main과 새 main이 **같은 탭**에 있어야 대리 부모가 잡힌다. 다른 탭이나 pane 없는 대리 부모는 아래 라벨을 쓴다.

### 명시적 대리 부모 라벨 (`herdr.stand`)
- `hc label <parent> herdr.stand=name:<name>`을 붙인다. 같은 머신에서 이름이 `<name>`인 live·비종료(shell/비-agent 제외) 최상위(`!parent`) 터미널이 **정확히 1개**일 때만 연결된다.
- 접두사 없는 `herdr.stand=<addr>`은 정확 주소(live·비종료)만 매칭한다. 명시 라벨이 실패하면 같은 탭 fallback 없이 대리 부모를 잡지 않는다(fail-closed).
- 경고: `name:` 다중 매칭(`>1`)·빈 `name:`(`invalid`)·space 미배치(`no_space`)는 즉시, `name:` 0매칭(`missing`)은 30초 유예 뒤 중복 억제 경고를 1회 띄운다(미존재 bare 주소는 경고 없음).
- pane 없는 대리 부모는 탭 없는 가상 최상위 행으로 표시되고 클릭 시 `terminal.peek`로 연다.
- 상세 분석·설계·롤아웃 기록: `docs/herdr-stand-in-tree.md`.

## 확인 (보고 전 필수)
- `hc ls --json`: `parent`가 main 주소인지 확인한다.
- `herdr-app ls`: 그 터미널에 `pane`이 있고 부모와 같은 space인지 확인한다.
- `herdr-app status`: `layout=my-layout`인지 확인한다.
- 사이드바 화면은 에이전트가 볼 수 없다. 최상위 중복이 사라졌는지는 사용자 확인으로 남기고 "확인했다"고 쓰지 않는다.
- 보고에는 이름, `parent`, space, 탭 유무, layout을 적는다.

## 금지
- 사용자 목표가 트리+탭인 동안 `terminal.park`을 남겨 두지 않는다(위 이동 절차의 park → keep만 예외). "pane 0개"를 확인하고 성공이라고 보고하지 않는다.
- `space.select --id …` 플래그 형식을 쓰지 않는다.
- `layouts/.state/*.json`과 출고본 mod·layout을 직접 편집하지 않는다.
- 사용자가 준 명령이 목표와 반대 효과를 내면(예: `park`) 실행 전에 그 점을 한 줄로 알린다.

## 머신 (ssh / Add machine)
`~/.ssh/config` 별칭은 이렇게 정리돼 있다(HostName·포트는 `~/.ssh/config`에만 둔다. 이 파일은 공개 저장소에 있다). herdr의 "Add machine"에는 별칭을 입력한다.
| ssh 별칭 | 경유 | herdr 머신 이름 |
|---|---|---|
| `lcdd-local` | 직접 | `lcdd-local` |
| `lcdd-server` | 직접 | `lcdd-server` |
| `lcdd-master` (임시 호환 별칭 `lcdd-cluster`) | `ProxyJump lcdd-local` | `lcdd-master` (현재 target=`lcdd-cluster`, 옛 이름 `lcdd-cluster1`) |
| `lcdd-ai-master` | `ProxyJump lcdd-local` | `lcdd-ai-master` |
- `lcdd-local`과 `lcdd-server`는 IP가 같고 포트만 다른 **별개 서버**다(hostname, machine-id 다름).
- ProxyJump 경로에서는 점프 호스트가 이름을 해석하므로 `HostName`은 IP로 쓴다. 이 Mac의 `/etc/hosts`에만 있는 이름은 쓰지 않는다.
- `lcdd-master`와 `lcdd-ai-master`는 호스트명이 둘 다 `master`지만 서로 다른 서버다(machine-id, IP 다름).
- 표준 이름은 `lcdd-master`이고 bare `master` 별칭은 없앴다(2026-12-02 결정). `lcdd-cluster`는 herdr transport 호환 별칭(`Host lcdd-master lcdd-cluster`)으로만 유지한다. 온라인 도달성만으로는 `rm`/`add` 권한이 생기지 않는다. 별칭 제거는 Main의 명시적 승인 뒤 다음 게이트를 모두 통과할 때만 한다: hc·herdr·OMS 상태 스냅샷·백업 → 비대화형 `ssh lcdd-master` 확인 → `hc machine rm` 후 `add lcdd-master` → 동일 machine id, `connected`, `herdr-app status` 오류 없음, `hc ls`의 터미널 id·`parent`·라벨, `herdr-app ls`의 pane·탭·space·레이아웃, OMS 바인딩이 전후 스냅샷과 일치. 실패하면 호환 별칭을 유지하고 저장한 상태로 이전 transport(`target=lcdd-cluster`)를 복구한다.

## 제약
- 머신을 넘는 `parent` 지정은 확인되지 않았다 `[미확인]`. main과 같은 머신에서 띄운다.
- 부모 프로그램이 끝나면 자식도 종료된다(`--outlive-parent`는 기본값이 아님).
- keep한 터미널은 프로그램이 사라지면 원래 명령을 재실행하지 않고 셸을 남긴다(`AGENTS.md:136`).
- peer 래퍼(`peer-ask` 등)가 내부에서 `--no-parent`를 쓰는지는 확인하지 않았다 `[미확인]`. 래퍼로 띄운 뒤 "확인" 절차를 수행한다.

## 공유 서버 CPU
<!-- shared:cpu-cap -->
- Compute started from a Herdr terminal on a shared server is capped: 6 CPUs on lcdd-local, 10 on lcdd-server, lcdd-ai-master and lcdd-master.
- Size workers from `nproc` or `len(os.sched_getaffinity(0))`, never `os.cpu_count()` (it ignores the cap and reports the whole host).
- It is a guard, not a sandbox: terminals older than the cap, running tmux servers and plain `ssh` sessions are outside it. Do not call it an absolute limit.
<!-- /shared:cpu-cap -->

- 로그인 노드(Herdr 터미널이 도는 서버) 기준: lcdd-local 12개 중 6개(`0-5`), lcdd-server·lcdd-ai-master 24개 중 10개, lcdd-master 48개 중 10개(`0-9`).
- 적용·복구 도구와 절차: vault `herdr/docs/guide/cpu-cap.md`(`herdr-cpu-cap`, ssh stdin으로 실행, 호스트에 설치하지 않음).

## oms panel 재부착 (fork `09fbbd3`)
- 증상: panel 탭을 닫고 새 탭에서 `oms panel`을 다시 열면 tmux 안의 omo main은 옛 `HC_TERMINAL_ID`를 쥐고 있다. 새 탭이 agent로 표시되지 않고, main이 `hc run`으로 띄운 peer의 parent가 닫힌 터미널이 된다.
- 조치(도구에 반영됨): 재부착하는 `oms panel`이 tmux 세션 env의 `HC_*`를 새 값으로 바꾸고 새 탭에 마지막 Pi 상태(`@oms_pi_state`)를 OSC로 한 번 다시 보낸다. `pi-oms-extension`은 tool 실행 직전마다 세션 env의 `HC_*`를 다시 읽는다. omo는 OMS에서 resume이 막혀 있어(`FRESH_ONLY`) 재시작 대신 이 방식이다.
- **한계**: 업데이트 전에 시작한 omo는 재부착 뒤 `/reload`(또는 재시작)를 해야 parent가 갱신된다. claude/codex main은 이 경로가 없어 옛 ID를 쓴다 `[미해결]`.
