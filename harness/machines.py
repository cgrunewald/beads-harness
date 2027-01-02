"""Workers on other machines: make one, send a bead's code to it, run an agent there,
bring the commits and the report back, remove the machine. Used by bh.

A provider is three shell commands in config.toml, [machine.<name>]: `create`, `run`
and `destroy`. Everything travels through the stdin and stdout of `run`, so the
machine needs no access to the repository, its remote, or the beads database.
"""
import base64, contextlib, hashlib, io, json, os, pathlib, re, secrets, shlex, signal, subprocess, sys, tarfile, tempfile, time, types

bh = None            # bh's own functions; bh calls use() first
CHECKS = None        # (machine, bead) while the checks of a bead run on its machine
POLL = int(os.environ.get("BH_POLL", "40"))   # seconds one look at a worker may wait for its end
PATIENCE = int(os.environ.get("BH_PATIENCE", "900"))  # seconds a machine may be out of reach before bh gives up on it
START, END = b"\n@@bh-start@@\n", re.compile(rb"\n@@bh-exit (\d+)@@\n\s*\Z")

DEFAULTS = {"create": "", "run": "", "destroy": "", "hosts": [], "agent": "", "setup": [], "max": 2, "slots": 1,
            "reuse": True, "checks": "here", "timeout": 0, "ready": 300}


def use(names):
    global bh
    bh = types.SimpleNamespace(**names)


class Unreachable(Exception):
    pass


# ---------------------------------------------------------------- settings

def kinds():
    return {k: {**DEFAULTS, **v} for k, v in bh.CFG["machine"].items()}


def kind(name):
    k = kinds().get(name) or bh.die(f"no [machine.{name}] in {bh.REL}/config.toml (have: {', '.join(kinds()) or 'none'})")
    bad = problems(name, k)
    return bh.die("; ".join(bad)) if bad else {**k, "name": name}


def problems(name, k):
    at, out = f"[machine.{name}]", []
    for x in sorted(set(k) - set(DEFAULTS)):
        out.append(f"{at} has no setting `{x}`")
    for x in ("run", "agent"):
        if not k[x]:
            out.append(f"{at} needs `{x}`")
    if k["run"] and not ("{command}" in k["run"] and "{machine}" in k["run"]):
        out.append(f"{at} run needs {{machine}} and {{command}}")
    if bool(k["hosts"]) == bool(k["create"]):
        out.append(f"{at} needs `create` and `destroy`, or `hosts` for machines that stay")
    if bool(k["create"]) != bool(k["destroy"]):
        out.append(f"{at} has only one of `create` and `destroy`")
    for x in ("create", "destroy"):
        if k[x] and "{machine}" not in k[x]:
            out.append(f"{at} {x} needs {{machine}}")
    if k["checks"] not in ("here", "machine"):
        out.append(f"{at} checks must be here or machine")
    if k["max"] < 1 or k["slots"] < 1:
        out.append(f"{at} max and slots must be 1 or more")
    return out


# ---------------------------------------------------------------- the machines bh has

@contextlib.contextmanager
def table():
    """What bh made or uses, by machine. Written back when the block ends."""
    path = bh.HERE / "machines.json"
    with bh.lock("machines"):
        t = json.loads(path.read_text()) if path.exists() else {}
        before = json.dumps(t)
        yield t
        if json.dumps(t) != before:
            bh.exclude(f"/{bh.REL}/machines.json")
            bh.write_json(path, t)


def look():
    with table() as t:
        return t


def update(m, **facts):
    with table() as t:
        t[m].update(facts)
        return t[m]


def job(m, name, **facts):
    with table() as t:
        t[m]["jobs"].setdefault(name, {}).update(facts)
        return t[m]["jobs"][name]


def holds_work(rec):
    return [n for n, j in rec["jobs"].items() if j.get("state") == "running"]


def acquire(name, k):
    """The machine this bead is on, else a free one, else a new one, else wait."""
    told = False
    while True:
        with table() as t:
            mine = [m for m, r in t.items() if name in r["beads"]]
            if mine and t[mine[0]]["state"] == "ready":
                return mine[0]
            if mine:
                raise SystemExit(f"bh: {mine[0]} was being made for {name} and is not ready ({t[mine[0]]['state']}). "
                                 f"`{bh.REL}/bh machines remove {mine[0]}`, then start again.")
            ours = {m: r for m, r in t.items() if r["kind"] == k["name"]}
            for h in k["hosts"]:
                if h not in t:
                    ours[h] = t[h] = {"kind": k["name"], "state": "ready", "beads": [], "jobs": {}, "since": time.time()}
            free = [m for m, r in ours.items() if r["state"] == "ready" and len(r["beads"]) < k["slots"]
                    and (not k["hosts"] or m in k["hosts"])]
            if free:
                m = min(free, key=lambda x: len(ours[x]["beads"]))
                t[m]["beads"].append(name)
                return m
            new = None
            if k["create"] and len(ours) < k["max"]:
                new = machine_name()
                t[new] = {"kind": k["name"], "state": "creating", "beads": [name], "jobs": {}, "since": time.time()}
            elif all(r["state"] == "failed" for r in ours.values()):
                raise SystemExit(f"bh: every machine of [machine.{k['name']}] has failed: {', '.join(ours)}. "
                                 f"`{bh.REL}/bh machines` says why, `{bh.REL}/bh machines clean` removes them.")
        if new:
            create(new, k)
            return new
        if not told:
            print(f"{name} waits for a machine ({len(ours)} of {k['name']} in use)", file=sys.stderr, flush=True)
            told = True
        time.sleep(min(POLL, 5))


def machine_name():
    slug = re.sub(r"[^a-z0-9]+", "-", bh.CFG["project"].lower()).strip("-")[:20] or "run"
    return f"bh-{slug}-{secrets.token_hex(3)}"


def create(m, k):
    print(f"making {m} ...", file=sys.stderr, flush=True)
    try:
        code, out, err = local(fill(k["create"], m), timeout=1800)
        if code:
            raise Unreachable(f"create exited {code}: {tail(err or out)}")
        end = time.time() + k["ready"]
        while True:
            try:
                sh(m, k, "true", timeout=60)
                break
            except Unreachable:
                if time.time() > end:
                    raise
                time.sleep(min(POLL, 3))
    except BaseException as e:
        # It may exist all the same, and cost money.
        update(m, state="failed", beads=[], why=str(e) or type(e).__name__)
        gone = remove(m, quiet=True)
        if isinstance(e, Unreachable):
            bh.die(f"{m} could not be made: {e}\n" + ("It was removed again." if gone else
                   f"It could not be removed either, so it may still exist. `{bh.REL}/bh machines remove {m}` tries again."))
        raise
    update(m, state="ready")


def release(name, m):
    """The bead is done with its machine."""
    with table() as t:
        rec = t.get(m)
        if not rec:
            return
        rec["beads"] = [b for b in rec["beads"] if b != name]
        k, idle = {**DEFAULTS, **bh.CFG["machine"].get(rec["kind"], {})}, not rec["beads"]
        rec["jobs"].pop(name, None)
    if idle and not k["reuse"] and not k["hosts"]:
        remove(m)
        return
    with contextlib.suppress(Unreachable, Failed):
        sh(m, k, f"rm -rf {q(bead_dir(rec, name))}")


def remove(m, force=False, quiet=False):
    """Destroys a machine bh made. Never one that still holds work, and never a host."""
    with table() as t:
        rec = t.get(m) or bh.die(f"bh did not make {m} and does not remove it")
        k = {**DEFAULTS, **bh.CFG["machine"].get(rec["kind"], {})}
        if not force and (rec["beads"] or holds_work(rec)):
            bh.die(f"{m} is in use by {', '.join(rec['beads'] or holds_work(rec))}; its work may not be back yet (--force throws it away)")
        own = m not in k["hosts"] and m.startswith("bh-")
        if own and not k["destroy"]:
            bh.die(f"[machine.{rec['kind']}] has no `destroy` any more, so {m} cannot be removed. Put it back in {bh.REL}/config.toml, "
                   f"or remove the machine yourself and then `{bh.REL}/bh machines forget {m}`.")
        rec["state"] = "removing" if own else rec["state"]
    if own:
        code, out, err = local(fill(k["destroy"], m), timeout=600)
        if code:
            update(m, state="failed", why=f"destroy exited {code}: {tail(err or out)}")
            if not quiet:
                print(f"bh: {m} was not removed: {tail(err or out)}", file=sys.stderr)
            return False
    else:
        with contextlib.suppress(Unreachable, Failed):
            sh(m, k, f"rm -rf {q(base(rec))}" if rec.get("home") else "true")
    with table() as t:
        t.pop(m, None)
    if not quiet:
        print(f"removed {m}" if own else f"cleaned up on {m}")
    return True


def clean(force=False):
    """Removes every machine that no bead is using."""
    ok = True
    for m, rec in look().items():
        if not force and (rec["beads"] or holds_work(rec)):
            print(f"kept {m}: in use by {', '.join(rec['beads'] or holds_work(rec))}")
        else:
            ok = remove(m, force) and ok
    return ok


# ---------------------------------------------------------------- talking to one

q = shlex.quote
base = lambda rec: f"{rec['home']}/.bh/{re.sub(r'[^A-Za-z0-9_.-]', '-', bh.CFG['project'])}-{hashlib.sha256(str(bh.HERE).encode()).hexdigest()[:8]}"
bead_dir = lambda rec, name: f"{base(rec)}/beads/{name}" if rec.get("home") else "/nonexistent"


def tail(data, n=1500):
    return (data.decode("utf-8", "replace") if isinstance(data, bytes) else data).strip()[-n:]


def fill(template, m, command=""):
    return template.replace("{machine}", q(m)).replace("{project}", q(bh.CFG["project"])).replace("{command}", q(command))


def local(cmd, input=None, timeout=300):
    """A provider's command, here. Returns its exit code, stdout and stderr."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(["bash", "-c", cmd], cwd=bh.ROOT, env=bh.ENV, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                             stdout=out, stderr=err, start_new_session=True)
        try:
            p.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            bh.stop_group(p)
            return 124, b"", f"no answer after {timeout} s".encode()
        except BaseException:
            bh.stop_group(p)
            raise
        out.seek(0), err.seek(0)
        return p.returncode, out.read(), err.read()


def remote(script):
    """One word that any login shell hands on unchanged to bash. The marks tell the
    output from a profile's greeting, and a lost connection from a failed command."""
    whole = f"printf '\\n@@bh-start@@\\n'\n(\n{script}\n)\nprintf '\\n@@bh-exit %s@@\\n' $?\n"
    return f"bash -lc 'eval \"$(echo {base64.b64encode(whole.encode()).decode()} | base64 -d)\"'"


def sh(m, k, script, input=None, timeout=300, ok=True):
    """Runs a bash script on the machine. Returns (exit code, stdout)."""
    code, out, err = local(fill(k["run"], m, remote(script)), input, timeout)
    end = END.search(out)
    if START not in out or not end:
        raise Unreachable(f"{m}: {tail(err) or tail(out) or f'run exited {code} without an answer'}")
    got, out = int(end.group(1)), out[out.index(START) + len(START):end.start()]
    if ok and got:
        raise Failed(f"{m}: {tail(err) or tail(out) or f'exit {got}'}")
    return got, out


class Failed(Exception):
    pass


def patiently(fn, *args, **kw):
    """Networks drop and laptops sleep; the worker goes on meanwhile."""
    begun, said = time.time(), False
    while True:
        try:
            return fn(*args, **kw)
        except Unreachable as e:
            if time.time() - begun > PATIENCE:
                raise
            if not said:
                print(f"out of reach, trying again: {e}", file=sys.stderr, flush=True)
                said = True
            time.sleep(min(POLL, 10))


def without_marks(data):
    return re.sub(rb"\n@@bh-(?:start|exit \d+)@@\n", b"", data)


def put(m, k, where, files):
    """Writes {path: text} under `where`. A path in bin/ is made executable."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for path, text in files.items():
            data, info = text.encode(), tarfile.TarInfo(path)
            info.size, info.mode, info.mtime = len(data), 0o755 if "bin/" in path or path.endswith("/bh") else 0o644, int(time.time())
            tar.addfile(info, io.BytesIO(data))
    sh(m, k, f"mkdir -p {q(where)} && tar -xf - -C {q(where)}", buf.getvalue())


def home(m, k):
    rec = look()[m]
    if not rec.get("home"):
        _, out = sh(m, k, 'command -v git >/dev/null || { echo "git is not installed there" >&2; exit 1; }\nprintf %s "$HOME"')
        rec = update(m, home=out.decode())
    return rec


def send_commit(m, k, commit):
    """Gets a commit and its history into the machine's copy of the repository.
    Later ones are sent as the difference to what it has."""
    rec = home(m, k)
    repo, ref = f"{base(rec)}/repo.git", f"refs/bh/{commit}"
    has = [h for h in rec.get("has", []) if bh.git_ok("cat-file", "-e", f"{h}^{{commit}}")]
    if commit in has:
        return repo, ref
    bh.git("update-ref", ref, commit)
    try:
        for known in ([has] if has else []) + [[]]:
            with tempfile.TemporaryDirectory() as tmp:
                f = pathlib.Path(tmp) / "bundle"
                bh.git("bundle", "create", "-q", str(f), ref, *(f"^{h}" for h in known))
                data = f.read_bytes()
            try:
                sh(m, k, f"""set -e
[ -d {q(repo)} ] || git init -q --bare {q(repo)}
f=$(mktemp); trap 'rm -f "$f"' EXIT
cat > "$f"
git -C {q(repo)} fetch -q "$f" {q(f'+{ref}:{ref}')}""", data, timeout=3600)
                break
            except Failed:
                if not known:
                    raise
    finally:
        bh.git("update-ref", "-d", ref)
    with table() as t:
        t[m]["has"] = (t[m].get("has", []) + [commit])[-20:]
    return repo, ref


def harness_files():
    out = {}
    for f in ("CONTRACTS.md", "GOAL.md", "env.sh"):
        if (bh.HERE / f).exists():
            out[f] = (bh.HERE / f).read_text()
    return out


def setup(m, k, src):
    """The project's own commands, once per machine, in a checkout of the project."""
    stamp = bh.digest("\0".join(k["setup"]))
    if not k["setup"] or look()[m].get("setup") == stamp:
        return
    with bh.lock(f"setup-{m}"):
        if look()[m].get("setup") == stamp:
            return
        for cmd in k["setup"]:
            print(f"setup on {m}: {cmd}", file=sys.stderr, flush=True)
            code, out = sh(m, k, f"cd {q(src)} || exit 1\nexec 2>&1 </dev/null\n{cmd}", timeout=3600, ok=False)
            if code:
                raise Failed(f"setup on {m} failed (exit {code}): {cmd}\n{tail(out)}")
        update(m, setup=stamp)


# ---------------------------------------------------------------- a worker there

# The worker has no beads database. These stand in for the few commands its prompt
# uses, and leave what it says in files that bh brings back.
BD = r'''#!/bin/sh
# Stands in for bd on a worker machine.
J=$(cd "$(dirname "$0")/../.." && pwd)
cmd=${1:-}; [ $# -gt 0 ] && shift
case "$cmd" in
  show)
    r=0
    for id in "$@"; do
      case "$id" in -*) continue ;; esac
      if [ -f "$J/beads/$id.txt" ]; then cat "$J/beads/$id.txt"; else echo "bd: only your bead and those it waits for are here, not $id" >&2; r=1; fi
    done
    exit $r ;;
  update)
    case "$*" in *--claim*) echo "claimed" ;; *) echo "bd: here, update only knows --claim" >&2; exit 2 ;; esac ;;
  note)
    [ $# -ge 2 ] || { echo "usage: bd note ID TEXT" >&2; exit 2; }
    shift
    n=$(ls "$J/out" | wc -l | tr -d ' ')
    printf '%s\n' "$*" > "$J/out/note-$n"; echo "noted" ;;
  close)
    reason=
    while [ $# -gt 0 ]; do
      case "$1" in
        --reason|-r) reason=${2:-}; [ $# -gt 1 ] && shift ;;
        --reason=*) reason=${1#--reason=} ;;
      esac
      shift
    done
    [ -n "$reason" ] || { echo "bd: close needs --reason \"<report>\"" >&2; exit 2; }
    printf '%s\n' "$reason" > "$J/out/close"; echo "closed; finish now, your commits are collected when you stop" ;;
  *) echo "bd: on this machine only show, update --claim, note and close work" >&2; exit 2 ;;
esac
'''
BH = r'''#!/bin/sh
# Stands in for bh on a worker machine.
J=$(cd "$(dirname "$0")/.." && pwd)
if [ "${1:-}" = block ]; then
  shift; note=
  while [ $# -gt 0 ]; do
    case "$1" in --note) note=${2:-}; [ $# -gt 1 ] && shift ;; --note=*) note=${1#--note=} ;; esac
    shift
  done
  [ -n "$note" ] || { echo "bh: block needs --note \"<question>\"" >&2; exit 2; }
  printf '%s\n' "$note" > "$J/out/block"; echo "parked; stop now and report"
else
  echo "bh: on this machine only block works; the rest happens where you were started" >&2; exit 2
fi
'''
ALONE = ("\n\nYou run alone on a separate machine. Nobody can answer you while you work, so what your instructions tell you to "
         "ask or tell the orchestrator goes into `bd note` or your report. `bd` and `bh` here are small stand-ins that know only the "
         "commands above. Commit your work on the branch: when you stop, your commits are collected, and this checkout is deleted later.")


def launch(r, name, s, m, k):
    """Puts the bead's branch, prompt and notes on the machine and starts the agent."""
    wd = s["workdir"]
    head = bh.git("rev-parse", "HEAD", cwd=wd)
    repo, ref = send_commit(m, k, head)
    rec = look()[m]
    J = bead_dir(rec, name)
    src = f"{J}/src"
    who = [(x, bh.git("config", x, cwd=wd, check=False)) for x in ("user.name", "user.email")]
    stop(name, m, k)  # one that an earlier, interrupted start may have left
    sh(m, k, f"""set -e
mkdir -p {q(J)}; cd {q(J)}; rm -rf out exit pid log; mkdir out
[ -d src/.git ] || git clone -q --shared --no-checkout {q(repo)} src
cd src
git fetch -q {q(repo)} {q(ref)}
git checkout -q -f -B {q(s['branch'])} FETCH_HEAD
""" + "\n".join(f"git config {x} {q(v)}" for x, v in who if v), timeout=1800)
    setup(m, k, src)
    issue = r.issue(name)
    near = [issue["id"]] + [r.issue(d)["id"] for d in r.deps(name)]
    prompt = bh.prompt(r, name, s, workdir=src, harness=f"{J}/harness", bd=f"{J}/harness/bin/bd",
                       rules=f"This checkout and its branch `{s['branch']}` are yours alone. Commit on it as you go. Never push, never switch branches.")
    files = {f"harness/{f}": t for f, t in harness_files().items()}
    files.update({f"beads/{i}.txt": bh.bd("show", i) + "\n" for i in near})
    files.update({"harness/bin/bd": BD, "harness/bh": BH, "prompt.md": prompt + ALONE + "\n",
                  "job.sh": f"cd {q(src)} || exit 1\n[ ! -f {q(J)}/harness/env.sh ] || . {q(J)}/harness/env.sh\n"
                            f"export PATH={q(J)}/harness/bin:\"$PATH\"\n{k['agent']}\n"})
    put(m, k, J, files)
    # set -m gives the job a process group of its own, so that it can be stopped whole.
    sh(m, k, f"""cd {q(J)} || exit 1
set -m
( trap '' HUP; bash -l job.sh < prompt.md > log 2>&1; echo $? > exit.tmp; mv exit.tmp exit ) < /dev/null > /dev/null 2>&1 &
echo $! > pid""")
    job(m, name, state="running", start=head, at=time.time())
    if issue["status"] == "open":
        bh.bd("update", issue["id"], "--claim")
    bh.journal(name, "working", f"on {m}")


def follow(name, m, k):
    """Waits for the agent to end. Returns its exit code, or why it has none."""
    J = q(bead_dir(look()[m], name))
    begun = look()[m]["jobs"][name]["at"]
    while True:
        _, out = patiently(sh, m, k, f"""cd {J} || {{ echo lost; exit; }}
i=0
while [ ! -e exit ] && kill -0 "$(cat pid)" 2>/dev/null && [ $i -lt {POLL} ]; do sleep 1; i=$((i+1)); done
if [ -e exit ]; then cat exit; elif kill -0 "$(cat pid)" 2>/dev/null; then echo running; else sleep 1; cat exit 2>/dev/null || echo lost; fi""",
                           timeout=POLL + 60)
        state = out.decode().strip()
        if state != "running":
            return state
        if k["timeout"] and time.time() - begun > k["timeout"] * 60:
            stop(name, m, k)
            return f"stopped after {k['timeout']:g} minutes ([machine.{k['name']}] timeout)"


def stop(name, m, k):
    sh(m, k, f"""cd {q(bead_dir(look()[m], name))} || exit 0
p=$(cat pid 2>/dev/null) || exit 0
kill -TERM -- -$p 2>/dev/null; i=0
while kill -0 -- -$p 2>/dev/null && [ $i -lt 10 ]; do sleep 1; i=$((i+1)); done
kill -KILL -- -$p 2>/dev/null; true""")


def collect(r, name, s, m, k):
    """Brings back commits, report, notes and the end of the log. Only then is the work marked as back."""
    rec = look()[m]
    J, start = bead_dir(rec, name), rec["jobs"][name]["start"]
    _, out = patiently(sh, m, k, f"""cd {q(J)}/src || exit 1
if [ -n "$(git status --porcelain)" ]; then
  git add -A >&2 && git commit -q --no-verify -m "Uncommitted work of {name}" >&2 || exit 1
fi
git rev-parse HEAD""")
    head, wd = out.decode().strip(), s["workdir"]
    if head != start:
        _, data = patiently(sh, m, k, f"git -C {q(J)}/src bundle create -q - HEAD ^{start}", timeout=3600)
        with tempfile.TemporaryDirectory() as tmp:
            f = pathlib.Path(tmp) / "bundle"
            f.write_bytes(data)
            bh.git("fetch", "-q", str(f), f"+HEAD:refs/bh/{name}")
    _, data = patiently(sh, m, k, f"cd {q(J)} && tail -c {bh.KEEP_OUTPUT} log > out/log; tar -cf - out")
    said = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for x in tar.getmembers():
            if x.isfile():
                said[pathlib.PurePosixPath(x.name).name] = tar.extractfile(x).read().decode("utf-8", "replace").strip()
    (bh.evidence_dir(name) / "worker.log").write_text(said.get("log", "") + "\n")
    job(m, name, state="back")
    if head != start:
        if not bh.git_ok("merge", "--ff-only", "-q", f"refs/bh/{name}", cwd=wd):
            bh.die(f"{name}: {s['branch']} moved here while its worker ran. The worker's commits are at refs/bh/{name}: merge them in {wd}.")
        bh.git("update-ref", "-d", f"refs/bh/{name}")
    return said


def cmd_work(a):
    """One bead, from a machine to its report. Safe to run again: it picks up a worker that is still running."""
    r = bh.Run()
    name, s = a.name, bh.settings(r.spec(a.name))
    if s["on"] == "local":
        bh.die(f"{name} works here, not on a machine: `{bh.REL}/bh start {name}` prints its worker's prompt")
    k = kind(s["on"])
    at = next((m for m, x in look().items() if name in x["beads"]), None)
    running = at and look()[at]["jobs"].get(name, {}).get("state") == "running"
    if a.stop:
        if not running:
            bh.die(f"no worker of {name} is running")
        stop(name, at, k)
        print(f"stopped the worker of {name}; `{bh.REL}/bh work {name}` collects what it did" )
        return
    with only_one(name):
        if running:
            m = at
            print(f"{name} is running on {m} already; following it", file=sys.stderr, flush=True)
        else:
            s = bh.prepare(r, name)
            if bh.git("status", "--porcelain", cwd=s["workdir"]):
                bh.die(f"{s['workdir']} has changes that are not committed, and the machine would not get them. Commit them on {s['branch']} first.")
            m = acquire(name, k)
            print(f"{name} on {m}", file=sys.stderr, flush=True)
            try:
                patiently(launch, r, name, s, m, k)
            except (Unreachable, Failed) as e:
                release(name, m)
                update_if(m, state="failed", why=tail(str(e), 300))
                bh.die(f"{name} did not start: {e}\n{m} is not used again. `{bh.REL}/bh machines clean` removes it.")
        try:
            code = follow(name, m, k)
            said = collect(r, name, s, m, k)
        except (Unreachable, Failed) as e:
            bh.die(f"{name}: lost touch with {m}: {e}\nIts work is still there, so the machine is kept. `{bh.REL}/bh work {name}` tries again.")
    issue = r.issue(name)
    for key in sorted(x for x in said if x.startswith("note-")):
        bh.bd("note", issue["id"], said[key])
        print(f"note: {said[key]}")
    log = bh.evidence_dir(name) / "worker.log"
    if said.get("block"):
        release(name, m)
        bh.cmd_block(types.SimpleNamespace(name=name, note=said["block"]))
        return
    if said.get("close"):
        bh.bd("close", issue["id"], "--reason", said["close"])
        bh.journal(name, "closed by its worker", f"on {m}")
        if k["checks"] != "machine":
            release(name, m)
        print(f"{said['close']}\n\n{name} is closed. Land it: {bh.REL}/bh land {name}   (the worker's output: {log})")
        return
    release(name, m)
    print(tail(said.get("log", ""), 3000))
    bh.die(f"{name}: its worker ended ({'exit ' + code if code.isdigit() else code}) without closing the bead. "
           f"What it committed is in {s['workdir']}, its output in {log}. `{bh.REL}/bh work {name}` goes on from there.")


def update_if(m, **facts):
    with table() as t:
        if m in t:
            t[m].update(facts)


@contextlib.contextmanager
def only_one(name):
    import fcntl
    with open(bh.evidence_dir() / f".work-{name}.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            bh.die(f"another `bh work {name}` is following it")
        yield


# ---------------------------------------------------------------- checks there

@contextlib.contextmanager
def checks_of(name, s, done=True):
    """Within this block, the bead's checks run on its machine when its settings say so."""
    global CHECKS
    k = kind(s["on"]) if s["on"] != "local" else None
    if not k or k["checks"] != "machine":
        yield
        return
    had = any(name in x["beads"] for x in look().values())
    m = acquire(name, k)
    CHECKS = (m, k)
    bh.Attempt.note(machine=m)
    try:
        yield
    except BaseException:
        if not had:
            release(name, m)
        raise
    finally:
        CHECKS = None
    if done or not had:
        release(name, m)


def check_command(cmd, cwd, bead, env, minutes):
    """The local command that runs one check on the machine, on exactly the content of `cwd`."""
    m, k = CHECKS
    tree = bh.content_of(cwd) or bh.die(f"cannot read the content of {cwd}")
    commit = bh.git("commit-tree", tree, "-p", "HEAD", "-m", f"what is checked for {bead}", cwd=cwd)
    try:
        repo, ref = patiently(send_commit, m, k, commit)
        b = base(look()[m])
        src = f"{b}/check"
        files = {f: t for f, t in harness_files().items() if f == "env.sh"}
        files["changed.txt"] = pathlib.Path(env["BH_CHANGED"]).read_text() if env.get("BH_CHANGED") else ""
        patiently(put, m, k, f"{b}/check-in", files)
        # Ignored files stay: they are the build cache.
        patiently(sh, m, k, f"""set -e
[ -d {q(src)}/.git ] || git clone -q --shared --no-checkout {q(repo)} {q(src)}
cd {q(src)}
git fetch -q {q(repo)} {q(ref)}
git checkout -q -f --detach FETCH_HEAD
git clean -fdq""", timeout=1800)
        setup(m, k, src)
    except (Unreachable, Failed) as e:
        bh.die(f"the checks of {bead} could not run on {m}: {e}")
    told = {"BH_ROOT": src, "BH_WORKDIR": src, "BH_BEAD": bead or "", "BH_CHANGED": f"{b}/check-in/changed.txt", "BH_BASE": env.get("BH_BASE", "")}
    inner = "\n".join([f"export {x}={q(v)}" for x, v in told.items()]
                      + [f"[ ! -f {q(b)}/check-in/env.sh ] || . {q(b)}/check-in/env.sh", f"cd {q(src)} || exit 1", cmd])
    late = f"{b}/check-in/late"
    watch = f"( sleep {minutes * 60:g}; touch {q(late)}; kill -TERM -- -$p; sleep 5; kill -KILL -- -$p ) > /dev/null 2>&1 &\nw=$!" if minutes else "w="
    # What the command leaves running is stopped: it would hold the connection open.
    return fill(k["run"], m, remote(f"""exec 2> /dev/null < /dev/null  # bash's own notices about jobs
rm -f {q(late)}
set -m
bash -c {q(inner)} 2>&1 &
p=$!
{watch}
wait $p; c=$?
[ -z "$w" ] || kill -KILL -- -$w 2>/dev/null
kill -KILL -- -$p 2>/dev/null
[ ! -e {q(late)} ] || c=124
exit $c"""))


def check_result(output):
    """The exit code a check had there, and its output without the marks."""
    end = END.search(output)
    text = output[output.index(START) + len(START):] if START in output else output
    if not end:
        return 255, text + b"\nbh: the connection ended before the check did, so it did not pass.\n"
    return int(end.group(1)), END.sub(b"\n", text)


# ---------------------------------------------------------------- bh machines

def line():
    """One line for bh status, or nothing."""
    t = look()
    if not t:
        return ""
    old = [m for m, x in t.items() if time.time() - x["since"] > 86400 and m.startswith("bh-")]
    busy = [f"{m} ({', '.join(x['beads'])})" for m, x in t.items() if x["beads"]]
    idle = [m + (" FAILED" if x["state"] == "failed" else "") for m, x in t.items() if not x["beads"]]
    return ("machines: " + " · ".join(x for x in (f"busy {', '.join(busy)}" if busy else "", f"idle {', '.join(idle)}" if idle else "") if x)
            + (f" · up for more than a day: {', '.join(old)}" if old else "") + f"   ({bh.REL}/bh machines)")


def cmd_machines(a):
    if a.what == "try":
        return attempt(a.name or bh.CFG["workers"]["on"], a.keep)
    if a.what == "clean":
        sys.exit(0 if clean(a.force) else 1)
    if a.what in ("remove", "forget"):
        m = a.name or bh.die(f"which one? `{bh.REL}/bh machines` lists them")
        if a.what == "remove":
            sys.exit(0 if remove(m, a.force) else 1)
        with table() as t:
            t.pop(m, None) or bh.die(f"no machine {m}")
        print(f"forgot {m}. If it still exists, it is yours to remove.")
        return
    t = look()
    for m, x in t.items():
        print(f"{m}  {x['kind']}  {x['state']}  {(time.time() - x['since']) / 3600:.1f} h  {', '.join(x['beads']) or 'idle'}"
              + (f"\n    {x['why']}" if x["state"] == "failed" and x.get("why") else ""))
    if not t:
        print("no machines")


def attempt(name, keep):
    """Proves the settings with one machine: made, reached, used, removed."""
    if name == "local":
        bh.die(f"[workers] on is local. Which one? `{bh.REL}/bh machines try NAME`")
    k, m, good = kind(name), None, False

    def step(what, fn):
        begun = time.time()
        try:
            note = fn()
        except (Unreachable, Failed) as e:
            print(f"FAILED  {what}: {e}")
            raise
        print(f"ok      {what}  ({time.time() - begun:.0f} s){'  ' + note if note else ''}", flush=True)

    def reach():
        nonlocal m
        m = acquire("(try)", k)
        return m

    def exact():
        data = bytes(range(256)) * 400
        _, out = sh(m, k, "cat", data)
        if out != data:
            raise Failed("what `run` was given on stdin did not come back unchanged on stdout (a terminal option such as -t?)")
        if sh(m, k, "exit 7", ok=False)[0] != 7:
            raise Failed("exit codes get lost")

    def code():
        repo, ref = send_commit(m, k, bh.git("rev-parse", "HEAD"))
        sh(m, k, f"rm -rf {q(src())}; git clone -q --shared --no-checkout {q(repo)} {q(src())} && cd {q(src())} && git fetch -q {q(repo)} {q(ref)} "
                 f"&& git checkout -q -f --detach FETCH_HEAD", timeout=1800)

    def agent():
        env = f"{bead_dir(look()[m], '(try)')}"
        put(m, k, env, {"env.sh": harness_files().get("env.sh", "")})
        got, out = sh(m, k, f"cd {q(src())} && . {q(env)}/env.sh\nprintf 'Reply with the single word: ready' | ( {k['agent']} ) 2>&1", timeout=300, ok=False)
        if got or b"ready" not in out.lower():
            raise Failed(f"`{k['agent']}` exited {got}: {tail(out)}")

    src = lambda: f"{bead_dir(home(m, k), '(try)')}/src"
    try:
        step("a machine, made and reached" if k["create"] else "a host, reached", reach)
        step("data and exit codes pass through `run`", exact)
        step("the project's code arrives", code)
        if k["setup"]:
            step("setup", lambda: setup(m, k, src()))
        step("the agent answers", agent)
        good = True
    except (Unreachable, Failed):
        pass
    finally:
        if m and keep:
            release("(try)", m)
            print(f"kept {m}")
        elif m:
            with table() as t:
                t[m]["beads"] = [b for b in t[m]["beads"] if b != "(try)"]
                idle = not t[m]["beads"]
            good = (remove(m) if idle else True) and good
    sys.exit(0 if good else 1)
