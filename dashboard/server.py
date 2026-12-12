#!/usr/bin/env python3
"""Read-only Proxmox host dashboard. Stdlib only. Serves index.html and /api/stats.
The one thing it changes is the laptop screen: POST /api/display/on|off."""
import glob, hmac, ipaddress, json, logging, os, socket, subprocess, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
NODE = socket.gethostname()
log = logging.getLogger("pve-dashboard")


def load_config(path):
    """Read config.json; host addresses and the API token live there, not in git."""
    with open(path) as f:
        cfg = json.load(f)
    services = {int(vmid): [(s["label"], s["host"], int(s["port"])) for s in items]
                for vmid, items in cfg.get("services", {}).items()}
    return {
        "name": cfg.get("name") or NODE,
        "bind": cfg.get("bind", "0.0.0.0"), "port": int(cfg.get("port", 8099)),
        "nic": cfg.get("nic", "vmbr0"), "token": cfg.get("token", ""), "services": services,
    }


CONFIG = load_config(os.environ.get("PVE_DASHBOARD_CONFIG", os.path.join(HERE, "config.json")))
NIC = CONFIG["nic"]
# Service checks per guest: vmid -> list of (label, host, port)
SERVICES = CONFIG["services"]

state = {}
lock = threading.Lock()


def authorized(client_ip, header_token, token):
    """Loopback (kiosk, pve-screen) may always toggle the screen; others need the token."""
    if ipaddress.ip_address(client_ip).is_loopback:
        return True
    return bool(token) and hmac.compare_digest(header_token.encode(), token.encode())

# Laptop screen on/off. "off" stops the kiosk browser and powers down the backlight; survives reboots.
DISPLAY_FILE = "/var/lib/pve-dashboard/display"
BACKLIGHT = "/sys/class/backlight/intel_backlight"


def display_on():
    return read(DISPLAY_FILE, "on") != "off"


def write_sys(path, value):
    try:
        with open(path, "w") as f:
            f.write(str(value))
    except OSError as e:
        log.warning("could not write %s: %s", path, e)


def set_display(on):
    os.makedirs(os.path.dirname(DISPLAY_FILE), exist_ok=True)
    with open(DISPLAY_FILE, "w") as f:
        f.write("on" if on else "off")
    if on:
        write_sys(BACKLIGHT + "/bl_power", 0)
        write_sys(BACKLIGHT + "/brightness", read(BACKLIGHT + "/max_brightness", "96000"))
        run(["systemctl", "start", "pve-kiosk"])
    else:
        run(["systemctl", "stop", "pve-kiosk"])
        write_sys(BACKLIGHT + "/brightness", 0)
        write_sys(BACKLIGHT + "/bl_power", 4)


def run(cmd, timeout=15):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("%s failed: %s", cmd[0], e)
        return ""


def pvesh(path, *args):
    out = run(["pvesh", "get", path, "--output-format", "json", *args])
    try:
        return json.loads(out)
    except ValueError:
        log.warning("pvesh %s returned no JSON", path)
        return None


def read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except (OSError, ValueError):  # missing sysfs/proc files are normal on other hardware
        return default


# ---------- fast collectors (every 2 s) ----------
_prev_cpu = None
_prev_net = None


def parse_cpu_times(stat_text):
    """(idle, total) jiffies from the aggregate line of /proc/stat."""
    v = [int(x) for x in stat_text.splitlines()[0].split()[1:]]
    return v[3] + v[4], sum(v)


def cpu_busy(prev, cur):
    dt = cur[1] - prev[1]
    return 100.0 * (1 - (cur[0] - prev[0]) / dt) if dt else 0.0


def cpu_percent():
    global _prev_cpu
    cur = parse_cpu_times(read("/proc/stat"))
    pct = cpu_busy(_prev_cpu, cur) if _prev_cpu else None
    _prev_cpu = cur
    return pct


def parse_netdev(text, nic):
    """(rx_bytes, tx_bytes) for one interface from /proc/net/dev, or None."""
    for line in text.splitlines()[2:]:
        name, data = line.split(":", 1)
        if name.strip() == nic:
            f = data.split()
            return int(f[0]), int(f[8])
    return None


def net_rate():
    global _prev_net
    now = time.time()
    counters = parse_netdev(read("/proc/net/dev"), NIC)
    if counters is None:
        return None
    rx, tx = counters
    res = None
    if _prev_net:
        dt = now - _prev_net[0]
        res = {"rx": (rx - _prev_net[1]) / dt, "tx": (tx - _prev_net[2]) / dt}
    _prev_net = (now, rx, tx)
    return res


def parse_meminfo(text):
    m = {}
    for line in text.splitlines():
        k, v = line.split(":")
        m[k] = int(v.split()[0]) * 1024
    return {
        "total": m["MemTotal"], "used": m["MemTotal"] - m["MemAvailable"],
        "cache": m.get("Cached", 0) + m.get("Buffers", 0),
        "swap_total": m["SwapTotal"], "swap_used": m["SwapTotal"] - m["SwapFree"],
    }


def memory():
    return parse_meminfo(read("/proc/meminfo"))


def sensors():
    temps, fans = {}, {}
    for h in glob.glob("/sys/class/hwmon/hwmon*"):
        name = read(h + "/name")
        for t in glob.glob(h + "/temp*_input"):
            val = read(t)
            if val is None:
                continue
            label = read(t.replace("_input", "_label"), "") or os.path.basename(t)[:-6]
            temps[f"{name}/{label}"] = int(val) / 1000
        for fpath in glob.glob(h + "/fan*_input"):
            label = read(fpath.replace("_input", "_label"), "") or "Fan"
            fans.setdefault(name, {})[label] = int(read(fpath, "0"))
    fans = fans.get("dell_ddv") or next(iter(fans.values()), {})
    cores = [v for k, v in temps.items() if k.startswith("coretemp/Core")]
    return {
        "cpu_package": temps.get("coretemp/Package id 0"),
        "cpu_core_max": max(cores) if cores else None,
        "nvme": temps.get("nvme/Composite"),
        "ram": temps.get("dell_ddv/SODIMM"),
        "ambient": temps.get("dell_ddv/Ambient"),
        "battery": temps.get("BAT0/temp"),
        "fans": fans,
    }


def power():
    bat = "/sys/class/power_supply/BAT0"
    return {
        "ac": read("/sys/class/power_supply/AC/online") == "1",
        "battery_pct": int(read(bat + "/capacity", "0")),
        "battery_status": read(bat + "/status", "Unknown"),
    }


def fast_loop():
    while True:
        try:
            load = read("/proc/loadavg").split()[:3]
            data = {
                "time": time.time(),
                "cpu": cpu_percent(),
                "cpu_freq_mhz": round(sum(int(read(p, "0")) for p in glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq"))
                                     / max(1, len(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq"))) / 1000),
                "load": [float(x) for x in load],
                "uptime": float(read("/proc/uptime").split()[0]),
                "mem": memory(),
                "temps": sensors(),
                "power": power(),
                "net": net_rate(),
            }
            with lock:
                state["fast"] = data
        except Exception as e:
            log.exception("fast collector failed")
            with lock:
                state["fast_error"] = str(e)
        time.sleep(2)


# ---------- medium collectors (every 10 s) ----------
def port_open(host, port):
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return True
    except OSError:
        return False


def medium_loop():
    while True:
        try:
            guests = []
            for r in pvesh("/cluster/resources", "--type", "vm") or []:
                vmid = r.get("vmid")
                guests.append({
                    "vmid": vmid, "name": r.get("name"), "type": r.get("type"), "status": r.get("status"),
                    "cpu": r.get("cpu", 0) * 100, "maxcpu": r.get("maxcpu"),
                    "mem": r.get("mem", 0), "maxmem": r.get("maxmem", 0),
                    "disk": r.get("disk", 0), "maxdisk": r.get("maxdisk", 0),
                    "uptime": r.get("uptime", 0),
                    "services": [{"label": l, "port": p, "up": port_open(h, p)} for l, h, p in SERVICES.get(vmid, [])],
                })
            guests.sort(key=lambda g: g["vmid"])
            storage = [{
                "name": s["storage"], "type": s.get("type"), "used": s.get("used", 0),
                "total": s.get("total", 0), "active": s.get("active", 0) == 1,
            } for s in (pvesh(f"/nodes/{NODE}/storage") or []) if s.get("enabled", 1)]
            lv = {}
            try:
                lv = json.loads(run(["lvs", "--reportformat", "json", "-o", "data_percent,metadata_percent", "pve/data"]))["report"][0]["lv"][0]
            except (ValueError, KeyError, IndexError):
                log.warning("thin pool usage unavailable")
            rootfs = os.statvfs("/")
            with lock:
                state["medium"] = {
                    "guests": guests, "storage": storage,
                    "thinpool": {"data": float(lv.get("data_percent") or 0), "meta": float(lv.get("metadata_percent") or 0)},
                    "rootfs": {"total": rootfs.f_blocks * rootfs.f_frsize, "used": (rootfs.f_blocks - rootfs.f_bfree) * rootfs.f_frsize},
                }
        except Exception as e:
            log.exception("medium collector failed")
            with lock:
                state["medium_error"] = str(e)
        time.sleep(10)


# ---------- slow collectors (every 10 min) ----------
def slow_loop():
    while True:
        try:
            smart = {}
            try:
                d = json.loads(run(["smartctl", "-j", "-a", "/dev/nvme0n1"]))
                h = d.get("nvme_smart_health_information_log", {})
                smart = {
                    "model": d.get("model_name"), "passed": d.get("smart_status", {}).get("passed"),
                    "wear_pct": h.get("percentage_used"), "spare_pct": h.get("available_spare"),
                    "written_bytes": h.get("data_units_written", 0) * 512000,
                    "power_on_hours": h.get("power_on_hours"), "media_errors": h.get("media_errors"),
                    "unsafe_shutdowns": h.get("unsafe_shutdowns"),
                }
            except ValueError:
                log.warning("SMART data unavailable")
            ver = (pvesh(f"/nodes/{NODE}/version") or {}).get("version")
            updates = pvesh(f"/nodes/{NODE}/apt/update")
            backups = pvesh("/cluster/backup") or []
            tasks = pvesh(f"/nodes/{NODE}/tasks", "--typefilter", "vzdump", "--limit", "1") or []
            ts = ""
            try:
                ts = json.loads(run(["tailscale", "status", "--json"]))["Self"]
                ts = {"online": ts.get("Online"), "name": ts.get("DNSName", "").rstrip("."), "ip": (ts.get("TailscaleIPs") or [""])[0]}
            except (ValueError, KeyError, TypeError, AttributeError):
                ts = None
            with lock:
                state["slow"] = {
                    "smart": smart, "pve_version": ver, "kernel": os.uname().release,
                    "cpu_model": next((l.split(":", 1)[1].strip() for l in read("/proc/cpuinfo").splitlines() if l.startswith("model name")), ""),
                    "cpu_threads": os.cpu_count(),
                    "updates": len(updates) if isinstance(updates, list) else None,
                    "backup_jobs": len(backups),
                    "last_backup": ({"time": tasks[0].get("endtime") or tasks[0].get("starttime"), "status": tasks[0].get("status")} if tasks else None),
                    "tailscale": ts,
                    "lan_ip": next((l.split()[2].split("/")[0] for l in run(["ip", "-br", "a", "show", NIC]).splitlines() if l), ""),
                }
        except Exception as e:
            log.exception("slow collector failed")
            with lock:
                state["slow_error"] = str(e)
        time.sleep(600)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/api/stats"):
            with lock:
                body = json.dumps({"node": NODE, "name": CONFIG["name"], "display_on": display_on(), **state}).encode()
            ctype = "application/json"
        elif self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                body = f.read()
            ctype = "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path not in ("/api/display/on", "/api/display/off"):
            self.send_error(404)
            return
        if not authorized(self.client_address[0], self.headers.get("X-Auth-Token", ""), CONFIG["token"]):
            log.warning("rejected display change from %s", self.client_address[0])
            self.send_error(403)
            return
        set_display(self.path.endswith("/on"))
        body = json.dumps({"display_on": display_on()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")  # journald adds timestamps
    if not display_on():
        set_display(False)  # re-apply after a reboot: backlight comes back on at boot
    for fn in (fast_loop, medium_loop, slow_loop):
        threading.Thread(target=fn, daemon=True).start()
    log.info("listening on %s:%d", CONFIG["bind"], CONFIG["port"])
    ThreadingHTTPServer((CONFIG["bind"], CONFIG["port"]), Handler).serve_forever()
