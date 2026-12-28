# Python batches on Google Colab

Optional: only when the user has a Google plan with Colab units and has installed and signed
in to the CLI at `~/.local/bin/colab`. Use it for Python batches that run on their own (science,
ML, evals, benchmarks) while this computer and any dedicated host are busy. It barely uses this
computer, so it doesn't need `heavy`. `colab skill` prints Google's guide.

| Machine | Flag | Units per hour |
| --- | --- | --- |
| Standard CPU | none | 0.08 |
| 8 cores, 51 GB RAM | `--high-mem` | 0.26 |
| T4, 15 GB | `--gpu T4` | 1.32 |
| L4, A100, H100, G4 | `--gpu <name>` | often unavailable |

## Rules

- **Data:** public, synthetic or otherwise harmless data only. Never secrets, customer
  or patient data, or anything from a project with private records, such as
  `example-payments`. Keep names out of the files. Ask the user before sending any data
  about real people.
- **Only batches:** no servers, agents, CI runners, proxies or Tailscale. Google bans those.
- **No money:** never run `colab pay` or buy units. Check `colab usage` first; below 200
  units, start only short jobs.
- **Two machines at once, for all threads together.** "Allocation refused" means both are
  taken: run locally or try later. `colab sessions` shows whose they are. Never stop
  another thread's, and never use `colab stop --all`.
- **Don't keep retrying a 503;** wait an hour. About eight starts in ten minutes were once
  followed by refusals for over 15 minutes, so put many small tasks in one job instead of one
  machine each. For L4 and up, set `COLAB_CLI_ASSIGN_RETRIES=0` (add it with `--setenv` below)
  and fall back to a T4, `--high-mem` or a local run.

## Run a job

Always as a service like this, in the background. A killed `colab` leaves its machine
running and using units; the interrupt signal lets it give the machine back. Without
`--timeout 0`, a script that prints nothing for 30 seconds is stopped. Set `RuntimeMaxSec`
well above the job's length: at the limit, the machine and its files are gone.

```bash
n=<project>-<job>
systemd-run --user --collect --wait --unit=colab-$n --same-dir --setenv=PATH \
  -p KillSignal=SIGINT -p RuntimeMaxSec=3h \
  ~/.local/bin/colab run -s $n --high-mem --timeout 0 script.py [args]
journalctl --user -u colab-$n -o cat   # the script's output
```

The machine is deleted at the end, and only printed output comes back. When files go in or
out, run `bash job.sh` in the same service instead of `colab run`:

```bash
set -e
n=<project>-<job>
trap 'colab stop -s $n' EXIT
colab new -s $n --high-mem
colab upload -s $n input.npz /content/input.npz
colab exec -s $n --timeout 0 -f work.py
colab download -s $n /content/result.npz result.npz
```

To end a job early, use `systemctl --user stop colab-$n`. Afterwards, check that
`colab sessions` no longer lists it; if it does, run `colab stop -s $n`.
