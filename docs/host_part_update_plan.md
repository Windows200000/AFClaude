# The host part renews itself with an update (plan, task #166)

Built: steps 1 to 5 of section 6 (step 5: "Step 5 as built" below; the installer's `--renew` / `--back` / `--undo`, `tools/deploy.py`, and the bridge's `kit-renew` with the state and platform in `kit-version`, and step 4: `host_renew.py`, see "Step 4 as built" below); steps 6 and 7 are not. Apart from them, the wrapper fix at the end. Binding inputs: D-692 (the installation does it itself),
D-694 (state and renewal in the dashboard, other platforms), D-696 (Kubernetes: AFClaude says it can't manage it; Coolify: protected too, D-720;
plain Docker on a server works fully), D-666 to D-668 and D-690 (memory protection on every deployment, no extra container, same limit
for all), D-121 / D-338 / D-712 (who installs; `host.json` is written only on the host), D-235 (nothing fails silently), D-630 (look of the
pages is frozen), D-679 (fixes of reviews stay). "Host part" = the host kit, "fingerprint" = one sha256 over all files of a kit.

**Recommendation.** The deploy command, which runs on the server anyway, renews the host part itself. For updates made without that
command, the container may ask for it over the bridge with two values that only narrow the choice: a version number and a fingerprint.
The server takes the files from its own checkout, the one the containers were built from, and switches one link.

## 1. Today

| What | Where (of the account AFClaude runs under) | Written by |
| --- | --- | --- |
| The kit: bridge program, launch script, `afclaude` command, memory guard, the sessions' `docker` | `~/.local/share/afclaude/host-kit/<version>/`, link `current` | `docker/install_host_bridge.sh` |
| `host.json`: checkout, data and working folders, Claude binary | `~/.local/share/afclaude/` | the same, only on the host (D-338) |
| Bridge key, and a copy for the runner | `~/.local/share/afclaude/bridge-key/`, `<data>/bridge/` | the same |
| One line in `authorized_keys`, limited to the kit's bridge program; the link `afclaude` | `~/.ssh/`, `~/.local/bin/` | the same |

**Rights.** All of it runs as that normal account, never as root. But the account may use Docker, which amounts to root. So where the kit's
files come from matters as much as for a root program.

**By whom.** A person types the installer line (README, "New install", step 4). On this server the task-manager may (D-712).

**How one sees that it is old.** `kit-version` answers the version and the sha256 of each file; the container compares them with its own copies
(`hostcheck.py`, check `kit`: every hour and before each session-window start).
- Older, and the code still knows it (`host.OLD_KITS`): a warning. AFClaude runs on, what needs the new kit is off. `tools/deploy.py` prints a line.
- Too old, newer than the code, or changed files: the check fails, automation pauses, and `tools/deploy.py` refuses.
- The quickview shows one tile for all checks. Nobody gets a message, unless the task-manager writes one.

## 2. Renewal on a plain Docker server

### Where the files come from, and who checks them

From the checkout on the server that `host.json` names. Whoever updates AFClaude has just pulled it, and the images are built from it, so the host
part needs no more trust than the containers already have. Nothing is downloaded.

1. **Only what is committed.** The files are read with `git cat-file` from the commit that is checked out, not from the working folder. So an unfinished
   change, or a line the bridge's `append-note` adds to a file there, never gets in. `cat-file` runs no hook and no filter.
2. **Two sides must agree.** The container sends the version and the fingerprint its own image was built with. The installed kit compares both with the
   commit before it runs anything of it. A checkout that was pulled but not rebuilt is refused, with that reason.
3. **Only forward.** The version must be higher than the installed one. An older kit, perhaps with a known hole, can't be asked for.
4. **The new kit's self-test**, as in the installer today (allowed and refused command, wrapper, `guard_start.py check`), before the switch.

### What a renewal changes

One new version folder and the link `current`. The `authorized_keys` line and the `afclaude` link both point to `current`, so the renewal (a new
installer mode, `--renew`) never touches SSH access, the key or `host.json`. The link moves in one step (`rename`). Version folders are never changed or
removed, so running sessions keep their files. Then `guard_start.py ensure` replaces the memory guard.
A kit that needs a new `host.json` or key can't come this way: it refuses, and the full installer is needed (section 5).

### Two ways to start it

- **`tools/deploy.py`** (the normal way). Old containers don't accept a newer kit, but new containers accept the kit before theirs. So: build, containers
  healthy, then `--renew`, then the host check. If the installed kit is too old even for the new code: drain, stop the runner, renew, then
  build; if the build fails, the link goes back and the old runner starts again.
- **The container**, for `docker compose up -d --build` by hand. The bridge gets one command, `kit-renew <version> <fingerprint>`. The kit
  starts the renewal as a process of its own, because the call may break off, and answers at once; `kit-version` reports how it stands. The runner asks by
  itself once per version, when no session runs and no window start is within 30 minutes. The button asks again at any time.

### What a taken-over container can do at worst

- **Already today:** it holds the bridge key and can start a Claude session with any text in an allowed folder. That session works with the
  account's rights. This plan does not change that.
- **With `kit-renew`:** it can start a renewal at a bad moment, to the version the owner has pulled anyway. One runs at a time, and after a failure the
  bridge refuses the next for 10 minutes. It can send no file, path, address or option.
- **By a detour:** a session it starts could commit a false kit to the checkout, and the container could then ask for it. But that session could
  change the installed kit directly, so the detour gives it nothing new.
- It can show a false state on the page. `afclaude host status` also comes from a container; on the server itself `tools/deploy.py` asks the kit directly.

### The root step

AFClaude needs **none**, neither at the first install nor later. What needs root belongs to preparing the server: Docker, sshd, tmux, Python, and letting
the account use Docker. Only a memory limit enforced by the system itself would need root, once, for a unit that creates a memory group at
boot. `docs/memory_protection_plan.md` (stage 5) tested the cases and advises against it: the guard holds them without root.

### How others do it

- **Tailscale:** the client fetches the update itself and checks it against keys built into it; the server only offers it. In containers it says: pull a new image.
  ([update](https://tailscale.com/kb/1067/update), [signatures](https://pkg.go.dev/tailscale.com/clientupdate/distsign))
- **Portainer:** its page starts an updater on the remote machine and shows the reason when that fails; only for plain Docker.
  ([docs](https://docs.portainer.io/admin/environments/update))
- **Coolify:** a script on the server downloads the new files over HTTPS; the script has no signature check. ([script](https://cdn.coollabs.io/coolify/upgrade.sh))

Taken over: the page only triggers, the server fetches, the reason is shown. Signatures become necessary when AFClaude downloads updates itself
(question 3). With the pulled checkout as the source they would protect nothing: who can change it has the account already.

## 3. What the dashboard shows

On the Server page, in words (the look needs the owner's OK, question 1):

| Part on the server | Button |
| --- | --- |
| Up to date (version 19). | none |
| An update is ready: version 19, installed is 18. AFClaude keeps running and installs it when no session is working. | Install now |
| Being installed since 14:02. | none |
| The update failed at 14:03: *reason*. Version 18 is still running. | Try again |
| Too old for this AFClaude. New sessions are paused. | Install now |
| Newer than this AFClaude. New sessions are paused. Update AFClaude on the server: *line to copy*. | none |
| The server doesn't answer: *reason*. Last seen 13:25. | none |
| Can't be installed from here: *reason*. Run this on the server: *line to copy*. | none |

| Memory protection | When |
| --- | --- |
| On. Last sign 3 seconds ago. Claude's commands may use 12 GB together. | the guard's heartbeat is fresh |
| Starts with the next session. | no session runs and no guard, e.g. after a reboot |
| Not running: *reason*. New sessions are paused. | a session runs without a guard |
| Needs the update above. | kit before 16 |
| Not managed by AFClaude here. *Where to set it.* | section 4 |

**Who.** Everyone who may open the Server page sees the state. Only owners may press, with a fresh sign-in like other far-reaching actions
(`docs/dashboard_design/09_security.md`). The web container has no bridge key: the press is a request in the database, written to the audit log, and the
runner carries it out. Sessions, task-managers included, can't press; on this server the task-manager uses the deploy command (D-712).

## 4. Other platforms

| Platform | Memory protection | What the page says |
| --- | --- | --- |
| Linux server, plain Docker | the guard. It reads `/proc`, so cgroup v1 or v2 makes no difference. Tried only on Oracle Linux 8 (ARM) | as in section 3 |
| Coolify | the guard, as on plain Docker (D-720; not tried on a real Coolify server). Coolify's own limit covers AFClaude's containers only: Claude's commands run on the server, outside Coolify | as in section 3, but without the button: after an update that needs it, the one line to type on the server. Plus "not tested under Coolify" |
| Kubernetes | none from AFClaude. Sessions can't run in the cluster: AFClaude needs a server with its host part | "AFClaude can't manage memory in Kubernetes. Set `resources.limits.memory` for its containers there. Claude sessions need a server of their own." |
| Other container platforms, or no checkout on the server | the platform's limit for the containers | "AFClaude can't renew its part on the server here", and the line to run on the server if a host part answers |
| Windows with WSL 2 | inside WSL it is Linux, so the guard should work; not tried. `memory` in `.wslconfig` caps the whole WSL machine | as plain Docker, plus "not tested on Windows" |
| macOS, Windows without WSL | none. The host part needs Linux (`/proc`), so sessions don't start there at all | setup stops: "AFClaude needs a Linux server", instead of a later "not protected here" |
| Linux where the guard's self-test fails (no `/proc` access, Python before 3.9) | none | "Not protected here: *reason*", and no session starts (D-235) |

**How it is recognised.** First what works: does a host part answer, has it a checkout, does the guard's self-test pass. The name only picks the text:
`KUBERNETES_SERVICE_HOST` (set in every pod) and `COOLIFY_RESOURCE_UUID` (in Coolify's list of predefined variables; the compose file must name it. Checked
against the docs only, D-295). Unknown means the general text, never "protected".

## 5. Failures

Each of these is shown on the page and, where marked, is also an alert. Nothing retries on its own after a failure.

| What happens | State after it | What the owner sees |
| --- | --- | --- |
| Cut off before the switch (power, `kill -9`) | the old kit runs; a leftover staging folder, removed by the next renewal | "stopped halfway, version 18 is still running", alert. Recognised by: state says running, but nobody holds the lock |
| Cut off after the switch | the new kit, already self-tested, runs; the guard may be missing | version 19; the next session start or the minute check starts the guard, else alert and pause as today |
| Self-test through the link, or the new guard, fails | the link goes back, the old guard starts again | the reason, alert |
| Going back fails too | unclear | alert and pause, with the one line that repairs it |
| Full disk, no git, commit without the kit, fingerprint differs | nothing changed | the reason, alert |
| New container, kit one release older | AFClaude runs, new functions off | "update ready"; installed at the next quiet moment |
| New container, kit too old | paused | "too old", button (if that kit knows `kit-renew`) or line |
| Old container, newer kit (someone went back) | paused, as today | "newer than this AFClaude", line |
| Kit needs a new `host.json` or key | nothing changed | the full installer's line |

**Going back a version** is done on the server only: `tools/deploy.py --back` from the older checkout. It drains, stops the runner, points `current`
to the older version folder after comparing its files with the checkout's, replaces the guard, and starts the older containers. The bridge can't do
it. Without the option the deploy refuses, as today, and names it.

**The first renewal (17 to 18)** can't be taken back that way: a checkout with kit 17 has no `--back` (its installer doesn't know the option). Run
`docker/install_host_bridge.sh --undo` from the NEW checkout first (it undoes the last renewal only), then check out and deploy the old one.

**Rule for later kits**, held by a test: each release accepts the kit of the release before it (`host.OLD_KITS`).

## 6. Build steps

Each fits one worker (about 70 turns). Steps 1 and 2 alone already fulfil D-692 wherever the deploy command is used.

| # | What | Tests | Live server |
| --- | --- | --- | --- |
| 1 | Installer `--renew` and `--back`: version folder and link only, files from a commit, fingerprint, put back on failure, lock and state file | `authorized_keys`, key and `host.json` byte for byte the same; ended with `kill -9` at every step; dirty checkout; guard that can't start; every other option refused | no |
| 2 | `tools/deploy.py`: renew after the healthy check, the too-old order, `--back`; the OLD_KITS test | order of calls with stubs; build fails, renewal fails; a deploy without kit change does nothing new | the first deploy with a new kit, watched |
| 3 | Kit: `kit-renew`, state and platform in `kit-version`; `host.py` side. Review by a second worker (security) | only number and fingerprint accepted; lower or same version, second call, call within 10 minutes of a failure refused; connection cut during the renewal | comes with step 2's way |
| 4 | Runner: asks once per version at a quiet time, alerts; action `host.renew` (owners, audit); host check `memory` | no ask near a window start, during a session or after a failure; roles; each row of section 3 from made-up answers | rebuild |
| 5 | Dashboard: API and the two lists on the Server page, after the answer to question 1; first in the preview | API per role; page states | no (the new dashboard is not live) |
| 6 | Platforms and first install: recognition, texts, stop on macOS; `afclaude.py setup` runs the installer itself instead of README step 4; README | each platform from made-up environments; setup on a throwaway folder | no |
| 7 | Trial: renew, fail on purpose, go back, on a throwaway account folder with its own data, then once for real | the table of section 5, row by row | yes, outside a run |

Order: 1, 2, 3, 4, 6, 7, and 5 whenever the look is approved. Until step 3 is installed, the button can't exist: the installed kit doesn't know the
command. Step 2 brings it in, so nobody has to type the installer line for that on a server that uses the deploy command.

**Step 4 as built (`host_renew.py`), where it differs or adds.**
- The runner looks inside its `memory_watch` job (every minute; no new job or setting). A failure of the look alerts and never pauses.
- Quiet: no drain, no session-acting run, open run-now request or open sprint, no window start 30 minutes ahead or behind, no planned step or scheduled job within 30 minutes, no run going on (`keepalive.run_active`) and no open session that works.
- An open session is idle (`host_renew.not_idle`; the task-manager's session stays open between runs, so without this there was hardly a quiet
  moment) when no run is going on, neither it nor a subagent wrote for 15 minutes, no turn or subagent is at work, nothing it waits for is open
  (`run_waits`, `chat_waits`: a timer counts too) and the owner isn't typing in it. What can't be read counts as working. Its Claude and tmux go on
  untouched; only the guard is replaced. Not seen: a command left running that is neither a turn's nor an open task of the run. The guard's
  heartbeat tells memory and a count, no command's work; telling a timer from work would need a new kit.
- Nor is it asked while the memory guard sees more sessions than the idle ones, nor in the first 15 minutes after a runner start (a deploy lifts its drain with it and then renews itself). The
  database's part is asked again in the transaction that claims the ask.
- A kit before 19 can't be asked at all: the renewal from 18 needs the deploy command or the line.
- AFClaude's own task-manager may press (D-712; section 3 said no session may). It is refused during its own
  turn, and the refusal names the deploy, which does it.
- Under Coolify and Kubernetes nothing is asked; Coolify is known by `COOLIFY_RESOURCE_UUID`, which `compose.services.yml` now passes in.
- The alert's line is `docker/install_host_bridge.sh --renew VERSION FINGERPRINT`, run in the checkout. Only a way back that failed too pauses,
  each time and with the line that repairs it (`repair_line`; the kit's own is cut at 500 characters).
- A version somebody took back on the server (`--undo`, `--back`) is not installed again by itself, only by the button, a deploy or the line.
- A call that broke off is no failure: `kit-version` tells within 10 minutes. A press within 10 minutes of a failure is answered, not asked.
- `host.renew` from a process without the bridge is taken by the runner within a minute, and the command waits for its answer.

**Kept from reviews (D-679):** no bridge command writes `host.json`; the kit trusts nothing in the data folder; the public key is derived; `from=` takes no
wildcards. Each has a test in `docs/review_fixes.toml`, and steps 1 and 3 must leave those tests unchanged.

**Chosen here, not decided by the owner:** the checkout as the source instead of a download; automatic renewal at a quiet moment besides the button (read from
D-692); only owners may press; no clean-up of old version folders (a few hundred KB each).

**Step 5 as built (`host_view.py`, the Server page), where it differs or adds.**
- The page never calls the server: it reads `kit_seen` (what the bridge and kit checks and `host_renew.step` last heard), `kit_renew`,
  the press, the guard's heartbeat file and the memory watch's last look. Older than 3 hours is "Not known" or "No answer".
- Where AFClaude can't update itself (Coolify, Kubernetes, no checkout) a waiting update is "Update available" in yellow without a
  button (D-729); Coolify keeps its line to type. Where nothing tells whether one exists, none is mentioned.
- The kit, bridge and memory checks beside the section are set to agree with it: a waiting update is no fault; a failed, too old or
  silent part and a guard that doesn't run never leave "All fine".
- The button is `POST /api/v1/server/renew` (owners, fresh sign-in): action `host.renew`, its refusal shown in its own words.

## 7. Questions for the owner

1. **May the Server page get a new section "Part on the server"?** It would have two lines, the state of that part and of the memory protection, and a
   button "Install now" that appears only when there is something to install. Options: (a) yes, and I show you a picture before it is built in; (b) not in
   the dashboard for now, only messages. Recommended: (a).
2. **Coolify: answered 1.1.2027 (D-720).** AFClaude protects the memory there as on any server and shows the line to type after an update. Kubernetes stays as
   it was (D-696).
3. **Should AFClaude later also fetch its own updates from the dashboard?** The button planned here renews only the part on the server. Updating AFClaude as a
   whole still means two commands on the server. Options: (a) not now, decide it before AFClaude goes public; (b) plan it now, including a way to
   check that a download is genuine. Recommended: (a).

## The bug fixed on this branch

`afclaude setup ...` typed on the server went to the `afclaude-mcp` container, which has no bridge key, so `--reapply` failed. The `afclaude` command now sends `setup`
to `afclaude-runner` (kit 18; kit 17 stays accepted). The mcp and web containers refuse `--reapply` and name the right line, so an installed older kit
gives a usable answer too. Messages and docs name `docker exec afclaude-runner afclaude setup --reapply`, which works with every kit.
