# herdr: sub-agent·peer를 띄울 때

사용자가 원하는 상태는 아래 세 가지이며, 셋 다 지켜야 한다.
1. **트리**: peer의 `parent`가 main이다.
2. **탭**: peer마다 자기 탭이 따로 있다. main 탭에 split으로 넣지 않는다.
3. **중복 없음**: 사이드바에는 peer가 부모 밑 트리로만 나온다. 이것은 Mac 앱의 `my-layout`이 처리한다.

상세 근거와 이력은 `~/.claude/rules/herdr-agent-tree.md`에 있다. 이 파일과 충돌하면 그 문서가 우선이다.

## 띄우기 (모든 머신 공통)
```sh
hc run --bg --name <이름> -- <명령>     # main 터미널 안에서 실행하면 parent가 자동으로 main이 된다
# claude·codex·agy peer는 hc run 대신 아래 herdr-peer 규칙을 따른다(이름을 직접 짓지 않는다)
```
- `--name`은 `a-z 0-9 - _` 조합으로 1-32자이며, 실행 중인 터미널끼리 겹치면 안 된다. main 밖에서 띄우면 `--parent <main 주소>`를 붙이고, `--no-parent`는 쓰지 않는다.
- **금지 1:** `--keep`, `--label herdr.space=…`, `--label herdr.tab=…`. tab id를 지어내도 탭이 생기지 않고 main 탭에 split으로 몰린다(2026-11-11 lcdd-master에서 10개 실측).
- **금지 2:** 옛 `herdr` CLI(legacy server). 그 pane은 herdr-app에 보이지 않는다.
- **사용자가 herdr-app 새 탭으로 띄운 peer**는 hc에서 `parent`가 null이고 바꿀 수 없다. main은 그 peer마다 `hc label <주소> herdr.parent=$HC_TERMINAL_ID`를 붙인다. Mac의 `my-agents`가 이 라벨을 부모로 써서 트리를 그린다. 이 라벨은 사이드바 표시용일 뿐이며, `hc wait --children`과 부모 종료 시 함께 종료되는 동작에는 반영되지 않는다.

<!-- shared:peer-start -->
- Start a peer from the Main terminal: `herdr-peer --role <role> -- <cli> --model <id> [args]`. It names the peer `<role>_<alias>` from the model (`_2`, `_3` … when taken), records the parent, which gives the tree, and checks the result. Do not pick the name yourself and do not call `hc run` for a peer.
- An `agy` peer always runs with `--dangerously-skip-permissions` (`herdr-peer` adds it): it runs every tool call without asking. Give it only work that is safe to run unattended.
- After exit 1, run `hc ls` before anything else: the peer may already be running.
- The tab is made on the Mac (`command -v herdr-app` succeeds): `herdr-agent-tree` (dry run), then `herdr-agent-tree --apply` (`--main <addr>` to limit). A remote Main stops after `herdr-peer` and asks the user to run `herdr-agent-tree --apply` on the Mac.
- Use `--switch-layout`, `--adopt --only` and `--move-across-spaces` only when asked.
- Never `terminal.park` while the goal is tree and tab: it removes the tab.
<!-- /shared:peer-start -->

## 탭 만들기
- 탭은 Mac의 herdr-app 명령으로만 생긴다. 원격 머신(lcdd-local, lcdd-server, lcdd-master, lcdd-ai-master)에는 `herdr-app`이 없고, `hc`에는 탭 명령이 없다. `hc keep`도 탭을 만드는 명령이 아니다.
- **원격 main**은 띄우기까지만 하고 사용자에게 이렇게 알린다: "Mac에서 `herdr-agent-tree --apply`(필요하면 `--main <머신/주소>`)를 실행하면 탭이 생깁니다." 앱 구조를 조사하거나 다른 우회책을 시도하지 않는다.
- **Mac main**(`command -v herdr-app`이 있는 경우)은 `herdr-agent-tree`(dry-run)로 할 일을 확인한 뒤 `herdr-agent-tree --apply`를 직접 실행한다. 기본은 모든 Main 그룹이며 `--main <주소>`로 한정한다. 레이아웃 전환(`--switch-layout`)·ADOPT(`--adopt --only <peer>`)·타 space 이동(`--move-across-spaces`)은 명시한 때만 쓴다.
- **oms-panel**(이름이 `oms-panel`로 시작)은 자기 탭이 아니라 main과 같은 탭에서 main의 왼쪽 분할로 둔다. 같은 명령이 이것도 처리하므로 따로 할 일은 없다.
- 이미 main 탭에 몰린 pane도 같은 명령이 각자의 탭으로 옮긴다. 옮기지 않을 터미널은 `--skip <name>`으로 제외한다.

## 공유 서버 CPU
- 쓸 수 있는 CPU 수는 로그인 노드(Herdr 터미널이 도는 서버) 기준이다: lcdd-local 12개 중 6개(`0-5`), lcdd-server·lcdd-ai-master 24개 중 10개, lcdd-master 48개 중 10개(`0-9`). Herdr 터미널은 이 CPU 일부에만 올라간다. 보호 장치이지 sandbox가 아니며, 적용 뒤에 연 터미널에만 닿는다.
- 근거·절차: vault `herdr/docs/guide/cpu-cap.md`.

<!-- shared:cpu-cap -->
- Compute started from a Herdr terminal on a shared server is capped: 6 CPUs on lcdd-local, 10 on lcdd-server, lcdd-ai-master and lcdd-master.
- Size workers from `nproc` or `len(os.sched_getaffinity(0))`, never `os.cpu_count()` (it ignores the cap and reports the whole host).
- It is a guard, not a sandbox: terminals older than the cap, running tmux servers and plain `ssh` sessions are outside it. Do not call it an absolute limit.
<!-- /shared:cpu-cap -->

## Showing a file from a remote server
<!-- shared:remote-viewer -->
- On a remote Linux server, show a file with `herdr-view <file>`; never `viewer-image`, `viewer-3d`, `viewer-html` or `viewer-pdf`, which are Mac only.
- `herdr-view` asks the Mac to open the file next to that terminal and prints a Cmd-clickable path (`--print` only prints).
- A PDF has no Cmd-click handler: run `herdr-view` again to retry.
<!-- /shared:remote-viewer -->

## Background computer use (never take the user's mouse, keyboard or focus)
- With the `cua-driver` MCP, use `delivery_mode="background"` (default). On macOS, if background input fails or an isolated canvas is needed, use `agent_display` + `set_window_frame` and remove the display when done.
- Without explicit user approval this turn, never use `delivery_mode="foreground"`, `bring_to_front`, `osascript ... activate`, a focus-taking headed browser, or built-in foreground `computer_*` tools.
- If a widget or modal rejects background delivery, stop and ask the user. Full rule: `~/.claude/rules/cua-computer-use.md`; procedure: skill `cua-computer-use`; reference: `~/.oh-my-env/docs/cua-computer-use-manual.md`.

## 보고
- `hc ls --json`으로 각 peer의 `name`·주소·`parent`(= main 주소)를 확인해 보고한다.
- 원격에서는 탭과 사이드바를 볼 수 없다. 따라서 "탭을 확인했다"고 쓰지 않고, 탭은 사용자 확인 항목으로 남긴다.
