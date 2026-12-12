# Agents monitor

A local dashboard for the launchd agents on a Mac (every label starting with `LABEL_PREFIX`). Python standard library only, no install step.

- **Growth and Admin:** jobs are split into Growth (they find, send, post or reply: leads, conversations, views) and Admin (they keep your systems running), both in the job list and in Live now.
- **What each job achieved:** every card leads with the job's own result, read from its log (for example "replies sent" or "backups saved"), for the last 24 hours and 7 days, or as a latest reading with its age. Jobs without a countable result show runs that finished without error.
- **Jobs:** status, schedule, last and next run, agent spend, and a plain failure line when the last run failed.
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
- Only touches launchd jobs whose label starts with `LABEL_PREFIX` and live `claude` processes.

## Configure

Copy `config.example.py` to `config.py` (git-ignored) to set the label prefix, area groups, plain-language titles, the Growth list, a descriptions file and per-job KPIs. Without it the monitor shows auto-generated names and run counts only. Run history starts when the monitor first runs (`~/.goi-agents-monitor/runs.jsonl`). Port: `GOI_MONITOR_PORT`.

Stop it: `launchctl bootout gui/$(id -u)/<your launchd label>`.
