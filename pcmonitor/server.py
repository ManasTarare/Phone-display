"""PC Monitor server: collects live stats from this PC and serves them to the phone app.

Run:   python server.py               Wi-Fi + USB (default)
       python server.py --usb-only    only reachable through a USB cable (adb reverse)
       python server.py --name "Gaming PC"   name shown on the phone

Pairing: the first time a phone opens the app, this window asks "Allow? (Y/N)".
Press Y and that phone is remembered (paired-phones.json). Delete that file to forget all phones.
"""
import hmac
import json
import os
import platform
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

try:
    import psutil
except ImportError:
    sys.exit("psutil is missing. Install it with:  python -m pip install psutil")

PORT = 8765
BEACON_PORT = 8766
HERE = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0
PAIRED_FILE = os.path.join(HERE, "paired-phones.json")


def arg(flag, default=None):
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return default


NAME = arg("--name") or socket.gethostname()


# ---------------------------------------------------------------- pairing ----
class Pairing:
    """Phones ask to pair; the person at the PC presses Y or N. Approved phones get a long random token."""

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}   # request id -> {"name", "ip", "t", "state", "token"}
        self.asking = None  # request id currently shown in the window
        try:
            with open(PAIRED_FILE) as f:
                self.phones = json.load(f)  # token -> {"name", "since"}
        except (OSError, ValueError):
            self.phones = {}

    def save(self):
        with open(PAIRED_FILE, "w") as f:
            json.dump(self.phones, f, indent=1)

    def is_paired(self, token):
        if not token:
            return False
        with self.lock:
            return any(hmac.compare_digest(token, t) for t in self.phones)

    def request(self, rid, name, ip):
        now = time.time()
        with self.lock:
            for k in [k for k, v in self.pending.items() if now - v["t"] > 180]:
                del self.pending[k]
            if rid not in self.pending:
                if len(self.pending) >= 3:
                    return False  # don't let anyone flood the window
                self.pending[rid] = {"name": name, "ip": ip, "t": now, "state": "pending", "token": None}
        self.ask_next()
        return True

    def status(self, rid):
        with self.lock:
            p = self.pending.get(rid)
            if not p:
                return {"state": "unknown"}
            p["t"] = time.time()  # phone is still waiting
            if p["state"] == "approved":
                del self.pending[rid]
                return {"state": "approved", "token": p["token"]}
            if p["state"] == "denied":
                del self.pending[rid]
                return {"state": "denied"}
            return {"state": "pending"}

    def ask_next(self):
        with self.lock:
            if self.asking in self.pending and self.pending[self.asking]["state"] == "pending":
                return
            self.asking = next((k for k, v in self.pending.items() if v["state"] == "pending"), None)
            if not self.asking:
                return
            p = self.pending[self.asking]
        print("\a")
        print("  ==========================================")
        print(f"  Phone \"{p['name']}\" ({p['ip']}) wants to connect.")
        print("  Allow it?  Type Y and press Enter (or N to refuse)")
        print("  ==========================================")
        sys.stdout.flush()

    def answer(self, yes):
        with self.lock:
            rid = self.asking
            p = self.pending.get(rid) if rid else None
            if not p or p["state"] != "pending":
                return False
            if yes:
                token = secrets.token_urlsafe(24)
                p["state"], p["token"] = "approved", token
                self.phones[token] = {"name": p["name"], "since": time.strftime("%Y-%m-%d %H:%M")}
                self.save()
            else:
                p["state"] = "denied"
            self.asking = None
            name = p["name"]
        print(f"  {'Allowed' if yes else 'Refused'}: {name}\n")
        sys.stdout.flush()
        self.ask_next()
        return True


pairing = Pairing()


def console():
    """Reads Y / N typed in the PC Monitor window."""
    while True:
        try:
            line = input().strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if line in ("y", "yes"):
            if not pairing.answer(True):
                print("  No phone is waiting to connect.")
        elif line in ("n", "no"):
            if not pairing.answer(False):
                print("  No phone is waiting to connect.")

state = {"ready": False}
lock = threading.Lock()


def run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              creationflags=NO_WINDOW).stdout.strip()
    except Exception:
        return ""


def ps(command):
    return run(["powershell", "-NoProfile", "-Command", command]) if IS_WIN else ""


def static_info():
    """Things that don't change: names of CPU, GPU, disk, etc."""
    cpu = ps("(Get-CimInstance Win32_Processor).Name") or platform.processor() or platform.machine()
    gpus = [g for g in ps("(Get-CimInstance Win32_VideoController).Name").splitlines() if g]
    disks = []
    for line in ps("Get-PhysicalDisk | ForEach-Object { $_.FriendlyName + '|' + $_.MediaType + '|' + $_.HealthStatus }").splitlines():
        parts = line.split("|")
        if len(parts) == 3:
            disks.append({"name": parts[0].strip(), "type": parts[1], "health": parts[2]})
    return {
        "host": NAME,
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "cpu": cpu,
        "cores": psutil.cpu_count(logical=False),
        "threads": psutil.cpu_count(logical=True),
        "ram_total": psutil.virtual_memory().total,
        "boot": psutil.boot_time(),
        "gpus": gpus,
        "disks": disks,
    }


def nvidia():
    """NVIDIA GPU stats, if nvidia-smi is available. Other GPUs show as 'idle / no data'."""
    out = run(["nvidia-smi",
               "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,fan.speed",
               "--format=csv,noheader,nounits"], timeout=4)
    if not out:
        return None
    p = [x.strip() for x in out.splitlines()[0].split(",")]

    def num(s):
        try:
            return float(s)
        except ValueError:
            return None
    return {"name": p[0], "util": num(p[1]), "mem_used": num(p[2]), "mem_total": num(p[3]),
            "temp": num(p[4]), "power": num(p[5]), "fan": num(p[6]) if len(p) > 6 else None}


def top_apps(procs_cache, n_cpu):
    """Group running processes by app name, with CPU % and RAM."""
    apps = {}
    seen = set()
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            pid = p.pid
            seen.add(pid)
            if pid not in procs_cache:
                procs_cache[pid] = p
                p.cpu_percent(None)  # first call primes the counter
                cpu = 0.0
            else:
                cpu = procs_cache[pid].cpu_percent(None) / n_cpu
            name = (p.info["name"] or "?")
            if name in ("System Idle Process", "Idle"):
                continue
            mem = p.info["memory_info"].rss if p.info["memory_info"] else 0
            a = apps.setdefault(name, {"name": name.replace(".exe", ""), "cpu": 0.0, "mem": 0, "count": 0})
            a["cpu"] += cpu
            a["mem"] += mem
            a["count"] += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    for pid in list(procs_cache):
        if pid not in seen:
            del procs_cache[pid]
    lst = sorted(apps.values(), key=lambda a: (a["cpu"] * 4e8 + a["mem"]), reverse=True)
    return lst[:12], len(seen)


def sampler():
    info = static_info()
    n_cpu = psutil.cpu_count() or 1
    procs_cache = {}
    psutil.cpu_percent(None, percpu=True)
    net0 = psutil.net_io_counters()
    disk0 = psutil.disk_io_counters()
    t0 = time.time()
    gpu, apps, nproc = None, [], 0
    tick = 0
    while True:
        time.sleep(1)
        t = time.time()
        dt = max(t - t0, 0.001)
        per_core = psutil.cpu_percent(None, percpu=True)
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        net = psutil.net_io_counters()
        dio = psutil.disk_io_counters()
        try:
            freq = psutil.cpu_freq()
        except Exception:
            freq = None
        if tick % 2 == 0:
            gpu = nvidia()
            apps, nproc = top_apps(procs_cache, n_cpu)
        drives = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype:
                continue
            try:
                u = psutil.disk_usage(part.mountpoint)
                drives.append({"mount": part.mountpoint, "total": u.total, "used": u.used, "free": u.free})
            except OSError:
                pass
        try:
            bat = psutil.sensors_battery()
        except Exception:
            bat = None
        snap = {
            "ready": True,
            "time": t,
            "info": info,
            "cpu": {"total": sum(per_core) / len(per_core), "cores": per_core,
                    "mhz": freq.current if freq else None},
            "ram": {"total": vm.total, "used": vm.total - vm.available, "free": vm.available,
                    "percent": vm.percent, "swap_used": sw.used, "swap_total": sw.total},
            "gpu": gpu,
            "disk": {"drives": drives,
                     "read_bps": (dio.read_bytes - disk0.read_bytes) / dt if dio and disk0 else 0,
                     "write_bps": (dio.write_bytes - disk0.write_bytes) / dt if dio and disk0 else 0},
            "net": {"down_bps": (net.bytes_recv - net0.bytes_recv) / dt,
                    "up_bps": (net.bytes_sent - net0.bytes_sent) / dt,
                    "recv_total": net.bytes_recv, "sent_total": net.bytes_sent},
            "battery": {"percent": bat.percent, "plugged": bat.power_plugged} if bat else None,
            "apps": apps,
            "proc_count": nproc,
        }
        with lock:
            state.clear()
            state.update(snap)
        net0, disk0, t0 = net, dio, t
        tick += 1


RID_OK = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def q(self, key):
        return parse_qs(urlsplit(self.path).query).get(key, [""])[0]

    def allowed(self):
        """USB (localhost) is always allowed; Wi-Fi phones need a token you approved."""
        if self.client_address[0] in ("127.0.0.1", "::1"):
            return True
        return pairing.is_paired(self.q("k"))

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/hello":  # lets the app check its token without loading the page
            ok = self.allowed()
            self._json(200 if ok else 403, {"name": NAME, "ok": ok})
            return
        if path == "/pair/request":  # phone asks to be approved
            rid, name = self.q("id"), self.q("name").strip()[:40] or "Unknown phone"
            if not RID_OK.match(rid):
                self._json(400, {"error": "bad id"})
                return
            ok = pairing.request(rid, name, self.client_address[0])
            self._json(200 if ok else 429, {"ok": ok})
            return
        if path == "/pair/status":  # phone waits for the answer
            rid = self.q("id")
            self._json(200, pairing.status(rid) if RID_OK.match(rid) else {"state": "unknown"})
            return
        if not self.allowed():
            self._send(403, b"This phone is not paired.", "text/plain")
            return
        if path == "/api":
            with lock:
                body = json.dumps(state).encode()
            self._send(200, body, "application/json")
        elif path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def log_message(self, *args):
        pass


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "?"
    finally:
        s.close()


def beacon():
    """Say "I'm here" on the Wi-Fi every second so the phone app finds this PC by itself.
    The message holds only the port and PC name, never the pairing code."""
    msg = f"PCMON1 {PORT} {NAME}".encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    while True:
        ip = lan_ip()
        targets = ["255.255.255.255"]
        if ip.count(".") == 3:
            targets.append(ip.rsplit(".", 1)[0] + ".255")
        for t in targets:
            try:
                s.sendto(msg, (t, BEACON_PORT))
            except OSError:
                pass
        time.sleep(1)


if __name__ == "__main__":
    wifi = "--usb-only" not in sys.argv
    host = "0.0.0.0" if wifi else "127.0.0.1"
    threading.Thread(target=sampler, daemon=True).start()
    if wifi:
        threading.Thread(target=beacon, daemon=True).start()
    try:
        srv = ThreadingHTTPServer((host, PORT), Handler)
    except OSError:
        sys.exit(f"Port {PORT} is busy. Is PC Monitor already running?")
    print("")
    print("  PC Monitor is running  -  " + NAME)
    print("  ------------------------------------------")
    if wifi:
        print(f"  PC address:    {lan_ip()}:{PORT}")
        n = len(pairing.phones)
        print(f"  Paired phones: {n}" + ("" if n else "  (open the app on your phone; it will ask here)"))
    else:
        print("  USB-only mode: plug in the phone, then open the app.")
    print("")
    print("  Keep this window open. Close it to stop.")
    sys.stdout.flush()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        console()  # Y / N answers to pairing requests
        while True:  # input closed (e.g. run in background): keep serving
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
