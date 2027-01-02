---
name: beads-harness-init
description: Use when choosing or changing where the workers of a beads harness run, or when a worker machine fails - "run the workers on VMs", "fan the beads out to other machines", "my laptop is too slow for this many workers", "use docker for the workers", "a fresh VM per bead", "set up the harness options", "bh machines try fails", "are there VMs left over?". Asks where workers should run, writes the [workers] and [machine] settings for any provider with a command line, proves them with one throwaway machine, and says how to clean up. Needs the harness in the project (beads-harness-bootstrap).
---

# Choose where the workers run

By default every worker runs here. With `[workers] on = "<name>"`, `harness/bh`
makes machines, runs one agent per bead on them, brings the commits and the
report back, and removes the machines it made. Landing stays here.

`bh` knows no provider. It knows three commands that you write into
`harness/config.toml`. All traffic goes through the stdin and stdout of `run`, so a
machine needs bash, git and a signed-in agent, and no access to the repository.

## 1. Ask, once

Look first: `harness/bh config`, which provider commands are installed, and what
the project or the person's instructions say about VMs. If a provider's command
has a guide for agents, read it. Then ask what you could not find out, together:

1. **Where:** here, VMs or containers from a provider, or machines that exist?
2. **How many at once, and how big?** Check what the provider has room for. Say
   what it costs when it costs money.
3. **Which agent, and what may it do without asking?** Nobody can answer a
   permission question there: what is not allowed is refused, and the worker
   fails. Options that allow everything are the person's decision. Name what
   such a worker could reach: the machine, its network, every login on it.
4. **Where do the checks run?** `here` when this computer has the toolchains and
   the time; `machine` when builds are heavy or need that system.

Recommend: a pool (`reuse = true`) with `max` 2 to 4. A new machine for every
bead (`reuse = false`) costs its start, its setup and a cold build each time.

## 2. Write the settings

| Setting | What |
| --- | --- |
| `create`, `destroy` | Make and remove `{machine}`. They end when it is done, and must not ask. |
| `hosts` | In their place: names of machines that are there and stay. `bh` only removes its own folder, `~/.bh/<project>`. |
| `run` | Run `{command}` on `{machine}`. Passes stdin, stdout and the exit code on. No terminal (`-t`). |
| `agent` | Reads the prompt on stdin. Starts in the checkout, after `env.sh`. |
| `setup` | Commands that install the toolchains. Once per machine, in a checkout of the project. |
| `max`, `slots` | Machines at once; beads at once on each. |
| `reuse`, `checks`, `timeout` | See above; minutes until a worker is stopped. |

Do not put quotes around `{machine}` and `{command}`: they come quoted.

```toml
[workers]
on = "vm"

# a provider's command line
[machine.vm]
create = "hcloud server create --name {machine} --type cpx41 --image my-worker-image --ssh-key me"
run = "hcloud server ssh {machine} {command}"
destroy = "hcloud server delete {machine}"

# a homelab: VMs made with the lab command
[machine.lab]
create = "lab new {machine} --cores 4 --ram 8G --tags beads-harness"
run = "lab ssh {machine} -- {command}"
destroy = "lab rm {machine} --force"
agent = "sr claude -p"     # lab keeps the logins in sr

# containers: an image with git and the agent
[machine.box]
create = "docker run -d --init --name {machine} my-worker-image sleep infinity"
run = "docker exec -i {machine} sh -c {command}"
destroy = "docker rm -f {machine}"

# computers that are there already
[machine.office]
hosts = ["build1", "build2"]
run = "ssh -o BatchMode=yes {machine} {command}"
slots = 2
```

The others need an `agent` too. If a provider's commands do not fit, for example
because it gives a machine an id of its own, write a small script in the project
that takes `create|run|destroy NAME` and call that.

- **Logins:** no keys or tokens in `config.toml` or `setup`; both are committed. The
  image or the provider brings the agent's login.
- **Toolchains:** `harness/env.sh` is used there too. Where this computer and the
  machine differ, decide with `case $(uname)`.
- **`destroy` without a question is safe here:** `bh` calls it only for machines it
  made, by names it chose (`bh-<project>-<random>`), and not while work is on them.
- **Not sent:** submodules, Git LFS files, and files that git ignores.
- One epic or bead elsewhere: `on = "..."` in `[epic.<name>]`, or `On: local` in the
  spec, for work that needs this computer (signing, a device, a local service).

## 3. Prove them

```sh
harness/bh doctor
harness/bh machines try vm     # makes one machine, uses it, removes it
```

`try` stops at the first thing that fails and says what it was: made and reached,
data and exit codes, the project's code, `setup`, the agent's answer. It asks the
agent for one word, which costs a little. Fix it and repeat until every line says
`ok`. Do not start a run on settings that were not proven.

"Not logged in" though the agent works when you log in to the machine: its name is
an alias or a shell function there, and scripts do not see those. Call what it
stands for (`type claude` in a shell there tells). An agent that is really not
signed in is the person's to fix. Do not copy logins around.

Tell the person in three lines: where workers run and how many, what they may do
without asking, and that machines go when the run ends. Commit `config.toml`.

## 4. In a run

- `harness/bh work NAME` in the background, one per ready bead. It waits when all
  machines are busy, and ends with the worker's report. Then `harness/bh land NAME`.
- Stopped halfway (sleep, network, a closed session): the worker goes on. The same
  command follows it again. `--stop` ends a worker.
- `harness/bh machines` lists what `bh` has. They are removed when every bead has
  landed and after `bh ship`; `harness/bh machines clean` does it at any other time.
- In a continuous run they stay until `bh ship` or `clean`, since more work may come.

| It says | Do |
| --- | --- |
| `lost touch with` | Its work is still there. Run `bh work NAME` again when it can be reached. |
| `may still exist` | Look with the provider's own command. Then `bh machines remove NAME`, or `forget NAME` if it is gone. |
| `in use by` on `remove` | Collect the work with `bh work NAME` first. `--force` throws it away: ask. |
| `ended ... without closing the bead` | Read the log it names. Usually a limit, a login, or a command the agent was not allowed. |
| `setup ... failed` | Fix the command, then `bh machines clean`. |

Never remove a machine that `bh machines` does not list.
