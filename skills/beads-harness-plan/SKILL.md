---
name: beads-harness-plan
description: Use after beads-harness-bootstrap, when you turn a design or a goal into a bead graph for parallel workers ("bead this out", "split this into beads", "plan the waves", "write the bead specs"). Settles the product decisions and where the work lands (base branch, push or pull request, epics on feature branches, in harness/config.toml), writes CONTRACTS.md, the interface and walking-skeleton beads, one spec per unit of work with ownership and proof, resolves shared dependencies, and has the person accept each bead on the review page before it is created.
---

# Plan the bead graph

The quality of the specs decides the quality of the result. Plan before any
worker starts.

## 1. Settle the decisions that cross beads

List every product and design decision that changes a concept more than one
bead touches (tenancy and visibility, the storage of a shared entity, the
API style, the auth model). Ask the person to settle each before wave 1.
A decision changed after several beads built on it is a refactor across all
of them.

## 2. Settle where the work lands

Ask the person once, then write it in `harness/config.toml`. The
`beads-harness` skill, section 4, maps what they say to the exact lines and
lists every key; check the result with `harness/bh config NAME`:

- the branch beads work against (`[git] base`; a feature branch is created
  on first use);
- what landing does: commit only, push after each bead, or a pull request
  per bead (`land`);
- how the run ships: nothing more, or one pull request from the base branch
  (`pr = true`, `into`);
- whether part of the work is an epic on its own feature branch
  (`[epic.<name>]`, and `Epic: <name>` in those specs);
- what must pass before any bead lands (`[gates] check`) and what runs beside
  the landings (`[gates] full`): section 2a; and the commit trailer the
  project uses.

Use `isolation = "worktree"` when workers would fight over one checkout:
a build directory with a lock, generated files, tests that need a clean
tree. Then every bead gets its own worktree and branch.

## 2a. Settle what is tested when

Time the whole suite once, build and run apart. Every landing pays for
`[gates] check`, and landings are serial: a 30 minute gate is at most two
landings an hour, however many workers there are.

- Under about 5 minutes: the whole suite is the gate. Put it in `check`, leave
  `full` empty, and stop here.
- Longer: first look at the tests. A few large ones usually hold most of the
  time: file a bead that splits them or makes them cheaper.
- Still longer: `check` is lint, build and the tests of the packages a bead can
  affect, each language with its own selection (`cargo ... -p`, Go's cache,
  `turbo --affected`, `vitest --changed`), and only the languages the bead
  touches; the whole suite goes in `full`. The `relevant-tests` skill has the
  commands, and a script for what those tools miss. Try the selection on a few
  past commits before you trust it. Never narrow `check` while `full` is empty: then nothing runs
  the rest.
- Set `timeout` to about three times the slowest healthy check, so that a hang
  is a failure and not a quiet hour.
- `reuse = true` when workers have worktrees: a check that passed on exactly
  the same content is not repeated. The price: a pass that a worker got with
  `bh verify` counts at landing.

Tell the person which tests no landing runs, and when they do run.

## 3. Write `harness/CONTRACTS.md`

Fill the template:

- **What we build** and a table of production pieces versus local stand-ins.
- **Layout and ownership**: every path and who owns it. Shared manifests,
  lockfiles and schemas belong to the orchestrator.
- **Conventions**: skills to load, test commands, what workers must not do.
- **Package APIs**: point at the code the interface bead writes. Keep prose
  here short; code holds the contract.
- **Shared protocols**: wire formats, event kinds, error codes, storage
  layout, so two beads agree without talking.
- **Local machine rules**: the hazards from bootstrap.

## 4. Write the specs

Test time is decided here: a bead whose proof is "run everything" makes its
worker and its landing run everything, and the other beads wait.

One file per bead in `harness/beads/NN-name.md`, from the templates. Number
them so every dependency sorts before the beads that need it.

1. `01-interfaces` (from `_interfaces.md`): every seam as compiling code
   with stubs. The compiler then enforces the contracts; prose seams drift.
2. `02-skeleton` (from `_skeleton.md`): the thinnest end-to-end path through
   every layer. Gaps between layers (a missing endpoint, a runtime file
   nothing serves, a process boundary) show up here, not in the last wave.
3. One bead per component. Each spec has:
   - `Owns:` disjoint from every other bead that can run at the same time.
     Shared files go to the orchestrator.
   - `Shares:` a path that this bead and others change at the same time (a
     folder of samples, a registry, a list of routes). Write it in each of
     them. They run together, each in a worktree; the second to land is merged
     with the first, and its `Verify:` runs on both. A few small edits per bead
     merge well; two beads that rewrite the same file do not: make that one bead.
   - `Deps:` only real dependencies (`none` when there are none): this bead
     calls, reads or changes what the other one builds. Never to keep two beads
     off one path: that is `Shares:`. A chain of beads is one worker at a time,
     whatever the number of workers. Fewer dependencies mean wider waves.
   - `Verify:` the exact command that proves it, one per line. `bh land`
     re-runs these, so they must exit non-zero on failure and run from the
     repo root. Name this bead's own tests (a package, a file, a filter),
     aim for under two minutes with a warm build, and never repeat a gate:
     `bh doctor` notes a `Verify:` that is one.
   - Its test inputs. Tests read files the bead owns. A folder that several
     beads add to (samples, fixtures, snapshots) is a hidden dependency: a
     sample one bead adds fails another bead's test. Give each bead its own,
     or declare who reads the folder, and let one bead own the sweep over
     all of it.
   - An expensive sweep (every sample, every size, a full render) goes in
     `full`, with one small representative in the bead's `Verify:`.
   - What to build, with pointers to the code to port or copy ("port
     `x/y.go`"), the exact names it exports, and its limits and error codes.
   - **Prove:** the exact commands, the hard cases (concurrency, conflicts,
     limits, authorization, failure paths), and "break the code once and
     show a test fails".
4. The last bead is `integration` (from `_integration.md`): wire
   everything, an end-to-end demo through the real client, and a negative
   control that breaks the core guarantee and must make the demo fail.
5. A UX pass bead after integration when there is a UI: drive every flow as
   each role in a headless browser, fix what is off, fresh screenshots.

Split along package seams, so that a bead's tests build and run without the
rest. If most beads touch one package that everything builds on, every landing
tests everything: put an interface there in wave 1 and the work behind it.

Size: a bead is one worker's focused session, one package or one UI area.
Split a bead that owns more than two packages or more than one layer.
Every worker is told to fit in `[workers] budget` (hours; 0 is none), so a bead
should fit in half of it: a worker that runs out lands the part worth most and
leaves the rest for another bead. A bead that many others wait for is the first
one to split: put what they need (the interface, the format) in a small bead of
its own, and the rest in a bead that nobody waits for.

## 5. Resolve shared dependencies first

Add every dependency the specs name to the manifests now, install
frontend packages, generate schema code, and check the repo builds. A worker
blocked on a missing lockfile entry waits for you.

## 6. Preflight the risky libraries

For each library or service the design depends on, write a tiny test that
proves it works in this environment (for example: the storage library
against the local fake). A wrong assumption here fails every worker at once.

## 7. Review and create

`harness/bh doctor` (fix every PROBLEM: an overlap that is not in `Shares:`,
unknown dependencies, a bead that waits for one landing on another branch). Then the
person reviews the specs; nothing is created before they accept it:

1. Run `harness/bh review --wait` in the background and tell the person the
   page is open. It returns when they send their review.
2. It prints what was created, what they want changed and why, and what they
   rejected. Edit those specs as asked, run `doctor`, and ask again with the
   same command. Do not bring back a rejected bead in another form.
3. Start the beads that were created; the rest can be reviewed meanwhile.

Never write `harness/reviews.json`, call the page's server, or set
`[review] required = false` yourself: the acceptance is the person's. With
`required = false`, set by them, run `harness/bh seed` instead.

Check with `harness/bh status`. Wave 1 should be several beads
wide. Spec files can be in any order; dependencies added to a
spec later, or taken out of it, are picked up by running `seed` again. Commit the specs, `config.toml`,
`CONTRACTS.md`, `harness/reviews.json`, and `harness/ids.json`.

If the run should keep going past this plan on its own, set up
`beads-harness-loop` now (goal, measures, budget).

Next: `beads-harness-run`.
