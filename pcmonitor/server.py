"""PC Monitor server: collects live stats from this PC and serves them to the phone app.

Run:   python server.py               Wi-Fi + USB (default)
       python server.py --usb-only    only reachable through a USB cable (adb reverse)
       python server.py --name "Gaming PC"   name shown on the phone
       python server.py --many-phones        let several phones connect at once (default: one)

Wi-Fi phones: every time PC Monitor starts, this window lists the phones that want to connect and
you type the number of the one to allow. Nothing is saved: closing the window forgets them all.
While a phone is connected, this PC stops announcing itself and other phones can't ask.
"""
import ctypes
import hmac
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

try:
    import psutil
except ImportError:
    sys.exit("psutil is missing. Install it with:  python -m pip install psutil")

# Windows (Hyper-V, Docker, WSL) sometimes reserves 8765, so there are spares. The phone app learns the port
# from the beacon. "Allow Wi-Fi (firewall).bat" opens the same three: keep both lists equal.
PORTS = [int(os.environ["PCMON_PORT"])] if os.environ.get("PCMON_PORT") else [8765, 18765, 28765]
PORT = PORTS[0]
USB_PORT = 8765  # what the app opens on the phone's side of a USB cable
BEACON_PORT = 8766
HERE = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0


def arg(flag, default=None):
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return default


NAME = arg("--name") or socket.gethostname()
ONE_PHONE = "--many-phones" not in sys.argv


# ---------------------------------------------------------------- pairing ----
class Pairing:
    """Phones ask to connect; the person at the PC picks which to allow. Allowed phones get a long random
    token that lives only in memory, so every start of PC Monitor asks again."""
    MAX_WAITING = 10  # don't let anyone flood the window
    GONE = 20         # seconds without a sign of life before a waiting phone leaves the list
    LEFT = 12         # seconds without a request before a connected phone counts as disconnected

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}  # request id -> {"name", "ip", "t", "state", "token"}
        self.phones = {}   # token -> request id of the allowed phone
        self.numbers = {}  # request id -> number in the list. Never reused, so a late "2" can't allow another phone.
        self.seen = {}     # request id (or "usb") -> when that connected phone last asked for something

    def is_paired(self, token):
        if not token:
            return False
        with self.lock:
            rid = next((r for t, r in self.phones.items() if hmac.compare_digest(token.encode(), t.encode())), None)
            if rid:
                self.seen[rid] = time.time()
            return rid is not None

    def usb_seen(self):
        with self.lock:
            self.seen["usb"] = time.time()

    def _busy(self, rid=None):
        """Is a phone (other than this one) connected right now? Call with the lock held."""
        now = time.time()
        return ONE_PHONE and any(r != rid and now - t < self.LEFT for r, t in self.seen.items())

    def busy(self):
        with self.lock:
            return self._busy()

    def _waiting(self):
        """[(number, request id, phone)] still waiting for an answer. Call with the lock held."""
        now = time.time()
        for k in [k for k, v in self.pending.items() if now - v["t"] > self.GONE]:
            del self.pending[k]
        for k, v in self.pending.items():
            if v["state"] == "pending" and self._busy(k):  # taken by another phone: free to try another PC
                v["state"], v["why"] = "denied", "busy"
        return sorted((self.numbers[k], k, v) for k, v in self.pending.items() if v["state"] == "pending")

    def request(self, rid, name, ip):
        name = "".join(ch for ch in name if ch.isprintable()) or "Unknown phone"
        with self.lock:
            self._waiting()
            if self._busy(rid):
                return False
            if rid in self.pending:
                return True
            if len(self.pending) >= self.MAX_WAITING:
                return False
            self.numbers.setdefault(rid, len(self.numbers) + 1)
            self.pending[rid] = {"name": name, "ip": ip, "t": time.time(), "state": "pending", "token": None}
        self.show(beep=True)
        return True

    def status(self, rid):
        with self.lock:
            p = self.pending.get(rid)
            if not p:
                return {"state": "denied", "why": "busy"} if self._busy(rid) else {"state": "unknown"}
            p["t"] = time.time()  # phone is still waiting
            self._waiting()
            if p["state"] == "pending":
                return {"state": "pending"}
            del self.pending[rid]
            return {"state": "approved", "token": p["token"]} if p["state"] == "approved" \
                else {"state": "denied", "why": p.get("why", "")}

    def show(self, beep=False):
        """List the waiting phones in the window."""
        with self.lock:
            waiting = self._waiting()
        if not waiting:
            return
        print("\a" if beep else "")
        print("  ==========================================")
        print("  Which phone do you want to allow?" if len(waiting) > 1 else "  A phone wants to connect:")
        for n, _, p in waiting:
            print(f"    {n}  {p['name']}  ({p['ip']})")
        if len(waiting) > 1:
            print("  Type its number and press Enter (N refuses all of them)")
        else:
            print("  Allow it?  Type Y and press Enter (or N to refuse)")
        print("  ==========================================")
        sys.stdout.flush()

    def answer(self, line):
        """What was typed: a number (or several), Y when only one phone waits, or N."""
        words = line.replace(",", " ").lower().split()
        if not words:
            return
        with self.lock:
            waiting = self._waiting()
            yes = words[0] not in ("n", "no")
            if not waiting:
                msg, chosen = "No phone is waiting to connect.", []
            elif words in (["n"], ["no"]) or (words in (["y"], ["yes"]) and len(waiting) == 1):
                msg, chosen = "", waiting
            elif words in (["y"], ["yes"]):
                msg, chosen = "More than one phone is waiting. Type the number of the one to allow.", []
            else:
                chosen = [w for w in waiting if str(w[0]) in words]
                if len(chosen) != len(set(words)):
                    msg, chosen = "That isn't in the list. Type a number from it, or N to refuse.", []
                elif ONE_PHONE and len(chosen) > 1:
                    msg, chosen = "Only one phone can connect at a time. Type one number.", []
            for _, rid, p in chosen:
                p["state"] = "approved" if yes else "denied"
                if yes:
                    p["token"] = secrets.token_urlsafe(24)
                    self.phones = {t: r for t, r in self.phones.items() if r != rid and not ONE_PHONE}
                    self.phones[p["token"]] = rid
                    self.seen[rid] = time.time()  # taken from this moment
        if chosen:
            for _, _, p in chosen:
                print(f"  {'Allowed' if yes else 'Refused'}: {p['name']} ({p['ip']})")
            if yes and ONE_PHONE:
                print("  Other phones can't connect to this PC until this one closes the app.")
        else:
            print("  " + msg)
        sys.stdout.flush()
        self.show()


pairing = Pairing()


def console():
    """Reads the answers typed in the PC Monitor window."""
    while True:
        try:
            line = input()
        except (EOFError, KeyboardInterrupt):
            return
        pairing.answer(line)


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
    """NVIDIA GPU stats, if nvidia-smi is available. Other GPUs are read by WindowsGpu."""
    out = run(["nvidia-smi",
               "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,fan.speed",
               "--format=csv,noheader,nounits"], timeout=4)
    if not out:
        return None
    p = [x.strip() for x in out.splitlines()[0].split(",")]
    if len(p) < 6:  # an error message instead of numbers
        return None

    def num(s):
        try:
            return float(s)
        except ValueError:
            return None
    return {"name": p[0], "util": num(p[1]), "mem_used": num(p[2]), "mem_total": num(p[3]),
            "temp": num(p[4]), "power": num(p[5]), "fan": num(p[6]) if len(p) > 6 else None}


class WindowsGpu:
    """Usage and memory of any GPU (AMD, Intel...), from the counters Task Manager uses. No temperature."""

    LUID = re.compile(r"luid_0x([0-9a-f]+)_0x([0-9a-f]+)_phys_\d+(?:_eng_(\d+))?", re.I)

    def __init__(self):
        self.query = None
        self.failed = not IS_WIN
        self.cards = []

    @staticmethod
    def adapters():
        """Real graphics cards, from DXGI: [{"luid", "name", "dedicated", "shared"}] (bytes)."""
        import ctypes as C

        class Desc(C.Structure):
            _fields_ = [("name", C.c_wchar * 128), ("vendor", C.c_uint), ("device", C.c_uint), ("sub", C.c_uint),
                        ("rev", C.c_uint), ("dedicated", C.c_size_t), ("system", C.c_size_t), ("shared", C.c_size_t),
                        ("low", C.c_uint), ("high", C.c_int), ("flags", C.c_uint)]

        def call(obj, index, *args, types=()):  # call a COM method by its position
            table = C.cast(obj, C.POINTER(C.POINTER(C.c_void_p))).contents
            return C.WINFUNCTYPE(C.c_long, C.c_void_p, *types)(table[index])(obj, *args)

        iid = (C.c_ubyte * 16)(*bytes.fromhex("78ae0a776ff2ba4da829253c83d1b387"))  # IDXGIFactory1
        factory, found = C.c_void_p(), []
        if C.WinDLL("dxgi").CreateDXGIFactory1(iid, C.byref(factory)) != 0:
            return found
        for i in range(16):
            card, d = C.c_void_p(), Desc()
            if call(factory, 12, i, C.byref(card), types=(C.c_uint, C.c_void_p)) != 0:  # EnumAdapters1
                break
            ok = call(card, 10, C.byref(d), types=(C.c_void_p,)) == 0  # GetDesc1
            call(card, 2)  # Release
            if ok and not d.flags & 2 and d.vendor != 0x1414:  # skip software renderers
                found.append({"luid": (d.high & 0xFFFFFFFF, d.low), "dedicated": d.dedicated, "shared": d.shared,
                              "name": re.sub(r"\((R|TM|C)\)", "", d.name, flags=re.I).strip()})
        call(factory, 2)
        return found

    def _open(self):
        import ctypes as C
        class Value(C.Structure):
            _fields_ = [("status", C.c_uint), ("num", C.c_double)]

        class Item(C.Structure):
            _fields_ = [("name", C.c_wchar_p), ("value", Value)]

        self.items = C.POINTER(Item)  # made once: ctypes never frees new types
        self.pdh = C.WinDLL("pdh")
        self.query = C.c_void_p()
        self.pdh.PdhOpenQueryW(None, None, C.byref(self.query))
        self.counters = {}
        for key, path in (("util", r"\GPU Engine(*)\Utilization Percentage"),
                          ("dedicated", r"\GPU Adapter Memory(*)\Dedicated Usage"),
                          ("shared", r"\GPU Adapter Memory(*)\Shared Usage")):
            h = C.c_void_p()
            if self.pdh.PdhAddEnglishCounterW(self.query, path, None, C.byref(h)) != 0:
                raise OSError("no GPU counters on this Windows")
            self.counters[key] = h
        self.pdh.PdhCollectQueryData(self.query)  # usage needs two readings

    def _values(self, key):
        import ctypes as C

        size, count = C.c_uint(0), C.c_uint(0)
        get, h = self.pdh.PdhGetFormattedCounterArrayW, self.counters[key]
        get(h, 0x200, C.byref(size), C.byref(count), None)
        if not size.value:
            return []
        buf = C.create_string_buffer(size.value)
        if get(h, 0x200, C.byref(size), C.byref(count), buf) != 0:
            return []
        items = C.cast(buf, self.items)
        return [(items[i].name, items[i].value.num) for i in range(count.value) if items[i].value.status in (0, 1)]

    def read(self):
        """(main GPU, graphics built into the CPU if there is a separate card too). Either can be None."""
        if self.failed:
            return None, None
        try:
            if self.query is None:
                self._open()
                self.cards = self.adapters()
                return None, None
            return self._read()
        except Exception:
            self.failed = True
            log_error("gpu counters")
            return None, None

    def _read(self):
        if not self.cards:
            return None, None
        self.pdh.PdhCollectQueryData(self.query)
        values = []
        for key in ("util", "dedicated", "shared"):
            for name, num in self._values(key):
                m = self.LUID.search(name)
                if m:
                    values.append((key, (int(m.group(1), 16), int(m.group(2), 16)), m.group(3), num))
        cards = sorted(self.cards, key=lambda a: -a["dedicated"])  # the graphics card wins over built-in graphics
        main = self._stats(cards[0], values)
        if main is None:  # ids change after a driver update
            self.cards = self.adapters()
        built_in = [a for a in cards[1:] if a["dedicated"] < 1 << 30]
        return main, self._stats(built_in[0], values) if built_in else None

    @staticmethod
    def _stats(card, values):
        engines, mem, seen = {}, {"dedicated": 0, "shared": 0}, False
        for key, luid, engine, num in values:
            if luid != card["luid"]:
                continue
            seen = True
            if key == "util":  # one entry per program: add them up per engine
                engines[engine] = engines.get(engine, 0) + num
            else:
                mem[key] += num
        if not seen:
            return None
        own = card["dedicated"] >= 1 << 30  # built-in graphics borrow normal RAM instead
        used = mem["dedicated"] + (0 if own else mem["shared"])
        total = card["dedicated"] + (0 if own else card["shared"])
        return {"name": card["name"], "util": min(100.0, max(engines.values(), default=0.0)),
                "mem_used": used / 1048576, "mem_total": total / 1048576, "mem_shared": not own,
                "temp": None, "power": None, "fan": None}


windows_gpu = WindowsGpu()


# ------------------------------------------------------- remote controls ----
# Windows system processes the phone is never allowed to close.
PROTECTED = {
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe",
    "lsass.exe", "lsaiso.exe", "svchost.exe", "dwm.exe", "fontdrvhost.exe", "memcompression",
    "secure system", "spoolsv.exe", "sihost.exe", "taskhostw.exe", "ctfmon.exe", "conhost.exe",
    "audiodg.exe", "searchindexer.exe", "msmpeng.exe", "nissrv.exe", "securityhealthservice.exe",
    "python.exe", "pythonw.exe", "py.exe", "cmd.exe",  # keeps PC Monitor itself alive
}

VK = {"play": 0xB3, "next": 0xB0, "prev": 0xB1, "mute": 0xAD, "vol_up": 0xAF, "vol_down": 0xAE}


def helper(code):
    """Runs a tiny Windows call in a separate process, so it can never freeze the server."""
    try:
        subprocess.Popen([sys.executable, "-c", "import ctypes;u=ctypes.windll.user32;" + code],
                         creationflags=NO_WINDOW, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def press(*keys):
    """Press keys like a keyboard would (media keys, Win+PrtScn...)."""
    down = ";".join(f"u.keybd_event({k},0,0,0)" for k in keys)
    up = ";".join(f"u.keybd_event({k},0,2,0)" for k in reversed(keys))
    return helper(down + ";" + up)


class Audio:
    """System volume through Windows Core Audio (pycaw). Runs on one COM thread."""

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        self.ok = False
        self.pool = None
        try:
            import comtypes  # noqa: F401
            from pycaw.pycaw import AudioUtilities  # noqa: F401
            self.pool = ThreadPoolExecutor(max_workers=1, initializer=lambda: __import__("comtypes").CoInitialize())
            self.ok = True
        except Exception:
            pass
        self.ev = None

    def _endpoint(self):
        if self.ev is None:
            from pycaw.pycaw import AudioUtilities
            spk = AudioUtilities.GetSpeakers()
            ev = getattr(spk, "EndpointVolume", None)
            if ev is None:  # older pycaw
                from ctypes import POINTER, cast
                from comtypes import CLSCTX_ALL
                from pycaw.pycaw import IAudioEndpointVolume
                ev = cast(spk.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
            self.ev = ev
        return self.ev

    def _call(self, fn):
        if not self.ok:
            return None
        try:
            return self.pool.submit(fn).result(timeout=3)
        except Exception:
            self.ev = None  # device changed (headphones plugged in...): reconnect next time
            return None

    def get(self):
        return self._call(lambda: {"level": round(self._endpoint().GetMasterVolumeLevelScalar() * 100),
                                   "muted": bool(self._endpoint().GetMute())})

    def set(self, level):
        level = max(0, min(100, int(level)))
        return self._call(lambda: self._endpoint().SetMasterVolumeLevelScalar(level / 100, None))

    def toggle_mute(self):
        return self._call(lambda: self._endpoint().SetMute(0 if self._endpoint().GetMute() else 1, None))


audio = Audio() if IS_WIN else None
media = {"now": None}


def media_poller():
    """What's playing (Spotify, YouTube in a browser...) via Windows media controls."""
    try:
        import asyncio
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
    except Exception:
        return

    async def loop():
        mgr = await Manager.request_async()
        while True:
            try:
                # Prefer whatever is actually playing; Windows' "current" can be an old paused tab.
                s = None
                for x in mgr.get_sessions():
                    if x.get_playback_info().playback_status == 4:
                        s = x
                        break
                if s is None:
                    s = mgr.get_current_session()
                if s:
                    p = await s.try_get_media_properties_async()
                    app = (s.source_app_user_model_id or "").split("!")[-1].replace(".exe", "")
                    media["now"] = {"title": p.title or "", "artist": p.artist or "", "app": app,
                                    "playing": s.get_playback_info().playback_status == 4}
                else:
                    media["now"] = None
            except Exception:
                media["now"] = None
            await asyncio.sleep(1.5)

    try:
        asyncio.run(loop())
    except Exception:
        media["now"] = None


def do_action(act, value=None):
    """Runs a button press from the phone. Returns (ok, message)."""
    if not IS_WIN:
        return False, "Controls work on Windows only"
    if act in ("play", "next", "prev", "vol_up", "vol_down"):
        press(VK[act])
        return True, act
    if act == "mute":
        if audio and audio.ok and audio.toggle_mute() is not None:
            return True, "mute"
        press(VK["mute"])
        return True, "mute"
    if act == "volume":
        if audio and audio.ok:
            audio.set(value)
            return True, "volume"
        return False, "Volume slider needs pycaw (python -m pip install pycaw)"
    if act == "lock":
        helper("u.LockWorkStation()")
        return True, "PC locked"
    if act == "screenshot":
        press(0x5B, 0x2C)  # Win + PrtScn: Windows saves it in Pictures\Screenshots
        return True, "Screenshot saved on the PC in Pictures > Screenshots"
    if act == "sleep":
        threading.Timer(1.0, lambda: run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])).start()
        return True, "Going to sleep"
    if act == "shutdown":
        run(["shutdown", "/s", "/t", "10"])
        return True, "Shutting down in 10 seconds"
    if act == "restart":
        run(["shutdown", "/r", "/t", "10"])
        return True, "Restarting in 10 seconds"
    if act == "close_app":
        exe = str(value or "")
        if not exe or exe.lower() in PROTECTED:
            return False, "That one is a Windows system process, so it stays open"
        n = 0
        for p in psutil.process_iter(["name"]):
            if p.info["name"] == exe:
                try:
                    p.terminate()
                    n += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        return (n > 0), (f"Closed {exe.replace('.exe', '')}" if n else "Could not close it")
    return False, "Unknown action"


# ---------------------------------------------------------------- alerts ----
ALERTS_FILE = os.path.join(HERE, "alerts.json")
DEFAULT_ALERTS = {
    "gpu_temp": {"on": True, "limit": 85},
    "ram": {"on": True, "limit": 90},
    "ssd_free_gb": {"on": True, "limit": 20},
    "battery": {"on": False, "limit": 20},
    "claude_done": {"on": True, "limit": 0},
    "birthday": {"on": False, "limit": 33},  # month * 32 + day
}


def load_alerts():
    try:
        with open(ALERTS_FILE) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    out = {}
    for k, d in DEFAULT_ALERTS.items():
        s = saved.get(k, {})
        out[k] = {"on": bool(s.get("on", d["on"])), "limit": float(s.get("limit", d["limit"]))}
    return out


def save_alerts(new):
    cur = load_alerts()
    for k in cur:
        if isinstance(new.get(k), dict):
            if "on" in new[k]:
                cur[k]["on"] = bool(new[k]["on"])
            if "limit" in new[k]:
                try:
                    cur[k]["limit"] = max(0.0, min(1000.0, float(new[k]["limit"])))
                except (TypeError, ValueError):
                    pass
    with open(ALERTS_FILE, "w") as f:
        json.dump(cur, f, indent=1)
    return cur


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
            a = apps.setdefault(name, {"name": name.replace(".exe", ""), "exe": name, "cpu": 0.0, "mem": 0, "count": 0,
                                       "closable": name.lower() not in PROTECTED})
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


# ------------------------------------------------------- Claude usage ----
# Claude Code keeps the plan limits in ~/.claude.json. Its own "/usage" command refreshes them
# without calling the AI. PC Monitor never reads the Claude password or login key.
CLAUDE_JSON = os.path.join(os.path.expanduser("~"), ".claude.json")
CLAUDE_EVERY = 120  # seconds between refreshes, and only while the Claude tab is open


class ClaudeUsage:
    def __init__(self):
        self.exe = shutil.which("claude") or next(
            (p for p in (os.path.join(os.path.expanduser("~"), ".local", "bin", n) for n in ("claude.exe", "claude"))
             if os.path.exists(p)), None)
        self.available = bool(self.exe and os.path.exists(CLAUDE_JSON))
        self.lock = threading.Lock()
        self.busy = False
        self.tried = 0.0
        self.free = True  # turned off for good if a refresh ever costs anything

    def _refresh(self):
        try:
            import tempfile
            cwd = os.path.join(tempfile.gettempdir(), "pc-monitor-claude")
            os.makedirs(cwd, exist_ok=True)
            out = subprocess.run([self.exe, "-p", "/usage", "--output-format", "json",
                                  "--no-session-persistence", "--strict-mcp-config"],
                                 cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=45,
                                 creationflags=NO_WINDOW)
            res = json.loads(out.stdout.decode("utf-8", "replace"))
            if res.get("num_turns") or res.get("total_cost_usd"):
                self.free = False
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            pass  # keep showing the last saved numbers
        finally:
            self.busy = False

    def get(self):
        if not self.available:
            return {"available": False}
        with self.lock:
            if self.free and not self.busy and time.time() - self.tried > CLAUDE_EVERY:
                self.busy, self.tried = True, time.time()
                threading.Thread(target=self._refresh, daemon=True).start()
        try:
            with open(CLAUDE_JSON, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return {"available": True, "error": "read"}  # being rewritten right now; the phone asks again
        acc = d.get("oauthAccount") or {}
        cache = d.get("cachedUsageUtilization") or {}
        if cache.get("accountUuid") != acc.get("accountUuid"):
            cache = {}  # numbers saved for another account
        use = cache.get("utilization") or {}

        def window(key):
            w = use.get(key) or {}
            if w.get("utilization") is None:
                return None
            return {"used": w["utilization"], "resets_at": w.get("resets_at")}

        return {"available": True, "email": acc.get("emailAddress"),
                "plan": str(acc.get("organizationType") or "").replace("claude_", "").replace("_", " ").title(),
                "five_hour": window("five_hour"), "seven_day": window("seven_day"),
                "updated": (cache.get("fetchedAtMs") or 0) / 1000 or None}


class OpenWindows:
    """Which programs have a window on screen or minimized? (Closed to the tray doesn't count.)"""

    def __init__(self):
        self.known = {}  # pid -> program name

    def names(self):
        if not IS_WIN:
            return set()
        user32, pids = ctypes.windll.user32, set()

        def each(hwnd, _):
            if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd):
                pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pids.add(pid.value)
            return True
        user32.EnumWindows(ENUM_WINDOWS(each), 0)
        self.known = {p: n for p, n in self.known.items() if p in pids}
        for p in pids - set(self.known):
            try:
                self.known[p] = psutil.Process(p).name().lower()
            except psutil.Error:
                pass
        return set(self.known.values())


class ClaudeActivity:
    """What Claude is doing on this PC: "work", "wait" (needs your answer), "play" (open, idle) or "nap" (closed).

    Claude Code (terminal, VS Code, desktop app) keeps one small status file per open session.
    Only the status is used; chats are never opened.
    """

    FOLDER = os.path.join(os.path.expanduser("~"), ".claude", "sessions")

    def sessions(self):
        """[(status, started by)] of sessions whose program is still running."""
        found = []
        try:
            files = [f for f in os.listdir(self.FOLDER) if f.endswith(".json")]
        except OSError:
            return found
        for name in files:
            try:
                with open(os.path.join(self.FOLDER, name), encoding="utf-8") as f:
                    d = json.load(f)
                if "pc-monitor-claude" in str(d.get("cwd")):  # our own usage check
                    continue
                if not re.search("claude|node|bun", psutil.Process(int(d["pid"])).name(), re.I):
                    continue
                found.append((d.get("status"), str(d.get("entrypoint"))))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, psutil.Error):
                continue  # closed, or being rewritten right now
        return found

    def get(self):
        """(what he is doing, how many sessions are working, how many wait for you)"""
        try:
            sessions = self.sessions()
            states = [st for st, _ in sessions]
            busy, waiting = states.count("busy"), states.count("waiting")
            if waiting:
                now = "wait"
            elif busy:
                now = "work"
            # The desktop app keeps idle sessions in the background, so there its window decides.
            elif any(by != "claude-desktop" for _, by in sessions) or "claude.exe" in open_windows.names():
                now = "play"
            else:
                now = "nap"
            return now, busy, waiting
        except Exception:
            return None, 0, 0


ENUM_WINDOWS = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p) if IS_WIN else None
open_windows = OpenWindows()
claude = ClaudeUsage()
claude_activity = ClaudeActivity()


# -------------------------------------------------------- ChatGPT Codex ----
class Codex:
    """Codex (ChatGPT app, terminal, VS Code) writes one log per session in ~/.codex/sessions.

    Only its "limits" and "task started / finished" lines are opened. Chat lines are skipped unread, and the
    login file is never touched. Codex itself is never started, so the numbers are from its last use on this PC.
    """
    HOME = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    WANTED = re.compile(rb'"type":\s*"event_msg",\s*"payload":\s*\{\s*"type":\s*'
                        rb'"(token_count|task_started|turn_started|task_complete|turn_complete|turn_aborted)"')
    TAIL = 2_000_000  # bytes to read from the end of a log seen for the first time
    QUIET = 600       # a task without any news for this long counts as stopped

    def __init__(self):
        self.lock = threading.Lock()
        self.logs = {}      # path -> {"pos": bytes read, "task": running?, "news": last change}
        self.limits = None  # (time, rate limits) of the newest report
        self.looked = -99.0
        self.app = self.cli = self.helper = False

    @property
    def available(self):
        return os.path.isdir(self.HOME)  # made when Codex is first opened, before any task

    def _read(self, path, news):
        log = self.logs.setdefault(path, {"pos": None, "task": None, "news": 0})
        size = os.path.getsize(path)
        if log["pos"] is None or size < log["pos"]:
            log["pos"] = max(0, size - self.TAIL)
        with open(path, "rb") as f:
            f.seek(log["pos"])
            data = f.read(self.TAIL * 4)
        end = data.rfind(b"\n") + 1  # the last line may still be being written
        log["pos"] += end
        log["news"] = news
        for line in data[:end].splitlines():
            m = self.WANTED.search(line[:300])
            if not m:
                continue
            kind = m.group(1).decode()
            if kind != "token_count":
                log["task"] = kind.endswith("started")
                continue
            try:
                d = json.loads(line)
                rl = d["payload"].get("rate_limits")
                if rl and rl.get("limit_id") in (None, "codex") and (rl.get("primary") or rl.get("secondary")):
                    t = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
                    if not self.limits or t >= self.limits[0]:
                        self.limits = (t, rl)
            except (ValueError, KeyError, TypeError, AttributeError):
                pass

    def _look(self):
        """New lines in the logs, and which Codex programs are running. Every 3 seconds is enough."""
        if time.monotonic() - self.looked < 3:
            return
        self.looked = time.monotonic()
        found = []
        for folder, _, names in os.walk(os.path.join(self.HOME, "sessions")):
            for n in names:
                if n.endswith(".jsonl"):
                    path = os.path.join(folder, n)
                    try:
                        found.append((os.path.getmtime(path), path))
                    except OSError:
                        pass
        found.sort(reverse=True)
        self.logs = {p: v for p, v in self.logs.items() if any(p == q for _, q in found[:50])}
        for i, (mtime, path) in enumerate(found[:50]):
            fresh = time.time() - mtime < self.QUIET or path in self.logs
            if not fresh and (self.limits or i >= 10):
                break
            try:
                log = self.logs.get(path)
                if not log or os.path.getsize(path) != log["pos"]:
                    self._read(path, time.time() if log else mtime)
            except OSError:
                pass
        app = cli = helper = False
        for p in psutil.process_iter(["name"]):
            name = (p.info["name"] or "").lower()
            if name in ("codex.exe", "codex"):
                try:
                    if "app-server" not in p.cmdline():
                        cli = cli or name == "codex" or bool(p.parent() and p.parent().name().lower() not in
                                                             ("chatgpt.exe", "codex.exe"))
                    else:
                        helper = True  # the engine inside the app or VS Code; it runs even when unused
                except psutil.Error:
                    pass
            elif name == "chatgpt.exe":
                app = True
        self.app, self.cli, self.helper = app, cli, helper

    def activity(self):
        """(what it is doing: "work", "play" or "nap", how many tasks are running)"""
        try:
            with self.lock:
                self._look()
                now = time.time()
                running = self.app or self.cli or self.helper
                fresh = [v for v in self.logs.values() if now - v["news"] < self.QUIET] if running else []
                # Never saw a start or finish in a long log: news in the last minute means it is working.
                busy = sum(1 for v in fresh if v["task"] or (v["task"] is None and now - v["news"] < 60))
                if busy:
                    return "work", busy
                if self.cli or fresh or open_windows.names() & {"chatgpt.exe", "codex.exe"}:
                    return "play", 0
                return "nap", 0
        except Exception:
            return None, 0

    def get(self):
        if not self.available:
            return {"available": False}
        with self.lock:
            when, rl = self.limits or (None, {})
        limits = []
        for w in (rl.get("primary"), rl.get("secondary")):
            if w and w.get("used_percent") is not None:
                at = w.get("resets_at") or (when + w["resets_in_seconds"] if w.get("resets_in_seconds") else None)
                limits.append({"minutes": w.get("window_minutes") or 0, "used": w["used_percent"],
                               "resets_at": at and at * 1000})
        limits.sort(key=lambda x: x["minutes"])
        return {"available": True, "plan": str(rl.get("plan_type") or "").replace("_", " ").title(),
                "limits": limits, "updated": when}


class WhichAI:
    """The sidebar has room for one: show the AI that is open. If both are open, the one that is working."""

    def __init__(self):
        self.shown, self.other_since = None, None

    def pick(self, claude_now, codex_now):
        """States are "wait", "work", "play", "nap", or None when that AI isn't on this PC."""
        have = {k: v for k, v in (("claude", claude_now), ("codex", codex_now)) if v}
        if len(have) < 2:
            self.shown = next(iter(have), None)
            return self.shown
        if self.shown not in have:
            self.shown = "codex" if claude_now == "nap" and codex_now != "nap" else "claude"
        other = "codex" if self.shown == "claude" else "claude"

        def rank(state):
            return {"nap": 0, "play": 1}.get(state, 2)
        if rank(have[other]) <= rank(have[self.shown]):
            self.other_since = None
            return self.shown
        # Give the current one a moment to finish its party, unless it was closed.
        self.other_since = self.other_since or time.monotonic()
        if have[self.shown] == "nap" or time.monotonic() - self.other_since > 10:
            self.shown, self.other_since = other, None
        return self.shown


codex = Codex()
which_ai = WhichAI()

ERROR_LOG = os.path.join(HERE, "error.log")


def log_error(where):
    """Write a crash to pcmonitor/error.log (kept small) instead of dying silently."""
    import traceback
    try:
        if os.path.exists(ERROR_LOG) and os.path.getsize(ERROR_LOG) > 200_000:
            os.remove(ERROR_LOG)
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} in {where}\n{traceback.format_exc()}")
    except OSError:
        pass


def sampler():
    """Keeps the stats coming: if anything goes wrong, log it and start again."""
    while True:
        try:
            _sampler()
        except Exception:
            log_error("sampler")
            time.sleep(2)


def _sampler():
    info = static_info()
    n_cpu = psutil.cpu_count() or 1
    procs_cache = {}
    psutil.cpu_percent(None, percpu=True)
    net0 = psutil.net_io_counters()
    disk0 = psutil.disk_io_counters()
    t0 = time.time()
    gpu, igpu, apps, nproc = None, None, [], 0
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
            main_gpu, igpu = windows_gpu.read()
            gpu = nvidia() or main_gpu
            apps, nproc = top_apps(procs_cache, n_cpu)
        doing, busy, waiting = claude_activity.get() if claude.available else (None, 0, 0)
        cx_doing, cx_busy = codex.activity() if codex.available else (None, 0)
        volume = audio.get() if audio else None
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
            "igpu": igpu,
            "disk": {"drives": drives,
                     "read_bps": (dio.read_bytes - disk0.read_bytes) / dt if dio and disk0 else 0,
                     "write_bps": (dio.write_bytes - disk0.write_bytes) / dt if dio and disk0 else 0},
            "net": {"down_bps": (net.bytes_recv - net0.bytes_recv) / dt,
                    "up_bps": (net.bytes_sent - net0.bytes_sent) / dt,
                    "recv_total": net.bytes_recv, "sent_total": net.bytes_sent},
            "battery": {"percent": bat.percent, "plugged": bat.power_plugged} if bat else None,
            "apps": apps,
            "proc_count": nproc,
            "volume": volume,
            "media": media["now"],
            "controls": IS_WIN,
            "claude": claude.available,
            "claude_now": doing,
            "claude_busy": busy,
            "claude_wait": waiting,
            "codex_now": cx_doing,
            "codex_busy": cx_busy,
            "ai": which_ai.pick(doing or ("nap" if claude.available else None),
                                cx_doing or ("nap" if codex.available else None)),
        }
        with lock:
            state.clear()
            state.update(snap)
        net0, disk0, t0 = net, dio, t
        tick += 1


RID_OK = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class Handler(BaseHTTPRequestHandler):
    timeout = 10  # drop connections that never finish (e.g. phone left Wi-Fi)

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
            if "Android" in self.headers.get("User-Agent", ""):  # a phone on the cable, not a browser on this PC
                pairing.usb_seen()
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
            self._send(403, b"This phone is not allowed.", "text/plain")
            return
        if path == "/api":
            with lock:
                body = json.dumps(state).encode()
            self._send(200, body, "application/json")
        elif path == "/settings":
            self._json(200, load_alerts())
        elif path == "/claude":
            self._json(200, claude.get())
        elif path == "/codex":
            self._json(200, codex.get())
        elif path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        """Buttons and settings from the phone. Paired phones (or USB) only."""
        path = urlsplit(self.path).path
        # Block other websites from pressing buttons (e.g. a page open in a browser on this PC):
        # the dashboard always sends this header, and browsers can't add it cross-site without our OK.
        origin = self.headers.get("Origin")
        same = origin in (None, "null") or urlsplit(origin).netloc == self.headers.get("Host")
        if self.headers.get("X-PC-Monitor") != "1" or not same:
            self._json(403, {"ok": False, "msg": "Forbidden"})
            return
        if not self.allowed():
            self._json(403, {"ok": False, "msg": "This phone is not allowed."})
            return
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 10000)
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, OSError):
            self._json(400, {"ok": False, "msg": "Bad request"})
            return
        if path == "/action":
            ok, msg = do_action(str(body.get("do", "")), body.get("value"))
            self._json(200, {"ok": ok, "msg": msg})
        elif path == "/settings":
            self._json(200, save_alerts(body))
        else:
            self._json(404, {"ok": False, "msg": "not found"})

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


def beacon_routes():
    """[(own address, broadcast address)], one per network this PC is on (Wi-Fi, Ethernet, hotspot...)."""
    main, found, seen = lan_ip(), [], set()
    try:
        up = {name for name, st in psutil.net_if_stats().items() if st.isup}
        cards = [(a.address, a.netmask) for name, addrs in psutil.net_if_addrs().items() if name in up
                 for a in addrs if a.family == socket.AF_INET and a.netmask]
    except Exception:
        cards = []
    # Only one address per network: with Ethernet and Wi-Fi on the same router, the phone would see two PCs.
    for ip, mask in sorted(cards, key=lambda x: x[0] != main):
        try:
            net = ipaddress.ip_network(f"{ip}/{mask}", strict=False)
        except ValueError:
            continue
        if net.is_loopback or net.is_link_local or net.prefixlen > 30 or net in seen:
            continue
        seen.add(net)
        found.append((ip, str(net.broadcast_address)))
    if not found and main.count(".") == 3:
        found.append((main, main.rsplit(".", 1)[0] + ".255"))
    return found


def beacon():
    """Say "I'm here" on every local network each second so the phone app finds this PC by itself.
    The message holds only the port and PC name, never the pairing code."""
    msg = f"PCMON1 {PORT} {NAME}".encode()
    tick, routes = 0, []
    while True:
        if tick % 10 == 0:  # Wi-Fi may connect or change later
            routes = beacon_routes()
        tick += 1
        for ip, broadcast in ([] if pairing.busy() else routes):  # quiet while a phone is connected
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((ip, 0))  # leave through this network, not just the default one
                    for t in (broadcast, "255.255.255.255"):
                        s.sendto(msg, (t, BEACON_PORT))
            except OSError:
                pass
        time.sleep(1)


def is_pc_monitor(port):
    """Is another PC Monitor already answering on this port?"""
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        c.request("GET", "/hello")
        return json.loads(c.getresponse().read(200)).get("name") is not None
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        c.close()


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):  # a phone that just left is not an error
            super().handle_error(request, client_address)


def open_server(host):
    """Start on the first port that works."""
    for port in PORTS:
        try:
            return Server((host, port), Handler)
        except OSError:
            if is_pc_monitor(port):
                sys.exit("PC Monitor is already running in another window.")
            print(f"  Port {port} is blocked by Windows or used by another program.")
    sys.exit("  No free port. Restart Windows and try again.")


def usb_link():
    """If adb is installed and a phone is plugged in, connect it to our port."""
    adb = os.environ.get("PCMON_ADB")
    if adb:
        try:
            subprocess.Popen([adb, "reverse", f"tcp:{USB_PORT}", f"tcp:{PORT}"], creationflags=NO_WINDOW,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


if __name__ == "__main__":
    wifi = "--usb-only" not in sys.argv
    host = "0.0.0.0" if wifi else "127.0.0.1"
    threading.Thread(target=sampler, daemon=True).start()
    threading.Thread(target=media_poller, daemon=True).start()
    if IS_WIN:
        # Clicking inside the black window ("QuickEdit") pauses programs on Windows. Turn that off.
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-10)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, (mode.value | 0x80) & ~0x40)  # extended flags on, QuickEdit off
        except Exception:
            pass
        # Never share the port with an old copy of PC Monitor.
        ThreadingHTTPServer.allow_reuse_address = False
    srv = open_server(host)
    PORT = srv.server_address[1]
    if wifi:
        threading.Thread(target=beacon, daemon=True).start()
    usb_link()
    print("")
    print("  PC Monitor is running  -  " + NAME)
    print("  ------------------------------------------")
    if wifi:
        print(f"  PC address:    {lan_ip()}:{PORT}")
        print("  Open the app on your phone. This window asks which phone to allow, every time.")
        if ONE_PHONE:
            print("  One phone at a time. (For several, start with --many-phones)")
    else:
        print("  USB-only mode: plug in the phone, then open the app.")
    if PORT != PORTS[0]:
        print("")
        print(f"  Using port {PORT} instead of {PORTS[0]}. For Wi-Fi this needs:")
        print("    - phone app 1.2.1 or newer (from the Releases page)")
        print('    - "Allow Wi-Fi (firewall).bat" run once more')
    print("")
    print("  Keep this window open. Close it to stop.")
    sys.stdout.flush()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        console()  # answers to "which phone?"
        while True:  # input closed (e.g. run in background): keep serving
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
