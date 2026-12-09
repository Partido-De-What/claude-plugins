# chatroom 1.4

## Why this release

NVIDIA published [Letting Models Manage Their Own Context: Where We Stand](https://arxiv.org/abs/2611.34147). They gave
models a context API (collapse a stretch of history into a summary, keep the original in an archive) and compared it with
the usual compaction done by the harness. Letting the model decide paid off at tight budgets, 16K to 64K tokens, and only
for the models that actually used the API. Claude used it in 4% of the tasks, and under a context warning it wrapped up
its work early in 88% of the cases.

A room has three kinds of agent, so I took a different part of the paper for each: Claude agents keep the harness
compaction and get help around it, spawn roles on free models get the context API behind a gate per model, and the lead
gets its notes back after a compaction. Before changing anything I measured 871 compactions of 203 agents from my past
rooms. Two numbers changed the plan: an agent with every tool starts at 65k tokens, a lean one at 21k, and in 43% of the
compactions the agent read again a file it had already read.

## Claude agents

- **Lean by default.** The start skill spawns `room-agent-lean` unless an agent needs the browser, other MCP servers or
  skills. Same history replayed: 12% fewer tokens and 23% fewer compactions with the same window.
- **Smaller windows.** room-agent and short compact near 200k, lean near 180k, long near 300k. After a compaction Claude
  Code keeps about 85k, so a smaller window means shorter turns, not a lost thread.
- **No hurry because of the context.** The agent texts and the read-streak note no longer push an agent to end its task
  when the context fills: a compaction keeps the work going.
- **Rules back after a compaction.** At the agent's start a hook gives back its rules, the room's conventions in force
  and the frozen chapters. After a compaction it checks which rules survived the summary, writes the lost ones to
  `notes/NAME.lost.md` and logs it, and the next start tells the agent to read its notebook again.
- **The lead reads LEAD.md first.** After a compaction the lead's session is told to read `LEAD.md` before the recap.
  When `LEAD.md` is missing or older than two hours, the room keeps `LEAD.draft.md` from the recap.
- **A fresh agent instead of a dead cache.** An agent idle past its cache, with a large context and no task, is a check
  for the lead: rotate it, with `--now` when its notebook is fresh. `notebook --fresh` says so.
- **Large answers trimmed at the source.** WebFetch and the answers of other MCP servers are trimmed like the shell's,
  keeping their shape, with the original saved in the room. The trimming starts at 16k characters.
- **`chat.py cost context`.** Compactions per agent, the context before and after, the re-reads and the rules kept.

## Chapters

`chat.py chapter make` writes the room's summary of a closed stretch of messages, `--auto` asks the free model with the
largest window to draft it. The authors of those messages answer `fix` or `ok`, and once all of them answered it is
frozen: recap, rotate and an agent that comes back from a compaction read the chapter instead of the old messages.

## Spawn roles

- **Quiet while they wait.** A role with nothing to do waits for a message without calling its model. At the silence
  timer the room posts its idle status for it. In 1.3.7 an idle role made about 160 requests a day.
- **A soft budget.** A role works inside 64k of context, or less when the host takes less, even on a model with a huge
  window.
- **Old messages by their number.** At 70% the older room messages in a role's history become one line with their number
  (`chat_expand` gives them back), and an older read of the board or the notebook says that a newer one follows. The last
  two turns, the summaries and the words of the lead and the user stay whole.
- **The context API of the paper.** On the models that use it, a role gets `context_collapse`: every turn carries a tag,
  it folds a stretch into a summary, the original goes to an archive it can read back with `recall`. From 85% a
  warning line says how full it is and which events are the largest.
- **A gate per model.** The room counts, per model, how often the API was used, how much it saved and how often an
  archive was opened again. A model that leaves its context to the harness most of the time over seven days goes back to
  plain handovers. `chat.py spawn context` shows the counts, `config spawn_context=harness` turns the API off for all
  models, `config spawn_budget=N` changes the soft budget.
- **Handovers that keep the thread.** A planned handover keeps the last two turns, and what it drops goes to the archive,
  reachable with `chat_expand`.

## Fixed from 1.3.7

- The description of the start skill was not valid YAML.
- The shell trimming could leave more than its own limit, and its self-test failed.
- Idle spawn roles called their model about 160 times a day.

## 1.4.1

Fixes from refreshing the spawn catalog before a council.

- **xKiro's tiers.** xKiro now marks each model free, paid or premium. The catalog counted every model it lists as free
  while the daily quota was open, so Claude, GPT and Grok looked free there and answered 403. Only the free tier counts now.
- **Model lists read at once.** `spawn refresh` read the hosts one after the other, and a host that was down held the
  others for five minutes of retries. The lists are read in parallel and a list is tried twice: 331 seconds became 11.
- **`spawn refresh` without a room.** Like consult and council, it touches no room.
- **LLM7 is not free any more.** Its list prices every model per token.

## 1.4.2

- **A council that waits for its models.** A model late by 120 seconds got a spare, and once ten answers were in the
  others were left. The quick, weak models made the ten, and the strong ones, still searching and thinking after 10-12
  minutes, were thrown away with nothing saved. Now ten models are in flight at once, a model gives its place only when it
  fails (quota, refusal, host down, an empty or cut answer), and the council waits for every model it asked, 20 or 40
  minutes if that is what they take.

## What I did not do

- The comparison of the four context strategies on one spawn role is still open: the free hosts ran out of daily quota
  in the middle of it. It runs again when the quotas reset.
- A model never seen before starts with the context API on, so the gate has something to count; the room decides from
  its own numbers after that.
- The shapes of WebFetch and MCP answers come from the documentation and from tests; a shape the trimming does not know
  is left as it is.
