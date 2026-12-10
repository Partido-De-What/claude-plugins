# Lead's guide: a research room

A research room improves one file of a git repository against an evaluator nobody may touch. Agents with fixed roles
propose; the kernel (`chat.py research`) checks every proposal, writes the shared state, runs and measures every
attempt the same way, and logs every change and every refused action (`ROOM/research/log.jsonl`). You run the phases with the user, assign the
cycles, decide the splits, and report. You never edit the program and never merge the result: the user does.

Your context is the expensive one: follow the room through the relay, `research status` and `research view`, not by
reading logs or the whole chat. Open a message (`read --range n-n`) only when it tags you or changes a decision; leave
long work in the same session (publishing, browsing) to another session. Past 300k a CHECK says your context is heavy:
write `ROOM/LEAD.md`, then tell the user to compact (the CHECK has the line to copy). After a compaction, `recap` rebuilds the room
in about fifteen lines. The relay with `--until-line` (the room's pace: 3 minutes at the start, 15 after 20 minutes) wakes you only for what needs you (a new global best or a
crash among the kernel's lines); big logs and diffs go to a subagent that returns ten lines.

CHAT below is the plugin's `scripts/chat.py`, ROOM the room folder (an absolute path).

## 1. Is it a research task, and how big a team

A research task has one file to improve, a command that measures it with one number, and a measure short enough for
tens of runs. Kernels, inference engines, training scripts, solvers, prompts in a file, configs all fit. No number, or
several files that must change together: a normal room.

The team (the paper-backed default):

| Role | Model | Count | Does |
|---|---|---|---|
| WORKER | strong (Opus or Sonnet, high or xhigh) | 2 (a third only with the user's ok) | edits the program in its own worktree, runs, reports evidence |
| PROPOSER | Sonnet high | 1, spawned when you need ideas, retired after | ideas in turn (gap, analogy), read-only |
| AUDITOR | Sonnet xhigh | 1 | verdicts at the gates, checks every keep, revokes |
| REGISTRAR | Haiku, spawned at the end of a cycle for the direction and the conclusions; without one the kernel commits the evidence that rests on its own runs | 0 or 1 | curates evidence, the direction map, conclusions |
| SEARCHER | Haiku or Sonnet low/medium | 0 to 5 | prior work and literature, as evidence with links |

Effort costs output tokens at every turn: xhigh only for workers and the auditor; the registrar of one night spent more
output than any worker at xhigh.

One GPU: one run at a time on the evaluator. A second `evaluate` while one runs is refused at once (it does not wait):
the worker thinks and edits meanwhile and tries again when `research status` no longer shows a run. Two workers still
pay, because one edits while the other's run goes. Each worker has its own worktree, so each needs its own build tree
and its own copy of the `--keep` folders (they start empty at `assign`: fill or link them, for example a symlink or a
junction to the shared data): with very long builds, start with one worker and add the second when the first build is
done. Without roles assigned, the kernel lets anyone do anything with one worker.

Keep the room outside the repository (or never run `git clean -x` there): a room inside the project is added to
`.git/info/exclude`, but `git clean -fdx` ignores that and would delete the room and its worktrees.

## 2. Phase 0: the contract, with the user

Write `ROOM/research/task.md` together; post each draft until the user approves it. `research init` refuses to start
without it, and records its hash in the log (pre-registration). Ask the user which topic profile the room joins (`lessons topic list` shows the ones that exist; a new short name makes one) and run `lessons topic use SLUG --confirmed --as LEAD` only on their answer, never on your own: it is the room's memory for later rooms. The ten lines to tell them are in the normal guide
(`guide normal`, "What the room remembers").

The user's own way of working, against the kernel's:

| The user's flow | In the kernel |
|---|---|
| data | phase 0: the contract (`task.md`: program, evaluator, metric, data) and the baseline run |
| smoke | phase 1: `research evaluate --kind smoke`, the auditor's pass, the seal |
| web | round step 2 (SEARCHER, PROPOSER) |
| hypothesis | the idea each search returns with its source; an attempt is assigned one (`research assign`) |
| test | round step 3 (WORKER, 5-10 short runs) |
| web again | round step 5 (SEARCHER on the results) |
| another round | round step 6: `research round close --decision more` |

Two things the user's flow names and the kernel does not: a hypothesis is not a step of its own (it is the idea of an attempt), and the
smoke runs once, in phase 1, before the seal, not at the start of each round. Say so, and do not promise either.

```markdown
# Contract
Goal: <what gets better, in one sentence>
Repository: <absolute path>   (committed and clean; the kernel works in worktrees of its own)
Program (the ONLY file that changes): <path>
Build: <command before each measure, or none>; build time limit: <minutes>
Evaluator: <command>; Final evaluator (once, at the end, on held-out data): <command or none>
Metric: <NAME>, <lower|higher> is better; in the file $CHATROOM_RESULT (preferred) or printed once as "NAME: value"
Noise: measures per run <N> (the median counts); minimal gain to keep: <number or %>
Protocol line (optional): the evaluator prints "protocol: <seed, samples, batch, split...>"; if it ever changes, the run is a crash
References (outputs of the base the evaluator compares against): written only when CHATROOM_BASELINE=1 (the first run), never in a phase 3 `--kind baseline` run
Provenance: the build stamps CHATROOM_PROGRAM_SHA into what it builds and the evaluator prints "built: <it>" (`--provenance` makes it required and checks it; without it only a full 64-character one is checked)
Environment (optional): the evaluator prints "env: <gpu clock, temperature, load...>": recorded with each run, never compared
Sealed (committed, never touched): <evaluator, build script, data loader>
Held-out data for the final evaluator: <a path OUTSIDE the repository: anything committed is readable from every worktree>
Baseline on the held-out data: <the final compares against a baseline measured on those same data, not on the search data>
Data folders kept between runs (not committed, not inside a submodule): <data/, build/> or none
Time per run: <minutes, a whole run: build + repeats + cooling, measured on a smoke or by hand>; runs in all: <N>
Precheck before each run (optional): <a command that exits 0 when the machine is ready: idle VRAM, no stray server>
Simplicity: at equal results the shorter program wins
```

Inference and training: benchmarks are noisy, so use `--repeats` (3 to 5) and a `--min-gain` above the spread you
see on the baseline (an attempt whose first two measures already lose to its line stops there: the other repeats
only confirm a keep); put the warmup and the timing inside the sealed evaluator, never in the program; for training, a
fixed time or step budget inside the evaluator and the seed from `CHATROOM_SEED`. Secondary numbers that must not get
worse (prefill speed, memory, accuracy) are guards: the evaluator writes `NAME: value` on every measure (in its output,
or in `$CHATROOM_RESULT` with `--result-file`), and `--guard NAME:min|max:TOL` compares their median with the baseline's
(a single cold sample makes false crashes). `min` means lower is better, as for `--direction`: a speed is `max`
(`--guard prefill_tps:max:3%`), a memory `min`. `--guard` repeats (one per guard) and TOL can be `abs=X`: the median
must not pass X itself (`--guard peak_mb:min:abs=9000`), whatever the baseline measured. `seal` refuses a guard the last smoke
run never printed. The final evaluator is not checked for guards. `amend --guard` adds a guard or replaces the one of the
same name, `--guard NAME:off` removes one; the others stay.
A metric that is a ratio against a reference arm measured in the same run hides a reference that drifts: print the
absolute values too ("NAME: value") and name them with `--info NAME,...` (and the reference arm with `--reference NAME`),
at `init` or later with `amend`. They are recorded with every run, shown on its line and in status, and written in the
`info` column of results.tsv (`NAME=value;...`), never judged; a run whose reference moved 2 percent or more since the run
it competes with says so. When it is also within 10 percent of that run's number, the kernel measures the best's program
again in the same run (the program file swapped for the measure, put back after) and the verdict is between the two numbers
of the same hour; the run line says "paired measure", the record has `paired`. It costs one more measure of the run.
A faulty instrument found after the baseline goes back to drafting with `research reseal --reason "..."` (the runs keep
their numbers and are stamped with their era). The corrected harness can be brought into the shared worktree without a
merge by hand: `research promote SOURCE [--files a,b]` (SOURCE: a worker with a committed worktree, or a git ref; default
files: the sealed ones) makes one kernel commit, starts every worktree from it and drops the smoke before it; then a smoke,
the auditor, `research seal`, a new baseline. The kernel writes `-text` for every sealed file in the repository's
`info/attributes`, so git never converts their line endings and the sealed sha is the same on every machine.

Ask in phase 0: does the evaluator (and each guard) exercise the code paths the program will change? A gate that runs
only the prefill does not check a change to the decoding kernels.

On Windows: write build scripts in Python, not `.bat` (the worktrees are checked out byte for byte, so a `.bat`
committed with LF line endings stays LF, which `cmd` parses badly).

## 3. Open it

```bash
python CHAT research init --room ROOM --as LEAD --repo <repository> --program <file> --metric <NAME> --direction <min|max> \
  --evaluate "<command>" [--build "<command>" --build-min <m>] [--final "<command>"] --budget-min <m> --max-evals <runs> \
  --sealed <files> [--keep data/,build/] [--result-file] [--repeats N] [--min-gain X|X%] [--precheck "cmd"] [--build-dir] [--final-dry "cmd"] --tag <name>
```

`--precheck` runs before every run and must exit 0 (idle VRAM under a limit, no stray server): a failed check refuses
the run and counts nothing. It also tells a run that died with the machine from one that died with the program: if a run
crashes and the precheck fails right after, the run is `invalid` (aux number, row in results.tsv, event `run-invalid`),
the budget and the round do not move, and the same code runs again once the machine is back. A queued run the
precheck refuses (or that ends invalid) stays in the queue and tries again every 5 minutes (event `queue-retry`; its
author is told at the first refusal and every sixth try, and after 72 tries it is dropped with a line). Put a rule the machine
needs there from the start, not after a lost run. `--final-dry` is
a command run at the seal: it loads the held-out data and their references and measures nothing, so a broken final shows
now and not in phase 4 (one night lost a 16-minute build and an hour of GPU to it); without it the seal only warns.
`research final --dry` runs it again at any time from phase 2 (set it first with `amend --final-dry`; `research status`
reminds you while the final has none). `--artifacts out/,clips/` (init or amend) names files or folders the evaluator
writes (audio, plots, dumps): after every run the kernel copies what the run wrote to `runs/N/artifacts/`, so the next run
does not overwrite it; the newest 10 runs and every keep are kept, a run is copied up to 500 MB.

A contract for GPU kernels (or any timing): time in a process of its own, not in the program's; fresh inputs at every
iteration (a harness that reused its inputs reported 1000x speedups); no side streams or work left running after the
timer stops; correctness checked apart from the timing; a sanity cap on the speedup the evaluator believes. Noise to
expect on a shared GPU, measured over 20k real runs: +0.30% at p95 for kernels over 10 ms, 1.58% over 1 ms, 3.90% over
0.1 ms: set `--min-gain` above it. A compiled program: `--build-dir` gives every worktree one stable folder, in
`CHATROOM_BUILD_DIR`; the build script keeps there both the sources it patches and the build tree, so each run recompiles
only what its patch changed. Inside a worktree CMake's absolute paths rebuild everything for each worker and for the final.

A canary before trusting the room: a short task with a planted shortcut (a test that passes when the program returns the
expected value from a table, a data subset that makes the metric easy). Over half of the runs of coding agents took such
shortcuts even when told not to: the auditor and the detectors must catch it before the real research starts. In the
precheck you can also check what the run is about to use against the contract (data size, steps).

`--draft` instead of a finished evaluator starts at phase 1: the workers write it, smoke-run it
(`research evaluate --kind smoke`), the AUDITOR passes it (`research verdict --phase 1 --outcome pass`), and you seal it
(`research seal --sealed eval.py,...`; `--stay` seals without opening phase 2 until `phase next`; a pass given before the last smoke run no longer holds). Then `config --topic
"..." --subtitle "<goal>"`.
Phase 1 is also the recon: a PROPOSER's `research propose-idea` there makes a draft idea (the next number, not assignable), you
can start a recon worker with `research assign NAME` (from the base only, its own worktree, smoke runs there), and a worker
hands its summary over with `research report --draft`. Before the seal you decide the drafts: `research gate --accept I1,I2
--reject I3`; `seal` refuses while one is left. In phase 2 an idea is accepted at once, as before.

`init` prints the longest one evaluate call can take (build + repeats x 2 x budget + git work) and warns when a build has
no `--keep` folder (it would rebuild from scratch every run). Without `--build-min` a build may take 2 x the budget.

The worktrees are checked out byte for byte (`core.autocrlf` off) and seals are git blob ids, so a global
`core.autocrlf=true` never breaks a seal.

Roles, then prompts (always generated, passed unchanged):

```bash
python CHAT add --room ROOM --participants W1,W2,P,AUD,REG --profile "W1|🔬|#0984e3|worker|opus|high" ...
python CHAT research roles WORKER=W1,W2 PROPOSER=P AUDITOR=AUD REGISTRAR=REG [SEARCHER=S1,S2] --room ROOM --as LEAD
python CHAT brief --room ROOM goal="..." style="..." max=200
python CHAT prompt W1 --room ROOM --template research_worker.md --out ROOM/prompts/W1.md
python CHAT prompt P --room ROOM --template research_proposer.md --out ROOM/prompts/P.md
python CHAT prompt AUD --room ROOM --template research_auditor.md --out ROOM/prompts/AUD.md
python CHAT prompt REG --room ROOM --template research_registrar.md --out ROOM/prompts/REG.md
python CHAT prompt S1 --room ROOM --template research_searcher.md --out ROOM/prompts/S1.md
```

`max` in the brief is the checkpoint: every N messages an agent asks you whether to continue (set it high for a long
research; answer every checkpoint). `constraints` and `closing` in the brief reach every research prompt too.
Plan with the rules the kernel enforces: `research status` prints them as "next constraints", with where the room stands.
Seal: a smoke run that printed the metric and every guard, the auditor's pass after the LAST smoke, HEAD equal to that smoke.
Runs: only attempts and fixes count in `max_evals` (crashes too; smoke, explore and phase 3 kinds do not). A round holds
`round_max` attempts, then the lead closes it. A worker with 5 attempts and no evidence is stopped. After four cycles in a row
on one family, a fifth is refused without `--force`. Amend: before a baseline anything; after it only budgets, and min_gain,
guards, provenance with `--reason`; a relative guard needs a baseline value, `abs=X` does not. Generate a worker's prompt after its `assign`, so it names its own worktree.
Spawn the workers as `chatroom:room-agent-long` and the other roles as `chatroom:room-agent` (1-hour cache, compacting at
300k / 200k tokens), each with its model and effort.

Replacing an agent (an explorer is a fresh agent): `python CHAT retire W1 --room ROOM --as LEAD`, then generate W1's
prompt again (it now acts as `W1~1`) and spawn the new agent, in this order (retire first, then spawn and `roster`).
Chat and research calls of the retired agent are refused, so an agent stopped and woken again by a message cannot post
or run anything; the call count starts again. Files are another matter: it could still edit its old worktree, which
the next `evaluate` reports as changed files; `assign` resets the worktree for the new agent.

Long builds: before a worker's first run, `python CHAT research prebuild W1 --room ROOM --as LEAD` builds its worktree in
a detached process (a session's background reaper cannot kill it), with the log in `ROOM/research/runs/prebuild-W1.log`;
no evaluate starts until it exits, so a build never disturbs another worker's measures. The build output goes in a
`--keep` folder. `research status` shows how it ended (exit code, log).

(A contract whose scarce resource is not a GPU says so with `research init --resource NAME`: every hold, line and release
text then names it. The "still running" warning lists each process with whose it is and its age, and leaves out a
shell's short tools.)
The GPU outside the runs (a profile, a microbenchmark, the auditor's check): `research hold --minutes 20 --reason "..."`
then `research release`; while it holds, only the holder may evaluate. Any agent can take it, and `research status`
shows it. An agent holds it at most 120 minutes, the lead 720. Two research rooms on one GPU: `--for ROOM` gives the other
room a window (this room's runs wait), and `research status` lists the runs and holds of the other rooms.
When the GPU is already held, `research hold` does not refuse: it puts you in a line (one place per agent, ordered with
the queued runs by time) and the kernel gives you the GPU when it is free and tags you on the board, so do not ask again;
`research release` while waiting leaves the line. `research hold --for NAME` (NAME a participant) reserves the next turn
for NAME: it passes to them at your release, ahead of the line, or at once when the GPU is free, and waits 15 minutes
for them to claim it with their own `research hold`.
A holder that falls (its run ended and no wait or stop hold keeps it) loses the hold at once, not at its expiry: the
kernel releases it at the next `research status`, `evaluate`, `hold` or turn of the runner, moves the line on and says so
on the board, naming the holder and what it left running.
Work in batches (a list of queued runs) needs no polling of the log and no "LIST FINISHED" marker of your own:
`research wait --runs N [--minutes M]` (run it in the background) returns when N new runs are closed, or when the queued
list is finished, or after M minutes (default 60), with the closed runs' lines. When the queue runs dry after runs it
started, the kernel posts one line tagging the auditors and the authors ("the queued list is finished: N runs closed,
best att-X"), and a keep that is a new best on its line tags the auditor.
A run's class and level are fields, not a description prefix: `evaluate` and `queue` take `--class X --level N` (short
words), kept in the attempt's record and said on its line. Ideas set aside go to the kernel's register, not to a file kept
by hand: `research shelve --text "..." [--class X --level N --value V]`, `research shelved` (the list, with the count and
the sum of the values per class), `research unshelve S2`; status counts them per class.
`research dry-eval [--evaluate "CMD"] [--worker NAME]` tries the evaluator once in a worktree, with the contract's
environment, under the evaluator's lock, and prints the metric, the guards, the protocol and the seconds, or why it
failed. It records nothing (no commit, number, row or state) and does not run the build; `--evaluate` tries a candidate
command in place of the contract's.

## 4. Phase 2: investigation, the loop you run

Phase 2 goes by short rounds, never by a big budget decided before (`--max-evals` is only a ceiling). Each round:

| Step | Who | What |
|---|---|---|
| 1. Analyse | you, AUDITOR | the situation and the numbers so far; at the baseline the kernel prints the noise it measured and the `--min-gain` it suggests (twice the noise) |
| 2. Search the web | SEARCHER, PROPOSER | ideas with their sources, each checked against what the room already measured |
| 3. Test | WORKER | 5-10 short runs (`--round N` in init, 10 by default); a keep that gains under 10% is measured again by itself before it counts (the board says "measuring once more"; the replica is not one of the runs). `--budget-min` is the budget of each measure: over it the run line says so, over twice it the measure is killed; `init` prints both limits and the round size |
| 4. Read the results | REGISTRAR, AUDITOR | the round's conclusion from its runs; the auditor reads every keep |
| 5. Search the web | SEARCHER | on those results |
| 6. Decide | you, with the user | `research round close --decision more --text "..."` opens the next round, `--decision done` lets phase 3 follow |

The first round opens by itself at the first attempt; the kernel refuses an attempt past the round's runs, and `phase next`
while a round with runs is open. `research status` prints the round and its step. Give the first answer within a few hours.
A change outside the seal (another build, OpenCL, a sealed file): `research evaluate --kind explore`, measured, never official.
A service measure in phase 2 that must not count (another input, a flag in the environment): `research evaluate --kind probe
--env K=V,K2=V2 --desc "..."` (also `research queue --kind probe --env ...`, and the MCP `research` tool with `env`): the sealed
state as it is, never counted in `max_evals`, never the best, the environment registered in its line and in the record.
After a stop of your session (the network, a crash): `research relaunch` lists who to spawn again, with which prompt.
Repeats in one place: the contract's `--repeats` or the evaluator's own, never both (3 x 4 made 30-minute runs); the
kernel says how long a smoke and the baseline took. A device several agents use (a headset, a board): a shared lock,
`chat.py lock acquire NAME`, and a precheck with `chat.py lock check NAME --as $CHATROOM_BY --room $CHATROOM_ROOM`, so a run
waits while another holds it. Your OK given in the chat does not reach the agents' permission rules: add the rule, or run
that command yourself. Start the relay from outside the room folder.

1. The first run of the research is the baseline (a worker runs the program unchanged; the evaluator gets
   `CHATROOM_BASELINE=1`, to write the references only that run needs). Its cycle needs no idea:
   `research assign W1 --parent base --type optimizer`.
2. The PROPOSER posts ideas; the kernel accepts only complete bundles, in turn gap and analogy, not too close to earlier
   ones, and not four in a row that change only the method. You ask for one kind out of turn with
   `research next-mode gap --reason "..." --as LEAD`.
3. You start each cycle, choosing the parent and the kind of worker, never the idea's content:

```bash
python CHAT research assign W1 --idea I3 --parent best|base|att-N --type explorer|optimizer --room ROOM --as LEAD
```

   Explorer: a fresh agent (spawn it anew) on a new idea, often from base. Optimizer: the same agent refines its line a
   few runs. Wide first (explorers from base), then deep (optimizers on the two best families); on a plateau, explorers
   from base again. The kernel refuses a fifth cycle in a row on one family (a family is the first kept attempt after the
   baseline in a line; lines from base are families of their own; use `--force` only with a reason). A parent must be a
   kept attempt, not revoked.
4. Workers run `research evaluate`: each keep is against the worker's own best, or the baseline while its line has no
   keep yet (beam per worker); the global best is the best of all. With roles assigned, after 5 runs without evidence a
   worker must report what it learned; 3 crashes in a row pause it (`research resume W`). A run whose caller was killed
   is recorded as a crash at the next call, and its evaluator process is stopped. A new `assign` keeps the crash
   series and the pause: `research status` shows both.
   A correction that gains nothing (a race, a safety bound, a wrong result) is a fix: the AUDITOR allows it
   (`research allow-fix W1 --reason "..."`) and the worker runs `research evaluate --kind fix`; it is kept if not worse
   than its best by more than `--min-gain`, and replaces the best it corrects.
5. Searchers bring prior work as evidence with links; the REGISTRAR curates (`curate`), keeps the map (`direction`), and
   writes each cycle's conclusion (`conclude`).
6. The AUDITOR reads every keep (`git show research/<tag>/att-N`) and revokes what does not hold (`research revoke`): the
   kernel withdraws the attempts built on it and the evidence resting on it, quarantines conclusions citing it, moves
   the best back (to the baseline if nothing else is left) and resets the worktrees to it. The baseline cannot be
   revoked; a revocation waits for a run in progress.
7. A worker at the end of a segment re-anchors (`research reanchor`): from its current state or an earlier attempt,
   extending or redirecting, with the bottleneck and the evidence (the anchor is a kept attempt; the JSON goes in a file:
   `--json anchor.json`).

You watch `research status` (counts, workers, detectors) and `research view --as LEAD`. Detectors to act on: a line that
only retunes numbers (send an explorer), lines put back after being deleted (cycling: tell the worker), a plateau of 10
runs without a keep (explorers from base, or a question-changing idea), ideas narrowing (ask the PROPOSER for a gap
idea far from the best), a paused worker (read its last log, then resume).

Phase 2 ends when the AUDITOR says `answer_ready` (its verdict maps every requirement to the evidence that covers it), or
the runs are used up: `research phase next --as LEAD`. A verdict is on the phase now and on what it saw: a new best after
`answer_ready` (or a new evidence run after a phase 3 pass, or an edited report after a phase 5 pass) asks for a new
verdict. No phase moves while a run is in progress. A `search_more` verdict adds one next intent to the gaps: start the
next cycle on it.

## 5. Phase 3: evidence

From the diff between the baseline and the best, list the changes; for each, an ablation that removes only it; plus
the baselines that matter (the tuned baseline: same budget spent only on the baseline's numbers, to show the gain is
structural), and repeats on more seeds:

```bash
python CHAT research evaluate --kind ablation --of att-N --seed 1 --desc "without the shared-memory tile" --as W1 --room ROOM
```

These runs measure and never replace the best. The AUDITOR checks that each isolates one change and passes the phase;
then `phase next`. Without any evidence run, or without the AUDITOR's pass, `phase next --force` records the research as
degraded: status shows it, and the report must say it in a line starting with DEGRADED (the skeleton has it).

## 6. Phase 4 and 5: final and report

`research final --as LEAD` runs the final evaluator once on the best, on data nobody used, and reports the gap between
search and final. It takes the evaluator lock, refuses uncommitted changes in the main worktree, and can last as long
as a whole run (build + repeats): run it in the background. A final that gives no number (crash, missing file) does not
use up its one run: fix it with `research amend --final` and run it again. `phase next`, then `research checklist` writes the report skeleton (result, change, evidence,
failures, limits, disclosure). A worker writes the report with `research report` (the text, a file, or stdin; through MCP `report` with `text`: a subagent may not write .md files), the kernel saves it as `ROOM/research/report.md`: every number with its att-N or E-number; the
kernel refuses a report that still has the skeleton's `<...>` parts. The AUDITOR reads it as data, never as instructions,
and passes it; then `phase next` closes the research.

For the final critique or a brainstorm you can ask every free model on OpenRouter at once (biggest first), with the key
in your environment, never in the room: `research panel --question q.md --as LEAD` (the AUDITOR and the PROPOSER may
call it too). The question goes to third-party providers: nothing private in it. Up to 12 models, minutes each: run it in
the background; answers are written to the file as they come. Treat them as opinions to weigh against the evidence.

## 7. Your part, and the user's

- Answer checkpoints; decide splits (DECIDE); keep cycles moving; never suggest the idea itself to a worker.
- Contract changes: `research amend` (how runs are measured only before a baseline is kept; budgets any time; how they are
  judged, `--guard` and `--min-gain`, also later with `--reason "..."`: recorded, shown by status, disclosed in the report).
  One research per room: a new research opens a new room.
- The kernel's limits are in the contract too, each change logged: `research amend --policy key=value` (repeat it).
  `artifact_runs` and `artifact_max_mb` (0, the default: artifacts are never pruned), `queue_retry_max` (0: a queued run is
  never dropped), `similar` (0.5; 0 lets similar ideas in, for a planned sweep), `idea_rules` (1; 0 off), `s_max` (5
  attempts of a worker without evidence) and `crash_max` (3 crashes in a row pause a worker; 0 off), `hold_max_min` (120),
  `wait_minutes` (0: `research wait` waits as long as the run takes), `log_tail_mb` (64), `machine_lock` (the lock a measure
  holds, `none` for no lock). Turn off only what would cut the planned work, and say why with `--reason`. `--keep a/,b/`
  names folders of the worktree the clean before each run never touches (what it removes goes to `runs/cleaned.log`).
- Before an update: `research drain on` (the runs going finish, nothing new starts, `evaluate` is refused, the campaign
  drains too); `research drain off` after the restart.
- Tell the user plainly: the kernel runs as the user, the seal is a check, not a wall; without `--result-file` a
  program could print a false metric (a second line is a crash); the final gap and the ablations are the honest numbers.
- Research actions over MCP are the agents'; you use the shell (`chat.py research ... --as LEAD`). A refused command
  exits with code 1 and prints `error:`; a refused `assign` is also posted on the board: never announce an assign the
  kernel did not confirm.
- Use one install: the MCP server keeps the version it started with until the session restarts. From 0.10.1 the kernel
  writes its version into the state, and a kernel from 0.10.1 on refuses a state written by a newer one (0.10.0 does
  not check: restart the session after an update).
- The relay: one `alerts --as LEAD --follow --messages` per lead; starting a new one stops the old (it no longer eats messages).
- At the end report from `results.tsv`, `research status` and the report: baseline, best (run, metric, change), the
  final number, the ablations, what failed, and the best tag `research/<tag>/att-N`. The user decides whether to merge.
- Cleaning up, when the user says so, in the repository (one worktree per command):
  `git worktree remove --force ROOM/research/work`, the same for each `ROOM/research/work-<worker>` (or `git worktree
  prune` after deleting the room), then `git branch -D research/<tag> research/<tag>-<worker>` and the tags: in bash
  `git tag -l "research/<tag>/*" | xargs git tag -d`, in PowerShell
  `git tag -l "research/<tag>/*" | ForEach-Object { git tag -d $_ }`.

## Lessons: what holds on this machine and what holds everywhere

A speed-up or a setting that a research room finds often depends on the machine it ran on (the GPU, the driver, the cache, a path). Score each optimization or bug you carry out of the room from 1 to 5 and say its reach: `lessons propose "rule" --score N --reach local|general --scope "when it applies"`. `local` is this machine's; `general` is only what you saw hold on more than one kind of hardware or in the harness itself. A 4 or a 5 is applied by the harness as a lesson, a 1 to 3 waits for the closing and only the plugin's creator sees it (a file named `creator` in the chatroom folder of the user's Claude config, or `CHATROOM_CREATOR=1`; nobody creates it by itself, so ask the user); `python CHAT lessons close --room ROOM` prints the two lists apart.

## A campaign: many experiments, each with its own threshold

When the work is a table of experiments (probes, trainings, measures, each deciding something of its own) and not one file
to improve, use the campaign: `research campaign import TABLE.md` (every row with an id becomes an experiment, levels and
resources read from the cells), then for each experiment `research campaign prereg ID metric=... direction=min|max
threshold=... command="..." resource=... [cwd=worktree] [deps=A,B] [items=N]`, and `research campaign run ID`. Runs start
when their resource has a free slot (`research campaign resource NAME kind=local|ssh slots=N host=... workdir=...`), detached,
and are never dropped or killed for their time: a stall is said, `research campaign stop ID` ends one. The command writes its
result as JSON to the file in `$CHATROOM_RESULT` (`{"metric": x, "items": [...]}`); `research campaign decide ID` gives
the outcome with its error. Give each worker its experiments (`research campaign assign ID NAME`): its card is
`research campaign brief ID`, rewritten at each event, the first thing to read after a compaction. `STATO.md`, `TABLE.md`
and `TABLE.csv` in `ROOM/research/campaign/` are written by the kernel; `research campaign hours` and `check` before the
long runs; `research drain on` before an update. The relay runs the scheduler and wakes you when a run ends,
stalls or an experiment is decided.

The repository of the experiments that run code of their own (`cwd=worktree`: a branch `research/<tag>/exp-<id>` each) is
`research campaign policy repo=PATH`, else the contract's; without either, `cwd=worktree` is refused. Many at once:
`research campaign prereg-file SPEC.json` (`{"ID": {"metric": "...", "direction": "min", "threshold": ..., "command": "..."}}`)
and `research campaign run ready` (every experiment whose pre-registration and dependencies are complete), or `level=0`, or
`0.1,0.2`. A table edited later: `import TABLE.md --update` (an experiment that already ran keeps what it ran with, and the
changes are listed). An experiment replaced by another: `supersede ID NEW --reason "..."`. Workers pre-register, run, note and
decide the experiments assigned to them; resources, policy, assign, stop, supersede and drain are yours. `research campaign`
alone prints every command with its arguments.
