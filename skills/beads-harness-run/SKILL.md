---
name: beads-harness-run
description: Use when you orchestrate a seeded beads harness ("run the harness", "start the waves", "keep the workers going", "build it with beads", "where are we?", "continue"). Starts one worker per ready bead in parallel with `harness/bh start`, lands each bead with `harness/bh land` as it closes (verify, then commit, push or pull request as configured), keeps CONTRACTS.md and running workers in step when a seam changes, resumes a run after a stop, and ships at the end. Needs beads-harness-plan to have seeded the graph.
---

# Run the harness

You are the orchestrator. You do not build components; you start workers,
land their work, fix seams, and keep the run moving.

If `harness/bh` is missing, the project has an older harness: update it with
`"$(dirname "$(readlink ~/.claude/skills/beads-harness)")/../install.sh" project .`

## Start of every session

1. `harness/bh status` and `harness/bh journal 30`. The journal says what
   earlier sessions landed and decided.
2. A bead listed as in progress with no live worker was cut off (network,
   usage limit, restart). Start it again: `harness/bh start NAME` prints the
   same prompt, and the worker continues from what is on disk. On a machine the
   worker may still be running: `harness/bh work NAME` follows it again.
3. Before the first wave of a run: `harness/bh doctor`, and tell the person
   in one line where beads will land (`harness/bh config NAME` for one of
   them). If they have not said how to ship (push, one pull request, a pull
   request per bead), ask once now and write the answer in
   `harness/config.toml` (`beads-harness` skill, section 4, has the line for
   each answer). Do not ask again. When they change their mind mid-run
   ("make it one PR", "push to main"), edit the config the same way; beads
   already landed stay where they are, and `harness/bh ship` handles the
   branch.

## The loop

1. `harness/bh status`. For every ready bead, `harness/bh start NAME`, then
   start a worker with exactly that output as its prompt, plus a short "key
   facts" paragraph: the deviations in the close reasons of its dependencies
   and anything learned since the spec was written. All ready beads in one
   message, in parallel. When `start` says that the bead works on a machine,
   start no worker: run the `harness/bh work NAME` it prints in the background.
   Put the key facts on the bead first (`bd note`), since its worker reads only that.
2. Workers run in the background. Do not poll them.
3. When a worker reports: `beads-harness-verify` on its bead, which ends in
   `harness/bh land NAME`. A bead counts for its dependents only when it has
   landed, so land promptly. With `[git] after = "close"` dependents start
   before that, stacked on its branch: `status` says on what, and that lands first.
4. After each landing, start what it made ready. Do not wait for the wave.
5. When `harness/bh status` or a landing says the whole suite is due, run
   `harness/bh full` in the background and keep landing meanwhile. See "The
   whole suite".
6. After each wave, tell the person: the first line of `harness/bh status`,
   then one short table of what landed, what you re-ran, what started, and
   any question waiting for them.

Never commit, merge, or push a bead by hand, and never chain those steps in
one shell line: `harness/bh land` stops at the first failure and is safe to
run again.

## The whole suite

Only when `[gates] full` is set. It runs on the base branch in its own
worktree, so it needs no quiet moment. That worktree must be able to run it
from a clean checkout; the first run builds everything, later ones reuse its
build cache. You own it, not a worker:

- **Green:** nothing to do.
- **Red:** landings stop; `bh land` refuses them. Running workers go on.
  1. `harness/bh full --bisect --cmd "<the failing test alone>"`. The narrow
     command makes each step minutes, not an hour.
  2. If it names a commit, give the failure to that bead's worker, or revert
     the commit when a fix takes longer than a few minutes. Two beads that
     each passed can fail together; the one named landed second and need not
     be the one that is wrong.
  3. If the test passes when repeated, its fault is load, time or order. File
     it as a bead; do not rerun until it is green and call that a pass.
  4. Ask why the landing did not run that test. An input nobody declared goes
     in the selection now, or it happens again.
  5. Land the fix with `--while-red "<why>"`, then `harness/bh full`.
- Report it as it is: "green at <commit>, N commits since", never "all tests
  pass" when only the selected ones ran.

If landings queue up or workers wait for the machine, run `harness/bh times`
first. Its first table is the landings, its second what the workers ran
themselves, which is often far more. Then shorten the check at the top of the
list (`relevant-tests` skill); adding workers makes it worse. Never skip, loosen or delete a test for time.

## Keep moving

- Proposed beads wait for the person, the rest of the run does not. When
  `harness/bh status` lists specs waiting for review, run
  `harness/bh review --wait` in the background, tell the person, and keep
  landing and starting accepted beads. It returns their verdicts.

- `harness/bh status` starts with `WARNING:` when the run has become one line: a
  bead that runs too long with others behind it, a single bead with many behind
  it, or ready beads with no worker. Act on it before anything else:
  - Ready beads: start them now.
  - A bead past `[workers] budget`: ask its worker what is whole and proved.
    Have it close the bead with that part and a precise `Left:`, land it, and
    file the rest at once (`harness/bh file`), split so that several can run.
    If the spec's `Verify:` covers a part that was left out, move that line to
    the new bead's spec, and tell the person; do not loosen it. If nothing is
    whole yet, journal why and agree on a next point with the worker.
  - Beads that wait behind it: read why. A dependency that only kept two beads
    off one path becomes `Shares:` in both specs; then `harness/bh seed`.
- A worker's question for the person does not stop the run:
  `harness/bh block NAME --note "<question, options, your recommendation>"`,
  continue with every other bead, and ask at the next report. When they
  answer: `harness/bh unblock NAME --note "<answer>"`.
- A failed landing goes back to its worker with the output (`SendMessage`),
  or `bd reopen <id>` and a new worker. A worker on a machine is gone by then:
  reopen, put the output in a `bd note`, and run `harness/bh work NAME`.
- A merge conflict on landing: the message names the worktree. Have the
  bead's worker merge the base there, re-run its proof, then land again.
  Generated files are never mended by hand: with `[generated] paths` and `cmd`
  set, `bh` makes them again when only they conflict.
- When nothing is ready, in progress, or waiting to land: if
  `config.toml` has `[loop] continuous = true`, use `beads-harness-loop`.
  Otherwise go to Ending.

## When a seam changes

Workers change seams: a name already taken, a field a protocol lacks. When a
report or note names one:

1. Decide it. Update `CONTRACTS.md` (and the interface code) at once.
2. Send it to every running worker it affects (`SendMessage`) and add a note
   to beads that have not started (`bd note "$(harness/bh id NAME)" "..."`).
3. If a landed bead must change: fix it yourself when it is a few lines,
   with that package's tests. Otherwise `harness/bh file` a follow-up.

## Shared files

Only you edit dependency manifests, lockfiles, schemas, and generated code (or a worker whose spec has the
generated paths in `Shares:`, with `[generated] cmd` set).
When a worker asks for a dependency, add it, check the build, and tell the
worker. When a bead needs a file another bead owns (a shared test, a stub),
make the edit yourself or accept the worker's with
`harness/bh land NAME --also PATH`.

## When the person changes the product mid-run

Their ask becomes a proposal like any other, which they accept on the review page:
`harness/bh file NAME --person --title ... --owns ... --verify ... --body -`.
If it changes a concept running beads build on, first stop starting beads
that touch it, make the change across the code yourself in one pass, update
`CONTRACTS.md`, tell the running workers, then continue.

## Ending

1. Every bead landed; `harness/bh full` is green on the last commit (without
   `[gates] full`: `harness/check` or the gates pass); the demo passes
   and its negative control fails as expected.
2. Every process and browser you or a worker started is stopped. Check with
   `ps`; stop by PID.
   `harness/bh machines` lists none that you do not need (`machines clean`).
3. `harness/bh scout`: turn what beads left behind into beads or fixes
   (`beads-harness-follow-ups`), or list it for the person.
4. `harness/bh ship` (or `--epic NAME`): pushes the base branch and, when
   `pr = true`, opens the pull request. With `land = "pr"` it pushes
   nothing and lists each bead's pull request with its state. Then watch the checks
   (`gh pr checks <url> --watch`) and fix failures until they pass: the run
   is not done while CI is red. `harness/bh cleanup` removes finished
   worktrees.
