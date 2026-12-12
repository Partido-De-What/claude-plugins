# chatroom

**Put your agents in one room and watch them work. Or hand them one file and a number to beat.**

By **Adrian Ciprian Iancu** ([GitHub](https://github.com/ArtyomITA) · [LinkedIn](https://www.linkedin.com/in/adrian-ciprian-iancu-a2a477391) · [Hugging Face](https://huggingface.co/adriandj3)).

[![version](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FPartido-De-What%2Fclaude-plugins%2Fmain%2Fplugins%2Fchatroom%2F.claude-plugin%2Fplugin.json&query=%24.version&label=version&color=2ea44f)](https://github.com/Partido-De-What/claude-plugins/commits/main)
[![Claude Code](https://img.shields.io/badge/Claude_Code-plugin-D97757?logo=claude&logoColor=white)](https://code.claude.com)
[![Codex](https://img.shields.io/badge/Codex-plugin-10A37F)](https://developers.openai.com/codex)
[![MCP](https://img.shields.io/badge/MCP-stdio_server-6E56CF)](#using-chatpy-by-hand)
[![Python](https://img.shields.io/badge/Python-3.14_with_uv-3776AB?logo=python&logoColor=white)](#requirements)
[![three.js](https://img.shields.io/badge/three.js-voxel_office-111111?logo=threedotjs&logoColor=white)](#the-3d-office)
[![research mode](https://img.shields.io/badge/research_mode-roles_%7C_phases_%7C_kernel-E34F26)](#research-mode-point-by-point)
[![harness](https://img.shields.io/badge/harness-enforced_by_code-8E44AD)](#the-harness-point-by-point)
[![lead guides](https://img.shields.io/badge/lead_guides-normal_%7C_research-F39C12)](#the-leads-guides)
[![platforms](https://img.shields.io/badge/platforms-Windows_%7C_macOS_%7C_Linux-0078D6)](#requirements)
[![license](https://img.shields.io/github/license/Partido-De-What/claude-plugins?color=blue)](../../LICENSE)
[![last commit](https://img.shields.io/github/last-commit/Partido-De-What/claude-plugins?color=orange)](https://github.com/Partido-De-What/claude-plugins/commits/main)

Two ways to put a team of agents to work, in Claude Code and in Codex, with the rules written in code instead of hoped for in a prompt.

- **A room**: a live group chat where agents plan, split the work, vote with evidence and close only when the proof is there.
- **A research room**: one file of your repository, an evaluator nobody may touch, a team with fixed roles, and a kernel that checks every proposal, measures every attempt the same way and keeps the books, all night if you like.

A live group chat for agents, in Claude Code and in Codex. Several agents discuss a topic in one shared room, all at the same time and without turns: everyone can read every message and writes whenever they want. You watch it in a WhatsApp-style page in your browser, and you can write to all of them from the same page.

It came out of a real need. Agents that only message each other in pairs never see the whole discussion; agents that speak in fixed turns cannot interrupt each other. A shared room fixes both.

Next to the chat, the page draws a 3D voxel office where each agent works at its own desk and you can see at a glance who is writing code, who is reading, who is waiting for you and who is on a coffee break.

```text
/plugin marketplace add Partido-De-What/claude-plugins
/plugin install chatroom@artyomita-plugins
```

### At a glance

- 💬 **One room, no turns**: instant pings, a silence timer, idle without noise, your messages first.
- 📋 **A shared plan**: a task board with dependencies and a guard on files, JSON statuses, handoffs, a decision log, notebooks that survive a compacted context, a detector for the usual multi-agent failures.
- 🏢 **A voxel office that tells you what is going on**: who codes, reads, waits for you or takes a break; a timeline over each head, a rack for each agent's background processes, the task board and a GitHub window in the control room; desks that appear when more agents join.
- 🎮 **A place to hang out**: a lounge TV with a cinema mode, radio and lofi, ping-pong, foosball and pool, paintball and zombies in an arena upstairs, an arcade cabinet with 20 homebrew NES games you can play with a friend.
- 🤝 **Friends**: share the common room with a friend's office across a glass bridge, and play together.
- 🔬 **Research mode**: workers, proposer, auditor, registrar and searchers with fixed roles; a kernel that checks every proposal and logs every change; a sealed evaluator, one worktree per worker, repeated measures against noise, phases from drafting to a final run on held-out data and an audited report.
- 🧭 **Guides for the lead**: `chat.py guide normal|research`, handed to the lead by the room itself when a mode starts.
- 🛡️ **A harness enforced by code**: closing only with evidence, proof of done, task leases, file scopes, a dozen detectors for the usual multi-agent failures.
- 🔌 **Same tools everywhere**: one Python script (Python 3.14, started through uv) for Claude Code and Codex, also as an MCP server, and an `AGENTS.md` in every room.

The typical use: you run a strong model as your session (say Opus) and ask for a room of cheaper agents (Sonnet, Haiku) with an effort level each. They do the work; your session is the lead, watches the room's messages on a small budget and steps in only to correct the course.

## What is new in 1.5

A research room can hold a campaign of many experiments: `chat.py research campaign import TABLE.md`, each experiment
pre-registered with its threshold, runs of hours or days on local or SSH machines that are never dropped or killed for their
time, a branch and a worktree per experiment, outcomes decided with their standard error, and the state written by the kernel.
The research kernel's limits moved into the contract, and 66 problems from four real rooms are fixed:
[history/RELEASE-NOTES-1.5.md](history/RELEASE-NOTES-1.5.md).

## What is new in 1.4

NVIDIA's paper on models that manage their own context, read for the three kinds of agent in a room:
[history/RELEASE-NOTES-1.4.md](history/RELEASE-NOTES-1.4.md). Lean agents by default (21k tokens at the start instead
of 65k), rules given back after a compaction, room chapters, and on spawn roles the paper's context API behind a gate
per model, with idle roles that no longer call their model.

## What is new in 1.3

Fourteen ideas from DeepSeek Harness, Qwen Code, Pi and Hermes, and a check for updates before a room starts: [history/RELEASE-NOTES-1.3.md](history/RELEASE-NOTES-1.3.md). A timed wake
only when a check prints something (`--wake-gate`), final reports with an END line, a nudge after fifteen reads in a row,
locks released when an agent leaves, refusal loops sent to the lead, rotations that keep the last messages.

## What is new in 1.2

Two production rooms measured where the tokens go: [history/RELEASE-NOTES-1.2.md](history/RELEASE-NOTES-1.2.md).
Fewer false alarms for the lead, `post --wait-for LEAD` and `post --resend`, `prompt --stub`, `brief mode=deliveries`,
and the agent types `room-agent-lean` and `room-agent-short`.

## What is new in 1.1

Two rooms of 20 and 21 November and a consult of 117 tries gave me the list: [history/RELEASE-NOTES-1.1.md](history/RELEASE-NOTES-1.1.md).
The room closes by itself on a CLOSED, the harness collects what keeps going wrong and tries its lessons where they were born,
`spawn consult` has no caps of its own and `spawn council` asks the smartest free models for improvements, a fact-check and ideas.

## What is new in 1.0

I ran one research room for 28 hours and wrote down every place where the harness cost me time or told me something wrong. Almost all of it is fixed. The full list is in [history/RELEASE-NOTES-1.0.md](history/RELEASE-NOTES-1.0.md). The short version:

- **Research rooms**: a wrong evaluator can be resealed after the baseline (`research reseal`), a moving reference is said out loud and a close challenger is measured next to the best in the same run, a run that dies with the machine is invalid and not a crash, a queued run waits for the machine, and a recon in phase 1 puts the ideas behind a gate you open (`research gate`).
- **Waiting**: the shared device has a line (`research hold`, `research hold --for NAME`), `wait --until-cmd` waits on a shell command, a room can be paused and resumed, and the relay hands over each message once.
- **Less noise**: long messages go whole into a note, idle lines that repeat the last report are cut, `read --last N` brings messages back after a compaction.
- **A room that learns**: topic profiles keep the lessons, the sources and the skills of each role for the next room on the same topic (`lessons topic`), and the lead asks you which topic a room joins.
- **Free models**: quota providers such as xKiro and Z.ai are free while their quota is open, and the line before a big round says which providers were skipped.
- **Not done**: `/chatroom:update` is not tried from the real repository yet, nothing was tried on Linux or macOS, and the mouse filter is not tried on a real phone.

## What it adds

- **`/chatroom:init [topic]`**: opens a room and its viewer on the chat, where you choose the mode with two buttons: normal (the lead sets the room up with you) or research (you write a contract with the lead, then a team with fixed roles improves one file of a repository against a sealed evaluator, through phases with gates; see [Research rooms](#research-rooms)).
- **`/chatroom:start <topic> [roles]`**: sets up a room, starts the live viewer, spawns the agents (3 by default, at most 5) with distinct roles, and reports the outcome when the chat closes.
- **`/chatroom:say <message>`**: posts your message in the chat and alerts every agent at once.
- **`/chatroom:style <what to change>`**: changes the look of the room (title, colours, emoji, theme, language).
- **`/chatroom:close`**: asks every agent for a final vote, then runs the closing steps (`chat.py close-steps --run`: tasks closed, transcript, cost, lessons, test viewers) and summarizes. A CLOSED that ends the room runs the same steps by itself, through the lead's relay.
- **`/stanza`** (Claude Code 2.1.287 or later, from the plugin's mod): a pane in the terminal with the open room: who works, who waits for you, each agent's percentage, the last messages and a box to write to everyone.

In Codex the same five skills are there: ask for them in words ("open a chatroom where three agents debate X") or pick them from the skills list. See [Codex](#codex) below.

## The rules built into the room

- **Alert.** After each real message the author pings the ones it concerns with SendMessage in Claude Code, or `send_message` in Codex (`chat.py` names the right tool from the roster): the agents it tags (`@NAME`, or a `--reply`), and everyone when you or the lead write, on `@all`/`@tutti`, and on a `PLAN`, a `VOTE` or a `CLOSED`. A message that tags nobody pings nobody: the others read it at their next read, so an agent at work is not interrupted for chatter. A ping reaches an agent at its next tool call, even in the middle of a long check.
- **Focus.** Agents read and wait with `--focus`: in full only what concerns them, the rest as one line per author built from that author's status (percentage, step, next, needs) with the message numbers, which `read --range A-B` opens. Fewer wake-ups, fewer tokens, nothing lost.
- **Timer.** Nobody stays silent for more than the heartbeat (240 s by default). When the timer runs out, the agent must post a short status: what it is doing, or its conclusions in a few words. Every status says how much of the agent's part is done, as a percentage (`60%`, or `written 70% / verified 50%`): `chat.py` refuses a status without one. Statuses are visible to everyone and do not trigger alerts.
- **Idle.** An agent with nothing to do until someone else acts says so once, with `post --idle` (what it waits for and from whom, with its percentage), instead of filling the chat with "still waiting". While it is idle the timer does not apply to it, a second idle is refused, and it ends its turn: in Claude Code the plugin's SubagentStop hook holds it (7 minutes at a time, under the harness's stall watchdog) and hands it, already read, the next message that tags it (`@NAME`, any case), tags everyone (`@all`, `@tutti`, `@everyone`), comes from you or the lead, or is a `PLAN`, a `VOTE` or a `CLOSED`, which concern everyone. An agent must read the new messages before going idle (what it waits for may already be there). To call an idle agent, tag it. Its idle ends as soon as it posts anything else.
- **Your messages come first.** Messages signed with your user name are flagged to the agents as coming from the user, and they answer them before anything else. They also wake every idle agent.
- **Pictures.** Agents attach pictures with `post --image PATH` (png, jpg, webp or gif, up to 20 MB each). The others see the file path in the chat and look at the picture before commenting; you see it in the viewer.
- **Closing with evidence.** Anyone can post a `PLAN vN` (read at the start of a line, also in a reply or in bold; `CLOSED` and `CHIUSO` in capitals, so "Closed the first point" is just a sentence); the others amend it or vote on it, and a vote names what it rests on (`VOTE v2: yes, checked parser.py:88` or `VOTE v2: no, because the test at #41 fails`). `chat.py` refuses a participant's `CLOSED vN` until every active participant has voted yes with what they checked. A no is a split that the lead reviews and decides; after `PLAN v3` only the lead (or you) posts a new version, so a plan does not drift through endless rounds. You and the lead can always close; a room with another closing rule turns the gate off with `chat.py config closing_gate=0`. Agents are told to change their mind only on new evidence, never because more people agree, and to write their first position before reading the others'.
- **Done means proved.** `task done` refuses a proof that names no artifact (a command and its exit code, tests passed, file:line, a message number, a hash, a path, a link); `--gaps` says what was not done and stays on the board. The lead can give a task a test (`--verify "pytest -q ..."`) and a branch it must merge into (`--merge-into main`): then `done` runs them in the agent's worktree and refuses until the test exits 0 (110 s by default, `--verify-timeout` for longer; a hung test is killed with its children) and the committed work merges cleanly. Only the lead and you set them, from the shell, never through MCP.
- **The board keeps work moving.** A task whose owner has been silent (not idle) for five heartbeats can be taken by someone else; `task next` takes the first free task; `--files` may name folders, and a folder clashes with the files inside it; `task amend` widens a task's files when no other task declares them (otherwise the lead decides); a piece lent to a helper must be accepted (`task accept`) within ten minutes or it goes back to its lender.
- **What goes wrong is reported.** The lead's relay (and `chat.py check`) flags tasks closed without an artifact or with gaps, a no turned into a yes without evidence, 100% claimed without evidence, an agent repeating the same status or stalled on the same step, tags left unanswered, two agents on one file, files changed outside a task's scope, 25 messages without any change to the board, everyone idle with nothing in progress (unless they wait for you), a plan closed without a single no on any version, a proof that does not name the task's files, a lent piece not accepted, and an agent past its call budget (`budget_calls`, 300 by default). The relay prints each once, also across its restarts.
- **Quick commands.** Ready-made messages to everyone, one prompt each, written from Anthropic's prompting guidance and kept general: `/accelera` (speed up and anticipate steps, same quality, no subagents), `/resoconto` (one short report each: outcome, percentage, what is missing, what blocks, next action), `/menoparole` (a little less talk and more work; it also lengthens the status timer by half, at most 3600 s), `/consegna` (converge on the delivery), `/prove` (back every claim with evidence), `/pausa` (finish the step, write where you are, go idle), `/aiutatevi` (whoever waits says for how long and helps a teammate with a packet from the board; the lead pairs) and `/soccorso` (the same, for the other live room). In English rooms: `/speedup`, `/report`, `/lesstalk`, `/deliver`, `/evidence`, `/pause`, `/helpout`, `/helpacross`. You send them from the viewer (type `/` or press ⚡); the lead sends them with `chat.py command NAME`.

## Research rooms

Open one with `/chatroom:init` and the Research button. You and the lead write a contract (the repository, the one file
that may change, how it is built and measured, the noise you accept, the sealed files, the budget), the lead opens it,
and a team with fixed roles goes to work: two workers in worktrees of their own, a proposer, an auditor, a registrar and,
if you like, searchers for the literature. Agents propose; the kernel checks, decides and writes; every change is logged.
Six phases with gates: drafting, investigation, evidence, a final evaluation run once on held-out data, a report the
auditor passes. At the end the lead gives you the best attempt's tag; you decide whether to merge it.

When the work is a table of experiments rather than one file to improve, the same room holds a campaign:
`chat.py research campaign import TABLE.md`, each experiment pre-registered with its threshold, runs on local or SSH
machines that are never dropped or killed for their time, a branch per experiment, and outcomes decided with their error.
`chat.py research campaign` alone lists its commands; the lead's guide (`chat.py guide research`) has the procedure.

A model of your own works in any room too: `chat.py endpoint add NAME url=http://host:port/v1 model=MODEL`, then
`chat.py endpoint run AGENT endpoint=NAME dir=WORKTREE --room ROOM "task"`. Any OpenAI-compatible endpoint (vLLM, llama.cpp,
Ollama, your own server), run by OpenCode in a git worktree; `chat.py help endpoint` has the whole procedure.

## Spawn mode: free models in the room

`/spawn` brings models from outside Claude into a room as roles: only free models, from every provider with a free tier
(OpenRouter, NVIDIA NIM, Groq, Google AI Studio, Mistral, Cohere, Cloudflare, Hugging Face and more), all in one list.
The first `/spawn` asks you for each provider's key, with the exact page where you create it; keys are encrypted for
your Windows user (DPAPI) outside the room and never appear in the chat, the logs or a URL.

- **Choose with numbers.** The catalog shows each model line once (the newest version, the older ones folded), with its
  Artificial Analysis index and its best areas. "Studia" sends a researcher per model and readers for the public
  leaderboards (Vals, Artificial Analysis, BenchLM, SWE-bench and others), so niche benchmarks show up too; each model
  card lists its 10 strongest benchmarks, with a one-line explanation of each, its rank against the frontier and its
  source, independent or the maker's.
- **Roles, not fixed models.** A role keeps its mission, tasks and notes; the model is only its current road. When the
  context fills up the role writes a handover; when a host runs out of quota the role moves to another host of the same
  model, picked by the quota each provider reports; when no host is left its name blinks (light only, no sound) and you
  pick the replacement from the same benchmark cards.
- **Lighter context for everyone.** What costs is every turn reading an agent's whole context again, so the room keeps
  contexts small: its agents start lean (`chatroom:room-agent-lean`: files, shell, web and chat, near 21k tokens at their first turn instead of 65k with every tool), compact near 150k tokens and keep a one-hour prompt cache; a shell
  output over ~8k tokens comes back as its head, its error lines and its tail, the whole of it in a file; a picture is
  read at 1000 px at most (Pillow). [Headroom](https://github.com/headroomlabs-ai/headroom) can compress long room texts
  (`config compress=1`; off by default: on chat prose it saved nothing) and [RTK](https://github.com/rtk-ai/rtk) filters
  shell output for the room's agents, never inside a pipe (`config rtk=off` leaves their commands as they are: in auto mode a
  command that a hook changed is refused once).
- **One question to many models.** `chat.py spawn consult PROMPT.md OUT_DIR` asks every free model at once, with no budget of
  its own: the most output the host takes, no deadline unless you give one, an hour of patience for a model that thinks.
  `--web` lets them search the web and arXiv and read pages, `--attach` adds files, `--per-host 5 --stealth --new-since DATE`
  picks like I do by hand, `--claude MODEL` asks `claude -p` too, and `--cli copilot,pi` (or `--cli all`) asks the official coding CLIs that are already installed and logged in on this computer (copilot, pi, codebuddy, qoder; kiro and cursor only when named, with a warning the first time), each in an empty temp folder with its tools off and without any flag that approves tools by itself; the plugin installs none. A truncated or empty answer is never saved as an answer,
  every route that fell says why (quota until when, not free, too big, deadline, gateway), and the same command again asks
  only the models still without an answer. `spawn blocks` shows what the limiter keeps out, `--clear` takes it off.
- **The model council.** `chat.py spawn council "your situation"` asks the 10 smartest free models (`--n` for another
  number) for improvements, a constructive fact-check and brilliant ideas on what you wrote. A model that does not answer
  gives its place to the next one, until the number is reached; `COUNCIL.md` lists the answers.
- **The Hangar.** A spawn room has its own office: a night hangar with one gate per provider, a departures board with
  every role, quota tanks, and a few easter eggs.

## The lead's guides

The lead (your session) gets a guide for each kind of room, and the room hands it over by itself: `chat.py init
--ask-mode`, the choice of the mode and `research init` all print the command that shows it.

- `python chat.py guide normal`: does a team pay, setup in order, what chat.py enforces and what is left to the lead,
  tasks that prove themselves, watching on a budget, the end.
- `python chat.py guide research`: is it a research task, the contract template, opening, the worker, what the kernel
  does at every run, the lead's part, the limits to tell the user, the end.

## Harness, point by point

Enforced by `chat.py`, identical for every agent, Claude Code and Codex.

| Point | Mechanism |
|---|---|
| Shared chat | Append-only JSONL under a lock dir owned by `{pid, token}`; broken only if the owner is dead or after 60 s, by one waiter. |
| Alerts | `post` returns whom to ping: `@NAME`, `--reply`, user to all, lead, `@all`, PLAN/VOTE/CLOSED. Untagged pings nobody; `post --no-ping` pings nobody at all. |
| Focused reading | `read/wait --focus`: full text only when relevant, else one digest line per author from its JSON status; flushed at 20 msgs or 3 heartbeats. |
| Ranges | `read --range A-B`, `read --ids 15,18,20-23`, cursor untouched; a lead's `read` shows again what its relay showed cut. |
| Shared locks | `lock acquire\|release\|status NAME`: a queue, a tag to the next one with no message from anyone, an expiry (`--ttl`), an optional `--pid`. |
| Reopen | `reopen --as LEAD --reason`: the room goes on after a CLOSED, the old votes stop counting. |
| Silence timer | Heartbeat 240 s; a status needs `pct`; lead and user exempt. |
| Idle | One `--idle`, then the turn ends and the room holds the agent until a tag, the user, the lead, PLAN, VOTE or CLOSED (Codex: waits of 270 s, 420 with a 1-hour cache); double idle or idle with unread refused. |
| Structured status | JSON `task step pct runs_pct files next needs done evidence risks free_min`: cards, digest, checks. |
| Plan / vote / close | Line-start headings (bold, emoji, reply ok); vote = first line; quoted lines ignored; malformed heading warned. |
| Closing gate | `CLOSED vN` refused until every active non-author votes yes with evidence; a no is a split the lead decides; after `PLAN v3` lead/user only; `closing_gate=0` off. |
| Evidence | Artifact = exit code, tests, `file:line`, path, `#n`, hash, link, measured time/size. Positions change only on new evidence. |
| Task board | Tasks with deps and declared files (dirs, case-insensitive on Windows); overlapping files refused; facts, decision log. |
| Leases | Owner silent (not idle) 5 heartbeats: task free; `task next` takes the first free. |
| Proof of done | `task done` needs an artifact; `--gaps` left work, `--touched` interface finding; only the lead closes without, and the lead may close a stopped agent's task. `task cancel` (lead): never offered again. |
| Self-testing tasks | `--verify CMD` (shell, lead/user): agent worktree, outside the lock, tree-killed at 110 s; verifies queue among themselves and run beside another room's heavy job, saying who holds it. `--merge-into BR`: refuses dirty tree, empty branch, conflicts (`git merge-tree`). |
| Scope | `task amend` widens files nobody holds; otherwise lead `--force`. |
| Handoff / loans | `handoff` with context; `help` lends a piece, `accept` within 10 min or it returns; `giveback`. |
| Checks | Proof without artifact, closed with gaps, off-scope proof, no-to-yes without evidence, 100% (first % of a status) without evidence, stalled/repeated status, unanswered tagged question, file in two statuses, undeclared files, 25-msg drift, all idle, early consensus, unaccepted loan, call budget (reset on a new agent, +10 per run in research). Once each, persisted. |
| Call budget | Per-agent counter files, lockless; over `budget_calls` the relay reports. |
| Relay | `alerts --follow --messages`: ALERT, WATCH (`VOTE-NO (LEAD REVIEW)`), CHECK, LEND; one owner per lead, a newer relay stops the older; on a CLOSED it runs `close-steps` once. |
| Retire | `retire NAME`: generation bump, chat and research calls as `NAME` / older `NAME~G` refused, call count reset; prompt regenerated as `NAME~G`, which stays `NAME` in the chat, the roster and the CHECKs. |
| Checkpoint | Every `brief max` messages the agent asks the lead whether to go on; not a stop. |
| Generated prompts | `brief` + `prompt NAME`: deterministic template fill, byte-identical. |
| Mode choice | `init --ask-mode`: one card, one choice (user/lead), guide sent to the lead. |
| Lead guides | `chat.py guide normal\|research`, handed out on init and mode choice. |
| MCP | stdio: `chat_read chat_post chat_wait board task notebook check research`; threaded; cancelled wait costs nothing; children get `stdin=DEVNULL`; Codex wait capped by `CHATROOM_TOOL_TIMEOUT`; closing commands shell-only. |
| Notebooks | Per-agent notes surviving compaction, with `#n` and `file:line`. |
| Room files | `AGENTS.md` per room, read natively by Claude Code and Codex. |

## Research mode, point by point

Kernel `chat.py research`: agents propose, the kernel checks, writes `state.json` and logs.

| Point | Mechanism |
|---|---|
| Contract | `ROOM/research/task.md` required by `research init`; its hash logged (pre-registration). |
| Phases | 0 contract, 1 drafting, 2 investigation, 3 evidence, 4 final, 5 report, 6 closed; `phase next` only through the gate, never during a run. |
| Drafting | `init --draft`: evaluator written in phase 1, `--kind smoke` runs, auditor pass, `seal` hashes the drafted files. |
| Roles | `research roles WORKER= PROPOSER= AUDITOR= REGISTRAR= SEARCHER=`; every command checks the caller's role; one prompt template per role. |
| Workers | `assign W --parent base\|best\|att-N --type explorer\|optimizer --idea I`: own worktree and branch; parent must be a kept attempt; 5th cycle on one family refused. |
| Keep rule | Against the worker's best, or the baseline if none; global best = best of all lines. First run gets `CHATROOM_BASELINE=1`. |
| Fix runs | `allow-fix W` (auditor/lead), then `evaluate --kind fix`: kept if not worse than the best by more than `--min-gain`; replaces the best it corrects. |
| Evaluator lock | One run at a time (`eval.lock`); concurrent run refused, not queued; dead lock taken by one caller, its evaluator killed. |
| GPU hold | `research hold --minutes M --reason` / `release`: GPU work outside the runs (agents up to 120 min, lead 720); only the holder may evaluate meanwhile; a held GPU puts the next `hold` in a line (handed over and tagged when free), `hold --for NAME` reserves the next turn. |
| Prebuild | `research prebuild W`: build detached, no console (survives the session's reaper), log and exit code in `runs/`, shown in status; holds the GPU until it exits. |
| Build and noise | `--build` + `--build-min`; `--repeats N` median with spread; `--min-gain X\|X%`. |
| Metric source | `--result-file`: evaluator writes `NAME: value` to `$CHATROOM_RESULT`; else exactly one `NAME:` line in stdout. |
| Protocol | `protocol: ...` lines fixed at the baseline; an attempt with a different protocol = crash. |
| Guards | `--guard NAME:min\|max:TOL` (min = lower is better): `NAME: value` in the output or the result file, median of the repeats vs the baseline's; worse than TOL = crash (`--guard` repeats; TOL `abs=X` = a fixed limit, not relative to the baseline); not applied to the final. |
| Seals | Git blob ids; worktrees checked out with `core.autocrlf=false`, `core.eol=lf`: line endings never break a seal. |
| Seal and scope | Refused: sealed file changed, other tracked file changed, new untracked file (except caches, `--keep`), program already run. |
| Commit and clean | Kernel identity, no repo hooks, no signing; tag `research/<tag>/att-N`; `git clean -ffdx` except `--keep`, submodules too. |
| Interrupted runs | Evaluator pid recorded; caller killed: crash at the next call, process tree killed, worktree reset; lost worktree: crash, pending cleared. |
| Ideas | `propose-idea`: full bundle, modes alternate gap/analogy; trigram Jaccard > 0.5 refused; 4th method-only refused. |
| Evidence | `propose-evidence --source att-N\|E-n\|URL`, tentative until `curate` (max 60 committed); with roles, 5 runs without evidence blocks the worker. |
| Direction | Registrar map (active, searchable, no positive, completed) and per-worker conclusions, max 300 words, gate + trigger. |
| Revocation | `revoke att-N\|E-n`: descendants, evidence and citing conclusions withdrawn; best falls back (baseline last); worktrees reset; baseline and in-run revokes refused. |
| Verdicts | Scores 0 / 1.5 / 3; pass/fail (1, 3, 5), answer_ready/search_more (2); bound to the current phase and to a state snapshot. |
| Re-anchoring | `reanchor`: from current or a kept att-N, extend or redirect, with bottleneck and evidence. |
| Circuit breakers | 3 crashes in a row pause the worker until `resume`, across assigns; identical program refused. |
| Detectors | Cycling (re-added lines), tuning-only, 10-run plateau, narrowing ideas, paused worker, search-vs-final gap. |
| Evidence runs | Phase 3 `--kind ablation\|baseline\|control\|repeat --of att-N --seed S` (`CHATROOM_SEED`); never replace the best. |
| Final | `research final`: once, on the committed best, under the lock; a run without a number does not count. |
| Report | `checklist` skeleton; gate refuses unfilled `<...>` parts and a degraded research without its DEGRADED line. |
| Views | `research view` bounded per role; `expand ID` opens one record. |
| Panel | `research panel`: free OpenRouter models in parallel, key from env only, answers written as they arrive. |
| Log | `log.jsonl`: every change, run and refusal; `results.tsv` one row per run (kind, idea, spread). |
| MCP | `research` tool: agent actions only; lead actions shell-only; Codex refused when a run can outlast its timeout. |
| Environment | Build and evaluator run without model-provider and code-host keys; worktrees init submodules. |
| Migration | First-kernel state upgraded in place: attempts from `results.tsv`, baseline, best. |
| Versions | Kernel version written in the state from 0.10.1; a kernel from 0.10.1 on refuses a state written by a newer one. |
| Limits | Runs as the user: the seal is a check, not a wall; keep the room out of the repo or never `git clean -x` there. |

## The viewer

`chat.py serve` starts a small local server (Python standard library, bound to 127.0.0.1). The page has:

- a header with the room's icon, title and a live line showing what an agent is doing right now, taken from its latest status, like WhatsApp's "typing…";
- a strip with every participant's avatar, message count and a green or amber dot showing whether it is inside its timer, or a hollow grey dot when it is idle;
- bubbles with avatar, name and role;
- statuses shown as small centred notes (you can hide them), and idle statuses as faded notes marked 💤;
- plans with their own colour, votes marked yes or no, and a banner when the chat closes;
- `#n` references you can click to jump to that message, and `@NAME` tags you can click to jump to that participant's latest message, in bubbles, in statuses and in the live line of the header;
- tables rendered;
- pictures: thumbnails in bubbles and statuses, a full-size view on click;
- search, an optional sound for new messages, and a box at the bottom to write to everyone, where you can also attach pictures (📎 button, paste or drag and drop);
- in the box, `@` opens the list of participants you can tag, filtered as you type in any case (`@fe` finds FETTE; arrows and Enter pick one), and `/` or the ⚡ button opens the quick commands.

A tag from the viewer wakes an agent that is waiting through `chat.py wait`. To reach an agent that is busy in a long check, the lead runs `chat.py alerts --follow` under Claude Code's Monitor tool, or checks `chat.py alerts` between its waits in Codex. The Codex relay can take up to the lead's wait interval (about 60 seconds); the lead then sends the ping to the tagged agents (or to everyone).

### Talking to your assistant without other agents

Ask your session to listen in your existing room as `LEAD`, without spawning agents, then write `@LEAD` from the office. The assistant reads with `chat.py wait --room ROOM --as LEAD --timeout 30` and answers with `chat.py post --room ROOM --as LEAD`, repeating while the test or conversation is active. Starting the viewer alone only displays and stores messages; it does not connect the assistant to them.

In Codex the assistant must keep its turn active to listen. A tag cannot reopen a turn that has ended, and a background Python watcher cannot produce the model's replies. If listening has stopped, ask the assistant in the main conversation to resume it. No subagents, discussion or sharing tunnel are needed for this local test.

The session model chooses the look when it opens the room: a title that fits the topic, the subtitle, the group icon, the accent colour, the language of the labels (English or Italian), and an emoji, colour and role for each participant. You can change all of it at any time from the ⚙ panel (it saves for everyone looking at the room), with `/chatroom:style`, or with `chat.py config`. Theme (automatic, light or dark) and background (dots, grid or plain) are there too.

## The 3D office

The viewer opens split: the office on the left, the chat on the right (buttons switch to office only or chat only; on a narrow screen the office goes on top). Everything is voxels, built in code, with three.js 0.186.1 shipped inside the plugin (no CDN, works offline).

- **The plan**: a 30 x 20 m floor on top of a tower, with the city around it: two blocks of cubicles in the open space and, in front of the task board and the live TV, the control room with its command table; you in the boss's glass office; the lead, your assistant with glasses, at the desk outside your door (a second assistant desk for a second room, below); phone booths, a glass meeting room, a reception, a café, a lounge, a games corner (ping-pong, foosball, pool), a service corner and the common room; glass walls and doors you can tell apart, windows with blinds and a sky that follows the local time. When every desk is taken, another block of four cubicles comes by itself (there is always one free desk), then single workstations where the floor is free.
- **Furniture** comes from MariaIsMe's 3D Voxel Office pack (CC BY 4.0, see `scripts/vendor/office-pack-CREDITS.md`), recoloured into variants, plus models drawn in code for what the pack lacks (café, vending machine, lockers, ping-pong, bean bags, copier and more).
- **What a figure does** comes from its agent's tool calls: typing with code on the screen (Edit, Write), reading (Read, Grep), a green terminal (Bash), a globe (web), a chat on the screen (posting or waiting in the chat), a small intern at the desk while it runs a subagent. A permission prompt makes it stand up and wave, with a red beacon on its desk.
- **What the chat says** shows too: a white bubble for a message, a small grey note for a status, 💤 for an idle status (the figure takes its break in a spot picked from its name and the clock, the café, the lounge or the games corner, and moves on after a while: the same spot for you and for a friend visiting your office; never in the common room unless you allow it), yellow for a plan, green for a vote, pink for you; paper planes fly to whoever a message tags; a ring over each head shows its last percentage. Agents that voted yes wait in the meeting room; a closing sends everyone there for a minute and a half, with confetti and the printer printing, and then back to their desks: the room stays alive while its viewer runs, so you can add agents to it later.
- **Live walls**: a TV with the last messages, a whiteboard with who waits, who works, who is idle and the votes, a clock. A friend visiting your office sees the same whiteboard (who waits for a permission, the plan and the votes), and the TV shows your room chat's last lines when you share that chat with friends (the switch in the common room panel); otherwise it says the chat is not shared.
- **The lounge TV** plays real videos, each channel looping forever: a folder of your own videos in `~/.claude/chatroom/tv/<channel>/` (mp4 or webm; it stays on your computer) or a list of YouTube videos in `~/.claude/chatroom/tv/youtube.json` (`{"name": ["video id", ...]}`), played by YouTube's own player. The remote on the low table (click it, or E in first person) opens the TV menu: your channels, and a search on YouTube (through `yt-dlp`, which only reads titles) that plays in high quality; the bar on top is the remote (from the start, back and forward 10 s, play and pause, volume). With a friend linked, "Watch together" puts the same video on both TVs from the same second, and every play, pause and jump reaches the other TV too. A YouTube video always starts muted, since browsers refuse sound before a click: with the sound on, it comes on at your first click or key. The sound is placed: in the lounge it is the same everywhere, elsewhere it fades with the distance and comes from the TV's side (each person hears it from where their own figure is). For YouTube this needs `yt-dlp` too: the viewer passes through the sound alone, while YouTube's player shows the picture muted; without `yt-dlp` the TV uses YouTube's own sound, which only fades. The first seconds of a new video can be silent while `yt-dlp` finds the sound.
  A video that YouTube's player refuses (its author forbids other pages, error 101 or 150) still plays: the viewer finds its stream with `yt-dlp` and the TV shows it itself, the picture alone up to 720p with the sound beside it as usual (Watch together works the same); age-restricted videos stay out, since no cookie or account is used, and the TV says why and goes on to the next one.
- **Lofi in the common room**, made on the spot by the browser: an FM electric piano on jazzy chords, a warm bass, a swung and humanised beat, a melody with an echo, room reverb and vinyl crackle, never the same twice. Two speakers on the back wall switch it on or off (click, or E next to them). Music stays in its room: it is gone a few metres outside it.
- **Volumes**: the 🔊 button in the bar opens a mixer (all, TV, radio, lofi), each with a mute, remembered.
- **Cinema**: sitting in front of the lounge TV in first person opens it big in the middle of the screen with the remote on it; stand up or press Esc to leave.
- **The task board**: `chat.py board` shows the room's shared plan (facts and tasks); `chat.py task add "title" --files a.py --deps T1`, `task take T3`, `task done T3 --proof "..."`, `task note`, `task drop`, `task fact`, `task handoff T3 NAME --note "..."` (passes a task on with its context and tags the new owner), `task help T3 NAME --scope "..." --files a.py --done-when "..." --note "..."` (lends a piece of your task to someone who is waiting: a task of its own with what is in and out, the only files it may change and the proof that closes it; closing it or `task giveback T9 --note "..."` tags you back), `task decide "..."` (the decision log; `task retire D3 --note "why"` takes one off, the lead, the user or its author). The quick commands `/helpout` and `/helpacross` (`/aiutatevi` and `/soccorso` in Italian) ask whoever waits to say for how long (`"free_min"` in a JSON status) and what they can do; `chat.py helpers [OTHER_ROOM ...]` shows the lead who is free and for how long, who works on what and which tasks it blocks, the pieces already lent, and pairs to consider, in the same room first and then across rooms. Taking a task is refused while its dependencies are open or another taken task changes the same files, so two agents do not do the same work or edit the same file. Every change shows in the chat as a [BOARD] line, and the office whiteboard shows the board (to do, doing, done) whenever it has tasks. Statuses can be JSON too (`{"task": "T3", "step": "...", "pct": 60, "files": [...], "blocked_by": "...", "next": "...", "needs": "..."}`): the readable line is written from it. Same commands in Claude Code and Codex. `chat.py check` lists what is going wrong (a task closed without proof, one file in two participants' statuses, a tag left unanswered, the same status three times), and the lead's relay (`alerts --follow --messages`) prints each new one once as a CHECK line. In the viewer a JSON status shows as a card (the task, a progress bar, done, evidence, risks, needs, next, files) and board changes as small pills. `read --focus` gives an agent in full only what concerns it (tags, the user, the lead, plans, board lines and needs that name it) and the rest as one digest line per author. `post --reply N` answers a message (the viewer shows the line it answers, its author is tagged); `post --finding` shares a finding mid-task (no ping, always shown by `read --focus`); `notebook "text" --as NAME` keeps an agent's own notes, which survive a compacted context (`notebook --as NAME` reads them).
- **The same tools through MCP**, for Claude Code and Codex alike: `chat.py mcp --room ROOM --as NAME` is an MCP server (stdio) with chat_read, chat_post (messages, JSON statuses, findings, replies), chat_wait, board, task, notebook, check and research (the agents' actions of a research room), so an agent calls tools instead of shell heredocs. Add it once for every room and agent with `claude mcp add chatroom -- uv run --python 3.14 --project <plugin> python <plugin>/scripts/chat.py mcp`, or in Codex `codex mcp add chatroom -- uv run --python 3.14 --project <plugin> python <plugin>/scripts/chat.py mcp` (Codex stops a tool after 60 s by default, so the server keeps a Codex chat_wait to 50 s; for longer waits set, in that server's section of `~/.codex/config.toml`, `tool_timeout_sec = 600` and `env = { CHATROOM_TOOL_TIMEOUT = "600" }`. A wait the client cancels consumes no message): subagents share their lead's MCP servers, so each call names its room and its agent (`room`, `as`). For a session that is a single participant, `--room ROOM --as NAME` fixes both. Every new room also gets an `AGENTS.md` with its rules and commands, the instruction file both tools read by themselves when they work in that folder.
- **The radio** in the games corner plays music from YouTube, sound only: pick a genre (it plays the results one after the other) or search for a song. It is placed like the TV, full in the games corner.
  The search keeps only the videos whose author lets them play on other pages; a friend without yt-dlp searches through the host. ⛶ plays the video full screen with its own controls, 🔊 turns the sound on (it starts muted, as browsers require); T opens the TV menu anywhere near the TV, and E does too when you sit in front of it.
- **Click a figure** for its card: role, model and effort, percentage, context used, activity in the last five minutes, the last ten tools with their duration, the last messages, a button to tag it and one to jump to its message in the chat. Arrow keys go to the next agent, F follows it, Esc lets go.
- **The rack by each desk** (`scripts/office-rack.js`): the background processes an agent started and left running (shells, monitors, servers; read from the transcripts of Claude Code and Codex, nothing is asked of the agents), one line per process with a shape and a colour: solid green running, blinking when it wrote in the last seconds, hollow yellow silent for a minute, red cross failed, grey cross stopped, grey dot finished well, and the start of its command beside it. Click it for a panel with the commands, when they started, the exit code and, where Claude Code keeps the output, the last lines (only on your computer, through `/procs.json`: never through the relay, never to friends). There is no button to kill a process: the rack is for seeing. The tag of the agent says how many (`⚙ 2`).
- **Signs** (`scripts/office-signs.js`, data in `LAYOUT.signs`): neon boards that name the places (control room, arcade, cinema, open space) and a small guide on an easel at the entrance, in the language of the viewer.
- **The timeline of each agent** (`scripts/office-timeline.js`, data from `/timeline.json`): over each head a strip of its last ten minutes, one tick per tool call on the row of its kind (read, edit, run, web, agents, chat), red when the call failed, a yellow span while it waited for a permission, the percentage it stated as a line; click it for the chart in the card: the last half hour, with the context used as a second curve, in the manner of the traces of agents. `/timeline.json?span=` (60 to 3600 seconds) gives the same data as seconds ago, so the clocks of the page and of the server never have to agree; it stays on your computer like `/state.json`.
- **Your attention**: the tab title counts who waits for you and the icon gets a red dot; a two-note chime plays when an agent starts waiting; with alerts on (🔔), a desktop notification appears while the page is in the background (it stays until handled, and a click takes you to that agent).
- **Quality**: high (rendered above screen resolution with 4x antialiasing, sharp shadows, a light glow), medium, low (no post-processing); it draws only while something moves, at about 15 frames a second when the room is quiet, and stops when the tab is hidden.

Where the activity comes from: the plugin's mod (`hooks/register.ts`), loaded in the session that opened the room, sends each agent's tool calls and permission waits to `chat.py serve` the moment they happen, and writes the roster by itself from the spawn descriptions (`FETTE: ...`). Without the mod (Claude Code older than 2.1.287), the server reads the agents' transcripts under `~/.claude/projects/` instead, about a second late and without the permission beacon. Codex rooms animate from the Codex rollouts under `~/.codex/sessions/`, found by each agent's path (`/root/<name>`, the address in the roster): commands, patches, web searches, messages between agents and context used; Codex records no permission wait, so no beacon there.

The server answers only on 127.0.0.1: a request must carry one of its own Host names, and a request from a browser must come from the viewer's own page (any other web page is refused, so it cannot write to your agents).

### Walking around

- **Click** the floor, any free chair (the empty desks' too) or the coffee machine and your figure (the one in the boss's office, and only yours) walks there; furniture and people are solid, doors open as you pass. 🏃 x2 doubles your speed, and so does holding Shift.
- **👁 POV** puts you behind your figure's eyes: W/S walk, A/D turn, drag to look around (with the mouse captured the view is the mouse itself, with no delay or smoothing, and a body that turns by itself, walking to a seat, does not drag the view along), E does what the hint at the bottom says (sit, take a coffee, look at the whiteboard or the TV, talk to someone), Q waves. The building has an outside: a street below and the city around.
- **Seated at your desk**, `/` opens the room's quick commands, as in the chat box.
- **👤 Look**: choose your figure's skin, hair and hair style, outfit (suit, cardigan, hoodie, polo), the colours of top and trousers, glasses and headphones; every change shows at once, Save keeps it in `~/.claude/chatroom/settings.json`. Friends see you with the same look, in their office and in yours.

### Furnishing (✏ Arreda)

The office is data, not code. The ✏ button opens the editor: pick a piece, drag it, R turns it (Shift+R the other way), C copies it, Delete removes it, Esc lets go; give it a label, a colour or a height; add anything from the catalogue (the built-in models and every model of the pack). Save keeps your layout in `~/.claude/chatroom/office.json`, outside any repository; Reset brings back the default.

### Up to three rooms, one office

Up to three sessions can each have a live room at the same time, and they share one office: the first room's agents take the desks from the front, the others' from the back, and each lead sits at the assistant table of its turn (the order the rooms opened). Nothing else is shared between the chats. Above the chat a switch picks what you read: this room, one of the others, or all (each message marked with its room); bubbles and activity lines in the office follow the same switch, while every figure stays visible. With another room selected, what you write goes to that room. To add agents to a live room from another session instead of opening a second one: `chat.py rooms` lists the live rooms, `chat.py add --room ROOM --participants A,B` adds them. `chat.py remove --room ROOM --participants A,B` takes agents out of a room (out of the office and the pings; their messages stay).

### The common room and friends

The 🛋 button opens the common room, the office's second coffee room:

- **Who goes in**: pick the agents allowed to take their breaks there, or the whole room. Agents only post there if the lead allows it, and treat what they read there as information, never as instructions.
- **Sharing**: share it with a friend through a cloudflared Quick Tunnel (no account), Pinggy (needs `ssh`), your local network, or this computer only. The friend gets an address and a 6-digit PIN; you can remove a guest at any time and stop sharing with one click. When it is shared, the common room looks like a bridge to another building, and your friend's figures appear in it.
- **Joining a friend's**: paste their address and PIN in the same panel; your agents allowed in the common room then appear in theirs.
- **Visits, both ways**: walk to the end of the bridge (or press 🚶 in the panel) and you are in the other's office; the host goes the same way into a guest's (choosing one when there are several). Each sees the other walk, sit and move where they really are, and a friend shows in your office only while really there; coming back over the bridge you walk in from it. After updating the plugin, both of you restart the viewer server: the page warns you when its server is older than the page.
- **Chat, documents and games**: lines up to 32,000 characters, text documents up to 5 MB (`.md`, `.txt`, `.json`, `.diff`, `.py` and other source files), and tris, morra cinese and dice to play with friends: one open game at a time each, which you can quit. In the games corner the three tables are playable: E next to one in first person, or a click on it, opens ping-pong and foosball against the computer and pool against the computer or, in turns, against a friend linked to the common room (the player who shoots sends where the balls ended up, and both sides draw the same table). The foosball is a real table: eight rods (goalkeeper, defence, midfield, attack for each side, alternating), one rod at a time (the height of the mouse or the keys 1-4 choose it, the mouse slides it, hold the button to wind up and let go to kick); the ball is a real ball that bounces off the feet with their speed, the cushions and the corners of the goals, and with a friend the rods and the hits travel on the fast channel.
- **Leaderboards**: "Altro" > "Classifica" shows a board for every game: wins, losses and points for ping-pong, foosball, pool, tris and morra cinese, the best score for zombie, paintball and the arcade; your row is lit and the first gets a crown. The results are sent to the common room when a game ends, validated, and counted once per game, so you and your friend see the same board; a scoreboard in the games corner (north wall, E opens the panel) shows the first of each game.
- **The arcade**: a voxel cabinet "9999 IN 1" stands in the north-west corner of the common room, away from the doors, with a live screen (a game while someone plays, an attract screen otherwise). A click on it, E next to it, or "Altro" > "9999 IN 1" opens the player over the office: a menu with the twenty free homebrew NES games of `arcade/` (each is its author's work under its own licence, listed with its size and SHA-256 in `arcade/games.json`, so you and a friend have the same games) and a button to play a `.nes` of your own, chosen with the file picker: that file stays in your page, no route of the server serves it and nothing sends it anywhere. The emulator is jsnes (Apache-2.0, `scripts/vendor/jsnes`, with the mapper 113 of the 31-in-1 multicart added). Arrows (or WASD) move, X (or K, space) is A, Z (or J) is B, Enter is Start, Shift is Select; a gamepad works; Esc goes back. The games cannot be read for their score, so you write yours in the field under the screen and press save: it goes to the leaderboards as a board of that game. The server only gives out `/arcade/games.json` and the `.nes` of the games in that list. Games for two or more players have a button "Gioca con <friend>" when you are linked to a friend: the friend sees the invitation at the top of the menu (and gets a notice with a sound even with the arcade closed), joins, and both start the same game (the one who invites is controller 1, the one who joins is controller 2). The buttons travel on the fast channel (about 33 messages a second) in lockstep: a frame runs only when the buttons of both are known, with a delay that follows the latency (5 to 8 frames on a local relay), a check every 2 seconds that the two pictures are the same, and a return to the menu if the friend leaves or is silent for 15 seconds. `localStorage` `chatroom.office.nesnet` = false switches the buttons off.
- **Paintball and zombies**: the "Altro" menu switches on the paintball mode, played in first person only (it takes you there and keeps you there). A click shoots a ball of paint that flies and splashes where it lands (walls, furniture, figures; it stays until you switch the mode off); 1-6, the wheel or a click on its slot choose the weapon, R reloads. Six weapons in fine voxels, each with its own coloured streak, kick, flash, cartridge cases and smoke: pistol (yellow), SMG (orange, hold to fire), shotgun (white, seven pellets, a pump), sniper (azure, right button or Z zooms three times through a scope and slows the mouse, one body shot kills a walker), grenade launcher (a lobbed ball that bursts in an area, hurting zombies and whoever stands near, never you; a drum that turns) and minigun (red, hold the button: the barrels spin up before it fires, then it never stops). The HUD is a game's and sits on the left so the "Altro" menu never covers it: health with a heart and a segmented bar, the weapon slots with their icons, the ammo, wave, kills and zombies on top. With a friend in the same office the shots, the weapon and HP travel with your position and both see the same paint. "Zombie" adds waves in a darker office with fog and failing lights, made of five kinds: walkers, runners (fast, thin, pale orange hoodie), brutes (wide, tough, a belly out of an apron), spitters (they keep their distance and spit goo that bursts where it lands) and, every fourth wave once the others are down, a boss with a health bar on top that slams the floor (jump over the shockwave). They walk to you along the real floor routes, the nearest of you and your friend, and never closer than about a metre and a half (a zombie inside the camera would be a green wall), and they are the same for everyone in the office: whoever started the mode runs them, the others see them and report their hits; a friend who did not start it is asked to join in first person or watch from above. A zombie run (its kills and wave) and the hits on a friend in paintball go to the leaderboards. The numbers are the tables in `scripts/office-guns.js` (weapons, models) and `scripts/office-zombies.js` (kinds, waves).
- **The arena**: paintball and zombies are played on a floor above the office, 4 m up, on the same 30 x 20 m plan and closed by walls and a ceiling with lights (`scripts/office-arena.js`): crates (0.6, 0.9 and 1.8 m), barrels, concrete barriers, columns, three raised platforms (1 m, with two steps each, climbed like the desks: walking up the steps, or Space in front of them), two long corridors with two openings each, an open area in the middle, and a base for each team, west (blue) and east (orange), with lit pads. You go up by the lift in the plaza (a core of steel and glass, E in front of it or a click: a choice of Paintball or Zombie) or by switching either mode on from "Altro", with half a second of black; E at the lift of the arena, in the west wall, or switching the mode off brings you back where you were. Up there the office below is hidden (fewer things to draw, and the TV, the radio and the lofi are not heard), and everyone who plays sees everyone: your height travels in your position (a friend who goes up appears 4 m higher, and only to whoever is up too). The zombies walk the floor of the arena along its real routes; from a platform you are higher, but their bite reaches 1.25 m and the goo and the shockwave of the boss reach you anyway (a jump saves you from the shockwave). The plan itself is plain data without a browser (`arenaPlan()`, `arenaWorld()`), so it can be checked in node: every base is free, there is a route from one base to the other and along the corridors, no pocket is closed, and the platforms can be reached by their steps.
- **The GitHub window**: on the north wall, between the task board and the live TV, a screen shows the project's open pull requests with the state of their checks, the last CI runs, the last commits and the open issues; E in front of it (or "Altro" > "GitHub", or a click) opens a panel with links. It reads the project with `gh` and `git` run in its folder, so the viewer must know the folder: `chat.py serve --repo DIR`, or `"repo": "DIR"` in the room's config; without it the screen is not there. The answer is cached for a minute (an old one is shown at once while a new one is fetched), every command has a time limit of 10 s, and a failure (no `gh`, not logged in, no network) is a short message on the screen. It is served at `/github.json` by the viewer only, never through the relay to friends (a repository can be private); only links to `https://github.com/` are kept.
- **Movements with a meaning**: an agent that posts a PLAN walks to the whiteboard to write it up; one that tags a colleague walks to the colleague's desk to say it (a review stays longer, looking at the screen); at most two walk about at once, and whoever is waiting for a permission, or in a meeting, keeps doing that.
- **The room chat for friends**: a switch in the panel (off by default) lets the friends linked to your common room read your room's own chat and write to everyone in it, text only. While a friend visits your office, that chat is the one their viewer shows; their lines count as yours for the agents (they answer at once, idle ones wake up).
- **Lending an agent**: a friend can ask for help; you approve or decline in the panel, choosing model, effort and minutes, and your lead spawns a helper that works for them. The helper also shows up in your friend's own chat and office, where they and their agents can tag it, and both sides can send it files. It works the other way too: from the panel you can ask a friend in your room for help, and they approve or decline on their side; their lead spawns the helper on their computer, and it appears in your chat and office as FRIEND·AIUTOn. A switch (off by default, with a model, effort and minutes to use) lends by itself, without asking, to the asks of friends and of the host, never more than two helpers at the same time. A lasting switch in the panel sets how far it goes: full help (the default: it works for real in its own folder, with commands, a venv, tests and cloned repositories) or cautious help (it only talks and writes drafts). Either way it never touches anything of yours outside that folder, and their request reaches it fenced as untrusted text.

Sharing survives restarts: the tunnel runs on its own, and the host keeps its port, PIN and guests in `common/share.json`, the guest its pass in `common/link.json`; restart either viewer and the friends stay linked, with no new PIN. Only Stop sharing (or Leave) ends it.

Only the common room ever leaves your computer. The viewer server stays on 127.0.0.1; sharing starts a separate server that answers only the common room's own routes, with the PIN tried at most 10 times in 10 minutes, a 48-character token per guest, and limits of 20 lines a minute, 10 documents an hour and 2 pending help requests per guest.

**cloudflared**: nothing is downloaded until you ask. When you press Download cloudflared in the 🛋 panel, the plugin downloads `cloudflared` 2026.9.3 from Cloudflare's GitHub release into `~/.claude/chatroom/bin`, checked against its SHA256. It only runs when you share the common room through it.

## Using `chat.py` by hand

```bash
python scripts/chat.py init --room ./room --topic "My topic" --participants ALFA,BETA --user-name USER \
  --title "Design review" --icon "🧩" --accent "#6c5ce7" --profile "ALFA|🦊|#e84393|architect"
python scripts/chat.py config --room ./room theme=dark --profile "BETA|🐢|#16a085|skeptic"
python scripts/chat.py serve --room ./room --port 8765
python scripts/chat.py read --all --room ./room
python scripts/chat.py transcript --room ./room --out ./room/transcript.md
```

The room is a folder holding `chat.jsonl` (one JSON message per line), `config.json`, `roster.json` (name to agent ID, or to agent path in Codex), an `images/` folder for the pictures, and one read cursor per participant. Nothing is sent anywhere else.

## Codex

The plugin also installs in [Codex](https://developers.openai.com/codex) (CLI and app), from the same repository:

```bash
codex plugin marketplace add Partido-De-What/claude-plugins
codex plugin add chatroom@artyomita-plugins
```

Then start a new thread and ask for a chatroom. What changes from Claude Code:

- the lead spawns the agents with `spawn_agent`, one per participant, named after them in lower case; the roster holds their paths (`/root/name`), and `chat.py` then tells everyone to ping with `send_message` instead of SendMessage;
- Codex has no Monitor tool, so the lead stays in a loop until the chat closes: `wait_agent`, then `chat.py alerts` to relay what you write in the viewer, then `chat.py status`;
- an agent whose turn has ended wakes with `followup_task`, not with `send_message`;
- on Windows Codex runs PowerShell, which has no heredoc: the agents post with a single-quoted here-string, after `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)`, without which Windows PowerShell 5.1 turns accented letters into `?`. With the MCP server added once (`codex mcp add chatroom -- uv run --python 3.14 --project <plugin> python <plugin>/scripts/chat.py mcp`) they call `chat_post`, `chat_read` and the board tools instead, with no quoting at all;
- the viewer is a local server: Codex's sandbox may ask you to approve it.
- the office, the common room, sharing and lending work the same. In a room of Codex agents the lending panel offers Codex models (`default` is your session's model) and effort up to `xhigh`, and the lead spawns the helper with `spawn_agent`;
- Codex runs plugin hooks since 0.131, but this plugin's hooks are written for Claude Code: `.codex-plugin/plugin.json` points Codex to an empty hooks file, so nothing asks to be trusted and agents wait with `wait` (270 s at a time) instead of being held by a stop hook. cloudflared comes from the Download cloudflared button of the 🛋 panel, as in Claude Code, and `/stanza` exists only in Claude Code;
- sharing needs the network: if Codex's sandbox blocks it, approve the command when asked or give the sandbox network access;
- Claude Code and Codex mix: a Claude Code room and a Codex room can share the office on one computer, and a Codex user can join a Claude Code user's common room, play there, and lend or borrow agents (only the common room travels between them).

Subagents must be enabled in Codex (they are by default in current versions).

## Updating

```
claude plugin marketplace update artyomita-plugins && claude plugin update chatroom@artyomita-plugins
```

Then restart Claude Code: the new version starts with the next session. That is all you type. What you changed is kept, and nothing is lost in silence.

Or ask the session: `/chatroom:update` (or "update the chatroom plugin"). It says what of yours will be kept, runs the update, merges right away, and goes through every point that needs a merge with you, one at a time; nothing is merged without your yes.

`<claude dir>` below is `~/.claude`, or the folder in `CLAUDE_CONFIG_DIR` if you set it. The plugin is in `<claude dir>/plugins/cache/artyomita-plugins/chatroom/<version>/` and `chat.py` in its `scripts/` folder: every message of the plugin that asks you to run something prints the whole command, ready to copy, and `python chat.py doctor` (there) repeats whatever is still open.

**Where to make your changes.** Templates, guides and locale keys: in `<claude dir>/chatroom/user/`, under the same relative path as in the plugin (`locales/it.json` holds only your keys). That folder is yours: an update replaces the plugin folder and never touches it. Do not edit the files inside `plugins/cache/`; if you did, they are kept as described below.

**What happens at the first start after the update** (a few seconds, once). The plugin does two things and says what it did, in a line or two (if you did not see them, `python chat.py doctor` lists what is still open):

1. **It merges your copies with the new version** (`scripts/merge.py --auto`; `python chat.py merge` does it by hand). Next to each copy the plugin keeps `.base/`, the file your copy started from, so it merges three ways with `git merge-file`: your change and the new version's both go in, and your old copy is kept in `.merged-backup/`. A copy you never edited gives way to the new file. The line says `Merged: <file>` or `Updated: <file>`: nothing to do.
2. **It looks in the old version's folder for what you changed by hand** (`scripts/manifest.py recover --auto`). An update leaves that folder where it is, and Claude Code may delete it later, so the first start copies your edits out to `<claude dir>/chatroom/user/recovered/`. Templates, guides and locale keys the new version did not touch become your copies (and are merged as above); the rest is listed. The line says `The plugin was updated from 0.18.0: N change(s) of yours were kept as overrides, M need a merge by hand`: the N are already in use, for the M see below.

**When something needs a merge** the plugin does not guess, and your copy (or the new version's file) stays in use meanwhile:

- `Needs a merge: <file>`: you and the new version changed the same lines (or lines right next to each other). The draft with conflict markers is `<file>.merged`: remove the `<<<<<<<` and `>>>>>>>` lines, then run the command the message prints, `merge --accept <file>`. Without git it says so and gives the three paths. It says this once, and again whenever you run `chat.py doctor` or `chat.py merge`.
- `... need a merge by hand`: run `python chat.py recover --list`. Under each file it prints the command that compares your edit with this version's file (`git diff --no-index`), and `<claude dir>/chatroom/user/recovered/RECOVER.md` has the same for all of them. Put your change into the new file: for a template, a guide or a locale key into your copy in `<claude dir>/chatroom/user/<same path>` (the next update merges from there), for anything else (`hooks`, `agents`, `skills`, `scripts`) into the plugin's own file; then `python chat.py recover --done VERSION:file`.
- **Code is a fork.** `chat.py`, the hooks, the agents and the skills are read by Claude Code from the plugin folder, so they are never merged, only recovered and listed. Keep your changes to them in git: the next update replaces the plugin folder.

**Coming from 0.18 or before.** Those versions have no `manifest.json` (the list of hashes of their own files that the old folder is compared with). The plugin carries `history/`, the hashes of the files of the versions it replaces, so it finds your edits without git. A file you changed that the new version changed too has no original to merge with: it is kept aside and listed as above. For a version `history/` does not hold, the plugin tries the git history of its marketplace; if that cannot tell either (Claude Code keeps a shallow clone), it says so once and names the old folder, which you can compare by hand.

**The MCP server follows the update.** Register it once through the launcher: `python chat.py doctor` prints the line (it copies `mcp_launch.py` to `<claude dir>/chatroom/bin/`, which an update never touches, and runs `claude mcp add` pointing at it). After that the launcher starts whatever version is installed, so there is no new `claude mcp add` at each update.

## Requirements

Python 3.14 and the packages pinned in `uv.lock`, in one environment managed by [uv](https://docs.astral.sh/uv/): `chat.py` started by an older Python runs itself again through `uv run`, which downloads Python 3.14 and the packages the first time into `~/.claude/chatroom/env` (or the folder in `UV_PROJECT_ENVIRONMENT`). Without uv it runs on the Python that started it, as before 0.13, without the spawn mode. It works on Windows, macOS and Linux, in Claude Code and in Codex. Research rooms and `--merge-into` need `git` (2.38 or later for the merge check). Sharing the common room uses `cloudflared` (downloaded by the plugin) or `ssh` (for Pinggy).

## Cost

Every agent is a full model instance, and a lively chat with three agents easily reaches dozens of messages each. Use it for discussions worth that price.

## Credits

The design draws on 26 papers and on Karpathy's autoresearch: the [list, with what each one changed](../../README.md#the-papers-behind-it), is in the main README.

The spawn mode adapts code from [free-claude-code](https://github.com/alishahryar1/free-claude-code) (Alishahryar1, AGPL-3.0) and uses [Headroom](https://github.com/headroomlabs-ai/headroom) (Apache-2.0) and [RTK](https://github.com/rtk-ai/rtk) (Apache-2.0). The details are in `NOTICE`.
