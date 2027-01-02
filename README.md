# beads-harness

A harness for building one project with several AI agent workers at the same
time, with [beads](https://github.com/gastownhall/beads) (`bd`) holding the
work graph. The orchestrator agent starts one worker per ready bead, lands
each bead when it closes (its proof re-run, then a commit, a push, or a pull
request, as you configure), and starts what that made ready. In continuous
mode it also files its own next beads until a goal is met.

It comes from building a Go service and a React app with 26 beads in about
eight waves. What made the results reliable was not the queue: it was specs
that say how to prove each bead (including breaking the code once to show a
test fails), an orchestrator that re-runs every proof, and an end-to-end demo
with a negative control.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/cgrunewald/beads-harness/main/install.sh | sh
```

This clones the repo into `~/.beads-harness` (set `BEADS_HARNESS_HOME` to
change it), installs `bd` through Homebrew when it is missing, and links the
skills into `~/.claude/skills`. Run it again, or run
`~/.beads-harness/install.sh`, to update: both pull that clone first. From any
other clone, `./install.sh` installs that clone as it is. A project's copy
updates with `~/.beads-harness/install.sh project .`; `harness/bh doctor` says
when it is behind.

Or give your agent `skills/beads-harness/SKILL.md` and ask it to install the
harness: that skill bootstraps the machine and says which skill handles each
step after it.

## Quick start

In your project, ask your agent, one step at a time:

1. "Set up the beads harness here." (`beads-harness-bootstrap`: installs
   `harness/`, runs `bd init`, removes its side effects, checks the setup.)
2. "Bead out <the goal or design doc>." (`beads-harness-plan`: settles the
   decisions that cross beads, writes `harness/CONTRACTS.md` and one spec per
   bead in `harness/beads/`, resolves dependencies, seeds the graph.)
3. "Run the harness." (`beads-harness-run`: starts a worker per ready bead,
   lands each one as it closes, keeps going until none is open, then ships.)
4. "Bead out the gaps." (`beads-harness-follow-ups`, when the run leaves
   loose ends.)
5. "Keep going on your own until the goal is met." (`beads-harness-loop`:
   a goal, measures, and a budget; the orchestrator files its own beads.)

## Review before anything is created

![The review page: the list of running beads on the left, one bead's checks and its worker's report on the right](docs/review.png)

A spec is a proposal until you accept it. `harness/bh review` opens a local
page with every proposed bead, in the order they build on each other. Rules
that many specs repeat are folded into one place. Accept it, reject it,
edit it, or say what should change. "Create beads" makes the accepted ones and
hands the rest, with your comments, to the agent waiting in
`bh review --wait`. Beads the agent files for itself wait for you too. If a
spec changes after you accept it, it needs a new look, and the page shows
the difference.

The other views follow the run: **Running** (questions for you first),
**Landed** (newest first, with search) and **Map** (how the unfinished beads
depend on each other). For each bead it keeps apart what the harness checked
(each command, its exit code and output, the commit and its files) and what
the worker says.

- The page is served on 127.0.0.1 only and stops after two idle hours, or
  with `bh review --stop`.
- Your verdicts are in `harness/reviews.json`, committed with the beads.
  Command output is in `harness/evidence/`, which stays out of git because it
  can hold secrets.
- Beads that exist already are not affected. `[review] required = false` in
  `config.toml` turns the gate off.
- The gate keeps an honest agent in step with you. It is not a security
  boundary: an agent with a shell on your machine can write the same files.

## How a run works

```text
plan                     run (repeats until nothing is open)
----                     -----------------------------------
decisions settled        bh status ── ready beads
config.toml (landing)         │
CONTRACTS.md                  ├── bh start NAME -> a worker per bead, in parallel
01-interfaces  ──┐            │        claim, build in Owns: paths, prove, close
02-skeleton      ├─ review    │        with a report that ends in "Left: ..."
NN-components    │            │
NN-integration ──┘  + seed    ├── on each close: bh land NAME
                              │        ownership -> Verify: -> gates -> ratchet
                              │        -> commit | merge | push | pull request
                              │
                              └── queue empty: bh scout -> bh file (continuous)
                                               or bh ship (push, pull request)
```

A bead spec is a markdown file:

```markdown
# store: control plane on sqlite
Owns: `internal/store/`
Deps: 01-interfaces
Verify: `go test -race ./internal/store/...`

Implement the store interface from internal/api/store.go on ...

Prove: two writers creating the same slug (exactly one wins). Break the
uniqueness check once and show the test fails.
```

## Where the work lands

`harness/config.toml` decides, once, for the run, an epic, or one bead.

| You want | Set |
| --- | --- |
| A commit per bead on the checked-out branch (default) | nothing |
| Push after each bead | `[git] land = "push"` |
| A feature branch, one pull request at the end | `[git] base = "feature/x"`, `land = "push"`, `pr = true`; then `bh ship` |
| A pull request per bead | `[git] land = "pr"`, or `Land: pr` in one spec |
| One epic on its own feature branch, pushed | `[epic.x] base = "feature/x"`, `land = "push"`; specs say `Epic: x` |
| Start a bead on finished work that has not landed yet | `[git] after = "close"`, or `After: close` in one spec |
| Each worker in its own worktree and branch | `[git] isolation = "worktree"` |

A bead whose base is not the checked-out branch, or that lands as a pull
request, gets its own worktree under `.worktrees/` automatically.
`harness/bh config NAME` prints what a bead resolves to.

## Workers on other machines

Eight workers are eight builds. They can run on VMs, in containers or on other
computers in place of yours. Ask for it ("run the workers on VMs",
`beads-harness-init`), or write it down:

```toml
[workers]
on = "vm"

[machine.vm]
create = "my-cloud create {machine}"
run = "my-cloud ssh {machine} -- {command}"
destroy = "my-cloud delete {machine} --yes"
agent = "claude -p"
setup = ["scripts/worker-setup.sh"]
max = 3
```

`bh` knows no provider, only these commands. `hosts = [...]` in place of `create`
and `destroy` uses machines that are there already.

- **`bh work NAME`** takes a machine from the pool or makes one, sends the code,
  runs the agent, and brings back its commits and report. Landing stays here; its
  checks can run there (`checks = "machine"`).
- **The machine needs** bash, git and a signed-in agent. It gets no access to your
  repository, its remote or the beads database: everything goes through `run`.
- **Nothing is lost when you close the laptop.** The worker goes on, and the same
  command follows it again.
- **Machines are removed** when every bead has landed, after `bh ship`, and with
  `bh machines clean`. `bh` removes only what it made, and nothing that still holds
  work. If your computer is off, nobody removes them: look at `bh status`.
- **`bh machines try`** proves the settings with one machine before you rely on them.

An agent there can use everything on that machine, its network and its logins
included. Give it only what the work needs. The whole suite (`bh full`) and
the measures always run here. Submodules and Git LFS
files are not sent, so keep beads that need them here (`On: local`).

## Which tests run when

The checks of a bead are paid for at every landing, and landings wait for each
other. So a run has two sets:

| Set | When | Holds |
| --- | --- | --- |
| the spec's `Verify:` | the worker, then the landing | the tests that prove this bead, by name |
| `[gates] check` | every landing, on the merged base | lint, build, the tests of the packages the bead can affect |
| `[gates] full` | `bh full`, in its own worktree, beside the landings | everything |

With `full` empty, which is the default, `check` is the only gate: keep the
whole suite there while it takes a few minutes. When you move it, `bh` does
not let it be forgotten. `bh status` says how many commits landed since it was
green and when it is due. Once it is red, nothing lands until the orchestrator
has fixed or reverted the cause, which `bh full --bisect` finds. `bh ship`
wants it green on the code it ships.

```toml
[gates]
check = ["make lint", "tools/affected.py inputs", "tools/affected.py run -- cargo test {cargo}"]
full = ["make check"]
full_every = 10
timeout = 40      # minutes until a check that hangs has failed
reuse = true      # do not repeat a check that passed on exactly this content

[generated]       # when a merge conflicts only here, run the command, then the checks
paths = ["src/generated/"]
cmd = "make generate"
```

Checks get `$BH_CHANGED` (a file listing the paths the bead changed) and
`$BH_BASE`. The `relevant-tests` skill in
[cgrunewald/skills](https://github.com/cgrunewald/skills) has a script that
turns them into packages for cargo, go and npm or pnpm workspaces, and says how
to design tests that can be selected. `harness/bh times` shows which checks
take the time, and what the workers themselves spent theirs on: it reads the
session logs of Claude Code on this machine, prints only kinds of commands, and
says how much it cannot explain.

## The self-filing loop

With `[loop] continuous = true` the run does not end when the first plan
does. Each time the queue runs dry, the orchestrator runs `bh scout`, which
prints `GOAL.md`, the measures against their targets, and what landed beads
left behind, and files the next beads with `bh file`. It stops when the
goal's "Done when" holds, when the budget (`max_filed`) is spent, or when
only your answers are missing.

```toml
[loop]
continuous = true
max_filed = 30

[measure.conformance]
cmd = "make -s conformance-rate"   # last output line ends in a number
better = "up"
target = 97
ratchet = true                     # bh land refuses a bead that lowers it
```

## Commands

`harness/bh --help` lists them all.

| Command | What |
| --- | --- |
| `bh status` | To land, ready, in progress, waiting for you; a warning when many beads wait behind one. |
| `bh start NAME` | Prepare the bead's workdir, print its worker prompt. |
| `bh work NAME` | Run the bead's worker on a machine and bring its work back. |
| `bh machines [try\|clean]` | The machines `bh` has; prove the settings; remove them. |
| `bh land NAME` | Verify, then commit, merge, push or open a pull request. Safe to run again. |
| `bh block NAME --note Q` | Park a bead on a question; the rest keeps going. |
| `bh review [--wait]` | Open the review page; `--wait` returns when you send your review, and prints it. |
| `bh seed` | Create beads from the accepted specs; adds new specs, and adds or removes dependencies as `Deps:` changed. |
| `bh file NAME ...` | Propose a bead (follow-ups, self-filed work). |
| `bh scout` | What to file next. |
| `bh measure [--record]` | Run the measures. |
| `bh full [--bisect]` | Run the whole suite on the base branch in its own worktree; find the commit that turned it red. |
| `bh times` | Where the checks' time went, and the workers' own, from their session logs. |
| `bh ship [--epic E]` | Push the base branch and open its pull request; with `land = "pr"`, list the beads' pull requests. |
| `bh config [NAME]`, `bh doctor`, `bh journal` | Settings, checks, the run's log. |

Requirements: [beads](https://github.com/gastownhall/beads) (`bd`), git,
Python 3.9 or later, `gh` for pull requests, and an agent that can run
subagents in parallel (Claude Code).

## Contents

| Path | What |
| --- | --- |
| `harness/` | Goes into a project (`./install.sh project DIR`): `bh`, the review page, `config.toml`, `CONTRACTS.md`, `GOAL.md`, `worker.md`, spec templates. |
| `skills/beads-harness` | Start here: install on a machine, which skill to use when, the commands. |
| `skills/beads-harness-bootstrap` | Set up a project. |
| `skills/beads-harness-init` | Choose where workers run: here, VMs, containers, other computers. |
| `skills/beads-harness-plan` | Decisions, landing, contracts, specs with proof, seeding. |
| `skills/beads-harness-run` | The orchestrator loop, resuming, shipping. |
| `skills/beads-harness-worker` | The protocol for one worker. |
| `skills/beads-harness-verify` | Check and land a closed bead. |
| `skills/beads-harness-follow-ups` | Turn gaps into beads or quick fixes. |
| `skills/beads-harness-loop` | Continuous mode: goal, measures, self-filed beads. |

## Lessons built in

- Seams as code: wave 1 writes compiling interfaces, so contracts cannot
  drift the way prose does.
- A walking skeleton in wave 1, so integration gaps show up early.
- Disjoint ownership, checked by `bh doctor` and `bh land`, and one commit per bead.
- A shared path is not a dependency. Two beads that both add to one folder say
  `Shares:` and run together; the second to land is checked with the first
  merged. Chained with `Deps:` they would be a line with one worker.
- Shared manifests and schemas belong to the orchestrator; dependencies are
  resolved before the wave that needs them.
- Product decisions that cross beads are settled before wave 1.
- Every bead's proof is re-run by `bh land`, not trusted, and a bead counts
  for its dependents only after it lands.
- Workers have a time budget. One that runs out lands the best part whole, with
  every check, and leaves the rest as new beads; the beads behind it can start.
- A landing runs the tests its change can affect; the whole suite runs beside
  it, with an owner and a rule for red. Two beads can each pass and fail
  together, so neither replaces the other.
- Landing is one command that stops at the first failure; nobody chains
  commit, merge and push by hand.
- A journal carries decisions between sessions, so a stopped run resumes.
- Work that beads leave behind, and measures short of their target, become
  the next beads.

## Tests

`python3 -m unittest discover -s tests` runs the real `bh`, `bd` and git in
throwaway projects. For one part: `-p test_gates.py`, `-p test_line.py`, `-p test_machines.py` or `-p test_review.py`.

## License

[MIT](LICENSE)
