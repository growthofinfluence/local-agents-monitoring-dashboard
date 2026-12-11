"""Copy to config.py (git-ignored) and edit. Everything here is optional."""
import re
K = lambda name, rx, agg="sum": {"name": name, "re": re.compile(rx), "agg": agg}

# Group jobs on the page: (area name, substrings of the launchd label).
AREAS = [("Reports", ("report",)), ("Sync", ("sync", "backup"))]

# launchd label -> plain-language title shown on the card.
TITLES = {"com.goi.example-report": "Sends the daily example report"}

# Optional markdown file with a table or bold labels, used for each job's description.
REGISTER = ""

# Per-job KPIs read from the job's own dated log lines. The first KPI is the card's big number.
# agg: "sum" adds group 1, "count" counts matching lines, "items" counts comma-separated names in group 1.
KPI = {
    "com.goi.example-report": {"kpis": [K("reports sent", r"report sent", "count")]},
}
