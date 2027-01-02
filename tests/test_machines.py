"""End-to-end tests of workers on other machines. A folder with its own HOME stands for a machine.

    python3 -m unittest discover -s tests -p test_machines.py
"""
import json, os, pathlib, signal, subprocess, time, unittest

import test_gates, test_review as common

setUpModule, tearDownModule = common.setUpModule, common.tearDownModule

CLOUD = r'''#!/bin/bash
# cloud create|run|destroy NAME [COMMAND]: machines are folders beside this script
here=$(cd "$(dirname "$0")" && pwd); echo "$1 $2" >> "$here/calls"
case $1 in
  create) [ ! -e "$here/no-room" ] || { echo "no room left" >&2; exit 1; }; mkdir "$here/$2" ;;
  destroy) [ ! -e "$here/stuck" ] || { echo "try later" >&2; exit 1; }; rm -r "${here:?}/${2:?}" ;;
  run) [ -d "$here/$2" ] && [ ! -e "$here/down" ] || { echo "no route to $2" >&2; exit 255; }
       cd "$here/$2" && echo "Welcome to $2" && exec env -u BEADS_DIR HOME="$here/$2" bash -c "$3" ;;
esac
'''
# Does what a worker would: reads its bead, writes in its path, commits, reports.
AGENT = r'''set -e
cat > ~/prompt-$$
bd=$(sed -n 's/.*`\([^` ]*bin\/bd\) show.*/\1/p' ~/prompt-$$ | head -1)
bead=$(git branch --show-current); bead=${bead#bead/}
id=$(ls ../beads | head -1)
"$bd" show "$(grep -l "$bead" ../beads/* | head -1 | xargs basename | sed 's/.txt$//')" > ~/spec-$bead
mkdir -p $bead; echo "made on $(basename "$HOME")" > $bead/file; git add -A; git commit -qm "work on $bead"
'''
CLOSE = 'echo more > $bead/second; "$bd" note x "needs: nothing"; "$bd" close x --reason "built $bead. Left: nothing"\n'


class Machines(test_gates.Gates):
    def setUp(self):
        super().setUp()
        self.cloud = self.root.parent / (self.root.name + "-cloud")
        self.cloud.mkdir()
        (self.cloud / "cloud").write_text(CLOUD)
        (self.cloud / "cloud").chmod(0o755)
        self.agent(AGENT + CLOSE)

    def agent(self, text):
        (self.cloud / "agent").write_text(text)

    def machine(self, more="", on="vm"):
        c = self.cloud / "cloud"
        self.config('on = "local" ', f'on = "{on}" ')
        with (self.h / "config.toml").open("a") as f:
            f.write(f'\n[machine.vm]\ncreate = "{c} create {{machine}}"\nrun = "{c} run {{machine}} {{command}}"\n'
                    f'destroy = "{c} destroy {{machine}}"\nagent = "bash {self.cloud}/agent"\n{more}\n')
        self.git("add", "-A"); self.git("commit", "-qm", "setup")

    def bh(self, *args, **kw):
        common.ENV.update(BH_POLL="1", BH_PATIENCE="4")
        return super().bh(*args, **kw)

    def calls(self, what):
        f = self.cloud / "calls"
        return [l.split()[1] for l in (f.read_text() if f.exists() else "").splitlines() if l.startswith(what + " ")]

    def up(self):
        return sorted(p.name for p in self.cloud.iterdir() if p.is_dir())

    def table(self):
        f = self.h / "machines.json"
        return json.loads(f.read_text()) if f.exists() else {}

    def text(self, p):
        return p.stdout + p.stderr


class Life(Machines):
    def test_a_bead_goes_there_and_comes_back_and_the_machine_is_removed(self):
        self.spec("01-a"); self.machine(); self.bh("seed")
        self.assertIn("bh work 01-a", self.bh("start", "01-a").stdout)
        out = self.bh("work", "01-a").stdout
        self.assertIn("built 01-a", out)
        self.assertIn("note: needs: nothing", out)
        m = self.up()[0]
        self.assertTrue(m.startswith("bh-"))
        self.assertIn("Build it.", (self.cloud / m / "spec-01-a").read_text())
        prompt = next((self.cloud / m).glob("prompt-*")).read_text()
        self.assertNotIn(f"{self.root}/", prompt)
        self.bh("land", "01-a")
        self.assertEqual((self.root / "01-a/file").read_text(), f"made on {m}\n")
        self.assertEqual((self.root / "01-a/second").read_text(), "more\n")  # was not committed there
        self.assertEqual((self.up(), self.table()), ([], {}))
        self.assertNotIn("machines.json", self.git("status", "--porcelain"))
        self.assertEqual(self.git("for-each-ref", "refs/bh"), "")

    def test_the_next_bead_uses_the_same_machine_and_gets_what_landed(self):
        self.spec("01-a"); self.spec("02-b", deps="01-a", verify="test -e 01-a/file"); self.machine(); self.bh("seed")
        for n in ("01-a", "02-b"):
            self.bh("work", n); self.bh("land", n)
        self.assertEqual(len(self.calls("create")), 1)

    def test_without_reuse_each_bead_gets_a_new_one(self):
        self.spec("01-a"); self.spec("02-b"); self.machine("reuse = false"); self.bh("seed")
        for n in ("01-a", "02-b"):
            self.bh("work", n)
            self.assertEqual(self.up(), [])
        self.assertEqual(len(set(self.calls("create"))), 2)

    def test_two_at_once_stay_within_max(self):
        for n in ("01-a", "02-b", "03-c"):
            self.spec(n)
        self.machine("max = 2"); self.bh("seed")
        ps = [subprocess.Popen([self.h / "bh", "work", n], cwd=self.root, env=common.ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
              for n in ("01-a", "02-b", "03-c")]
        for p in ps:
            self.assertEqual(p.wait(90), 0, p.stdout.read())
            p.stdout.close()
        self.assertLessEqual(len(self.calls("create")), 2)
        for n in ("01-a", "02-b", "03-c"):
            self.bh("land", n)
        self.assertEqual(self.up(), [])

    def test_hosts_are_used_and_never_removed(self):
        self.spec("01-a"); self.machine()
        (self.cloud / "box1").mkdir(); (self.cloud / "box1" / "mine").write_text("x")
        t = (self.h / "config.toml").read_text()
        keep = [l for l in t.splitlines() if not l.startswith(("create =", "destroy ="))]
        (self.h / "config.toml").write_text("\n".join(keep) + '\nhosts = ["box1"]\n')
        self.bh("seed"); self.bh("work", "01-a"); self.bh("land", "01-a")
        self.assertEqual((self.cloud / "box1" / "mine").read_text(), "x")
        self.assertEqual(list((self.cloud / "box1" / ".bh").iterdir()), [])
        self.assertEqual(self.calls("destroy"), [])


class Trouble(Machines):
    def test_a_worker_that_stops_early_leaves_its_work_and_goes_on_later(self):
        self.agent(AGENT + "echo out of quota; exit 3\n")
        self.spec("01-a"); self.machine(); self.bh("seed")
        p = self.bh("work", "01-a", ok=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("exit 3", self.text(p)); self.assertIn("out of quota", self.text(p))
        self.assertTrue((self.root / ".worktrees/01-a/01-a/file").exists())
        self.agent('test -e 01-a/file && ../harness/bin/bd close x --reason "went on. Left: nothing"\n')
        self.assertIn("went on", self.bh("work", "01-a").stdout)

    def test_a_follower_that_is_killed_does_not_lose_the_worker(self):
        self.agent(AGENT + f"while [ ! -e {self.cloud}/go ]; do sleep 0.2; done\n" + CLOSE)
        self.spec("01-a"); self.machine(); self.bh("seed")
        p = subprocess.Popen([self.h / "bh", "work", "01-a"], cwd=self.root, env=common.ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        self.wait_for(lambda: self.table() and "running" in json.dumps(self.table()))
        os.killpg(p.pid, signal.SIGKILL); p.wait()
        self.assertNotEqual(self.bh("machines", "clean").stdout.find("kept"), -1)
        self.assertNotEqual(self.bh("machines", "remove", self.up()[0], ok=False).returncode, 0)
        self.assertEqual(len(self.up()), 1)
        (self.cloud / "go").touch()
        self.assertIn("built 01-a", self.bh("work", "01-a").stdout)
        self.assertEqual(len(list((self.cloud / self.up()[0]).glob("prompt-*"))), 1)  # one worker, not two

    def wait_for(self, what):
        end = time.time() + 40
        while not what():
            self.assertLess(time.time(), end)
            time.sleep(0.1)

    def test_a_machine_out_of_reach_is_kept_with_its_work(self):
        self.agent(AGENT + f"touch {self.cloud}/down\n" + CLOSE)
        self.spec("01-a"); self.machine(); self.bh("seed")
        p = self.bh("work", "01-a", ok=False)
        self.assertIn("still there", self.text(p))
        self.assertEqual(len(self.up()), 1)
        (self.cloud / "down").unlink()
        self.assertIn("built 01-a", self.bh("work", "01-a").stdout)

    def test_stop(self):
        self.agent(AGENT + "sleep 300 & sleep 300\n")
        self.spec("01-a"); self.machine(); self.bh("seed")
        p = subprocess.Popen([self.h / "bh", "work", "01-a"], cwd=self.root, env=common.ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.wait_for(lambda: self.up() and (self.cloud / self.up()[0] / "spec-01-a").exists())
        self.wait_for(lambda: self.table() and "running" in json.dumps(self.table()))
        self.bh("work", "01-a", "--stop")
        out = p.communicate(timeout=60)[0]
        self.assertEqual(p.returncode, 1, out)
        self.assertEqual([x["beads"] for x in self.table().values()], [[]])

    def test_a_question_parks_the_bead_and_frees_the_machine(self):
        self.agent(AGENT + '../harness/bh block $bead --note "tabs or spaces?"\n')
        self.spec("01-a"); self.machine(); self.bh("seed"); self.bh("work", "01-a")
        out = self.bh("status").stdout
        self.assertIn("tabs or spaces?", out); self.assertIn("machines: idle bh-", out)

    def test_create_that_fails_says_so_and_what_cannot_be_removed_is_remembered(self):
        (self.cloud / "no-room").touch()
        self.spec("01-a"); self.machine(); self.bh("seed")
        p = self.bh("work", "01-a", ok=False)
        self.assertIn("no room left", self.text(p)); self.assertIn("may still exist", self.text(p))
        self.assertEqual([x["state"] for x in self.table().values()], ["failed"])

    def test_remove_that_fails_keeps_the_record(self):
        self.spec("01-a"); self.machine(); self.bh("seed"); self.bh("work", "01-a")
        (self.cloud / "stuck").touch()
        self.assertEqual(self.bh("machines", "clean", ok=False).returncode, 1)
        self.assertIn("try later", self.bh("machines").stdout)
        (self.cloud / "stuck").unlink()
        self.bh("machines", "clean")
        self.assertEqual((self.up(), self.table()), ([], {}))

    def test_setup_that_fails_shows_why(self):
        self.spec("01-a"); self.machine('setup = ["echo no such compiler; false"]'); self.bh("seed")
        self.assertIn("no such compiler", self.text(self.bh("work", "01-a", ok=False)))


class Checks(Machines):
    WHERE = "basename $HOME; cat $BH_CHANGED; git cat-file -e $BH_BASE; test -e 01-a/file"

    def test_checks_run_there_and_their_result_counts(self):
        self.gates(f'check = ["{self.WHERE}", "test ! -e 01-a/bad"]')
        self.spec("01-a", verify=self.WHERE); self.machine('checks = "machine"'); self.bh("seed")
        self.bh("work", "01-a")
        m = self.up()[0]
        bad = self.root / ".worktrees/01-a/01-a/bad"
        bad.write_text("x")
        self.assertIn("gates fail", self.text(self.bh("land", "01-a", ok=False)))
        self.assertEqual(self.up(), [m])
        bad.unlink()
        self.git("rm", "-q", "--cached", "01-a/bad", cwd=bad.parent.parent)
        self.bh("land", "01-a")
        for c in self.checks("01-a")[:2]:
            self.assertEqual((c["exit"], set(c["output"].split()) - {"01-a/bad"}), (0, {m, "01-a/file", "01-a/second"}))
        self.assertEqual(self.up(), [])

    def test_a_lost_connection_is_not_a_pass(self):
        self.spec("01-a", verify=f"touch {self.cloud}/down; kill -9 $(ps -o ppid= -p $(ps -o ppid= -p $PPID))")
        self.machine('checks = "machine"'); self.bh("seed"); self.bh("work", "01-a")
        self.assertNotEqual(self.bh("land", "01-a", ok=False).returncode, 0)

    def test_a_check_that_hangs_is_stopped(self):
        self.config("timeout = 0             # minutes until a check", "timeout = 0.03  # minutes until a check")
        self.spec("01-a", verify="sleep 200"); self.machine('checks = "machine"'); self.bh("seed"); self.bh("work", "01-a")
        begun = time.time()
        self.assertIn("did not finish", self.text(self.bh("land", "01-a", ok=False)))
        self.assertLess(time.time() - begun, 60)


class Try(Machines):
    def test_try_proves_and_removes(self):
        self.agent("cat >/dev/null; echo Ready.\n"); self.machine('setup = ["test -e harness/bh"]')
        out = self.bh("machines", "try", "vm").stdout
        self.assertEqual(out.count("ok      "), 5, out)
        self.assertEqual((self.up(), self.table()), ([], {}))

    def test_try_names_what_fails_and_removes(self):
        self.agent("echo not signed in; exit 1\n"); self.machine()
        p = self.bh("machines", "try", ok=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("not signed in", p.stdout)
        self.assertEqual(self.up(), [])

    def test_doctor_checks_the_settings(self):
        self.machine('checks = "there"\nsized = 3')
        p = self.bh("doctor", ok=False)
        self.assertIn("checks must be", p.stdout); self.assertIn("no setting `sized`", p.stdout)


if __name__ == "__main__":
    unittest.main()
