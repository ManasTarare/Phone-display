"""PC Monitor server: collects live stats from this PC and serves them to the phone.

Run:   python server.py            (USB mode: only reachable via `adb reverse`)
       python server.py --wifi     (also reachable from other devices on your Wi-Fi)
Then on the phone open http://localhost:8765 (USB) or http://<pc-ip>:8765 (Wi-Fi).
"""
import hmac
import json
import os
import secrets
import platform
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import psutil

PORT = 8765
HERE = os.path.dirname(os.path.abspath(__file__))


def load_key():
    """A secret key for Wi-Fi access, made once and kept in key.txt so the phone's bookmark keeps working."""
    path = os.path.join(HERE, "key.txt")
    try:
        with open(path) as f:
            k = f.read().strip()
            if k:
                return k
    except OSError:
        pass
    k = secrets.token_urlsafe(8)
    with open(path, "w") as f:
        f.write(k)
    return k


KEY = load_key()
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

state = {"ready": False}
lock = threading.Lock()


def run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              creationflags=NO_WINDOW).stdout.strip()
    except Exception:
        return ""


def static_info():
    """Things that don't change: names of CPU, GPU, disk, etc."""
    info = {
        "host": socket.gethostname(),
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "cpu": run(["powershell", "-NoProfile", "-Command",
                    "(Get-CimInstance Win32_Processor).Name"]) or platform.processor(),
        "cores": psutil.cpu_count(logical=False),
        "threads": psutil.cpu_count(logical=True),
        "ram_total": psutil.virtual_memory().total,
        "boot": psutil.boot_time(),
        "gpus": [g for g in run(["powershell", "-NoProfile", "-Command",
                                 "(Get-CimInstance Win32_VideoController).Name"]).splitlines() if g],
        "disk": run(["powershell", "-NoProfile", "-Command",
                     "Get-PhysicalDisk | ForEach-Object { $_.FriendlyName + '|' + $_.MediaType + '|' + $_.HealthStatus }"]),
    }
    disks = []
    for line in info.pop("disk").splitlines():
        parts = line.split("|")
        if len(parts) == 3:
            disks.append({"name": parts[0].strip(), "type": parts[1], "health": parts[2]})
    info["disks"] = disks
    return info


def nvidia():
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
    gpu = None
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
        freq = psutil.cpu_freq()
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
        bat = psutil.sensors_battery()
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


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        """USB (localhost) is always allowed; Wi-Fi visitors need the secret key in the link."""
        if self.client_address[0] in ("127.0.0.1", "::1"):
            return True
        q = parse_qs(urlsplit(self.path).query)
        return hmac.compare_digest(q.get("k", [""])[0], KEY)

    def do_GET(self):
        if not self.allowed():
            self._send(403, b"Wrong or missing key. Use the link shown in the PC Monitor window.", "text/plain")
            return
        if self.path.startswith("/api"):
            with lock:
                body = json.dumps(state).encode()
            self._send(200, body, "application/json")
        elif self.path.split("?")[0] in ("/", "/index.html"):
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
    """Shout "I'm here" on the Wi-Fi every second so the phone app can find this PC by itself.
    The message holds only the port and PC name, never the key."""
    msg = f"PCMON1 {PORT} {socket.gethostname()}".encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    while True:
        ip = lan_ip()
        targets = ["255.255.255.255"]
        if ip.count(".") == 3:
            targets.append(ip.rsplit(".", 1)[0] + ".255")
        for t in targets:
            try:
                s.sendto(msg, (t, 8766))
            except OSError:
                pass
        time.sleep(1)


if __name__ == "__main__":
    wifi = "--wifi" in sys.argv
    host = "0.0.0.0" if wifi else "127.0.0.1"
    threading.Thread(target=sampler, daemon=True).start()
    if wifi:
        threading.Thread(target=beacon, daemon=True).start()
    srv = ThreadingHTTPServer((host, PORT), Handler)
    print(f"PC Monitor running on http://localhost:{PORT}")
    if wifi:
        print(f"On the phone (same Wi-Fi): http://{lan_ip()}:{PORT}/?k={KEY}")
    else:
        print("USB mode: run  adb reverse tcp:8765 tcp:8765  then open http://localhost:8765 on the phone")
    sys.stdout.flush()
    srv.serve_forever()
