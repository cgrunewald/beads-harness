"""End-to-end tests of the gates: what a check is told, reuse, the time limit, the whole suite.

    python3 -m unittest discover -s tests -p test_gates.py
"""
import json, subprocess, unittest

import test_review as common

setUpModule, tearDownModule = common.setUpModule, common.tearDownModule


class Gates(common.Project):
    def setUp(self):
        super().setUp()
        self.config("required = true", "required = false")

    def gates(self, text):
        self.config("check = []", text)

    def worktrees(self):
        self.config('isolation = "auto"', 'isolation = "worktree"')
        self.git("add", "-A")
        self.git("commit", "-qm", "setup")

    def git(self, *args, cwd=None):
        return common.sh("git", *args, cwd=cwd or self.root).stdout.strip()

    def build(self, name, files, ok=True, **land):
        """Writes a bead's files where its worker would, and lands it."""
        self.bh("seed")
        self.bh("start", name)
        wd = self.root / ".worktrees" / name
        wd = wd if wd.exists() else self.root
        for path, text in files.items():
            (wd / path).parent.mkdir(parents=True, exist_ok=True)
            (wd / path).write_text(text)
        return self.land(name, ok=ok)

    def land(self, name, *args, ok=True):
        closed = name in getattr(self, "closed", set())
        self.closed = getattr(self, "closed", set()) | {name}
        return self.bh("land", name, *([] if closed else ["--close", "done. Left: nothing"]), *args, ok=ok)

    def checks(self, name):
        last = sorted((self.h / "evidence" / name).glob("2*.json"))[-1]
        return [c for c in json.loads(last.read_text())["checks"] if c["kind"] != "ownership"]


class Told(Gates):
    def test_checks_see_only_this_beads_files_in_a_shared_checkout(self):
        self.gates('check = ["cat $BH_CHANGED; git rev-parse -q --verify $BH_BASE >/dev/null"]')
        self.spec("01-a"); self.spec("02-b")
        self.bh("seed")
        (self.root / "02-b").mkdir()
        (self.root / "02-b" / "other").write_text("x")
        self.build("01-a", {"01-a/mine": "x"})
        self.assertEqual(self.checks("01-a")[-1]["output"].split(), ["01-a/mine"])

    def test_checks_on_the_merged_base_see_the_beads_files(self):
        self.gates('check = ["cat $BH_CHANGED; test $BH_BASE = $(git rev-parse HEAD)"]')
        self.spec("01-a")
        self.worktrees()
        self.build("01-a", {"01-a/mine": "x"})
        self.assertEqual(self.checks("01-a")[-1]["output"].split(), ["01-a/mine"])


class Reuse(Gates):
    COUNT = "echo run >> $BH_ROOT/../$BH_BEAD.count"

    def runs(self, name):
        f = self.root.parent / f"{name}.count"
        n = len(f.read_text().splitlines()) if f.exists() else 0
        f.unlink(missing_ok=True)
        return n

    def test_by_default_every_check_runs_every_time(self):
        self.gates(f'check = ["{self.COUNT}"]')
        self.spec("01-a", verify=self.COUNT)
        self.build("01-a", {"01-a/f": "x"})
        self.assertEqual(self.runs("01-a"), 2)

    def test_reuse_runs_one_check_once_per_content(self):
        self.gates(f'check = ["{self.COUNT}"]')
        self.config("reuse = false", "reuse = true")
        self.spec("02-c", verify=self.COUNT)
        self.worktrees()
        self.bh("seed"); self.bh("start", "02-c")
        f = self.root / ".worktrees" / "02-c" / "02-c" / "f"
        f.parent.mkdir()
        f.write_text("x")
        self.bh("verify", "02-c"); self.bh("verify", "02-c")
        self.assertEqual(self.runs("02-c"), 1)
        f.write_text("y")
        self.land("02-c")  # its Verify:, and the gate on a merge with the same content
        self.assertEqual(self.runs("02-c"), 1)
        self.assertTrue(self.checks("02-c")[-1]["reused"])

    def test_a_failure_is_never_reused(self):
        self.config("reuse = false", "reuse = true")
        self.spec("03-d", verify=self.COUNT + "; false")
        self.build("03-d", {"03-d/f": "x"}, ok=False)
        self.land("03-d", ok=False)
        self.assertEqual(self.runs("03-d"), 2)

    def test_content_that_moved_on_the_base_is_checked_again(self):
        self.gates(f'check = ["{self.COUNT}"]')
        self.config("reuse = false", "reuse = true")
        self.spec("04-e", verify=self.COUNT)
        self.worktrees()
        self.bh("seed"); self.bh("start", "04-e")
        (self.root / "elsewhere").write_text("x")
        self.git("add", "elsewhere"); self.git("commit", "-qm", "base moved")
        self.build_in("04-e")
        self.land("04-e")
        self.assertEqual(self.runs("04-e"), 2)

    def build_in(self, name):
        d = self.root / ".worktrees" / name / name
        d.mkdir()
        (d / "f").write_text("x")


class Limit(Gates):
    def test_a_check_that_hangs_is_stopped_with_its_children_and_has_failed(self):
        self.gates('check = ["sleep 600 & echo $! > $BH_ROOT/../child; wait"]')
        self.config("timeout = 0", "timeout = 0.02")
        self.spec("01-a")
        self.bh("seed"); self.bh("start", "01-a")
        p = subprocess.run([self.h / "bh", "land", "01-a", "--close", "done"], cwd=self.root, env=common.ENV, timeout=120,
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.checks("01-a")[-1]["exit"], 124)
        self.assertIn("did not pass", self.checks("01-a")[-1]["output"])
        child = int((self.root.parent / "child").read_text())
        self.assertNotIn("sleep", subprocess.run(["ps", "-o", "command=", "-p", str(child)], capture_output=True, text=True).stdout)


class Whole(Gates):
    """A suite that fails once two beads, each fine alone, are both there."""
    def setUp(self):
        super().setUp()
        self.config("full = []", 'full = ["test ! -e 01-a/f || test ! -e 02-b/f"]')
        self.config("full_every = 10", "full_every = 2")
        for n in ("01-a", "02-b", "03-c"):
            self.spec(n)

    def test_it_says_when_it_did_not_run_and_when_it_is_due(self):
        self.assertIn("NOT RUN yet", self.bh("status").stdout)
        self.assertIn("green on main", self.bh("full").stdout)
        self.assertNotIn("due", self.build("01-a", {"01-a/f": "x"}).stdout)
        self.assertIn("2 commits since. It is due", self.build("03-c", {"03-c/f": "x"}).stdout)
        self.assertIn("green on main", self.bh("full").stdout)
        self.assertIn("already", self.bh("full").stdout)

    def test_red_names_the_commits_stops_landings_and_is_bisected(self):
        self.bh("full")
        self.build("01-a", {"01-a/f": "x"}); self.build("02-b", {"02-b/f": "x"})
        p = self.bh("full", ok=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("02-b: title", p.stdout)
        p = self.build("03-c", {"03-c/f": "x"}, ok=False)
        self.assertIn("red on main", p.stderr)
        self.assertIn("RED", self.bh("status").stdout)
        self.assertRegex(self.bh("full", "--bisect").stdout, r"first commit where .* fails: \w+ 02-b: title")
        self.assertRegex(self.bh("full", "--bisect", "--cmd", "test ! -e 01-a/f").stdout, r"fails: \w+ 01-a: title")
        (self.root / "02-b" / "f").unlink()
        self.git("add", "-A"); self.git("commit", "-qm", "fix")
        self.assertIn("red on main", self.land("03-c", ok=False).stderr)
        self.land("03-c", "--while-red", "the fix is in")
        self.bh("full")
        self.assertNotIn("RED", self.bh("status").stdout)

    def test_it_tests_the_commit_and_not_what_a_worker_is_writing(self):
        for n in ("01-a", "02-b"):
            (self.root / n).mkdir()
            (self.root / n / "f").write_text("x")
        self.assertIn("green", self.bh("full").stdout)

    def test_a_red_that_passes_when_repeated_is_not_blamed_on_a_commit(self):
        self.config("test ! -e 01-a/f || test ! -e 02-b/f", "test ! -e $BH_ROOT/../flaky")
        self.bh("full")
        self.build("01-a", {"01-a/f": "x"})
        flag = self.root.parent / "flaky"
        flag.write_text("")
        self.bh("full", ok=False)
        flag.unlink()
        self.assertIn("load, time or order", self.bh("full", "--bisect", ok=False).stderr)

    def test_ship_wants_it_green_on_this_code(self):
        for n in ("02-b", "03-c"):
            (self.h / "beads" / f"{n}.md").unlink()
        self.build("01-a", {"01-a/f": "x"})
        self.assertIn("NOT RUN", self.bh("ship", ok=False).stderr)
        self.bh("full")
        self.assertIn("no git remote", self.bh("ship", ok=False).stderr)


class Notes(Gates):
    def test_a_worker_leaves_the_gates_to_the_landing_only_when_there_are_any(self):
        self.spec("01-a")
        self.bh("seed")
        self.assertIn("No gate runs at landing", self.bh("start", "01-a").stdout)
        self.gates('check = ["make test"]')
        self.assertIn("Do not run the gates or the whole suite (`make test`)", self.bh("start", "01-a").stdout)

    def test_doctor_points_at_double_runs_and_a_missing_whole_suite(self):
        self.gates('check = ["harness/affected"]')
        self.spec("01-a", verify="harness/affected")
        out = self.bh("doctor", ok=False).stdout
        self.assertIn("is also a gate", out)
        self.assertIn("nothing ever runs the rest", out)

    def test_times_adds_up_the_evidence(self):
        self.spec("01-a", verify="echo hello")
        self.build("01-a", {"01-a/f": "x"})
        self.assertIn("verify: echo hello", self.bh("times").stdout)


if __name__ == "__main__":
    unittest.main()
