#!/usr/bin/env python3
"""Homelab status for the Car Thing. Listens on 127.0.0.1:8770 only;
the Car Thing reaches it through `adb reverse tcp:8770 tcp:8770`."""
import json, os, re, subprocess, threading, time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))


def load_env(path):
    """Read KEY=VALUE lines from .env next to this file. Real env vars win."""
    try:
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


load_env(os.path.join(HERE, ".env"))
E = os.environ.get
DNS_SERVER = E("DNS_SERVER", "192.168.1.1")
PING_TARGET = E("PING_TARGET", "9.9.9.9")
BASIC_MEMORY_URL = E("BASIC_MEMORY_URL", "")
ADGUARD_CT = int(E("ADGUARD_CT", "101"))
SERVICES_CT = int(E("SERVICES_CT", "102"))
CONTAINERS_EXPECTED = int(E("CONTAINERS_EXPECTED", "0"))
BACKUP_UNIT = E("BACKUP_UNIT", "")
# BOXES=name=ip,name=ip  -> LAN machines to ping (falls back to Tailscale peer state)
BOXES = [tuple(b.split("=", 1)) for b in E("BOXES", "").split(",") if "=" in b]
WX_LAT, WX_LON, WX_TZ = E("WX_LAT", "40.71"), E("WX_LON", "-74.01"), E("WX_TZ", "America/New_York")
PORT = int(E("PORT", "8770"))
INTERVAL = 30
STATE = {"checks": [], "updated": 0}
LOCK = threading.Lock()


def sh(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip()
    except subprocess.TimeoutExpired:
        return 124, ""


def check(name, fn):
    try:
        status, value = fn()
    except Exception as e:  # a broken check must not kill the page
        status, value = "bad", "error: %s" % type(e).__name__
    return {"name": name, "status": status, "value": value}


def host_cpu():
    load = os.getloadavg()[0]
    n = os.cpu_count() or 1
    st = "ok" if load < n * 0.7 else ("warn" if load < n else "bad")
    return st, "load %.2f" % load


def host_mem():
    m = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":")
        m[k] = int(v.split()[0])
    pct = 100 * (1 - m["MemAvailable"] / m["MemTotal"])
    st = "ok" if pct < 80 else ("warn" if pct < 92 else "bad")
    return st, "%d%% used" % pct


def host_disk():
    _, out = sh("pvesm status")
    worst = 0.0
    for line in out.splitlines()[1:]:
        f = line.split()
        if len(f) >= 7 and f[2] == "active":
            worst = max(worst, float(f[6].rstrip("%")))
    st = "ok" if worst < 80 else ("warn" if worst < 90 else "bad")
    return st, "%d%% max" % worst


def uptime():
    s = float(open("/proc/uptime").read().split()[0])
    d, h = int(s // 86400), int(s % 86400 // 3600)
    return "ok", ("%dd %dh" % (d, h)) if d else "%dh %dm" % (h, int(s % 3600 // 60))


def ct(vmid):
    def f():
        _, out = sh("pct status %d" % vmid)
        return ("ok" if "running" in out else "bad"), out.replace("status: ", "")
    return f


def adguard():
    rc, out = sh("dig @%s example.com +short +time=2 +tries=1" % DNS_SERVER)
    ok = rc == 0 and re.search(r"\d+\.\d+\.\d+\.\d+", out or "")
    return ("ok", "resolving") if ok else ("bad", "no answer")


def internet():
    rc, out = sh("ping -c1 -W2 %s" % PING_TARGET)
    m = re.search(r"time=([\d.]+)", out)
    return ("ok", "%s ms" % m.group(1)) if rc == 0 and m else ("bad", "offline")


def basic_memory():
    _, code = sh("curl -s -o /dev/null -w '%%{http_code}' -m 6 '%s'" % BASIC_MEMORY_URL)
    return ("ok", "healthy") if code in ("400", "405", "406", "401") else ("bad", "HTTP %s" % (code or "timeout"))


def docker():
    _, out = sh("pct exec %d -- docker ps --format '{{.Names}} {{.Status}}'" % SERVICES_CT)
    lines = [l for l in out.splitlines() if l.strip()]
    up = [l for l in lines if " Up " in " %s " % l and "unhealthy" not in l]
    want = CONTAINERS_EXPECTED or len(lines)
    st = "ok" if len(up) >= want else "bad"
    return st, "%d/%d up" % (len(up), want)


def backup():
    _, out = sh("pct exec %d -- systemctl show %s -p Result -p ExecMainExitTimestampMonotonic" % (SERVICES_CT, BACKUP_UNIT))
    kv = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
    if kv.get("Result") != "success":
        return "bad", kv.get("Result", "unknown")
    # compare against container-independent clock: use timestamp line instead
    _, ts = sh("pct exec %d -- systemctl show %s -p ExecMainExitTimestamp --value" % (SERVICES_CT, BACKUP_UNIT))
    try:
        t = datetime.strptime(" ".join(ts.split()[1:3]), "%Y-%m-%d %H:%M:%S")
        age = (datetime.now() - t).total_seconds() / 60
    except Exception:
        return "warn", "no timestamp"
    st = "ok" if age < 35 else ("warn" if age < 90 else "bad")
    return st, "%d min ago" % age


def tailscale():
    rc, out = sh("tailscale status --json")
    d = json.loads(out)
    st = d.get("BackendState")
    return ("ok", "running") if st == "Running" else ("bad", st or "down")


def box(name, lan_ip):
    def f():
        rc, _ = sh("ping -c1 -W2 %s" % lan_ip)
        if rc == 0:
            return "ok", "online"
        _, out = sh("tailscale status --json")
        for p in json.loads(out).get("Peer", {}).values():
            if p.get("HostName") == name and p.get("Online"):
                return "warn", "tailnet only"
        return "bad", "offline"
    return f


def nic():
    _, out = sh("journalctl -k -b --no-pager | grep -c 'Hardware Unit Hang'")
    n = int(out or 0)
    return ("ok" if n == 0 else ("warn" if n < 5 else "bad")), "%d hangs" % n


CHECKS = [
    ("Proxmox CPU", host_cpu), ("Memory", host_mem), ("Storage", host_disk), ("Uptime", uptime),
    ("AdGuard CT", ct(ADGUARD_CT)), ("Services CT", ct(SERVICES_CT)), ("DNS", adguard), ("Internet", internet),
] + ([("Basic Memory", basic_memory)] if BASIC_MEMORY_URL else []) + [
    ("Containers", docker),
] + ([("Git backup", backup)] if BACKUP_UNIT else []) + [
    ("Tailscale", tailscale),
] + [(n, box(n, ip)) for n, ip in BOXES] + [("NIC", nic)]


REFRESH = threading.Event()
HIST_LEN = 120  # 120 x 30 s = 1 hour
STATUS_HIST = {}  # check name -> deque of "ok"/"warn"/"bad"
SERIES = {"load": deque(maxlen=HIST_LEN), "mem": deque(maxlen=HIST_LEN), "ping": deque(maxlen=HIST_LEN)}


def num(s):
    m = re.search(r"[\d.]+", s or "")
    return float(m.group(0)) if m else None


def loop():
    while True:
        results = [check(n, f) for n, f in CHECKS]
        by = {c["name"]: c for c in results}
        with LOCK:
            STATE["checks"] = results
            STATE["updated"] = time.time()
            for c in results:
                STATUS_HIST.setdefault(c["name"], deque(maxlen=HIST_LEN)).append(c["status"])
            SERIES["load"].append(round(os.getloadavg()[0], 2))
            SERIES["mem"].append(num(by.get("Memory", {}).get("value")))
            p = by.get("Internet", {})
            SERIES["ping"].append(num(p.get("value")) if p.get("status") == "ok" else None)
        REFRESH.wait(INTERVAL)
        REFRESH.clear()


# ---- detail data for the extra pages (view only) ----
DETAIL = {}
AG_CODE = r"""
import json,os,collections,datetime
p='/opt/AdGuardHome/data/querylog.json'
day=datetime.datetime.now().strftime('%Y-%m-%d')
f=open(p,'rb');sz=os.path.getsize(p);f.seek(max(0,sz-120*1024*1024))
if f.tell():f.readline()
n=b=0;top=collections.Counter();pre=('{"T":"'+day).encode()
for l in f:
    if not l.startswith(pre):continue
    n+=1
    if b'"IsFiltered":true' in l:
        b+=1
        try:top[json.loads(l)['QH']]+=1
        except Exception:pass
print(json.dumps({'queries':n,'blocked':b,'top':top.most_common(4)}))
"""


def gb(b):
    return "%.1fG" % (b / 1073741824.0)


def dur(s):
    s = int(s or 0)
    d, h = s // 86400, s % 86400 // 3600
    return ("%dD %dH" % (d, h)) if d else "%dH %dM" % (h, s % 3600 // 60)


def collect_detail(adguard_too):
    d = {}
    _, out = sh("pvesh get /cluster/resources --output-format json", timeout=20)
    res = json.loads(out or "[]")
    d["node"] = [{"cpu": round(100 * (r.get("cpu") or 0)), "mem": gb(r.get("mem") or 0),
                  "maxmem": gb(r.get("maxmem") or 0), "up": dur(r.get("uptime"))}
                 for r in res if r.get("type") == "node"][:1]
    d["guests"] = [{"id": r.get("vmid"), "name": (r.get("name") or "").upper(), "status": r.get("status"),
                    "cpu": round(100 * (r.get("cpu") or 0)), "mem": gb(r.get("mem") or 0),
                    "maxmem": gb(r.get("maxmem") or 0), "up": dur(r.get("uptime"))}
                   for r in sorted(res, key=lambda r: r.get("vmid") or 0) if r.get("type") in ("lxc", "qemu")]
    d["storage"] = [{"name": r.get("storage", "").upper(), "pct": round(100.0 * r["disk"] / r["maxdisk"]),
                     "used": gb(r["disk"]), "size": gb(r["maxdisk"])}
                    for r in res if r.get("type") == "storage" and r.get("maxdisk")]
    _, out = sh("pct exec %d -- docker ps -a --format '{{.Names}}|{{.Status}}'" % SERVICES_CT)
    d["containers"] = [dict(zip(("name", "status"), l.split("|", 1))) for l in out.splitlines() if "|" in l]
    _, out = sh("pct exec %d -- journalctl -u %s -n 60 --no-pager -o short-iso"
                " | grep -E 'Finished|Failed with'" % (SERVICES_CT, BACKUP_UNIT)) if BACKUP_UNIT else (0, "")
    runs = []
    for l in out.splitlines()[-6:][::-1]:
        runs.append({"t": l[11:16], "ok": "Finished" in l})
    d["backups"] = runs
    _, out = sh("tailscale status --json")
    try:
        peers = json.loads(out).get("Peer", {}).values()
        d["peers"] = sorted(({"name": (p.get("HostName") or "?").upper(), "online": bool(p.get("Online")),
                              "os": (p.get("OS") or "").upper()} for p in peers),
                            key=lambda p: (not p["online"], p["name"]))
    except Exception:
        d["peers"] = []
    if adguard_too:
        try:
            r = subprocess.run(["pct", "exec", str(ADGUARD_CT), "--", "python3", "-c", AG_CODE],
                               capture_output=True, text=True, timeout=60)
            d["adguard"] = json.loads(r.stdout)
        except Exception:
            d["adguard"] = None
    return d


def detail_loop():
    n = 0
    while True:
        try:
            d = collect_detail(n % 10 == 0)  # AdGuard log scan every ~10 min
            if "adguard" not in d:
                d["adguard"] = DETAIL.get("adguard")
            with LOCK:
                DETAIL.update(d)
                DETAIL["at"] = time.time()
        except Exception:
            pass
        n += 1
        REFRESH_D.wait(60)
        REFRESH_D.clear()


REFRESH_D = threading.Event()


# Weather: Open-Meteo (no key), location from .env, every 15 min.
WEATHER = {}
WX_URL = ("https://api.open-meteo.com/v1/forecast?latitude=" + WX_LAT + "&longitude=" + WX_LON +
          "&current=temperature_2m,weather_code"
          "&hourly=temperature_2m,weather_code,precipitation_probability"
          "&daily=temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max"
          "&temperature_unit=fahrenheit&timezone=" + WX_TZ.replace("/", "%2F") + "&forecast_days=6")


def wx_kind(code):
    if code == 0: return "CLEAR", "sun"
    if code in (1, 2): return "PARTLY CLOUDY", "partly"
    if code == 3: return "CLOUDY", "cloud"
    if code in (45, 48): return "FOG", "fog"
    if code in (71, 73, 75, 77, 85, 86): return "SNOW", "snow"
    if code >= 95: return "STORMS", "storm"
    return "RAIN", "rain"


def weather_loop():
    import urllib.request
    while True:
        try:
            d = json.load(urllib.request.urlopen(WX_URL, timeout=15))
            label, icon = wx_kind(int(d["current"]["weather_code"]))
            WEATHER["now"] = {"temp": round(d["current"]["temperature_2m"]), "label": label, "icon": icon,
                              "hi": round(d["daily"]["temperature_2m_max"][0]),
                              "lo": round(d["daily"]["temperature_2m_min"][0]), "at": time.time()}
            h, dy = d["hourly"], d["daily"]
            start = h["time"].index(d["current"]["time"][:13] + ":00") if (d["current"]["time"][:13] + ":00") in h["time"] else 0
            hours = []
            for i in range(start + 1, min(start + 13, len(h["time"]))):
                hr = int(h["time"][i][11:13])
                hours.append({"h": "%d%s" % (hr % 12 or 12, "A" if hr < 12 else "P"),
                              "temp": round(h["temperature_2m"][i]), "icon": wx_kind(int(h["weather_code"][i]))[1],
                              "pop": h["precipitation_probability"][i] or 0})
            days = []
            for i in range(1, len(dy["time"])):
                dt = datetime.strptime(dy["time"][i], "%Y-%m-%d")
                days.append({"d": dt.strftime("%a").upper(), "hi": round(dy["temperature_2m_max"][i]),
                             "lo": round(dy["temperature_2m_min"][i]),
                             "label": wx_kind(int(dy["weather_code"][i]))[0],
                             "icon": wx_kind(int(dy["weather_code"][i]))[1],
                             "pop": dy["precipitation_probability_max"][i] or 0})
            WEATHER["now"]["pop"] = dy["precipitation_probability_max"][0] or 0
            WEATHER["hours"], WEATHER["days"] = hours, days
            time.sleep(900)
        except Exception:
            time.sleep(120)


GROUPS = [
    ("PROXMOX", ["Proxmox CPU", "Memory", "Storage"]),
    ("ADGUARD", ["AdGuard CT", "DNS"]),
    ("MEMORY", ["Basic Memory", "Containers", "Services CT"]),
    ("BACKUP", ["Git backup"]),
    ("AGENTS", [n for n, _ in BOXES]),
    ("NETWORK", ["Internet", "Tailscale", "NIC"]),
]
RANK = {"ok": 0, "warn": 1, "bad": 2}
SHORT = {"Proxmox CPU": "", "Memory": "RAM", "Storage": "DISK", "AdGuard CT": "CT",
         "DNS": "DNS", "Basic Memory": "", "Containers": "", "Services CT": "CT",
         "Git backup": "",
         "Internet": "PING", "Tailscale": "TS", "NIC": ""}


def groups(checks):
    by = {c["name"]: c for c in checks}
    out = []
    for gname, names in GROUPS:
        cs = [by[n] for n in names if n in by]
        if not cs:
            continue
        worst = max(cs, key=lambda c: RANK.get(c["status"], 2))["status"]
        shown = [c for c in cs if c["status"] != "ok"] or cs
        parts = [("%s %s" % (SHORT.get(c["name"], c["name"]), c["value"])).strip().upper() for c in shown[:2]]
        out.append({"name": gname, "status": worst, "detail": "  ".join(parts)})
    return out


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype):
        b = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/api/status"):
            with LOCK:
                s = dict(STATE)
            s["now"] = datetime.now().strftime("%a %b %-d  %-I:%M %p")
            s["epoch"] = time.time()
            s["tzoff"] = datetime.now().astimezone().utcoffset().total_seconds()
            s["groups"] = groups(s["checks"])
            s["weather"] = WEATHER.get("now")
            self.send(json.dumps(s), "application/json")
        elif self.path.startswith("/api/detail"):
            with LOCK:
                s = {"detail": dict(DETAIL),
                     "series": {k: list(v) for k, v in SERIES.items()},
                     "hist": {k: list(v) for k, v in STATUS_HIST.items()}}
            s["hours"], s["days"] = WEATHER.get("hours", []), WEATHER.get("days", [])
            s["cfg"] = {"adguard_ct": ADGUARD_CT, "services_ct": SERVICES_CT, "ping": PING_TARGET,
                        "boxes": dict((n.upper(), ip) for n, ip in BOXES)}
            self.send(json.dumps(s), "application/json")
        elif self.path in ("/", "/index.html"):
            self.send(open(os.path.join(HERE, "index.html")).read(), "text/html; charset=utf-8")
        else:
            self.send_error(404)

    def do_POST(self):
        # Only action: rerun the read-only checks now. Changes nothing on the server.
        if self.path.startswith("/api/refresh"):
            REFRESH.set()
            REFRESH_D.set()
            self.send('{"ok":true}', "application/json")
        else:
            self.send_error(404)


if __name__ == "__main__":
    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=detail_loop, daemon=True).start()
    threading.Thread(target=weather_loop, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
