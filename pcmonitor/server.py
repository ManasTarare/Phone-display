"""PC Monitor server: collects live stats from this PC and serves them to the phone app.

Run:   python server.py               Wi-Fi + USB (default)
       python server.py --usb-only    only reachable through a USB cable (adb reverse)
       python server.py --name "Gaming PC"   name shown on the phone

The first run creates a pairing code (pair-code.txt). Type it into the phone app once.
"""
import hmac
import json
import os
import platform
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
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L, easy to type


def arg(flag, default=None):
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return default


def norm_code(c):
    return "".join(ch for ch in (c or "").upper() if ch.isalnum())


def load_code():
    """The pairing code, made once and kept in pair-code.txt. Delete the file to make a new one."""
    path = os.path.join(HERE, "pair-code.txt")
    try:
        with open(path) as f:
            c = norm_code(f.read())
            if len(c) >= 8:
                return c
    except OSError:
        pass
    c = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    with open(path, "w") as f:
        f.write(c)
    return c


CODE = load_code()
NAME = arg("--name") or socket.gethostname()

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


# Simple brute-force guard: after 5 wrong codes, that device waits a minute.
fails = {}
fails_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        """USB (localhost) is always allowed; Wi-Fi devices need the pairing code."""
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1"):
            return True
        now = time.time()
        with fails_lock:
            n, since = fails.get(ip, (0, now))
            if n >= 5 and now - since < 60:
                return False
        given = norm_code(parse_qs(urlsplit(self.path).query).get("k", [""])[0])
        if hmac.compare_digest(given, CODE):
            with fails_lock:
                fails.pop(ip, None)
            return True
        with fails_lock:
            n, since = fails.get(ip, (0, now))
            if now - since >= 60:
                n, since = 0, now
            fails[ip] = (n + 1, since)
        return False

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/hello":  # lets the app check the code without loading the page
            ok = self.allowed()
            self._send(200 if ok else 403, json.dumps({"name": NAME, "ok": ok}).encode(), "application/json")
            return
        if not self.allowed():
            self._send(403, b"Wrong or missing pairing code.", "text/plain")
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
    pretty = CODE[:4] + "-" + CODE[4:]
    print("")
    print("  PC Monitor is running  -  " + NAME)
    print("  ------------------------------------------")
    if wifi:
        print(f"  Pairing code:  {pretty}")
        print("  Open the PC Monitor app on your phone (same Wi-Fi) and type this code once.")
        print(f"  PC address:    {lan_ip()}:{PORT}")
    else:
        print("  USB-only mode: plug in the phone, then open the app.")
    print("")
    print("  Keep this window open. Close it to stop.")
    sys.stdout.flush()
    srv.serve_forever()
