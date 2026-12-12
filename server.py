#!/usr/bin/env python3
"""Agents monitor: a local-only view of every launchd agent and Claude Code session on this Mac.

Serves http://127.0.0.1:8787/ (bound to localhost only). The page polls /api/state every few seconds.
Reads launchd, ps, log files and an optional cost ledger. A small set of actions runs on POST /api/action: run now,
stop the current run, pause, resume, open log, show in Finder, end a Claude session. Actions need the per-start token
embedded in the page plus a same-origin Origin header, only touch launchd jobs whose label starts with LABEL_PREFIX or
live claude processes, and are logged to ~/Library/Logs/goi-agents-monitor-actions.log.
"""
import datetime as dt
import glob
import json
import os
import plistlib
import secrets
import signal
import threading
import re
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python -I leaves the script folder out
import kpis  # noqa: E402

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("GOI_MONITOR_PORT", "8787"))
AGENTS_DIR = os.path.join(HOME, "Library/LaunchAgents")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import config as _cfg    # private settings; see config.example.py for every name
except ImportError:
    _cfg = None
AREAS = getattr(_cfg, "AREAS", [])
TITLES = getattr(_cfg, "TITLES", {})
REGISTER = getattr(_cfg, "REGISTER", "")
GROWTH = set(getattr(_cfg, "GROWTH", set()))
# label -> {exit code: (status, plain reason)}: exit codes that mean something other than "failed".
EXIT_MEANING = getattr(_cfg, "EXIT_MEANING", {})
# label -> [files]: while any of them exists the job is switched off on purpose (a kill file), not broken.
PAUSE_FILES = getattr(_cfg, "PAUSE_FILES", {})
# folder (with ~) -> label: headless Claude runs started from that folder belong to that job.
CWD_JOBS = getattr(_cfg, "CWD_JOBS", {})
# Settings with defaults; override any of them in config.py.
LABEL_PREFIX = getattr(_cfg, "LABEL_PREFIX", "com.goi")           # launchd labels this monitor shows and may touch
COSTS_DIR = os.path.expanduser(getattr(_cfg, "COSTS_DIR", "~/.agents-costs"))   # optional *.jsonl cost ledger
BROWSER_LOCK = os.path.expanduser(getattr(_cfg, "BROWSER_LOCK", "~/.agents-browser-lock"))  # optional shared Chrome lock
UID = os.getuid()
TOKEN = secrets.token_urlsafe(24)
SELF_LABEL = LABEL_PREFIX + ".agents-monitor"
ACTION_LOG = os.path.join(HOME, "Library/Logs/goi-agents-monitor-actions.log")
ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}



def sh(cmd, timeout=15):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def area_of(label):
    low = label.lower()
    for name, keys in AREAS:
        if any(k in low for k in keys):
            return name
    return "Other"


def nice_name(label):
    if label in TITLES:
        return TITLES[label]
    n = re.sub("^" + re.escape(LABEL_PREFIX) + "[-.]", "", label).replace("goi-brain.", "GOI Brain ")
    n = n.replace(".", " · ").replace("-", " ")
    return n[:1].upper() + n[1:]


_reg_cache = {"mtime": 0, "data": {}}


def register_notes():
    """label -> one-line description, from the Scheduled Automations Register."""
    try:
        m = os.path.getmtime(REGISTER) if REGISTER else (_ for _ in ()).throw(OSError())
    except OSError:
        return {}
    if m == _reg_cache["mtime"]:
        return _reg_cache["data"]
    data = {}
    for line in open(REGISTER, encoding="utf-8", errors="replace"):
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 2:
                for lab in re.findall("(" + re.escape(LABEL_PREFIX) + r"[\w.\-]*\w)", cells[0]):
                    if lab not in data:
                        txt = re.sub(r"`([^`]*)`", r"\1", cells[1])
                        data[lab] = re.sub(r"\*\*|\[\[|\]\]", "", txt)[:420]
            continue
        for lab in re.findall(r"\*\*`?(" + re.escape(LABEL_PREFIX) + r"[\w.\-]*)`?\*\*", line):
            if lab in data:
                continue
            txt = line.split("**", 2)[-1]
            txt = re.sub(r"`([^`]*)`", r"\1", txt)
            txt = re.sub(r"\*\*|\[\[|\]\]", "", txt).strip(" :-")
            txt = re.sub(r"^\([^)]*\)\s*:?\s*", "", txt)
            data[lab] = txt[:420]
    _reg_cache.update(mtime=m, data=data)
    return data


def launchctl_list():
    out = {}
    for line in sh(["launchctl", "list"]).splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 3:
            pid, status, label = parts
            out[label] = {"pid": None if pid == "-" else int(pid),
                          "status": None if status == "-" else int(status)}
    return out


def disabled_set():
    s = set()
    for m in re.finditer(r'"([^"]+)"\s*=>\s*(true|disabled)', sh(["launchctl", "print-disabled", f"gui/{UID}"])):
        s.add(m.group(1))
    return s


def ps_table():
    rows = {}
    for line in sh(["ps", "-axo", "pid=,ppid=,etime=,command="]).splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(\S+)\s+(.*)", line)
        if m:
            rows[int(m.group(1))] = {"ppid": int(m.group(2)), "etime": m.group(3), "cmd": m.group(4)}
    return rows


def etime_seconds(e):
    d = 0
    if "-" in e:
        d, e = e.split("-", 1)
    parts = [int(x) for x in e.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return int(d) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def tail(path, n=40):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 24000))
            lines = f.read().decode("utf-8", "replace").splitlines()
        return lines[-n:]
    except OSError:
        return []


def schedule_text(p):
    if p.get("StartInterval"):
        s = int(p["StartInterval"])
        return f"every {s // 3600} h" if s >= 3600 and s % 3600 == 0 else (
            f"every {s // 60} min" if s >= 60 else f"every {s} s")
    ci = p.get("StartCalendarInterval")
    if ci:
        items = ci if isinstance(ci, list) else [ci]
        days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        parts = []
        for it in items[:6]:
            t = f"{it.get('Hour', '*'):0>2}:{it.get('Minute', 0):0>2}" if "Hour" in it else f"hourly :{it.get('Minute', 0):0>2}"
            if "Weekday" in it:
                t = f"{days[int(it['Weekday'])]} {t}"
            if "Day" in it:
                mon = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
                t = f"{it['Day']} {mon[int(it['Month'])]} {t}" if "Month" in it else f"day {it['Day']} {t}"
            parts.append(t)
        more = f" +{len(items) - 6}" if len(items) > 6 else ""
        return ", ".join(parts) + more
    if p.get("KeepAlive"):
        return "always on"
    if p.get("RunAtLoad"):
        return "at login"
    return "on demand"


_next_cache = {}


def next_calendar_run(ci, now):
    key = (json.dumps(ci, sort_keys=True), now.strftime("%Y%m%d%H%M"))
    if key in _next_cache:
        return _next_cache[key]
    items = ci if isinstance(ci, list) else [ci]
    start = now.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    best = None
    for it in items:
        hours = [int(it["Hour"])] if it.get("Hour") is not None else range(24)
        mins = [int(it["Minute"])] if it.get("Minute") is not None else range(60)
        for off in range(62):
            d = (start + dt.timedelta(days=off)).date()
            if it.get("Day") is not None and d.day != int(it["Day"]):
                continue
            if it.get("Month") is not None and d.month != int(it["Month"]):
                continue
            if it.get("Weekday") is not None and d.isoweekday() % 7 != int(it["Weekday"]) % 7:
                continue
            hit = next((dt.datetime.combine(d, dt.time(h, m)) for h in hours for m in mins
                        if dt.datetime.combine(d, dt.time(h, m)) >= start), None)
            if hit:
                if best is None or hit < best:
                    best = hit
                break
    if len(_next_cache) > 500:
        _next_cache.clear()
    _next_cache[key] = best
    return best


def costs_today():
    out = {}
    today = dt.date.today().isoformat()
    for f in sorted(glob.glob(os.path.join(COSTS_DIR, "*.jsonl")))[-2:]:
        try:
            lines = open(f, encoding="utf-8", errors="replace").read().splitlines()   # whole file: tail() undercounted
        except OSError:
            continue
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if str(e.get("at", "")).startswith(today):
                out[e.get("job")] = out.get(e.get("job"), 0) + float(e.get("cost_usd") or 0)
    return out


def browser_lock():
    if not os.path.isdir(BROWSER_LOCK):
        return None
    rd = lambda n: (open(os.path.join(BROWSER_LOCK, n)).read().strip() if os.path.exists(os.path.join(BROWSER_LOCK, n)) else "")
    return {"job": rd("job"), "pid": rd("pid"), "since": rd("since")}


SESSIONS_DIR = os.path.join(HOME, ".claude/sessions")
PROJECTS_DIR = os.path.join(HOME, ".claude/projects")
_title_cache = {}
_sid_path = {}


def _transcript_title(path):
    """Newest AI title of a Claude Code transcript; falls back to the latest prompt. Cached by mtime."""
    try:
        st = os.stat(path)
    except OSError:
        return "", ""
    key = (path, st.st_mtime, st.st_size)
    if key in _title_cache:
        return _title_cache[key]
    title = prompt = ""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, st.st_size - 900_000))
            for line in fh.read().decode("utf-8", "replace").splitlines():
                if '"ai-title"' in line:
                    try:
                        title = json.loads(line).get("aiTitle") or title
                    except ValueError:
                        pass
                elif '"last-prompt"' in line:
                    try:
                        prompt = json.loads(line).get("lastPrompt") or prompt
                    except ValueError:
                        pass
    except OSError:
        pass
    _title_cache.clear() if len(_title_cache) > 200 else None
    _title_cache[key] = (title.strip(), " ".join(prompt.split()))
    return _title_cache[key]


def session_info(pid):
    """Name and focus of a live Claude Code session: always returns a title."""
    try:
        meta = json.load(open(os.path.join(SESSIONS_DIR, f"{pid}.json")))
    except (OSError, ValueError):
        meta = {}
    title = prompt = ""
    sid = meta.get("sessionId")
    if sid:
        path = _sid_path.get(sid)
        if not path or not os.path.exists(path):
            path = next(iter(glob.glob(os.path.join(PROJECTS_DIR, "*", f"{sid}.jsonl"))), None)
            _sid_path[sid] = path
        if path:
            title, prompt = _transcript_title(path)
    if not title and prompt:
        title = prompt[:70] + ("…" if len(prompt) > 70 else "")
    if not title:
        title = "New session, nothing asked yet"
    return {"title": title, "last_prompt": prompt[:240], "state": meta.get("status", "")}


def claude_sessions(ps, job_pids):
    out = []
    for pid, r in ps.items():
        cmd = r["cmd"]
        if not re.match(r"^(\S*/)?claude(\s|$)", cmd):
            continue
        owner, p, hops = None, r["ppid"], 0
        while p and p > 1 and hops < 12:
            if p in job_pids:
                owner = job_pids[p]
                break
            p = ps.get(p, {}).get("ppid")
            hops += 1
        headless = " -p" in cmd or "--print" in cmd
        model = re.search(r"--model\s+(\S+)", cmd)
        rest = cmd.split(" ", 1)[1] if " " in cmd else ""
        rest = re.sub(r"--\S+(\s+(?!-)\S+)?", " ", rest).replace("\\012", "\n")
        rest = re.sub(r"(^|\s)-p(\s|$)", " ", rest)
        task = next((l.strip(" #") for l in rest.split("\n") if l.strip(" #")), "")
        out.append({"pid": pid, "elapsed": etime_seconds(r["etime"]), "kind": "headless" if headless else "interactive",
                    "job": owner, "model": model.group(1) if model else "", "cwd": "", "task": task[:220],
                    **(session_info(pid) if not headless and not owner else {"title": "", "last_prompt": "", "state": ""})})
    if out:
        lsof = sh(["lsof", "-a", "-d", "cwd", "-p", ",".join(str(o["pid"]) for o in out), "-Fpn"], timeout=4)
        cwd, cur = {}, None
        for l in lsof.splitlines():
            if l.startswith("p"):
                cur = int(l[1:])
            elif l.startswith("n") and cur:
                cwd[cur] = l[1:].replace(HOME, "~")
        for o in out:
            o["cwd"] = cwd.get(o["pid"], "")
            if not o["job"]:
                o["job"] = next((lab for d, lab in CWD_JOBS.items() if o["cwd"].startswith(d)), None)
    out.sort(key=lambda x: x["elapsed"])
    return out


def state():
    now = dt.datetime.now()
    lc, dis, notes, ps, costs = launchctl_list(), disabled_set(), register_notes(), ps_table(), costs_today()
    ledger, since = kpis.ledger_counts()
    cwin = kpis.costs_window(COSTS_DIR)
    jobs, job_pids = [], {}
    files = sorted(glob.glob(os.path.join(AGENTS_DIR, LABEL_PREFIX + "*.plist")))
    plists = []
    for f in files:
        try:
            plists.append(plistlib.load(open(f, "rb")))
        except Exception:
            continue
    # a log that several jobs write or read cannot tell when THIS job ran
    uses = {}
    for p in plists:
        lab = p.get("Label")
        own = {p.get("StandardOutPath"), p.get("StandardErrorPath")}
        cfg = kpis.KPI.get(lab) or {}
        own |= set(kpis._logs(cfg, p.get("StandardOutPath") or "")) if cfg else set()
        for x in own:
            if x:
                uses.setdefault(os.path.expanduser(x), set()).add(lab)
    shared = {x for x, labs in uses.items() if len(labs) > 1}
    for p in plists:
        label = p.get("Label") or os.path.basename(f)[:-6]
        info = lc.get(label)
        log = p.get("StandardOutPath") or p.get("StandardErrorPath") or ""
        try:
            lk = kpis.log_kpis(label, log) or {}
        except Exception as e:      # one bad KPI must never take the whole page down
            lk = {"kpis": [{"name": "KPI could not be read", "d24": None, "d7": None, "err": str(e)[:120]}]}
        led = ledger.get(label, {"r24": 0, "r7": 0, "f24": 0, "f7": 0})
        # last run = newest of: the run ledger, and the job's logs that no other job shares
        cands = [led.get("last")]
        cfg = kpis.KPI.get(label) or {}
        for x in {log} | (set(kpis._logs(cfg, log)) if cfg else set()):
            x = os.path.expanduser(x) if x else x
            if x and x not in shared:
                try:
                    cands.append(os.path.getmtime(x))
                except OSError:
                    pass
        last = max([c for c in cands if c] or [None])
        pid = info["pid"] if info else None
        running_for = None
        if pid:
            job_pids[pid] = label
            if pid in ps:
                running_for = etime_seconds(ps[pid]["etime"])
        nxt = None
        if info is not None and label not in dis:
            if p.get("StartInterval") and last:
                iv = int(p["StartInterval"])
                nxt = last + iv
                if nxt < time.time():   # a long run or a quiet log: the next tick after now
                    nxt = time.time() + iv - (time.time() - last) % iv
            elif p.get("StartCalendarInterval"):
                n = next_calendar_run(p["StartCalendarInterval"], now)
                nxt = n.timestamp() if n else None
        if label in dis:
            st = "paused"
        elif not info:
            st = "not loaded"
        elif pid:
            st = "running"
        elif info["status"] not in (0, None):
            st = "failed"
        else:
            st = "idle"
        reason = ""
        if st == "failed" and info and info["status"] in EXIT_MEANING.get(label, {}):
            st, reason = EXIT_MEANING[label][info["status"]]
        kill = next((x for x in PAUSE_FILES.get(label, ()) if os.path.exists(os.path.expanduser(x))), None)
        if kill and st in ("idle", "failed", "running"):
            st, reason = "paused", f"Switched off on purpose ({os.path.basename(kill)} file). Not broken."
        if st == "failed" and not reason and info:
            reason = f"Last run ended with error code {info['status']}."
        overdue = False
        if st == "running" and running_for and not p.get("KeepAlive"):
            limit = max(3 * int(p.get("StartInterval") or 0), 4 * 3600)
            if running_for > limit:
                overdue, reason = True, f"Running for {running_for // 3600} h, may be stuck."
        elif st in ("idle", "failed") and last and info is not None and label not in dis:
            if p.get("StartInterval"):
                overdue = time.time() - last > 3 * int(p["StartInterval"]) + 900
            elif p.get("StartCalendarInterval"):
                due = next_calendar_run(p["StartCalendarInterval"], dt.datetime.fromtimestamp(last))
                overdue = bool(due and due.timestamp() < time.time() - 2 * 3600)
        from_log = lk.get("runs7") is not None
        activity = {
            "runs24": lk["runs24"] if from_log else led["r24"], "runs7": lk["runs7"] if from_log else led["r7"],
            "runs_from": "log" if from_log else "ledger", "fails24": led["f24"], "fails7": led["f7"],
            "kpis": lk.get("kpis", []), "cost24": round(cwin.get(label, {}).get("c24", 0), 2),
            "cost7": round(cwin.get(label, {}).get("c7", 0), 2),
        }
        args = p.get("ProgramArguments") or [p.get("Program", "")]
        script = next((a for a in reversed(args) if "/" in a and not a.startswith("-")), " ".join(args))
        jobs.append({
            "label": label, "name": nice_name(label), "area": area_of(label), "group": "growth" if label in GROWTH else "admin", "status": st,
            "exit": info["status"] if info else None, "pid": pid, "running_for": running_for,
            "schedule": schedule_text(p), "reason": reason, "overdue": overdue, "last": last, "next": nxt, "log": log.replace(HOME, "~"),
            "keep_alive": bool(p.get("KeepAlive")),
            "note": notes.get(label, ""), "cost_today": round(costs.get(label, 0), 2),
            "script": script.replace(HOME, "~")[:300], "self": label == SELF_LABEL, "activity": activity,
        })
    sessions = claude_sessions(ps, job_pids)
    return {
        "now": time.time(), "host": os.uname().nodename, "built": time.time(),
        "jobs": jobs, "sessions": sessions, "browser_lock": browser_lock(),
        "cost_today": round(sum(costs.values()), 2), "actions": recent_actions(), "ledger_since": since,
    }


_built = {"json": None, "t": 0}
_wake = threading.Event()


def _builder():
    """Builds the page data every 5 s in one thread, so any number of open tabs costs one build."""
    while True:
        try:
            _built.update(json=json.dumps(state()), t=time.time())
        except Exception as e:
            _built["error"] = str(e)[:300]
        _wake.wait(5)
        _wake.clear()


def cached_state():
    if not _built["json"] or time.time() - _built["t"] > 60:
        _built.update(json=json.dumps(state()), t=time.time())
    return _built["json"]


def job_log(label):
    """Last 40 lines of the job's newest log (its launchd log or its own result log)."""
    path = plist_path(label)
    if not path:
        return {"lines": [], "path": ""}
    p = plistlib.load(open(path, "rb"))
    log = p.get("StandardOutPath") or p.get("StandardErrorPath") or ""
    cfg = kpis.KPI.get(label) or {}
    cands = [x for x in {log, p.get("StandardErrorPath")} | (set(kpis._logs(cfg, log)) if cfg else set()) if x]
    cands = [os.path.expanduser(x) for x in cands if os.path.exists(os.path.expanduser(x))]
    if not cands:
        return {"lines": [], "path": ""}
    best = max(cands, key=os.path.getmtime)
    return {"lines": [l for l in tail(best, 60) if l.strip()][-40:], "path": best.replace(HOME, "~")}


# ---------- actions ----------
def plist_path(label):
    for f in glob.glob(os.path.join(AGENTS_DIR, LABEL_PREFIX + "*.plist")):
        try:
            if (plistlib.load(open(f, "rb")).get("Label") or os.path.basename(f)[:-6]) == label:
                return f
        except Exception:
            pass
    return None


def descendants(pid):
    ps = ps_table()
    kids, frontier = [], [pid]
    while frontier:
        cur = frontier.pop()
        for p, r in ps.items():
            if r["ppid"] == cur and p not in kids:
                kids.append(p)
                frontier.append(p)
    return kids


def kill_tree(pid):
    tree = descendants(pid) + [pid]
    for p in tree:
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass

    def finish():
        time.sleep(4)
        for p in tree:
            try:
                os.kill(p, signal.SIGKILL)   # claude ignores SIGTERM at times (2026-12-11)
            except OSError:
                pass
    threading.Thread(target=finish, daemon=True).start()
    return len(tree)


def log_action(text):
    with open(ACTION_LOG, "a") as f:
        f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {text}\n")


def recent_actions():
    return [l for l in tail(ACTION_LOG, 8) if l.strip()][::-1]


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    return r.returncode, (r.stderr or r.stdout).strip()


def do_action(a):
    kind, label = a.get("action"), a.get("label") or ""
    svc = f"gui/{UID}/{label}"
    if kind == "session_stop":
        pid = int(a.get("pid") or 0)
        live = {x["pid"]: x for x in claude_sessions(ps_table(), {})}
        if pid not in live:
            return False, "That Claude process is no longer running."
        n = kill_tree(pid)
        log_action(f"ended Claude session pid {pid} ({live[pid]['kind']}, {live[pid]['cwd']}), {n} processes")
        return True, f"Ended Claude process {pid}."
    path = plist_path(label)
    if not path:
        return False, "Unknown job."
    if label == SELF_LABEL and kind in ("pause", "stop", "run"):
        return False, "The monitor cannot pause or restart itself from its own window."
    lc = launchctl_list().get(label)
    if kind == "run":
        if not lc:
            return False, "The job is paused or not loaded. Resume it first."
        if lc["pid"]:
            return False, "It is already running."
        rc, out = run(["launchctl", "kickstart", svc])
        log_action(f"run now {label} rc={rc}")
        return rc == 0, "Started." if rc == 0 else out or "launchctl refused."
    if kind == "stop":
        if not lc or not lc["pid"]:
            return False, "It is not running right now."
        n = kill_tree(lc["pid"])
        log_action(f"stopped current run of {label} (pid {lc['pid']}, {n} processes)")
        keep = plistlib.load(open(path, "rb")).get("KeepAlive")
        return True, "Restarting." if keep else "Stopped this run. The schedule stays on."
    if kind == "pause":
        rc1, out1 = run(["launchctl", "disable", svc])
        rc, out = run(["launchctl", "bootout", svc]) if lc else (0, "")
        if rc1 != 0 or label not in disabled_set():
            log_action(f"pause of {label} FAILED: {(out1 or out or '').strip()[:200]}")
            return False, "macOS did not pause it: " + ((out1 or out or "").strip()[:160] or "unknown error")
        log_action(f"paused {label}")
        return True, "Paused. It will not run again until you press Resume."
    if kind == "resume":
        rc0, out0 = run(["launchctl", "enable", svc])
        if rc0 != 0 or label in disabled_set():
            log_action(f"resume {label} failed: {out0[:200]}")
            return False, "macOS did not resume it: " + (out0[:160] or "unknown error")
        if not launchctl_list().get(label):
            rc, out = run(["launchctl", "bootstrap", f"gui/{UID}", path])
            if rc != 0 and "already" not in out.lower():
                log_action(f"resume {label} failed: {out[:200]}")
                return False, out or "launchctl refused."
        log_action(f"resumed {label}")
        return True, "Resumed. It runs on its normal schedule again."
    if kind in ("log", "finder"):
        p = plistlib.load(open(path, "rb"))
        if kind == "log":
            target = p.get("StandardOutPath") or p.get("StandardErrorPath")
            if not target or not os.path.exists(target):
                return False, "This job has no log file yet."
            subprocess.Popen(["open", "-a", "Console", target])
            return True, "Opened the log in Console."
        args = p.get("ProgramArguments") or []
        cand = [x for x in args if x.startswith("/") and os.path.exists(x) and not x.startswith(("/bin/", "/usr/"))]
        if not cand:
            m = re.findall(r"(/Users/[^'\"]+?\.(?:sh|py|mjs|js))", " ".join(args))
            cand = [x for x in m if os.path.exists(x)]
        subprocess.Popen(["open", "-R", cand[-1] if cand else path])
        return True, "Shown in Finder."
    return False, "Unknown action."


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if (host not in ("127.0.0.1", "localhost") or self.headers.get("Origin") not in ORIGINS
                or not secrets.compare_digest((self.headers.get("X-GOI-Token") or "").encode("utf-8", "replace"), TOKEN.encode())):
            return self._send(403, json.dumps({"ok": False, "msg": "forbidden"}), "application/json")
        if self.path != "/api/action":
            return self._send(404, "not found", "text/plain")
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 4000)
            ok, msg = do_action(json.loads(self.rfile.read(n) or b"{}"))
            _wake.set()             # rebuild the page data now, so the result shows at once
        except Exception as e:
            ok, msg = False, f"Error: {e}"
        self._send(200, json.dumps({"ok": ok, "msg": msg}), "application/json")

    def do_GET(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return self._send(403, "forbidden", "text/plain")
        try:
            if self.path.startswith("/api/state"):
                return self._send(200, cached_state(), "application/json")
            if self.path.startswith("/api/log"):
                from urllib.parse import urlparse, parse_qs
                label = (parse_qs(urlparse(self.path).query).get("label") or [""])[0]
                return self._send(200, json.dumps(job_log(label)), "application/json")
        except Exception as e:
            return self._send(500, json.dumps({"error": str(e)[:300]}), "application/json")
        if self.path in ("/", "/index.html"):
            return self._send(200, open(os.path.join(HERE, "index.html"), encoding="utf-8").read().replace("%%TOKEN%%", TOKEN), "text/html; charset=utf-8")
        self._send(404, "not found", "text/plain")


if __name__ == "__main__":
    kpis.start_ledger(lambda: [os.path.basename(f)[:-6] for f in glob.glob(os.path.join(AGENTS_DIR, LABEL_PREFIX + "*.plist"))])
    threading.Thread(target=_builder, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
