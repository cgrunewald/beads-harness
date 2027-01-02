# Harness: parallel agent work with beads

Several agent workers build one project at the same time. Beads (`bd`) holds
the work graph: one bead per unit of work, with dependencies. The orchestrator
(the main agent session) starts a worker per ready bead, lands each bead when
it closes, and starts whatever that made ready.

One command does everything: `harness/bh` (`harness/bh --help`).

| File | What |
| --- | --- |
| `config.toml` | Which branch beads work against, how they land (commit, push, pull request), gates, the loop, measures, epics. |
| `CONTRACTS.md` | The seams: ownership, conventions, package APIs, shared protocols. Workers read it first. |
| `GOAL.md` | What the run is for and when it is done. Read when the queue runs dry. |
| `beads/NN-name.md` | One spec per bead: `Owns:`, `Deps:`, `Verify:`, what to build, how to prove it. `_*.md` are templates. |
| `worker.md` | The prompt each worker gets; `bh start NAME` fills it in. Add project rules at its end. |
| `env.sh` | What every shell sources first (toolchain paths, no interactive prompts). |
| `journal.md` | Written by `bh`: what started, landed, was filed or blocked. Read its tail at the start of a session. |
| `ids.json`, `measures.json` | Written by `bh`: bead ids, recorded measures. |
| `review.py`, `review.html` | The page `bh review` opens. |
| `full.json` | Written by `bh full`: the last commit the whole suite was green on, and a red run since. |
| `sessions.py` | Reads the workers' session logs for `bh times`. |
| `machines.py` | Workers on other machines: `bh work`, `bh machines`. |
| `machines.json` | Written by `bh`: the machines it has. Not in git. Do not delete it while machines are up. |
| `reviews.json` | The person's verdict on each spec. Only the review page writes it. |
| `evidence/` | What `bh verify` and `bh land` ran and saw. Not in git. |

## Review

A spec becomes a bead only after the person accepts it on the page
`harness/bh review` opens. `harness/bh review --wait` returns their verdicts to
the agent. The same page shows progress and evidence.

## The loop

1. `harness/bh status`: what to land, what is ready, what waits for the person.
   Act on a `WARNING:` first: the run has become one line.
2. `harness/bh start NAME` for every ready bead; give each output to a new
   worker, all in parallel.
3. When a worker reports: `harness/bh land NAME`. It checks ownership, runs
   the spec's `Verify:` commands and the gates, then commits, merges, pushes
   or opens a pull request as `config.toml` says. A bead counts for its
   dependents only once it has landed; with `[git] after = "close"`, once its
   worker has closed it.
4. When `bh status` says the whole suite is due: `harness/bh full` in the
   background. If it is red, nothing else lands until that is fixed.
5. Queue empty: `harness/bh scout`, file the next beads with `harness/bh file`,
   or `harness/bh ship` when the goal is met.

## Where beads land

`harness/bh config NAME` says what a bead resolves to.

| You want | `config.toml` |
| --- | --- |
| Commit each bead on the branch that is checked out | the defaults |
| Also push after each bead | `[git] land = "push"` |
| Everything on a feature branch, one pull request at the end | `[git] base = "feature/x"`, `land = "push"`, `pr = true`, then `bh ship` |
| A pull request per bead | `[git] land = "pr"` (or `Land: pr` in one spec) |
| One epic on its own feature branch | `[epic.x] base = "feature/x"`, `land = "push"`; specs say `Epic: x` |
| Each worker in its own worktree | `[git] isolation = "worktree"` |

Workers can run on other machines: `[workers]` and `[machine.<name>]` in
`config.toml`, then `harness/bh work NAME`.

Rules that keep it reliable:

- Wave 1 is an interface bead (compiling seams) and a walking skeleton.
- Every spec has a `Verify:` command and says how to prove the hard case.
- A landing tests what the bead can affect (`[gates] check`); the whole suite
  (`[gates] full`) runs beside the landings. `harness/bh times` shows where the
  checks' time went.
- A path that several beads change is no reason for a dependency: write
  `Shares:` with the path in each of them. They run together in worktrees, and
  the second to land is merged with the first and proved again.
- Shared files (manifests, lockfiles, schemas) belong to the orchestrator.
- Settle product decisions before wave 1; park later ones with `bh block`.
- Never chain commit, merge and push by hand: `bh land` stops at the first
  failure and can be run again.
