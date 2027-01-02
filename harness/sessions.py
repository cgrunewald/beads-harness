"""Where the workers' own time went, from the session logs that Claude Code keeps. Used by `bh times`.

Reads only. Prints kinds of commands (`cargo test`, `git status`, a configured
check), never what was in a log.
"""
import collections, datetime, glob, json, os, pathlib, re, time

IDLE = 3600  # a longer silence with no command running is not counted as alive
NO_JOB = "waiting, for what is not known"
NO_COMMAND = "no command running (the model at work, or idle)"
HEAVY = set("""cargo go npm pnpm yarn bun npx make just cmake ninja bazel pytest tox vitest jest mocha playwright tsc eslint ruff mypy
pyright swift xcodebuild gradle gradlew mvn mix rebar3 lake dotnet docker zig sbt bundle rake rspec tests.py bh""".split())
WITH_PART = HEAVY | {"git", "gh", "bd", "uv", "kubectl", "pip", "brew"}   # the next word says what it does
TAKES_VALUE = set("-C -p -f -F -R -c -j --manifest-path --prefix --filter --project --directory --repo --package --features".split())
WRAPPERS = set("time nohup nice sudo env exec command setsid stdbuf caffeinate do then else if while until ! ( {".split())
SMALL = set("""cd source . export set echo printf true false : test [ [[ done fi esac for case sleep wait mkdir local read trap unset
kill } ) break exit return""".split())
LOOP = re.compile(r"\b(?:until|while|for)\b.*\bsleep\b|^\s*sleep\b|[;&\n]\s*sleep\s+\d{2,}|tail\s+--pid|(?:^|[;&\n])\s*wait\b", re.S)
BEHIND = re.compile(r"\bnohup\b|\bsetsid\b|(?<![&>])&\s*(?:$|\n|echo|disown|\))")


def roots(bh):
    """The project's folder, that of its worktrees, and each worktree elsewhere."""
    out = [bh.ROOT, (bh.ROOT / bh.CFG["git"]["worktrees"]).resolve()]
    out += [pathlib.Path(l[9:]) for l in bh.git("worktree", "list", "--porcelain").splitlines() if l.startswith("worktree ")]
    return [str(p) for p in dict.fromkeys(out)]


def places(bh):
    """Folders that hold one folder of logs per project."""
    given = os.environ.get("BH_SESSION_LOGS")
    if given is not None:
        return [p for p in given.split(os.pathsep) if p]
    home = os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"
    return list(dict.fromkeys([f"{home}/projects", "~/.claude/projects", *bh.CFG["times"]["logs"]]))


def find(bh, since):
    """The logs of this project that changed since then, each once, also when
    several places lead to it through links or hold copies of it."""
    names = [re.sub(r"[^A-Za-z0-9]", "-", r)[:200] for r in roots(bh)]
    found = {}
    for place in places(bh):
        for top in glob.glob(os.path.expanduser(place)):
            for d in os.scandir(top) if os.path.isdir(top) else []:
                if any(d.name.startswith(n) for n in names) and d.is_dir():
                    for at, _, files in os.walk(d.path):
                        for f in files:
                            path = os.path.join(at, f)
                            if f.endswith(".jsonl") and f not in found and os.path.exists(path) and os.path.getmtime(path) >= since:
                                found[f] = path
    return list(found.values())


def configured(bh):
    """The project's own checks, as (pattern, kind), the longest first."""
    own = {c: "gate" for c in bh.CFG["gates"]["check"] + bh.CFG["gates"]["full"]}
    for s in bh.specs().values():
        for v in s.verify:
            own.setdefault(v, "verify")
    out = []
    for cmd in sorted(own, key=len, reverse=True):
        words = " ".join(cmd.split())
        if len(words) > 5:  # `true` and the like would be found everywhere
            out.append((re.compile(r"(?:^|[\s;&|(\"'])" + re.escape(words) + r"\s*(?:$|[;&|)\"']|\d?>)"),
                        "a bead's Verify:" if own[cmd] == "verify" else f"gate: {words[:60]}"))
    return out


def part_kind(words):
    """The kind of one simple command, or "" when there is none."""
    while words and (words[0] in WRAPPERS or re.match(r"^\w+=", words[0]) or words[0] in ("timeout", "gtimeout")):
        if words.pop(0) in ("timeout", "gtimeout"):
            while words and (words[0].startswith("-") or re.match(r"^[\d.]+[smhd]?$", words[0])):
                words.pop(0)
    if not words:
        return ""
    tool = words[0].rsplit("/", 1)[-1]
    if re.match(r"^python[\d.]*$", tool) and words[1:2] == ["-m"] and len(words) > 2:
        tool, words = words[2], words[2:]
    if "pytest" in words[1:]:
        return "pytest"
    if not re.match(r"^[A-Za-z0-9_.+:\[\]-]{1,30}$", tool):
        return ""
    if tool not in WITH_PART:
        return tool
    rest = iter(words[1:])
    said = [tool]
    for w in rest:
        if w in TAKES_VALUE:
            next(rest, None)
        elif re.match(r"^[a-z][a-z0-9:_-]{0,20}$", w):
            said.append(w)
            if w != "run":
                break
        elif not w.startswith(("-", "+")):
            break
    return " ".join(said)


def kind_of(command, own, job=""):
    """(kind, whether it only waits). `job` is what the session last left in the background."""
    text = re.split(r"<<-?\s*[\"']?\w", command)[0][:20000]
    flat = " ".join(text.split())
    waits = bool(LOOP.search(text))
    for pattern, kind in own:
        if pattern.search(flat):
            return kind, False
    text = re.sub(r"\b(?:ba|z|)sh\s+-l?c\s+(['\"])(.*?)\1", r"; \2 ;", text, flags=re.S)
    text = re.sub(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"", " \"\" ", text)
    text = re.sub(r"\b\w+=\$\(|\$\(|(?:^|(?<=[\s;&|]))\((?=\S)", " ; ", text)  # what runs in $( ) and ( )
    kinds = [k for k in (part_kind(p.split()) for p in re.split(r"&&|\|\||[;\n|]|(?<![>&])&(?![>&])", text)) if k]
    heavy = [k for k in kinds if k.split()[0] in HEAVY]
    if heavy:
        return heavy[0], False
    if waits:
        return job or NO_JOB, True
    return next((k for k in kinds if k not in SMALL), kinds[0] if kinds else "other commands"), False


def read(path, own, where, since, seen):
    """One log: (stretches in which it was alive, [(start, end, kind)]), or None if it is not this project's."""
    times, calls, done, job, cwd = [], {}, [], "", None
    with open(path, errors="replace") as f:
        for line in f:
            try:
                j = json.loads(line)
                t = datetime.datetime.fromisoformat(j["timestamp"].replace("Z", "+00:00")).timestamp()
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if cwd is None and j.get("cwd"):
                cwd = j["cwd"]
                if not any(cwd == r or cwd.startswith(r + "/") for r in where):
                    return None
            if t < since:
                continue
            times.append((t, t))
            message = j.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("id") not in seen:
                    seen.add(b.get("id"))
                    name, given = b.get("name"), b.get("input") if isinstance(b.get("input"), dict) else {}
                    if name == "Bash":
                        command = str(given.get("command") or "")
                        kind, waits = kind_of(command, own, job)
                        if not waits and (given.get("run_in_background") or BEHIND.search(command)):
                            job = kind
                    elif name in ("BashOutput", "TaskOutput", "Monitor"):
                        kind = job or NO_JOB
                    elif name in ("Agent", "Task"):
                        kind = "waiting for a subagent"
                    else:
                        kind = "other tools (reading, editing)"
                    calls[b.get("id")] = (t, kind)
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                    start, kind = calls.pop(b["tool_use_id"])
                    done.append((start, t, kind))
    alive = []
    for a, b in sorted(times + [(a, b) for a, b, _ in done]):
        if alive and a - alive[-1][1] <= IDLE:
            alive[-1][1] = max(alive[-1][1], b)
        else:
            alive.append([a, b])
    return alive, sorted(done)


def report(bh, days, top):
    now = time.time()
    since = now - days * 86400
    own, where, seen = configured(bh), roots(bh), set()
    hours, count, stretches, logs = collections.Counter(), collections.Counter(), [], 0
    for path in find(bh, since):
        got = read(path, own, where, since, seen)
        if not got or not got[0]:
            continue
        logs += 1
        stretches += got[0]
        end = 0
        for a, b, kind in got[1]:  # commands side by side count once
            hours[kind] += max(0, b - max(a, end)) / 3600
            count[kind] += 1
            end = max(end, b)
    if not logs:
        print(f"\nno session logs of this project from the last {days:g} days ([times] logs says where else to look)")
        return
    alive = sum(b - a for a, b in stretches) / 3600
    busy = sum(hours.values())
    print(f"\n{logs} session logs of the last {days:g} days, the orchestrator's too: {alive:.1f} h alive, {busy:.1f} h of it in commands and tools"
          f"\n share   hours   calls  kind")
    rest = max(0, alive - busy)
    shown = [(k, h) for k, h in hours.most_common() if k != NO_JOB]
    for kind, h in shown[:top]:
        print(f"{h / (alive or 1):6.0%} {h:7.1f} {count[kind]:7}  {kind}")
    if shown[top:]:
        print(f"{sum(h for _, h in shown[top:]) / (alive or 1):6.0%} {sum(h for _, h in shown[top:]):7.1f} "
              f"{sum(count[k] for k, _ in shown[top:]):7}  {len(shown) - top} more kinds (--top)")
    print("unexplained:")
    for kind, h, n in ((NO_COMMAND, rest, ""), (NO_JOB, hours[NO_JOB], count[NO_JOB])):
        print(f"{h / (alive or 1):6.0%} {h:7.1f} {n:7}  {kind}")
    print("sessions alive at once, mean per day:")
    day = datetime.datetime.fromtimestamp(since).date()
    while day <= datetime.date.today():
        a = datetime.datetime.combine(day, datetime.time()).timestamp()
        day += datetime.timedelta(days=1)
        b = min(now, datetime.datetime.combine(day, datetime.time()).timestamp())
        a = max(a, since)
        total = sum(max(0, min(y, b) - max(x, a)) for x, y in stretches)
        if total and b > a:
            print(f"  {datetime.datetime.fromtimestamp(a):%m-%d}  {total / (b - a):.1f}")
