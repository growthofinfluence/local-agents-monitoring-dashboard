"""Activity numbers for the GOI Agents monitor .

Two sources, both local to this Mac:
1. Runs: a background thread reads launchd's own run counter (`launchctl print`, field "runs") for every com.goi job
   every 30 seconds and appends each new run to ~/.goi-agents-monitor/runs.jsonl. That counts every job, even runs
   that last a second, but only from the moment the monitor started (2026-12-11), so early numbers say "since".
2. Key KPIs: per-agent patterns over the dated lines of the job's own log (KPI below). Lines without a date take the
   date of the last dated line above them. Jobs not listed show runs only.
To add a KPI: add an entry to KPI with the label, a short name and a regex; agg "sum" adds group 1, "count" counts
lines, "items" counts the comma-separated names inside group 1. The first KPI of a job is its key KPI.
"""
import datetime as dt
import json
import os
import re
import subprocess
import threading
import time

HOME = os.path.expanduser("~")
DATA = os.path.join(HOME, ".goi-agents-monitor")
LEDGER = os.path.join(DATA, "runs.jsonl")
UID = os.getuid()
LOGS = os.path.join(HOME, "Library/Logs")

K = lambda name, rx, agg="sum": {"name": name, "re": re.compile(rx), "agg": agg}

try:
    from config import KPI
except ImportError:
    KPI = {}

DATE_RE = re.compile(r"(20\d\d-\d\d-\d\d)[ T](\d\d:\d\d(?::\d\d)?)")
DAY_RE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")      # date without a time: counted at 12:00 that day
_cache = {}


def _lines_with_time(path):
    """[(epoch, line)] for a log, cached by mtime and size. Undated lines take the last date seen above them."""
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (path, st.st_mtime, st.st_size)
    if _cache.get(path, (None,))[0] == key:
        return _cache[path][1]
    out, cur = [], None
    with open(path, "rb") as f:
        if st.st_size > 6_000_000:
            f.seek(st.st_size - 6_000_000)
        for raw in f.read().decode("utf-8", "replace").splitlines():
            m = DATE_RE.search(raw)
            d = None if m else DAY_RE.search(raw)
            try:
                if m:
                    cur = dt.datetime.fromisoformat(m.group(1) + " " + m.group(2)).timestamp()
                elif d:
                    cur = min(dt.datetime.fromisoformat(d.group(1) + " 12:00").timestamp(), time.time())
            except ValueError:
                pass
            if cur:
                out.append((cur, raw))
    _cache[path] = (key, out)
    return out


def _agg(k, hits):
    if k["agg"] == "count":
        return len(hits)
    if k["agg"] == "items":
        return sum(len([x for x in m.group(1).split(",") if x.strip(" '\"")]) for m in hits)
    return sum(int(m.group(1)) for m in hits)


def log_kpis(label, log):
    cfg = KPI.get(label)
    if not cfg or not log:
        return None
    lines = _lines_with_time(log)
    now = time.time()
    res = {"kpis": [], "runs24": None, "runs7": None}
    for name, span in (("24", 86400), ("7", 7 * 86400)):
        win = [l for t, l in lines if now - t <= span]
        if cfg.get("runs"):
            rr = re.compile(cfg["runs"])
            res["runs" + name] = sum(1 for l in win if rr.search(l))
        for i, k in enumerate(cfg["kpis"]):
            hits = [m for m in (k["re"].search(l) for l in win) if m]
            if len(res["kpis"]) <= i:
                res["kpis"].append({"name": k["name"]})
            res["kpis"][i]["d" + name] = _agg(k, hits)
    return res


# ---------- run ledger from launchd's run counter ----------
_state = {}
_lock = threading.Lock()


def _runs_counter(label):
    out = subprocess.run(["launchctl", "print", f"gui/{UID}/{label}"], capture_output=True, text=True, timeout=5).stdout
    r = re.search(r"^\s*runs = (\d+)", out, re.M)
    e = re.search(r"^\s*last exit code = (\S+)", out, re.M)
    return (int(r.group(1)) if r else None), (e.group(1) if e else None)


def _poll(labels_fn):
    os.makedirs(DATA, exist_ok=True)
    first = True
    while True:
        try:
            events = []
            for label in labels_fn():
                try:
                    runs, last = _runs_counter(label)
                except Exception:
                    continue
                if runs is None:
                    continue
                prev = _state.get(label)
                _state[label] = runs
                if prev is not None and runs > prev:
                    for _ in range(min(runs - prev, 500)):
                        events.append({"t": time.time(), "label": label, "exit": last})
            if events:
                with _lock, open(LEDGER, "a") as f:
                    for e in events:
                        f.write(json.dumps(e) + "\n")
            if first:
                first = False
                with open(os.path.join(DATA, "started"), "a") as f:
                    f.write(f"{time.time()}\n")
        except Exception:
            pass
        time.sleep(30)


def start_ledger(labels_fn):
    threading.Thread(target=_poll, args=(labels_fn,), daemon=True).start()


def ledger_counts():
    """label -> {r24, r7, f24, f7}; plus the time counting started."""
    now, out = time.time(), {}
    try:
        lines = open(LEDGER).read().splitlines()
    except OSError:
        lines = []
    keep = []
    for l in lines:
        try:
            e = json.loads(l)
        except ValueError:
            continue
        age = now - e["t"]
        if age > 8 * 86400:
            continue
        keep.append(l)
        c = out.setdefault(e["label"], {"r24": 0, "r7": 0, "f24": 0, "f7": 0})
        bad = e.get("exit") not in (None, "0", "(never", "(never exited)")
        if age <= 86400:
            c["r24"] += 1
            c["f24"] += bad
        c["r7"] += 1
        c["f7"] += bad
    if len(keep) < len(lines) - 200:      # prune old lines now and then
        with _lock, open(LEDGER, "w") as f:
            f.write("\n".join(keep) + ("\n" if keep else ""))
    try:
        since = float(open(os.path.join(DATA, "started")).readline())
    except (OSError, ValueError):
        since = now
    return out, since


def costs_window(costs_dir):
    """job -> {c24, c7} from the shared cost ledger."""
    now, out = time.time(), {}
    import glob
    for f in sorted(glob.glob(os.path.join(costs_dir, "*.jsonl")))[-2:]:
        for l in open(f, errors="replace"):
            try:
                e = json.loads(l)
                t = dt.datetime.fromisoformat(e["at"]).timestamp()
            except Exception:
                continue
            age = now - t
            if age > 7 * 86400:
                continue
            c = out.setdefault(e.get("job"), {"c24": 0.0, "c7": 0.0})
            c["c7"] += float(e.get("cost_usd") or 0)
            if age <= 86400:
                c["c24"] += float(e.get("cost_usd") or 0)
    return out
