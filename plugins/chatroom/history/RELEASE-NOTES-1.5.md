# chatroom 1.5

## Why this release

I am about to run a research campaign of about 180 experiments on a merged model: probes of minutes on a GTX 1080, trainings
of tens of hours on a Blackwell, each with its own question and threshold. The research room was built for something else:
one file improved against one evaluator, runs of at most 48 hours, artifacts pruned after ten runs, a queue that dropped what
waited too long, similar ideas refused. Any of these would have cut an experiment or forced it into a shape it does not have.

At the same time four reports came in from rooms I ran this month (a three day room with 1,250 messages, two rooms of the
video desk, a speed room, a council of ten free models), 66 problems in all. I checked each one against the code before
touching it, and a Sonnet checked my work after each part. This release is both: the bugs of the rooms, and a research room
that can carry a campaign.

## The campaign

A research room can now hold a campaign: `chat.py research campaign ...`, in `scripts/campaign.py`.

- **From my table.** `campaign import TABLE.md` reads every Markdown table with an id and an idea column. Each row becomes
  an experiment with its level, area, resource, planned hours and decision. Columns it does not know are kept as they are,
  and the tables it leaves out are named. A cell that names no machine takes the one of the row it points to ("come 0.1")
  or of its level. My real table gives 177 experiments, each with a resource.
- **Pre-registered.** `campaign prereg ID metric=... direction=min|max threshold=... command=... resource=...` seals what
  will judge the experiment. After a run, changing how it is judged needs a reason, kept with the before and the after.
  `campaign prereg-file SPEC.json` does many at once, and `campaign run ready` (or `level=0`, or `0.1,0.2`) queues them.
- **Runs that are never cut.** `campaign run ID` queues a run. It starts when its resource has a free slot, detached, and
  it outlives the caller, the app and a restart. A run is never dropped from the queue and never killed for its time: a log
  that stops moving is said to the lead, and only the lead stops it.
- **Two machines.** A resource is local (`gtx1080`, `cpu`) or SSH (`kind=ssh host=... workdir=...`): the run starts on the
  host with setsid and nohup, its result comes home, its checkpoints stay there, since my line is slow. A local run holds
  the machine lock of its GPU for its whole life, so the kernel's measures and the heavy jobs of the agents wait for it.
- **Tracked in git.** An experiment that runs code of its own gets a branch `research/<tag>/exp-<id>` in a worktree,
  with a commit and a tag at each run. Every run keeps its commit, seed, command, data hashes and GPU in `env.json`.
- **Decided by numbers.** `campaign decide ID` compares the result with the threshold. With per-item values the 95%
  interval decides: all of it past the threshold passes, all of it before fails, across it is inconclusive. `OUTCOME.md`
  carries the command that recomputes the outcome from the files alone.
- **Written by the kernel.** `STATO.md`, `TABLE.md`, `TABLE.csv` and each experiment's `BRIEF.md` are rewritten at each
  event, so an agent that was compacted reads its brief and goes on. Dependencies open an experiment only when what it
  needs is decided. `campaign hours` compares planned and used hours per level and resource, `campaign check` looks at
  everything before the first hour of GPU.

## The research kernel

Its limits are now in the contract, set by the lead with `research amend --policy key=value` and logged. By default
artifacts are never pruned and a queued run is never dropped. `research wait` waits as long as the run takes and the log
is read from its tail. Similar ideas, the idea rules, the crash pause and the attempts without evidence can be turned off for
planned sweeps. `keep` can be amended, and the clean before each run writes down what it removes. A second attempt in the
queue no longer replaces the first, a live run near the best is no longer killed by its own relay, and `research drain`
lets the runs going finish before an update.

## The bugs of the rooms

- **Locks.** A lock renews while its holder works, the next in queue confirms within three minutes, the old holder is
  told, a late release is no refusal, a living `--pid` keeps its lock.
- **The relay.** It ends on the command to start it again, never shows again what the lead had, finds lines with accents
  (nine came twice), cuts at a word, and counts only real questions.
- **False CHECKs.** No more "stuck in a loop" for an agent that posts fine, one "file changed" per task and file, no "does
  nothing" for an agent with a heavy job or a declared wait. On the 1,250 message room the checks that wake the lead drop
  by a quarter.
- **Agents that left.** Who voted stays while its PLAN is open, `config resident=` keeps a reviewer, long waits are held
  for hours (`long_wait_hours`), `gone.json` always says why, the report is asked again only after new work, the hold sits
  at 420 s under the watchdog.
- **Posts and tasks.** A crossed post is held only by a question or an order, refused idles and statuses keep their text,
  `task later`, `task open`, `task reassign`, `chat.py decide`, help per command and without a room, a mistyped command of
  the lead is refused instead of posted.
- **Accents and roster.** Every hook reads its input as UTF-8 (the "profonditÃ " of a final report), and a relaunched agent
  takes the roster place of one that left.
- **Spawn.** The council asks my own priority first (`spawn priority set "1: model=vote, ...; 2: ..."`), a stream keeps its
  partial, an HTML error page closes the host, `--ids` takes several hosts, the catalog keeps sizes apart (`gpt-oss:20b`
  and `:120b`) and joins a name without sizes to its model.
- **The rest.** Every test removes its temporary folder, `doctor --room` says what to start again after a restart, and the
  MCP server starts in 0.45 s instead of 3.6.

## What I did not do

The kernel's own long runs still die with their caller: the campaign is the place for runs of days. The 165 folders the old
tests left in my temp folder are still there, I want to look at them before deleting.

## 1.5.1: what a new user is given

I went through what the plugin hands to whoever starts it: the index that init prints, the skills, the guides, the agents'
prompts, the MCP texts. The 1.5 functions were in the code but not everywhere a lead looks for them.

- `research campaign` alone lists every command with its arguments, instead of pointing at the source.
- An experiment's card is text from the first import, not JSON, and carries the columns of the table the parser does not know.
- A column of hours (Ore, Hours, Tempo) and a column of decision (Decisione) are read.
- `chat.py help lock` and the other pages work without a room; `research --help` names the limits, the campaign and the guide.
- The research guide tells the kernel's limits in the contract (`amend --policy`, `--keep`), `research drain`, the campaign's
  repository, `prereg-file` and `run ready`. The update skill drains a research room first and names `doctor --room` for
  after the restart. The spawn skill tells how to set the council's priority.
- The MCP research tool describes its campaign action, an agent alone in its room is in a chat with the lead, and a brief
  without permissions no longer signs them by nobody.

## 1.5.2: the upstream room

A room of six agents worked 22 hours on the upstream integration, and I read what went wrong from its own files: 12
problems, each with its proof and its line of code.

- **The lead's session falls and takes everything with it.** Claude Code ends every process of a session when the session
  falls: agents, relay, viewer, servers. I found out 75 minutes later. `chat.py watchdog install` now puts a scheduled task
  outside any session: an open room whose relay is off and whose chat stood still for 15 minutes gets a Windows
  notification, once per stop. `chat.py detach -- CMD` starts a server that outlives the session.
- **The relay left off after a wake.** 61 minutes in a day with no relay, 31 at once, because the lead handled a wake and did
  not start it again. The lead's own tool calls now hear that the relay is off, once in 10 minutes with the command, and the
  end of its turn is held while the relay of an open room it leads is off. A paused room is left alone.
- **A relay that died at its start**, reading a cursor written half by the relay before it: the cursor is written whole.
- **heavy** no longer kills what its job leaves running (a dashboard down 7 minutes), and a job that uses only the CPU has
  its own lane, `heavy --cpu`, instead of waiting 32 minutes behind a GPU bench.
- **False CHECKs.** "Does nothing for 63 minutes" on an agent that posted four times, "waits for you" on idles that only
  named the lead (now said twice at most), "100% without proof" on a task closed with its proof 13 seconds before, "DI
  NUOVO" with nothing after it, a reply that tagged an agent that had finished its run.
- A WATCH line that is cut says how to open the whole message, and `post --resend` alone finds a held idle.

## 1.5.3: the second report of the upstream room

The same room worked another night, this time with four Qwen on our own server as participants. Its lead wrote 29 items; the
ones that belong to the plugin are here, the infrastructure ones are in the report.

- **A participant driven by a script.** `chat.py add --participants QWEN1 --external` (or `config external=QWEN1,QWEN2`): no
  roster, no ping, no GONE for it, its "parto" and "fatto" lines no longer make "97 messages since the board changed", and the
  status and the wake line name it apart.
- **"DI NUOVO" for what the lead had read.** The lead often reads the chat file itself, so the relay handed it again, after
  its pace, a message it already knew. The relay now looks for the text of each message in the lead's own transcript (not only
  the relay's own line, and further back) and hands over nothing it finds there.
- **A thanks wakes nobody.** "@ODY ricevuto, grazie" to an agent that ended its run raised GONE and a "resume it" CHECK; a
  thanks that asks nothing no longer does.
- **A flag is no setting.** `add --external` wrote `external: "False"` into the room's config through the loop that reads the look
  options; flags are skipped there now.
- **The Qwen draft** (`bozze/qwen-room-agent`, not part of the plugin): the next task is the whole first message of the lead
  after the previous task, not the last line that cites the name; an OpenCode that stops giving signs of life is ended with its
  children, said in the room and started again once; long commands go in the background. It has a test with a stand-in OpenCode.
- The relay that exits at every wake (A1) is the one of 1.5.2: the lead's hooks say it is off and hold the end of its turn,
  but they load only when Claude Code restarts, and that room's lead had not.

## 1.5.4: a model of your own as a participant

The draft I wrote for Qwen on a Blackwell, made general: it knows no machine. `chat.py endpoint add NAME url=http://host:port/v1
model=MODEL context=200000 output=50000` registers any OpenAI-compatible endpoint (vLLM, llama.cpp, Ollama, LM Studio, a server of
your own) and checks that it answers. `chat.py endpoint run AGENT endpoint=NAME dir=WORKTREE --room ROOM "task"` puts AGENT in the
room as an external participant and runs OpenCode on the task in that worktree, posting its starts and ends with the commits.
It does what the draft learned the hard way:

- the next task is the whole first message of the lead or the user after the previous task, read from the room's file: a status
  line, a TIMER or the agent's own words are never one, and queued tasks are not lost;
- an OpenCode that shows no sign of life (its session in OpenCode's db, its output) is ended with everything it started, said in
  the room, and started again once; a second launch of the same name is refused, so eight agents never start instead of four;
- the OpenCode config is generated per endpoint and merged on top of yours, with `git push` and `gh` denied; the round's output
  stays in the room, `ROOM/endpoint/AGENT/`; `chat.py endpoint stop AGENT --room ROOM` ends one with its children on Windows too;
- `chat.py help endpoint` has the procedure: one worktree and one branch per agent, how to write the task, how to look at them,
  the traps (a server with prefix caching on mixes sessions, two models on one GPU, a launcher inside a Monitor).

Not done: an endpoint that wants an API key. OpenCode refuses the key settings I tried (it hangs), so no key is sent.

## 1.5.5

`chat.py endpoint add` declares images in by default (`image=0` turns them off) and takes 170000 as the context when none is given.
I tried it on the real Blackwell: four Qwen in one room, each in its own worktree, each started, ran a shell command, read a file
and answered, in 17 seconds.
