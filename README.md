# Agents monitor

A local dashboard for every `com.goi*` launchd agent on a Mac. Python standard library only, no install step.

- **Jobs:** status, schedule, last and next run, last log lines, agent spend, key KPI for 24 hours and 7 days, runs and failed runs.
- **Claude Code sessions:** their own section. Every open session gets a name for the key thing it is working on (the session's AI title, else the last prompt), plus its state and last request.
- **Other Claude processes:** headless `claude -p` runs appear under Live now, and the page shows who holds a shared Chrome lock file.
- **Buttons:** Run now, Stop this run, Pause, Resume, Open log, Show in Finder, End session. Each asks first and is logged to `~/Library/Logs/goi-agents-monitor-actions.log`. The monitor cannot pause or stop itself.

## Run

```bash
./open.sh        # starts the server if needed and opens http://127.0.0.1:8787/ in a Chrome app window
```

To keep it alive, point a launchd job at `run.sh` (`KeepAlive`, `RunAtLoad`).

## Safety

- Binds to 127.0.0.1 only and refuses other Host headers.
- `POST /api/action` needs a token generated at each start and embedded in the page, plus a same-origin `Origin` header, so other websites cannot trigger actions.
- Only touches `com.goi*` launchd jobs and live `claude` processes.

## Configure

Copy `config.example.py` to `config.py` (git-ignored) to set area groups, plain-language titles, a descriptions file and per-job KPIs. Without it the monitor shows auto-generated names and run counts only. Run history starts when the monitor first runs (`~/.goi-agents-monitor/runs.jsonl`). Port: `GOI_MONITOR_PORT`.

Stop it: `launchctl bootout gui/$(id -u)/<your launchd label>`.
