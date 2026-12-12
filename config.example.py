"""Copy to config.py (git-ignored) and edit. Everything here is optional."""
import re
K = lambda name, rx, agg="sum", **kw: dict({"name": name, "re": re.compile(rx), "agg": agg}, **kw)
A = lambda name, rx, agg="sum", **kw: K(name, rx, agg, alert=True, **kw)   # a value above 0 is a problem (red)
N = lambda name, rx, agg="sum", **kw: K(name, rx, agg, needs=True, **kw)   # a value above 0 waits for you (gold)

# launchd labels this monitor shows and may act on (prefix match).
LABEL_PREFIX = "com.example"
# Optional: a folder of *.jsonl lines {"at": ISO time, "job": label, "cost_usd": n} for the spend panels.
COSTS_DIR = "~/.agents-costs"
# Optional: a JSON file {"job": label} written by whichever job holds a shared browser.
BROWSER_LOCK = "~/.agents-browser-lock"

# Group jobs on the page: (area name, substrings of the launchd label).
AREAS = [("Reports", ("report",)), ("Sync", ("sync", "backup"))]

# launchd label -> plain-language title shown on the card. Start with a verb: what it does, for whom.
TITLES = {"com.example.daily-report": "Sends the daily sales report to the team",
          "com.example.backup": "Backs up the database every night"}

# Jobs shown under "Growth" (they find, send, post or reply: leads, conversations, views).
# Every other job is shown under "Admin" (keeps your systems running). New jobs land in Admin.
GROWTH = {"com.example.daily-report"}

# Exit codes that do not mean "broken": label -> {code: (status shown, plain reason)}.
EXIT_MEANING = {"com.example.audit": {1: ("idle", "The audit found problems (see the count).")}}

# Kill files: label -> files; while one exists the card says "Paused (switched off on purpose)", not failed.
PAUSE_FILES = {"com.example.outreach": ["~/outreach/KILL"]}

# Folder -> label: headless Claude runs started from that folder are shown under that job.
CWD_JOBS = {"~/outreach": "com.example.outreach"}

# Optional markdown file with a table or bold labels, used for each job's description.
REGISTER = ""

# What each job achieved, read from its own log. The first KPI is the card's headline.
# "log": a path (or list of paths, or a pattern with * for the newest match) when the job logs somewhere other
#        than its launchd StandardOutPath.
# agg: "sum" adds group 1 of every match, "count" counts matching lines, "items" counts comma-separated names in
#      group 1, "last" shows the latest value of group 1 as a reading with its age (a level, not activity),
#      "lastsum" adds every number the regex finds on the latest matching line.
# K(..., after=regex): count matches since the last line matching regex (e.g. one report's findings).
# A(...) instead of K(...): a value above 0 turns the tile red and counts under "need attention".
# Job options: "undated": True reads the log as one reading taken when the file was last written;
#              "all_files": True with a * pattern reads every file changed in the last 8 days.
# Lines take their time from a date in their first 40 characters; undated lines take the time of the line above.
# Each run should write at least one dated line, or clock-only lines cannot tell one day from the next.
KPI = {
    "com.example.daily-report": {"kpis": [K("reports sent", r"report sent", "count")]},
    "com.example.backup": {"log": "~/Library/Logs/example-backup.log", "kpis": [
        A("failed backups", r"backup FAILED", "count"), K("backups saved", r"backup OK", "count"),
        K("size of last backup (MB)", r"size=(\d+)MB", "last")]},
}
