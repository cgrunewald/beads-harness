"""The review page of `bh review`: a local web server, standard library only.

The person accepts, rejects or comments on proposed beads, creates the accepted
ones, and follows progress and evidence. It listens on 127.0.0.1 only. Changing
anything needs the token in the page, because an accepted spec's Verify:
commands get run on this machine.
"""
import datetime, difflib, hashlib, http.server, json, os, pathlib, re, secrets, subprocess, sys, threading, time
import urllib.parse, urllib.request, webbrowser

HERE = pathlib.Path(__file__).resolve().parent
PAGE = HERE / "review.html"
FIRST_PORT = 7717
IDLE = 2 * 3600       # stop when nobody has looked for this long
PR_TTL = 60           # seconds a pull request's state is reused
bh = None             # the running bh script, set by main()


class Refuse(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- what the page shows

def live_run(prs):
    class LiveRun(bh.Run):
        def pr(self, name):
            at, value = prs.get(name, (0, None))
            if value is None or time.time() - at > PR_TTL:
                value = super().pr(name)
                prs[name] = (time.time(), value)
            return value
    return LiveRun()


def attempts(name):
    out = []
    for path in sorted((bh.EVIDENCE / name).glob("2*.json"), reverse=True):
        try:
            a = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if a["result"] == "running" and not running(a["pid"]):
            a["result"] = "stopped"
        out.append(a)
    return out


def running(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def journal():
    """The run's log: (time, bead, what happened), oldest first."""
    text = bh.JOURNAL.read_text() if bh.JOURNAL.exists() else ""
    return [(f"{d}T{t}", who, what) for d, t, who, what in
            re.findall(r"^- (\d{4}-\d\d-\d\d) (\d\d:\d\d) (\S+) (.*)$", text, re.M)]


def blocks(spec):
    """The spec's paragraphs and lists, without its header lines."""
    lines = spec.body.splitlines()
    while lines and (not lines[0].strip() or (re.match(r"^[A-Z][A-Za-z-]*:", lines[0]) and not lines[0].startswith("Prove:"))):
        lines.pop(0)
    return [b.strip("\n") for b in re.split(r"\n\s*\n", "\n".join(lines)) if b.strip()]


def timeline(name, issue):
    out = [{"at": at, "text": what} for at, who, what in journal() if who == name]
    for key, text in (("created_at", "created"), ("closed_at", "closed by its worker")):
        if issue and issue.get(key):
            when = datetime.datetime.fromisoformat(issue[key].replace("Z", "+00:00")).astimezone()
            out.append({"at": when.strftime("%Y-%m-%dT%H:%M"), "text": text})
    # The journal keeps minutes, so events of one minute go in the order they can happen.
    order = {"proposed": 0, "created": 1, "started": 2, "closed": 4, "landed": 5}
    return sorted(out, key=lambda e: (e["at"], order.get(re.split(r"\W", e["text"])[0], 3)))


class Board:
    """The state of the run, read again at most every few seconds."""

    def __init__(self):
        self.lock, self.prs = threading.RLock(), {}
        self.run, self.data, self.at = None, None, 0

    def read(self, fresh=False):
        with self.lock:
            if fresh or not self.data or time.time() - self.at > 3:
                self.data, self.at = self.build(), time.time()
            return self.data

    def build(self):
        bh.CFG.clear()
        bh.CFG.update(bh.load_config())
        bh.CFG["project"] = bh.CFG["project"] or bh.ROOT.name
        sp, ids, reviews, error = bh.specs(), bh.load_ids(), bh.load_reviews(), ""
        run = None
        if ids:
            try:
                run = live_run(self.prs)
                self.run = run
            except SystemExit as e:
                error, run = str(e), self.run  # the last state that could be read
                if run:
                    run.specs = sp
        here = bh.branch_of()
        beads = run.beads() if run else []
        done = {n for n in beads if run.landed(n)}
        found = bh.check_specs(sp, ids, done)
        deps = {n: [d for d in s.deps if d in sp] for n, s in sp.items()}
        for n in beads:
            deps[n] = list(dict.fromkeys(deps[n] + [d for d in run.deps(n) if d in sp]))
        wave = {}

        def depth(n, trail=()):
            if n in trail:
                return 0
            if n not in wave:
                wave[n] = 1 + max([depth(d, trail + (n,)) for d in deps[n]], default=0)
            return wave[n]

        since = {who: at for at, who, _ in journal()}
        out = []
        for n, s in sp.items():
            rec = reviews["beads"].get(n) or {}
            b = {"name": n, "title": s.title, "deps": deps[n], "wave": depth(n), "owns": s.owns, "verify": s.verify,
                 "epic": s.epic, "from": s.one("from"), "self_filed": s.one("filed") == "self", "id": ids.get(n, ""),
                 "hash": bh.digest(s.text), "comment": rec.get("comment", ""),
                 "edited": bool(rec) and rec["hash"] != bh.digest(s.text), "was": rec.get("state", ""),
                 "since": since.get(n, ""), "told": rec.get("told", False),
                 "problems": [t for k, names, t in found if k == "problem" and n in names],
                 "notes": [t for k, names, t in found if k == "note" and n in names],
                 "question": "", "left": "", "waits": [], "pr": "", "pr_state": "", "last": None}
            if n not in ids:
                b["state"] = bh.verdict(s, reviews)
            elif n not in beads:
                b["state"] = "missing"
                b["problems"].append(f"Its bead {ids[n]} is not in the beads database.")
            else:
                issue = run.issue(n)
                try:
                    b["state"] = run.state(n)
                    if b["state"] == "waiting":
                        b["waits"] = run.waiting_for(n)
                    if b["state"] == "landed" and bh.settings(s, here)["land"] == "pr":
                        b["pr"], b["pr_state"] = run.pr(n)
                except SystemExit as e:
                    b["state"] = "missing"
                    b["problems"].append(str(e))
                if b["state"] == "needs-you":
                    b["question"] = (issue.get("notes") or "").strip().rpartition("needs the person:")[2].strip()
                b["left"] = bh.leftovers(issue.get("close_reason"))
            tried = attempts(n)
            if tried:
                a = tried[0]
                b["last"] = {"result": a["result"], "what": a["what"], "checks": len(a["checks"]),
                             "no_verify": a.get("no_verify", False),
                             "passed": sum(1 for c in a["checks"] if c["exit"] == 0)}
            out.append(b)
        return {"project": bh.CFG["project"], "branch": here, "required": bh.CFG["review"]["required"],
                "beads": out, "error": error, "sent": reviews["sent"], "delivered": reviews["delivered"]}

    def bead(self, name):
        with self.lock:
            # The page reads the state every few seconds; opening a bead does not wait for that.
            data = self.data if self.data and time.time() - self.at < 15 else self.read()
            board = next((b for b in data["beads"] if b["name"] == name), None)
            sp = bh.specs()
            if not board or name not in sp:
                raise Refuse(404, f"There is no bead named {name}.")
            spec, issue = sp[name], None
            if self.run and board["id"]:
                issue = self.run.issues.get(board["id"])
            rec = bh.load_reviews()["beads"].get(name) or {}
            diff = "" if not rec else "\n".join(difflib.unified_diff(
                rec["text"].splitlines(), spec.text.splitlines(), "when you reviewed it", "now", lineterm="", n=2))
            # Rules pasted into many specs are read once, not in each of them.
            count = {}
            for n in bh.proposals(sp):
                for text in set(blocks(sp[n])):
                    count[text] = count.get(text, 0) + 1
            mine = blocks(spec)
            shared = [{"text": t, "beads": count[t]} for t in mine if count.get(t, 0) > 2]
            own = "\n\n".join(t for t in mine if count.get(t, 0) <= 2)
            files, lands = [], ""
            try:
                s = bh.settings(spec)
                lands = {"commit": f"a commit on {s['base']}", "push": f"a commit on {s['base']}, pushed",
                         "pr": f"a pull request into {s['base']}"}[s["land"]]
                if board["state"] in ("in-progress", "to-land", "needs-you") and s["workdir"].exists():
                    files = [f for f in bh.changed_files(s) if spec.owned(f)]
            except SystemExit:
                pass
            return {"name": name, "hash": bh.digest(spec.text), "text": spec.text, "own": own, "shared": shared, "diff": diff,
                    "lands": lands, "files": files, "attempts": attempts(name), "timeline": timeline(name, issue),
                    "report": (issue or {}).get("close_reason") or "", "worker_notes": (issue or {}).get("notes") or ""}


# ---------------------------------------------------------------- what the person does

def proposal(name, seen):
    """The spec, if it is still a proposal and still the text the person read."""
    spec = bh.specs().get(name)
    if not spec:
        raise Refuse(404, f"There is no proposal named {name}.")
    if bh.digest(spec.text) != seen:
        raise Refuse(409, "The spec changed while you were reading it. This is the new version.")
    return spec


def do_review(d):
    state, comment = d.get("verdict"), (d.get("comment") or "").strip()
    if state not in ("accepted", "changes", "rejected"):
        raise Refuse(400, "Unknown verdict.")
    if state == "changes" and not comment:
        raise Refuse(400, "Say what should change, so the agent can act on it.")
    with bh.lock("reviews"):
        spec = proposal(d.get("name"), d.get("hash"))
        if spec.name in bh.load_ids() and state != "accepted":
            raise Refuse(409, "This bead has been created already.")
        rv = bh.load_reviews()
        rv["beads"][spec.name] = {"state": state, "comment": comment, "hash": bh.digest(spec.text),
                                  "at": bh.now(), "text": spec.text}
        bh.write_json(bh.REVIEWS, rv)
    return {}


def do_edit(d):
    text = d.get("text") or ""
    if not text.strip():
        raise Refuse(400, "The spec is empty.")
    with bh.lock("reviews"):
        spec = proposal(d.get("name"), d.get("hash"))
        if spec.name in bh.load_ids():
            raise Refuse(409, "This bead has been created already.")
        spec.path.write_text(text.rstrip() + "\n")
    return {}


def run_bh(*args):
    p = subprocess.run([sys.executable, str(HERE / "bh"), *args], cwd=str(bh.ROOT), capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def do_finish(d):
    """Creates the accepted beads and hands every verdict to the agent."""
    before, output = set(bh.load_ids()), ""
    if "accepted" in bh.proposals().values():
        _, output = run_bh("seed")
    created = [n for n in bh.load_ids() if n not in before and not n.startswith("epic:")]
    with bh.lock("reviews"):
        rv = bh.load_reviews()
        rv["created"] = (rv.get("created", []) if rv["sent"] > rv["delivered"] else []) + created
        rv["sent"] += 1
        for rec in rv["beads"].values():
            rec["told"] = True
        rv["note"] = (d.get("note") or "").strip()
        bh.write_json(bh.REVIEWS, rv)
    states = bh.proposals()
    bh.journal("review", "sent", f"{len(created)} created, {list(states.values()).count('changes')} to change, "
               f"{list(states.values()).count('rejected')} rejected" + (f". {rv['note']}" if rv["note"] else ""))
    return {"created": created, "output": output,
            "held": [n for n, v in states.items() if v == "accepted"]}


def do_unblock(d):
    if d.get("name") not in bh.specs():
        raise Refuse(404, "There is no such bead.")
    if not (d.get("note") or "").strip():
        raise Refuse(400, "Write an answer first.")
    code, output = run_bh("unblock", d["name"], "--note=" + d["note"].strip())
    if code:
        raise Refuse(500, output)
    return {}


ACTIONS = {"/api/review": do_review, "/api/edit": do_edit, "/api/finish": do_finish, "/api/unblock": do_unblock}


# ---------------------------------------------------------------- the server

def version():
    return hashlib.sha256(b"".join((HERE / f).read_bytes() for f in ("bh", "review.py", "review.html"))).hexdigest()[:16]


def serve(port):
    token, board, seen = secrets.token_urlsafe(24), Board(), [time.time()]
    mine = version()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, kind="application/json", csp="default-src 'none'"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                         ("Content-Security-Policy", csp + "; frame-ancestors 'none'"),
                         ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def handle_it(self, method):
            seen[0] = time.time()
            url = urllib.parse.urlsplit(self.path)
            try:
                # Another site must not reach this through a name that resolves here.
                host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname
                if host not in ("127.0.0.1", "localhost"):
                    raise Refuse(403, "Open this page as 127.0.0.1 or localhost.")
                if method == "GET" and url.path == "/":
                    nonce = secrets.token_urlsafe(16)
                    page = PAGE.read_text().replace("__TOKEN__", token).replace("__NONCE__", nonce)
                    return self.reply(200, page.encode(), "text/html; charset=utf-8",
                                      f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                                      "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'")
                if not secrets.compare_digest(self.headers.get("X-Review-Token", "").encode(), token.encode()):
                    raise Refuse(403, "This page is from an earlier server. Reload it.")
                query = urllib.parse.parse_qs(url.query)
                if method == "GET" and url.path == "/api/ping":
                    return self.reply(200, {"version": mine, "root": str(bh.ROOT), "here": str(HERE)})
                if method == "GET" and url.path == "/api/state":
                    return self.reply(200, board.read("fresh" in query))
                if method == "GET" and url.path == "/api/bead":
                    return self.reply(200, board.bead(query.get("name", [""])[0]))
                if method == "POST":
                    size = int(self.headers.get("Content-Length") or 0)
                    if size > 1_000_000:
                        raise Refuse(413, "That is too long.")
                    data = json.loads(self.rfile.read(size) or b"{}")
                    if url.path == "/api/stop":
                        self.reply(200, {})
                        threading.Thread(target=server.shutdown, daemon=True).start()
                        return
                    if url.path in ACTIONS and isinstance(data, dict):
                        out = ACTIONS[url.path](data)
                        board.at = 0
                        return self.reply(200, out)
                raise Refuse(404, "Nothing here.")
            except Refuse as e:
                self.reply(e.code, {"error": str(e)})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except (Exception, SystemExit) as e:
                self.reply(500, {"error": str(e) or type(e).__name__})

        def do_GET(self):
            self.handle_it("GET")

        def do_POST(self):
            self.handle_it("POST")

    server = None
    for p in [port] if port else [*range(FIRST_PORT, FIRST_PORT + 20), 0]:
        try:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", p), Handler)
            break
        except OSError:
            continue
    if not server:
        bh.die(f"port {port} is in use")
    server.daemon_threads = True

    def watch():
        while time.time() - seen[0] < IDLE and HERE.exists():
            time.sleep(30)
        server.shutdown()

    threading.Thread(target=watch, daemon=True).start()
    info = {"port": server.server_address[1], "token": token, "pid": os.getpid()}
    bh.write_json(bh.evidence_dir() / "server.json", info)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if read_info() == info:
            info_file().unlink()


# ---------------------------------------------------------------- the command

def info_file():
    return bh.EVIDENCE / "server.json"


def read_info():
    try:
        return json.loads(info_file().read_text())
    except (OSError, ValueError):
        return None


def call(info, path, data=None):
    """Asks this project's server; None when it is not there."""
    req = urllib.request.Request(f"http://127.0.0.1:{info['port']}{path}", headers={"X-Review-Token": info["token"]},
                                 data=None if data is None else json.dumps(data).encode())
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def find():
    info = read_info()
    pong = info and call(info, "/api/ping")
    return (info, pong["version"]) if pong and pong.get("here") == str(HERE) else (None, None)


def stop(info):
    call(info, "/api/stop", {})
    for _ in range(50):
        if not call(info, "/api/ping"):
            return
        time.sleep(0.1)


def ensure(port):
    with bh.lock("server"):
        info, theirs = find()
        if info and theirs == version() and port in (0, info["port"]):
            return info
        if info:
            port = port or info["port"]  # updated harness: same address, new server
            stop(info)
        log = bh.evidence_dir() / "server.log"
        with open(log, "w") as f:
            p = subprocess.Popen([sys.executable, str(HERE / "bh"), "review", "--serve", "--port", str(port)],
                                 cwd=str(bh.ROOT), stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True)
        for _ in range(100):
            info, _v = find()
            if info:
                return info
            if p.poll() is not None:
                break
            time.sleep(0.1)
        bh.die("the review page did not start: " + (log.read_text().strip()[-1000:] or f"see {log}"))


def report(rv):
    """The person's review, for the agent that waits for it."""
    states, out = bh.proposals(reviews=rv), ["The person sent their review."]
    if rv["note"]:
        out.append(f"\nNote: {rv['note']}")

    def section(title, names, why=False):
        if names:
            out.append(f"\n{title}")
            for n in names:
                text = rv["beads"][n]["comment"] if why else ""
                out.append(f"  {n}" + (": " + text.replace("\n", "\n    ") if text else ""))

    pick = lambda v: [n for n, s in states.items() if s == v]
    section(f"Created (start them: {bh.REL}/bh status):", rv.get("created", []))
    section("Changes asked for (edit the spec, then ask for a review again):", pick("changes"), True)
    section("Rejected (do not file them again):", pick("rejected"), True)
    section("Accepted, held until what they depend on is accepted:", pick("accepted"))
    section("Not reviewed yet:", pick("proposed"))
    return "\n".join(out)


def wait(info):
    beat = 0
    while True:
        with bh.lock("reviews"):
            rv = bh.load_reviews()
            if rv["sent"] > rv["delivered"]:
                print(report(rv))
                rv["delivered"] = rv["sent"]
                bh.write_json(bh.REVIEWS, rv)
                return
        if not {"proposed", "accepted"} & set(bh.proposals(reviews=rv).values()):
            print("Nothing waits for review." + (" Specs the person wants changed have not been edited yet: "
                  f"{bh.REL}/bh status" if "changes" in bh.proposals(reviews=rv).values() else ""))
            return
        beat += 1
        if beat % 30 == 0:
            info = info if call(info, "/api/ping") else ensure(info["port"])
        time.sleep(1)


def main(module, a):
    global bh
    bh = module
    if a.serve:
        return serve(a.port)
    if a.stop:
        info, _ = find()
        if info:
            stop(info)
        print("stopped" if info else "the review page is not running")
        return
    info = ensure(a.port)
    url = f"http://127.0.0.1:{info['port']}/"
    print(f"review page: {url}", flush=True)
    if not a.no_open:
        webbrowser.open(url)
    if a.wait:
        wait(info)
