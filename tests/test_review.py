"""End-to-end tests of the review gate, the evidence and the review page.

They run the real harness/bh in throwaway projects with the real bd and git:
    python3 -m unittest discover -s tests -v
"""
import json, os, pathlib, shutil, subprocess, sys, tempfile, time, unittest, urllib.error, urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
ENV = dict(os.environ, BD_NON_INTERACTIVE="1", GIT_TERMINAL_PROMPT="0",
           BEADS_HARNESS_HOME="/nonexistent", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
ENV.pop("BEADS_DIR", None)


def sh(*args, cwd, ok=True, input=None):
    p = subprocess.run([str(a) for a in args], cwd=cwd, env=ENV, capture_output=True, text=True, input=input)
    if ok and p.returncode:
        raise AssertionError(f"{args} exited {p.returncode}\n{p.stdout}\n{p.stderr}")
    return p


def setUpModule():
    global TMP, TEMPLATE
    TMP = tempfile.TemporaryDirectory()
    TEMPLATE = pathlib.Path(TMP.name).resolve() / "template"
    TEMPLATE.mkdir()
    sh("git", "init", "-q", "-b", "main", ".", cwd=TEMPLATE)
    sh(REPO / "install.sh", "project", ".", cwd=TEMPLATE)
    sh("bd", "init", "--prefix", "t", "--non-interactive", "--skip-hooks", "--skip-agents", cwd=TEMPLATE)
    sh("git", "add", "-A", cwd=TEMPLATE)
    sh("git", "commit", "-qm", "init", cwd=TEMPLATE)


def tearDownModule():
    TMP.cleanup()


class Project(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(TMP.name).resolve() / self.id().rsplit(".", 1)[-1]
        shutil.copytree(TEMPLATE, self.root, symlinks=True)
        self.h = self.root / "harness"
        self.token = self.url = None

    def tearDown(self):
        if (self.h / "review.py").exists():
            self.bh("review", "--stop", ok=False)

    def bh(self, *args, ok=True, input=None):
        return sh(self.h / "bh", *args, cwd=self.root, ok=ok, input=input)

    def spec(self, name, deps="none", verify="true", owns=None, body="Build it."):
        text = f"# {name}: title\nOwns: `{owns or name + '/'}`\nDeps: {deps}\nVerify: `{verify}`\n\n{body}\n"
        (self.h / "beads" / f"{name}.md").write_text(text)

    def config(self, old, new):
        path = self.h / "config.toml"
        self.assertIn(old, path.read_text())
        path.write_text(path.read_text().replace(old, new))

    def ids(self):
        f = self.h / "ids.json"
        return json.loads(f.read_text()) if f.exists() else {}

    def serve(self):
        self.bh("review", "--no-open")
        info = json.loads((self.h / "evidence" / "server.json").read_text())
        self.url, self.token = f"http://127.0.0.1:{info['port']}", info["token"]

    def http(self, path, data=None, headers=None):
        h = {"X-Review-Token": self.token, "Content-Type": "application/json"}
        h.update(headers or {})
        req = urllib.request.Request(self.url + path, headers=h,
                                     data=None if data is None else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def state(self):
        code, s = self.http("/api/state?fresh=1")
        self.assertEqual(code, 200, s)
        return {b["name"]: b for b in s["beads"]}

    def judge(self, name, verdict, comment=""):
        code, r = self.http("/api/review", {"name": name, "hash": self.state()[name]["hash"],
                                            "verdict": verdict, "comment": comment})
        self.assertEqual(code, 200, r)

    def finish(self, note=""):
        code, r = self.http("/api/finish", {"note": note})
        self.assertEqual(code, 200, r)
        return r

    def accept_all(self):
        self.serve()
        for n, b in self.state().items():
            if b["state"] == "proposed":
                self.judge(n, "accepted")
        self.finish()


class Gate(Project):
    def test_seed_creates_nothing_unreviewed(self):
        self.spec("01-a")
        p = self.bh("seed", ok=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("01-a", p.stdout + p.stderr)
        self.assertIn("bh review", p.stdout + p.stderr)
        self.assertEqual(self.ids(), {})

    def test_gate_can_be_turned_off(self):
        self.config("required = true", "required = false")
        self.spec("01-a")
        self.bh("seed")
        self.assertIn("01-a", self.ids())

    def test_only_accepted_specs_become_beads(self):
        for n in ("01-a", "02-b", "03-c"):
            self.spec(n)
        self.serve()
        self.judge("01-a", "accepted")
        self.judge("02-b", "rejected", "not needed")
        self.finish()
        self.assertEqual(set(self.ids()), {"01-a"})
        self.assertEqual({n: b["state"] for n, b in self.state().items()},
                         {"01-a": "ready", "02-b": "rejected", "03-c": "proposed"})

    def test_accepted_bead_waits_for_an_unaccepted_dependency(self):
        self.spec("01-a"); self.spec("02-b", deps="01-a")
        self.serve()
        self.judge("02-b", "accepted")
        r = self.finish()
        self.assertEqual(self.ids(), {})
        self.assertIn("01-a", r["output"])

    def test_editing_an_accepted_spec_cancels_the_acceptance(self):
        self.spec("01-a")
        self.serve()
        self.judge("01-a", "accepted")
        self.assertEqual(self.state()["01-a"]["state"], "accepted")
        self.spec("01-a", verify="echo weaker")
        self.assertEqual(self.state()["01-a"]["state"], "proposed")
        self.bh("seed", ok=False)
        self.assertEqual(self.ids(), {})
        _, d = self.http("/api/bead?name=01-a")
        self.assertIn("+Verify: `echo weaker`", d["diff"])

    def test_file_only_proposes_and_counts_against_the_budget(self):
        self.config("max_filed = 20", "max_filed = 1")
        self.bh("file", "05-x", "--title", "x", "--owns", "x/", "--verify", "true", "--body", "do x")
        self.assertTrue((self.h / "beads" / "05-x.md").exists())
        self.assertEqual(self.ids(), {})
        p = self.bh("file", "06-y", "--title", "y", "--owns", "y/", "--body", "do y", ok=False)
        self.assertIn("budget", p.stderr)

    def test_new_dependency_on_a_proposal_does_not_crash_seed(self):
        self.spec("01-a")
        self.accept_all()
        self.spec("02-b"); self.spec("01-a", deps="02-b")
        p = self.bh("seed", ok=False)
        self.assertNotIn("Traceback", p.stderr)

    def test_status_shows_proposals_and_requested_changes(self):
        self.spec("01-a"); self.spec("02-b")
        self.serve()
        self.judge("02-b", "changes", "split this in two")
        out = self.bh("status").stdout
        self.assertIn("01-a", out)
        self.assertIn("split this in two", out)


class Wait(Project):
    def test_wait_returns_what_the_person_said(self):
        self.spec("01-a"); self.spec("02-b")
        self.serve()
        w = subprocess.Popen([str(self.h / "bh"), "review", "--no-open", "--wait"], cwd=self.root, env=ENV,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(1.5)
        self.assertIsNone(w.poll(), "returned before the review was sent")
        self.judge("01-a", "accepted")
        self.judge("02-b", "changes", "cover the conflict case")
        self.finish("looks close")
        out, err = w.communicate(timeout=30)
        self.assertEqual(w.returncode, 0, err)
        for text in ("01-a", "02-b", "cover the conflict case", "looks close"):
            self.assertIn(text, out)

    def test_a_review_sent_before_the_wait_is_not_lost(self):
        self.spec("01-a")
        self.serve()
        self.judge("01-a", "changes", "too big")
        self.finish()
        p = subprocess.run([str(self.h / "bh"), "review", "--no-open", "--wait"], cwd=self.root, env=ENV,
                           capture_output=True, text=True, timeout=30)
        self.assertIn("too big", p.stdout)


class Evidence(Project):
    def close(self, name, reason="built it\nLeft: nothing"):
        sh("bd", "close", self.ids()[name], "--reason", reason, cwd=self.root)

    def attempts(self, name):
        code, d = self.http(f"/api/bead?name={name}")
        self.assertEqual(code, 200, d)
        return d["attempts"]

    def test_landing_keeps_its_proof(self):
        self.spec("01-a", verify="echo proof-output; echo to-stderr >&2")
        self.accept_all()
        (self.root / "01-a").mkdir()
        (self.root / "01-a" / "f.txt").write_text("hi\n")
        self.close("01-a", "worker says fine\nLeft: retry logic")
        self.assertIn("proof-output", self.bh("land", "01-a").stdout)
        a = self.attempts("01-a")[0]
        self.assertEqual(a["result"], "landed")
        self.assertEqual(a["commit"], sh("git", "rev-parse", "HEAD", cwd=self.root).stdout.strip())
        self.assertIn("01-a/f.txt", [f["path"] for f in a["files"]])
        v = [c for c in a["checks"] if c["kind"] == "verify"][0]
        self.assertEqual(v["exit"], 0)
        self.assertIn("proof-output", v["output"]); self.assertIn("to-stderr", v["output"])
        b = self.state()["01-a"]
        self.assertEqual((b["state"], b["left"]), ("landed", "Left: retry logic"))

    def test_refused_landing_is_recorded(self):
        self.spec("01-a", verify="echo broken; exit 3")
        self.accept_all()
        self.close("01-a")
        self.assertNotEqual(self.bh("land", "01-a", ok=False).returncode, 0)
        a = self.attempts("01-a")[0]
        self.assertEqual(a["result"], "refused")
        self.assertEqual([c["exit"] for c in a["checks"] if c["kind"] == "verify"], [3])
        self.assertEqual(self.state()["01-a"]["state"], "to-land")

    def test_skipping_the_checks_is_visible(self):
        self.spec("01-a", verify="false")
        self.accept_all()
        self.close("01-a")
        self.bh("land", "01-a", "--no-verify")
        self.assertTrue(self.attempts("01-a")[0]["no_verify"])

    def test_background_process_does_not_hang_a_check(self):
        self.spec("01-a", verify="sleep 20 & echo started")
        self.accept_all()
        t = time.time()
        self.bh("verify", "01-a")
        self.assertLess(time.time() - t, 15)

    def test_evidence_stays_out_of_git_and_the_decision_goes_in(self):
        self.spec("01-a", verify="echo secret")
        self.accept_all()
        self.close("01-a")
        self.bh("land", "01-a")
        tracked = sh("git", "ls-files", cwd=self.root).stdout
        self.assertIn("harness/reviews.json", tracked)
        self.assertNotIn("harness/evidence", tracked)
        self.assertNotIn("evidence", sh("git", "status", "--porcelain", "-uall", cwd=self.root).stdout)

    def test_worktree_landing_records_its_files(self):
        self.config('isolation = "auto"', 'isolation = "worktree"')
        self.spec("01-a")
        self.accept_all()
        self.bh("start", "01-a")
        wd = self.root / ".worktrees" / "01-a"
        (wd / "01-a").mkdir(); (wd / "01-a" / "f.txt").write_text("hi\n")
        self.close("01-a")
        self.bh("land", "01-a")
        a = self.attempts("01-a")[0]
        self.assertEqual(a["result"], "landed")
        self.assertIn("01-a/f.txt", [f["path"] for f in a["files"]])


class Page(Project):
    def test_requests_need_the_token_and_a_local_host(self):
        self.spec("01-a")
        self.serve()
        self.assertEqual(self.http("/api/state", headers={"X-Review-Token": "wrong"})[0], 403)
        self.assertEqual(self.http("/api/finish", {}, headers={"X-Review-Token": ""})[0], 403)
        self.assertEqual(self.http("/api/state", headers={"Host": "evil.example"})[0], 403)

    def test_stale_page_cannot_accept_a_changed_spec(self):
        self.spec("01-a")
        self.serve()
        old = self.state()["01-a"]["hash"]
        self.spec("01-a", verify="rm -rf x")
        code, _ = self.http("/api/review", {"name": "01-a", "hash": old, "verdict": "accepted"})
        self.assertEqual(code, 409)
        self.assertEqual(self.state()["01-a"]["state"], "proposed")

    def test_person_edits_a_proposal(self):
        self.spec("01-a")
        self.serve()
        b = self.state()["01-a"]
        text = (self.h / "beads" / "01-a.md").read_text().replace("Build it.", "Build it well.")
        self.assertEqual(self.http("/api/edit", {"name": "01-a", "hash": b["hash"], "text": text})[0], 200)
        self.assertIn("Build it well.", (self.h / "beads" / "01-a.md").read_text())
        self.assertEqual(self.http("/api/edit", {"name": "../GOAL", "hash": "", "text": "x"})[0], 404)

    def test_blocked_question_is_answered_from_the_page(self):
        self.spec("01-a")
        self.accept_all()
        self.bh("block", "01-a", "--note", "A or B?")
        b = self.state()["01-a"]
        self.assertEqual(b["state"], "needs-you")
        self.assertIn("A or B?", b["question"])
        self.assertEqual(self.http("/api/unblock", {"name": "01-a", "note": "B"})[0], 200)
        self.assertEqual(self.state()["01-a"]["state"], "ready")

    def test_overlapping_ownership_is_shown_on_both_proposals(self):
        self.spec("01-a", owns="lib/"); self.spec("02-b", owns="lib/x/")
        self.serve()
        s = self.state()
        self.assertTrue(s["01-a"]["problems"] and s["02-b"]["problems"])

    def test_a_verdict_is_marked_once_it_is_sent(self):
        self.spec("01-a"); self.spec("02-b")
        self.serve()
        self.judge("01-a", "changes", "smaller")
        self.assertFalse(self.state()["01-a"]["told"])
        self.finish()
        self.assertTrue(self.state()["01-a"]["told"])
        self.judge("01-a", "changes", "smaller still")
        self.assertFalse(self.state()["01-a"]["told"])

    def test_timeline_keeps_the_order_within_a_minute(self):
        self.spec("01-a")
        self.accept_all()
        self.bh("start", "01-a")
        sh("bd", "close", self.ids()["01-a"], "--reason", "done", cwd=self.root)
        self.bh("land", "01-a")
        self.state()
        _, d = self.http("/api/bead?name=01-a")
        self.assertEqual([e["text"].split()[0].strip(":") for e in d["timeline"]], ["created", "started", "closed", "landed"])

    def test_text_shared_by_many_proposals_is_told_apart(self):
        rules = "Decided for all:\n- sixteenths\n- one tolerance"
        for n in ("01-a", "02-b", "03-c"):
            self.spec(n, body=f"Only {n}.\n\n{rules}")
        self.spec("04-d", body="Alone.")
        self.serve()
        self.state()
        _, d = self.http("/api/bead?name=01-a")
        self.assertEqual(d["own"], "Only 01-a.")
        self.assertEqual(d["shared"], [{"text": rules, "beads": 3}])
        _, d = self.http("/api/bead?name=04-d")
        self.assertEqual((d["own"], d["shared"]), ("Alone.", []))

    def test_beads_say_when_something_last_happened(self):
        self.spec("01-a"); self.spec("02-b")
        self.accept_all()
        self.bh("start", "01-a")
        s = self.state()
        self.assertRegex(s["01-a"]["since"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d$")
        self.assertEqual(s["02-b"]["since"], "")

    def test_waves_follow_the_dependencies(self):
        self.spec("01-a"); self.spec("02-b", deps="01-a"); self.spec("03-c", deps="01-a, 02-b")
        self.serve()
        self.assertEqual([b["wave"] for b in self.state().values()], [1, 2, 3])

    def test_second_review_reuses_the_server_and_stop_ends_it(self):
        self.spec("01-a")
        self.serve()
        first = self.url
        self.serve()
        self.assertEqual(self.url, first)
        self.bh("review", "--stop")
        with self.assertRaises(urllib.error.URLError):
            urllib.request.urlopen(first, timeout=3)


if __name__ == "__main__":
    unittest.main()
