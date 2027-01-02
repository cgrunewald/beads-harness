"""End-to-end tests of what keeps a run from becoming one long line: shared paths, stacking on
finished work, stuck-line warnings, the time budget, generated files, links that seed made.

    python3 -m unittest discover -s tests -p test_line.py
"""
import datetime, json, re, subprocess, time, unittest, unittest.mock

import test_gates
import test_review as common

setUpModule, tearDownModule = common.setUpModule, common.tearDownModule


class Line(test_gates.Gates):
    def header(self, name, *lines):
        """Adds header lines under a spec's Deps: line."""
        f = self.h / "beads" / f"{name}.md"
        f.write_text(f.read_text().replace("\nVerify:", "".join(f"\n{l}" for l in lines) + "\nVerify:", 1))

    def wd(self, name):
        return self.root / ".worktrees" / name

    def put(self, name, path, text):
        f = self.wd(name) / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def commit(self, name):
        self.git("add", "-A", cwd=self.wd(name)); self.git("commit", "-qm", "work", cwd=self.wd(name))

    def base(self, path, text=None):
        """Reads a file on the base branch, or commits one."""
        if text is None:
            return self.git("show", f"main:{path}")
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)
        self.git("add", "-A"); self.git("commit", "-qm", "base")

    def close(self, name):
        common.sh("bd", "close", self.ids()[name], "--reason", "done. Left: nothing", cwd=self.root)

    def links(self, name):
        issues = json.loads(common.sh("bd", "list", "--all", "--json", "--limit", "0", cwd=self.root).stdout)
        names = {v: k for k, v in self.ids().items()}
        i = next(i for i in issues if i["id"] == self.ids()[name])
        return {(names.get(d["depends_on_id"], "?"), d["type"]) for d in i.get("dependencies") or []}


LINES = "".join(f"line {n}\n" for n in range(1, 21))


class Shares(Line):
    def two(self, verify="true"):
        for n in ("01-a", "02-b"):
            self.spec(n, verify=verify)
            self.header(n, "Shares: `common/`")
        self.base("common/list", LINES)
        self.bh("seed"); self.bh("start", "01-a"); self.bh("start", "02-b")

    def test_doctor_wants_an_overlap_declared_by_both(self):
        self.spec("01-a", owns="common/"); self.spec("02-b", owns="common/list")
        p = self.bh("doctor", ok=False)
        self.assertEqual(p.returncode, 1)
        self.assertRegex(p.stdout, "PROBLEM: 01-a and 02-b .*common/list")
        self.assertIn("Shares: `common/list`", p.stdout)
        self.assertIn("only if one builds on the other", p.stdout)
        self.header("01-a", "Shares: `common/list`")
        self.assertIn("PROBLEM: 01-a and 02-b", self.bh("doctor", ok=False).stdout)
        self.header("02-b", "Shares: `common/list`")
        self.assertRegex(self.bh("doctor").stdout, "note: 01-a and 02-b share common/list")

    def test_a_filed_bead_can_share(self):
        self.bh("file", "01-a", "--title", "a", "--owns", "01-a/", "--shares", "common/", "--body", "x")
        self.assertIn("owns: 01-a/, common/", self.bh("config", "01-a").stdout)
        self.assertIn("worktree", self.bh("config", "01-a").stdout)

    def test_sharing_works_in_worktrees_only(self):
        self.two()
        self.assertTrue(self.wd("01-a").exists())
        self.config('isolation = "auto"', 'isolation = "shared"')
        self.assertIn("worktree", self.bh("start", "01-a", ok=False).stderr)

    def test_the_worker_is_told(self):
        self.two()
        self.assertRegex(self.bh("start", "01-a").stdout, "Other beads change `common/` too")

    def test_the_second_to_land_keeps_the_first_ones_edit_and_is_checked_on_both(self):
        self.two(verify="cat common/list")
        self.put("01-a", "common/list", LINES.replace("line 2\n", "first\n"))
        self.put("02-b", "common/list", LINES.replace("line 19\n", "second\n"))
        self.land("01-a"); self.land("02-b")
        self.assertIn("first", self.base("common/list")); self.assertIn("second", self.base("common/list"))
        seen = self.checks("02-b")[0]["output"]
        self.assertIn("first", seen); self.assertIn("second", seen)

    def test_a_proof_that_fails_only_with_the_first_bead_there_stops_the_second(self):
        self.two(verify="test $(grep -c extra common/list) -le 1")
        self.put("01-a", "common/list", "extra\n" + LINES)
        self.put("02-b", "common/list", LINES + "extra\n")
        self.land("01-a")
        self.assertIn("verify failed", self.land("02-b", ok=False).stderr)
        self.assertEqual(self.base("common/list").count("extra"), 1)

    def test_a_conflict_stops_the_second_and_touches_nothing(self):
        self.two()
        self.put("01-a", "common/list", "one\n"); self.put("02-b", "common/list", "two\n")
        self.land("01-a")
        p = self.land("02-b", ok=False)
        self.assertRegex(p.stderr, r"conflicts in:\ncommon/list")
        self.assertEqual(self.base("common/list"), "one")
        self.assertEqual((self.wd("02-b") / "common/list").read_text(), "two\n")
        common.sh("git", "merge", "main", cwd=self.wd("02-b"), ok=False)
        self.assertIn("merge is under way", self.land("02-b", ok=False).stderr)
        self.put("02-b", "common/list", "one\ntwo\n"); self.commit("02-b")
        self.land("02-b")
        self.assertEqual(self.base("common/list"), "one\ntwo")

    def test_two_landings_at_once_take_turns(self):
        up = self.root.parent
        self.gates(f'check = ["touch {up}/gate; while [ ! -e {up}/go ]; do sleep 0.1; done"]')
        self.two()
        self.put("01-a", "01-a/f", "x"); self.put("02-b", "02-b/f", "x")
        def landing(name):
            return subprocess.Popen([self.h / "bh", "land", name, "--close", "done"], cwd=self.root, env=common.ENV,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        one = landing("01-a")
        while not (up / "gate").exists() and one.poll() is None:
            time.sleep(0.1)
        two = landing("02-b")
        said = two.stderr.readline()  # it waits, or it has given up, while the first is in its gate
        (up / "go").touch()
        self.assertEqual((one.wait(120), two.wait(120)), (0, 0), said + one.stderr.read() + two.stderr.read())
        one.stderr.close(); two.stderr.close()
        self.assertIn("another landing is running", said)
        self.assertEqual(self.base("01-a/f") + self.base("02-b/f"), "xx")


class Stack(Line):
    """02-b needs 01-a, whose worker is done but which has not landed."""
    def chain(self, after="close"):
        self.config('after = "land" ', f'after = "{after}" ')
        self.spec("01-a"); self.spec("02-b", deps="01-a", verify="cat 01-a/f")
        self.git("add", "-A"); self.git("commit", "-qm", "setup")
        self.bh("seed"); self.bh("start", "01-a")

    def done(self):
        self.put("01-a", "01-a/f", "one\n"); self.put("01-a", "other", "accepted\n"); self.commit("01-a")
        self.put("01-a", "01-a/late", "not committed by its worker\n")
        self.close("01-a")

    def test_by_default_a_closed_dependency_does_not_count(self):
        self.config('isolation = "auto"', 'isolation = "worktree"')
        self.chain("land"); self.done()
        self.assertIn("waits for: 01-a", self.bh("start", "02-b", ok=False).stderr)

    def test_it_starts_on_the_closed_beads_work(self):
        self.chain()
        self.assertIn("waits for: 01-a", self.bh("start", "02-b", ok=False).stderr)
        self.done()
        self.assertRegex(self.bh("status").stdout, r"02-b .*stacked on 01-a, not landed")
        self.assertIn("starts from the work of 01-a", self.bh("start", "02-b").stdout)
        self.assertEqual((self.wd("02-b") / "01-a" / "late").read_text(), "not committed by its worker\n")

    def test_it_lands_only_after_what_it_stands_on(self):
        self.chain(); self.done(); self.bh("start", "02-b")
        self.put("02-b", "02-b/f", "two\n"); self.commit("02-b")
        for how in ([], ["--no-verify"]):
            self.assertIn("stands on 01-a", self.land("02-b", *how, ok=False).stderr)
        self.assertRegex(self.bh("status").stdout, r"02-b .*stacked on 01-a, not landed")
        # The landing asked 01-a for a change: 02-b is checked with it.
        self.put("01-a", "01-a/f", "one, mended\n"); self.commit("01-a")
        self.closed.add("01-a")
        self.land("01-a", "--also", "other")
        self.assertNotIn("stacked", self.bh("status").stdout)
        self.land("02-b")
        self.assertIn("mended", self.checks("02-b")[0]["output"])
        self.assertEqual(self.base("01-a/f") + self.base("02-b/f"), "one, mendedtwo")

    def test_ownership_does_not_blame_it_for_the_work_below(self):
        self.chain(); self.done(); self.bh("start", "02-b")
        self.put("02-b", "02-b/f", "two\n"); self.commit("02-b")
        self.bh("ownership", "02-b")
        self.put("02-b", "stray", "x"); self.put("02-b", "other", "changed here\n"); self.commit("02-b")
        said = self.bh("ownership", "02-b", ok=False).stdout
        self.assertIn(": stray", said); self.assertIn(": other", said)

    def test_it_needs_a_worktree(self):
        self.config('isolation = "auto"', 'isolation = "shared"')
        self.config('after = "land" ', 'after = "close" ')
        self.spec("01-a")
        self.assertIn("needs a worktree", self.bh("config", "01-a", ok=False).stderr)


class Stuck(Line):
    def setUp(self):
        super().setUp()
        self.spec("01-a"); self.spec("02-b", deps="01-a"); self.spec("03-c", deps="02-b"); self.spec("04-d", deps="01-a, 03-c")
        self.bh("seed")

    def claim(self, name):
        common.sh("bd", "update", self.ids()[name], "--claim", cwd=self.root)

    def test_one_bead_with_many_behind_it(self):
        self.assertNotIn("WARNING", self.bh("status").stdout)
        self.claim("01-a")
        out = self.bh("status").stdout
        self.assertIn("01-a: title  (0 h, 3 wait behind it)", out)
        self.assertIn("WARNING: only 01-a is in progress and 3 wait behind it", out)
        self.assertNotIn("has run for", out)

    def test_a_bead_that_runs_too_long_with_others_waiting(self):
        self.claim("01-a")
        self.config("warn_after = 12", "warn_after = 0.0001")
        time.sleep(1)
        self.assertRegex(self.bh("status").stdout, "WARNING: 01-a has run for 0 h and 3 wait behind it")
        self.config("warn_after = 0.0001", "warn_after = 0")
        self.assertNotIn("has run for", self.bh("status").stdout)

    def test_ready_beads_without_a_worker(self):
        self.spec("05-e"); self.bh("seed"); self.claim("01-a")
        self.assertIn("WARNING: 1 ready without a worker: 05-e", self.bh("status").stdout)
        self.claim("05-e")
        self.assertNotIn("WARNING", self.bh("status").stdout)


class Budget(Line):
    def test_a_worker_is_told_its_hours_and_that_no_check_pays_for_them(self):
        self.spec("01-a"); self.bh("seed")
        self.config("budget = 6", "budget = 3")
        said = self.bh("start", "01-a").stdout
        self.assertIn("about 3 hours", said)
        self.assertRegex(said, "no test or check is skipped, loosened or deleted")
        (self.h / "worker.md").write_text("An older prompt for {{BEAD_ID}}.\n")
        self.assertIn("about 3 hours", self.bh("start", "01-a").stdout)
        self.config("budget = 3", "budget = 0")
        self.assertNotIn("hours", self.bh("start", "01-a").stdout)

    def test_a_config_from_before_has_no_budget(self):
        self.spec("01-a"); self.bh("seed")
        (self.h / "config.toml").write_text("[review]\nrequired = false\n")
        said = self.bh("start", "01-a").stdout
        self.assertNotIn("hours", said); self.assertNotIn("{{", said)


class Links(Line):
    def deps(self, name, deps):
        f = self.h / "beads" / f"{name}.md"
        f.write_text(re.sub("(?m)^Deps:.*$", f"Deps: {deps}", f.read_text()))

    def setUp(self):
        super().setUp()
        for n in ("01-a", "02-b", "03-c"):
            self.spec(n)
        self.spec("04-d", deps="01-a, 02-b")
        self.header("04-d", "From: 03-c", "Epic: x")
        self.bh("seed")

    def test_a_dependency_taken_out_of_the_spec_goes(self):
        before = self.links("04-d")
        self.assertIn(("01-a", "blocks"), before)
        self.deps("04-d", "02-b")
        self.assertIn("04-d: no longer waits for 01-a", self.bh("seed").stdout)
        self.assertEqual(before - self.links("04-d"), {("01-a", "blocks")})
        self.assertEqual(self.bh("seed").stdout, "")
        self.deps("04-d", "01-a"); self.bh("seed")  # one added later goes the same way
        self.deps("04-d", "none"); self.bh("seed")
        self.assertEqual({t for _, t in self.links("04-d")}, {"discovered-from", "parent-child"})

    def test_a_link_made_by_hand_stays_and_is_named(self):
        common.sh("bd", "dep", "add", self.ids()["02-b"], self.ids()["03-c"], cwd=self.root)
        self.assertIn("02-b: still waits for 03-c", self.bh("seed").stdout)
        self.assertIn(("03-c", "blocks"), self.links("02-b"))

    def test_a_bead_from_before_bh_kept_count_keeps_its_links(self):
        common.sh("bd", "update", self.ids()["04-d"], "--unset-metadata", "seed_deps", cwd=self.root)
        self.deps("04-d", "02-b")
        self.assertIn("bd dep remove", self.bh("seed").stdout)
        self.assertIn(("01-a", "blocks"), self.links("04-d"))


class Generated(Line):
    """list.txt is made from the files in parts/."""
    MAKE = "mkdir -p gen && ls parts > gen/list && test ! -e parts/broken"

    def setUp(self):
        super().setUp()
        self.config('paths = []  ', 'paths = ["gen/"]  ')
        self.config('cmd = ""  ', f'cmd = "{self.MAKE}"  ')
        for n in ("01-a", "02-b"):
            self.spec(n, verify="test \"$(ls parts)\" = \"$(cat gen/list)\"")
            self.header(n, "Shares: `parts/`, `gen/`, `notes`")
        self.base("parts/0", "")
        self.base("gen/list", "0\n")
        self.bh("seed"); self.bh("start", "01-a"); self.bh("start", "02-b")

    def add(self, name, part, **more):
        self.put(name, f"parts/{part}", "")
        self.put(name, "gen/list", f"0\n{part}\n")
        for path, text in more.items():
            self.put(name, path, text)
        self.commit(name)

    def test_they_are_made_again_and_then_checked(self):
        self.add("01-a", "a"); self.add("02-b", "b")
        self.land("01-a"); self.land("02-b")
        self.assertEqual(self.base("gen/list"), "0\na\nb")
        self.assertEqual([c["kind"] for c in self.checks("02-b")], ["generate", "verify"])

    def test_another_conflict_stops_as_before(self):
        self.add("01-a", "a", notes="one\n"); self.add("02-b", "b", notes="two\n")
        self.land("01-a")
        said = self.land("02-b", ok=False).stderr
        self.assertRegex(said, r"conflicts in:\ngen/list\nnotes")
        self.assertIn("Never mend a generated file by hand", said)
        self.assertEqual(self.git("status", "--porcelain", cwd=self.wd("02-b")), "")
        self.assertEqual((self.wd("02-b") / "gen/list").read_text(), "0\nb\n")

    def test_a_command_that_fails_stops_and_leaves_the_branch_as_it_was(self):
        self.add("01-a", "a"); self.add("02-b", "broken")
        self.land("01-a")
        before = self.git("rev-parse", "HEAD", cwd=self.wd("02-b"))
        self.assertIn("[generated] cmd) failed", self.land("02-b", ok=False).stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.wd("02-b")), before)
        self.assertEqual(self.git("status", "--porcelain", cwd=self.wd("02-b")), "")

    def test_the_worker_is_told_the_command(self):
        self.assertIn("Never mend a generated file by hand (`gen/`)", self.bh("start", "01-a").stdout)


class Sessions(Line):
    """bh times on session logs, made here as Claude Code writes them."""
    def setUp(self):
        super().setUp()
        self.logs = self.root.parent / f"{self.root.name}-logs"
        self.t0 = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=20)

    def log(self, name, *calls, cwd=None, at=""):
        """calls: (tool, input, start, end) in hours since t0."""
        cwd = str(cwd or self.root)
        folder = self.logs / re.sub("[^A-Za-z0-9]", "-", cwd) / at
        folder.mkdir(parents=True, exist_ok=True)
        stamp = lambda h: (self.t0 + datetime.timedelta(hours=h)).isoformat().replace("+00:00", "Z")
        lines = []
        for n, (tool, given, a, b) in enumerate(calls):
            use = {"type": "tool_use", "id": f"{name}-{n}", "name": tool, "input": given}
            lines.append((a, {"cwd": cwd, "timestamp": stamp(a), "message": {"content": [use]}}))
            lines.append((b, {"cwd": cwd, "timestamp": stamp(b), "message": {"content": [{"type": "tool_result", "tool_use_id": use["id"]}]}}))
        text = "".join(json.dumps(l) + "\n" for _, l in sorted(lines, key=lambda x: x[0]))
        (folder / f"{name}.jsonl").write_text(text + "not json\n[]\n")

    def times(self, **env):
        with unittest.mock.patch.dict(common.ENV, {"BH_SESSION_LOGS": str(self.logs), **env}):
            return self.bh("times").stdout

    def hours(self, out, kind):
        return float(re.search(r"(?m)^ *\d+% +([\d.]+) +\d* +" + re.escape(kind) + "$", out).group(1))

    def test_hours_by_kind_across_root_worktrees_and_subagents(self):
        sh = lambda c, a, b, **more: ("Bash", {"command": c, **more}, a, b)
        self.log("main", sh("cd x && FOO=1 cargo +nightly test -p secret-name 2>&1 | tail", 0, 1),
                 sh("git -C /else status", 0.5, 1.5))  # side by side: the second adds half an hour
        self.log("worker", sh("cargo build &", 0, 0, run_in_background=True), sh("until grep -q done log; do sleep 9; done", 0, 2),
                 cwd=self.root / ".worktrees" / "01-a")
        self.log("agent-1", sh("while [ ! -e /x ]; do sleep 5; done", 4, 5), at="main/subagents")
        self.log("other", sh("make world", 0, 9), cwd=f"{self.root}-2")
        out = self.times()
        self.assertIn("3 session logs", out)
        self.assertEqual([self.hours(out, k) for k in ("cargo test", "git status", "cargo build", "waiting, for what is not known")],
                         [1.0, 0.5, 2.0, 1.0])
        self.assertIn("sessions alive at once", out)
        for hidden in ("secret-name", "FOO", "make world", "grep"):
            self.assertNotIn(hidden, out)

    def test_the_projects_own_checks_have_their_name(self):
        self.gates('check = ["tools/all-checks --fast"]')
        self.spec("01-a", verify="tools/prove 01-a")
        self.log("w", ("Bash", {"command": "cd y; tools/all-checks  --fast > log 2>&1"}, 0, 1), ("Bash", {"command": "tools/prove 01-a"}, 1, 3))
        out = self.times()
        self.assertEqual((self.hours(out, "gate: tools/all-checks --fast"), self.hours(out, "a bead's Verify:")), (1.0, 2.0))

    def test_a_log_reached_twice_counts_once_and_silence_is_not_alive(self):
        self.log("w", ("Bash", {"command": "ls"}, 0, 1), ("Bash", {"command": "ls"}, 6, 7))
        link = self.logs.parent / f"{self.logs.name}-link"
        link.symlink_to(self.logs)
        out = self.times(BH_SESSION_LOGS=f"{self.logs}:{link}")
        self.assertIn("1 session logs", out); self.assertIn("2.0 h alive", out)

    def test_without_logs_it_says_so(self):
        self.assertIn("no session logs", self.times(BH_SESSION_LOGS="/nonexistent"))
        self.assertIn("no session logs", self.times(BH_SESSION_LOGS=""))


if __name__ == "__main__":
    unittest.main()
