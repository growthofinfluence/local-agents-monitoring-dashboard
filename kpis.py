"""Activity numbers for the agents monitor: what each job achieved in the last 24 hours and 7 days.

Two sources, both local to this Mac:
1. Runs: a background thread reads launchd's own run counter (`launchctl print`, field "runs") for every job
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

# A line's own time must sit near its start (first 40 characters); dates later in a line are content, not the
# line's time. ISO times with Z or an offset are converted from that zone; others are local time.
DATE_RE = re.compile(r"(20\d\d-\d\d-\d\d)[ T](\d\d:\d\d(?::\d\d)?)(?:\.\d+)?(Z|[+-]\d\d:?\d\d)?")
DAY_RE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")      # date without a time: counted at 12:00 that day
UNIX_RE = re.compile(r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +(\d{1,2}) "
                     r"(\d\d:\d\d:\d\d) (\S+) (20\d\d)")   # the shell's `date` output
CLOCK_RE = re.compile(r"^\W{0,3}(\d\d):(\d\d)(?::(\d\d))?\b")   # a clock time alone: joins the last date seen
MON = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
HEAD = 40
_cache = {}


def _stamp(raw, cur):
    """(epoch, own) for one line: own=True when the line carries its own time."""
    head = raw[:HEAD]
    m = DATE_RE.search(head)
    if m:
        z = m.group(3)
        iso = m.group(1) + "T" + m.group(2)
        if z:
            iso += "+00:00" if z == "Z" else (z if ":" in z else z[:3] + ":" + z[3:])
        return dt.datetime.fromisoformat(iso).timestamp(), True
    m = UNIX_RE.search(raw[:60])
    if m:
        d = dt.datetime(int(m.group(5)), MON[m.group(1)], int(m.group(2)), *map(int, m.group(3).split(":")))
        if m.group(4) in ("UTC", "GMT"):     # `date -u`
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.timestamp(), True
    m, c = DAY_RE.search(head), CLOCK_RE.search(raw)
    if m and c:                     # "23:05:03 self check 2026-12-11": clock first, date later
        t = dt.datetime.fromisoformat(f"{m.group(1)} {c.group(1)}:{c.group(2)}:{c.group(3) or '00'}").timestamp()
        return (cur, False) if cur and t < cur - 3600 else (t, True)   # an older date is content
    if m:
        if cur and dt.datetime.fromtimestamp(cur).strftime("%Y-%m-%d") == m.group(1):
            return cur, True        # same day as the timed line above: keep that time, not noon
        t = dt.datetime.fromisoformat(m.group(1) + " 12:00").timestamp()
        return (cur, False) if cur and t < cur - 3600 else (t, True)
    m = CLOCK_RE.search(raw)
    if m and cur:
        base = dt.datetime.fromtimestamp(cur)
        t = base.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3) or 0))
        if t < base - dt.timedelta(hours=1):        # the clock wrapped past midnight
            t += dt.timedelta(days=1)
        return t.timestamp(), True
    return cur, False


def _head(path):
    """First bytes of a file: if they change, the log was rewritten or rotated, not appended to."""
    try:
        with open(path, "rb") as f:
            return f.read(256)
    except OSError:
        return None


def _read_tail(path, size):
    with open(path, "rb") as f:
        if size > 6_000_000:
            f.seek(size - 6_000_000)
        return f.read().decode("utf-8", "replace").splitlines()


def _lines_with_time(path, force_undated=False):
    """{"lines": [(epoch, line, own)], "undated": bool, "mtime": float}, cached by mtime and size.
    Lines without their own time take the time of the last dated line above them. Lines before any date are
    dropped. A log with no dates at all is "undated": every line takes the file's modified time, and only
    latest-reading KPIs are read from it (counts would put old lines in today)."""
    try:
        st = os.stat(path)
    except OSError:
        return {"lines": [], "undated": False, "mtime": None}
    key = (path, st.st_mtime, st.st_size, force_undated)
    old = _cache.get(path)
    if old and old[0] == key:
        return old[1]
    now = time.time()
    out, cur = [], None
    if (old and not force_undated and not old[1]["undated"] and len(old) > 2
            and old[0][3] == force_undated and st.st_size > old[2]["off"] and _head(path) == old[2]["head"]):
        # the log grew: parse only the new lines (git-autopush.log is MBs and changes every minute)
        with open(path, "rb") as f:
            f.seek(old[2]["off"])
            chunk = f.read()
        cut = chunk.rfind(b"\n") + 1
        raws = chunk[:cut].decode("utf-8", "replace").splitlines()
        off = old[2]["off"] + cut
        cur = old[2]["cur"]
        out = [l for l in old[1]["lines"] if now - l[0] <= 9 * 86400]
    else:
        with open(path, "rb") as f:
            if st.st_size > 6_000_000:
                f.seek(st.st_size - 6_000_000)
            chunk = f.read()
        cut = chunk.rfind(b"\n") + 1 or len(chunk)
        raws = chunk.decode("utf-8", "replace").splitlines()
        off = st.st_size - len(chunk) + cut
    if force_undated:
        res = {"lines": [(st.st_mtime, r, False) for r in raws[-2000:]], "undated": True, "mtime": st.st_mtime}
        _cache[path] = (key, res)
        return res
    for raw in raws:
        try:
            t, own = _stamp(raw, cur)
        except (ValueError, OverflowError):
            t, own = cur, False
        if own and t > now + 3600:   # a future date is content (a deadline), not when the line was written
            t, own = cur, False
        if own:
            t = min(t, now)
            cur = t
        if t:
            out.append((t, raw, own))
    res = {"lines": out, "undated": False, "mtime": st.st_mtime}
    if not out:
        res = {"lines": [(st.st_mtime, r, False) for r in raws[-2000:]], "undated": True, "mtime": st.st_mtime}
        _cache[path] = (key, res)
        return res
    _cache[path] = (key, res, {"off": off, "cur": cur, "head": _head(path)})
    return res


def _logs(cfg, log):
    """The job's log file(s). A pattern with * means: the newest matching file (e.g. a nightly report)."""
    import glob
    all_recent = cfg.get("all_files", False)
    paths = cfg.get("log") or log
    paths = paths if isinstance(paths, (list, tuple)) else [paths]
    out = []
    for p in paths:
        if not p:
            continue
        p = os.path.expanduser(p)
        if "*" in p:
            hits = sorted(glob.glob(p))
            if all_recent:          # every file touched in the last 8 days (counts over several nightly logs)
                out += [h for h in hits if time.time() - os.path.getmtime(h) < 8 * 86400]
            elif hits:
                out.append(hits[-1])
        else:
            out.append(p)
    return out


def _agg(k, hits):
    if k["agg"] == "count":
        return len(hits)
    if k["agg"] == "occ":           # every match on every line
        return sum(len(k["re"].findall(m.string)) for m in hits)
    if k["agg"] == "items":
        return sum(len([x for x in m.group(1).split(",") if x.strip(" '\"")]) for m in hits)
    return sum(int(m.group(1)) for m in hits)


def log_kpis(label, log):
    cfg = KPI.get(label)
    if not cfg:
        return None
    files = [_lines_with_time(p, cfg.get("undated", False)) for p in _logs(cfg, log)]
    if not any(f["lines"] for f in files):
        files = [{"lines": [], "undated": False, "mtime": None}]
    undated = all(f["undated"] for f in files if f["lines"]) and any(f["lines"] for f in files)
    lines = [l for f in files for l in f["lines"]]      # file order (oldest file first): "after" and "last" follow it
    mtime = max((f["mtime"] or 0) for f in files) or None
    now = time.time()
    res = {"kpis": [], "runs24": None, "runs7": None, "undated": undated, "mtime": mtime}
    for k in cfg["kpis"]:
        e = {"name": k["name"]}
        if k.get("alert"):
            e["alert"] = True
        if k.get("needs"):          # something waiting for you: counts toward "Need attention"
            e["needs"] = True
        if k.get("after"):          # matches since the last line matching "after" (one report's findings)
            ar = re.compile(k["after"])
            idx = [i for i, (_, l, _) in enumerate(lines) if ar.search(l)]
            if idx:
                part = lines[idx[-1]:]
                e.update(snap=True, d24=sum(1 for _, l, _ in part if k["re"].search(l)), d7=None, at=part[0][0])
                e["d7"] = e["d24"]
            else:
                e.update(snap=True, d24=None, d7=None, at=None)
            res["kpis"].append(e)
            continue
        if k["agg"] == "lastsum":   # latest line that matches: the sum of every number the regex finds on it
            val, at = None, None
            for t, l, own in lines:
                ms = list(k["re"].finditer(l))
                if ms:
                    val, at = sum(int(m.group(1)) for m in ms), t
            e.update(snap=True, d24=val, d7=val, at=at)
            res["kpis"].append(e)
            continue
        if k["agg"] == "last":      # latest reading in the log, whatever its age
            val, at, last_own = None, None, -1
            for i, (t, l, own) in enumerate(lines):
                if own:
                    last_own = i
                m = k["re"].search(l)
                if m:
                    val, at, mi, mown = int(m.group(1)), t, i, own
            if val is not None and not mown and last_own < mi and mtime:
                at = mtime          # an undated reading at the end of the log was written when the file was
            e.update(snap=True, d24=val, d7=val, at=at)
        res["kpis"].append(e)
    for name, span in (("24", 86400), ("7", 7 * 86400)):
        win = [l for t, l, _ in lines if now - t <= span]
        if cfg.get("runs") and not undated:
            rr = re.compile(cfg["runs"])
            res["runs" + name] = sum(1 for l in win if rr.search(l))
        for i, k in enumerate(cfg["kpis"]):
            if k["agg"] in ("last", "lastsum") or k.get("after"):
                continue
            if undated:
                res["kpis"][i]["d" + name] = None
                continue
            if k["agg"] == "sum":
                res["kpis"][i]["d" + name] = sum(int(m.group(1)) for l in win for m in k["re"].finditer(l))
            else:
                hits = [m for m in (k["re"].search(l) for l in win) if m]
                res["kpis"][i]["d" + name] = _agg(k, hits)
    return res


# ---------- run ledger from launchd's run counter ----------
_state = {}
_lock = threading.Lock()
_ledger_cache = {}


def _runs_counter(label):
    out = subprocess.run(["launchctl", "print", f"gui/{UID}/{label}"], capture_output=True, text=True, timeout=5).stdout
    r = re.search(r"^\s*runs = (\d+)", out, re.M)
    e = re.search(r"^\s*last exit code = (\S+)", out, re.M)
    st = re.search(r"^\s*state = (\S+)", out, re.M)
    return (int(r.group(1)) if r else None), (e.group(1) if e else None), bool(st and st.group(1) != "not")   # "running", "spawn", "xpcproxy": not ended yet


def _poll(labels_fn):
    """A run is written to the ledger when it has ended, with that run's own exit code (launchd's "last exit
    code" still shows the previous run while a new one is running)."""
    os.makedirs(DATA, exist_ok=True)
    first = True
    pending = {}                       # label -> [start times of runs not yet finished]
    sfile = os.path.join(DATA, "counters.json")
    try:                               # counters from before a restart, so runs in the gap are still counted
        if time.time() - os.path.getmtime(sfile) < 86400:
            _state.update(json.load(open(sfile)))
    except (OSError, ValueError):
        pass
    while True:
        try:
            events = []
            for label in labels_fn():
                try:
                    runs, last, running = _runs_counter(label)
                except Exception:
                    continue
                if runs is None:
                    continue
                prev = _state.get(label)
                _state[label] = runs
                if prev is not None and runs < prev:   # reloaded or rebooted: the counter started again from 0
                    prev = 0
                if prev is not None and runs > prev:
                    n = min(runs - prev, 500)
                    # runs that started and ended between two polls: only the newest has a known exit code
                    events += [{"t": time.time(), "label": label, "exit": None} for _ in range(n - 1)]
                    pending.setdefault(label, []).append(time.time())
                if pending.get(label) and not running:
                    for t0 in pending.pop(label):
                        events.append({"t": t0, "label": label, "exit": last})
            if events:
                with _lock, open(LEDGER, "a") as f:
                    for e in events:
                        f.write(json.dumps(e) + "\n")
            with open(sfile + ".tmp", "w") as f:
                json.dump(_state, f)
            os.replace(sfile + ".tmp", sfile)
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
    key = (len(lines), int(now // 60))     # same ledger in the same minute: same answer
    if _ledger_cache.get("key") == key:
        return _ledger_cache["val"]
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
        c = out.setdefault(e["label"], {"r24": 0, "r7": 0, "f24": 0, "f7": 0, "last": 0})
        c["last"] = max(c["last"], e["t"])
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
    _ledger_cache.update(key=key, val=(out, since))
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
