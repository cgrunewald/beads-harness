# <component>: <what it does>
Owns: `<path>/`
Deps: <NN-name>, <NN-name>
Verify: `<the tests of this package, by name; not the whole suite>`

<What to build, in a few bullets: the API (point at the interface file), the
behavior to port and where it lives today, the limits and error codes.>

Prove: the Verify command, covering <the hard cases: concurrency, conflicts,
limits, authorization, the failure path>, in under <2> minutes. New tests are
small: one reason to fail each, on the smallest input that shows it. They read
only files under Owns:, or say which others. Break the code once and show a test
fails.

<Optional headers, under Deps: `Shares: <path>` (this bead and others may
change it at the same time; write it in each), `Epic: <name>` (uses [epic.<name>] in
config.toml), `Base: <branch>`, `Land: commit|push|pr`, `Priority: 0-4`.
Delete this paragraph.>
