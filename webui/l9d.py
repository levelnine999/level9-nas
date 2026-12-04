#!/usr/bin/env python3
import collections
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
from functools import wraps
from pathlib import Path
from flask import (
    Flask,
    jsonify,
    redirect,
    render_template_string,
    request,
    send_file,
    session,
)

app = Flask(__name__)
app.secret_key = os.environ.get("L9_SECRET", secrets.token_hex(32))

ETC_L9 = Path("/etc/level9")
DB_FILE = ETC_L9 / "level9.db"
STACKS_DIR = ETC_L9 / "stacks"
COLD_SCRIPT = ETC_L9 / "mount-coldstorage.sh"
CADDY_FILE = Path("/etc/caddy/Caddyfile")
SMB_CONF = Path("/etc/samba/smb.conf")
SMB_L9_CONF = Path("/etc/samba/l9-shares.conf")
SNAPRAID_CONF = Path("/etc/snapraid.conf")
EXPORTS_FILE = Path("/etc/exports")
CRON_FILE = Path("/etc/cron.d/level9-schedules")

ALLOWED_SERVICES = [
    "docker",
    "smbd",
    "nfs-server",
    "libvirtd",
    "caddy",
    "l9-spindown",
    "cron",
    "ssh",
]

APP_CATALOG = [
    {
        "id": "jellyfin",
        "name": "Jellyfin",
        "cat": "Medien",
        "desc": "Open-Source Medienserver fuer Filme, Serien und Musik.",
        "port": 8096,
        "compose": (
            "services:\n"
            "  jellyfin:\n"
            "    image: jellyfin/jellyfin:latest\n"
            "    container_name: {name}\n"
            "    restart: unless-stopped\n"
            "    ports:\n"
            "      - \"{port}:8096\"\n"
            "    volumes:\n"
            "      - \"{data}/config:/config\"\n"
            "      - \"{data}/cache:/cache\"\n"
            "      - \"{media}:/media:ro\"\n"
        ),
    },
    {
        "id": "immich",
        "name": "Immich",
        "cat": "Fotos",
        "desc": "Private Foto- und Video-Backup-Cloud fuer Smartphones.",
        "port": 2283,
        "compose": (
            "services:\n"
            "  immich:\n"
            "    image: ghcr.io/imagegenius/immich:latest\n"
            "    container_name: {name}\n"
            "    restart: unless-stopped\n"
            "    environment:\n"
            "      - TZ=Europe/Berlin\n"
            "    ports:\n"
            "      - \"{port}:8080\"\n"
            "    volumes:\n"
            "      - \"{data}/config:/config\"\n"
            "      - \"{media}:/photos\"\n"
        ),
    },
    {
        "id": "paperless",
        "name": "Paperless-ngx",
        "cat": "Dokumente",
        "desc": "Volltext-Dokumentenarchiv mit OCR fuer Briefe und Rechnungen.",
        "port": 8000,
        "compose": (
            "services:\n"
            "  broker:\n"
            "    image: redis:7-alpine\n"
            "    restart: unless-stopped\n"
            "  webserver:\n"
            "    image: ghcr.io/paperless-ngx/paperless-ngx:latest\n"
            "    container_name: {name}\n"
            "    restart: unless-stopped\n"
            "    depends_on:\n"
            "      - broker\n"
            "    ports:\n"
            "      - \"{port}:8000\"\n"
            "    environment:\n"
            "      - PAPERLESS_REDIS=redis://broker:6379\n"
            "      - PAPERLESS_TIME_ZONE=Europe/Berlin\n"
            "      - PAPERLESS_OCR_LANGUAGE=deu+eng\n"
            "    volumes:\n"
            "      - \"{data}/data:/usr/src/paperless/data\"\n"
            "      - \"{data}/media:/usr/src/paperless/media\"\n"
            "      - \"{media}:/usr/src/paperless/consume\"\n"
        ),
    },
    {
        "id": "nextcloud",
        "name": "Nextcloud",
        "cat": "Cloud",
        "desc": "Eigene Datei-, Kalender- und Kontakte-Cloud.",
        "port": 8080,
        "compose": (
            "services:\n"
            "  nextcloud:\n"
            "    image: nextcloud:stable\n"
            "    container_name: {name}\n"
            "    restart: unless-stopped\n"
            "    ports:\n"
            "      - \"{port}:80\"\n"
            "    volumes:\n"
            "      - \"{data}/html:/var/www/html\"\n"
        ),
    },
    {
        "id": "vaultwarden",
        "name": "Vaultwarden",
        "cat": "Sicherheit",
        "desc": "Schlanker, Bitwarden-kompatibler Passwort-Server.",
        "port": 8222,
        "compose": (
            "services:\n"
            "  vaultwarden:\n"
            "    image: vaultwarden/server:latest\n"
            "    container_name: {name}\n"
            "    restart: unless-stopped\n"
            "    ports:\n"
            "      - \"{port}:80\"\n"
            "    volumes:\n"
            "      - \"{data}:/data\"\n"
        ),
    },
    {
        "id": "homeassistant",
        "name": "Home Assistant",
        "cat": "Smart Home",
        "desc": "Lokale Smart-Home-Zentrale fuer Shelly, PV-Speicher und Sensoren.",
        "port": 8123,
        "compose": (
            "services:\n"
            "  homeassistant:\n"
            "    image: ghcr.io/home-assistant/home-assistant:stable\n"
            "    container_name: {name}\n"
            "    restart: unless-stopped\n"
            "    network_mode: host\n"
            "    environment:\n"
            "      - TZ=Europe/Berlin\n"
            "    volumes:\n"
            "      - \"{data}:/config\"\n"
        ),
    },
    {
        "id": "qbittorrent",
        "name": "qBittorrent",
        "cat": "Downloads",
        "desc": "Download-Client mit Weboberflaeche.",
        "port": 8085,
        "compose": (
            "services:\n"
            "  qbittorrent:\n"
            "    image: lscr.io/linuxserver/qbittorrent:latest\n"
            "    container_name: {name}\n"
            "    restart: unless-stopped\n"
            "    environment:\n"
            "      - PUID=1000\n"
            "      - PGID=100\n"
            "      - TZ=Europe/Berlin\n"
            "      - WEBUI_PORT={port}\n"
            "    ports:\n"
            "      - \"{port}:{port}\"\n"
            "    volumes:\n"
            "      - \"{data}/config:/config\"\n"
            "      - \"{media}:/downloads\"\n"
        ),
    },
]

METRICS_LOCK = threading.Lock()
METRICS_HISTORY = collections.deque(maxlen=45)
TEMP_CACHE = {"ts": 0.0, "sensors": [], "disks": {}}


def run_cmd(cmd, timeout=25, input_text=None):
    try:
        res = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except Exception as exc:
        return 1, "", str(exc)


def db_conn():
    ETC_L9.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_FILE), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    ETC_L9.mkdir(parents=True, exist_ok=True)
    with db_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                smb_pass TEXT NOT NULL,
                role TEXT DEFAULT 'user'
            );
            CREATE TABLE IF NOT EXISTS shares (
                name TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                preset TEXT DEFAULT 'team',
                public INTEGER DEFAULT 0,
                readonly INTEGER DEFAULT 0,
                nfs INTEGER DEFAULT 0,
                shadow_copy INTEGER DEFAULT 1,
                users_json TEXT DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS cloud_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                remote_spec TEXT NOT NULL,
                source_path TEXT NOT NULL,
                dest_path TEXT NOT NULL,
                schedule TEXT DEFAULT '0 3 * * *',
                last_status TEXT DEFAULT 'Noch nicht gelaufen'
            );
            CREATE TABLE IF NOT EXISTS repl_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_dataset TEXT NOT NULL,
                target_host TEXT NOT NULL,
                target_dataset TEXT NOT NULL,
                schedule TEXT DEFAULT '30 3 * * *',
                last_status TEXT DEFAULT 'Noch nicht gelaufen'
            );
            CREATE TABLE IF NOT EXISTS nvme_targets (
                nqn TEXT PRIMARY KEY,
                device TEXT NOT NULL,
                port INTEGER DEFAULT 4420,
                active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS app_deployments (
                name TEXT PRIMARY KEY,
                template_id TEXT,
                dataset TEXT,
                compose_path TEXT,
                last_snapshot TEXT DEFAULT ''
            );
            """
        )
        defaults = {
            "admin_pass": "level9",
            "spindown_enabled": "1",
            "spindown_minutes": "30",
            "zfs_scrub_cron": "0 4 * * 0",
            "snapraid_sync_cron": "0 5 * * 0",
            "cold_config": "{}",
            "hw_assignments": "{}",
        }
        for k, v in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v)
            )
    try:
        os.chmod(DB_FILE, 0o600)
    except Exception:
        pass


def get_setting(key, default=""):
    with db_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key, value):
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


def save_persist():
    if Path("/usr/local/bin/l9-save-config").exists():
        run_cmd(["/usr/local/bin/l9-save-config"], timeout=15)


def human_size(num):
    num = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024:
            return f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} PB"


def read_cpu_times():
    line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
    vals = [int(x) for x in line.split()[1:9]]
    return vals[3] + vals[4], sum(vals)


def read_net_bytes():
    rx_t, tx_t = 0, 0
    for line in Path("/proc/net/dev").read_text(encoding="utf-8").splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        iface = iface.strip()
        if iface == "lo" or iface.startswith(("veth", "docker", "br-", "virbr")):
            continue
        cols = rest.split()
        if len(cols) >= 9:
            rx_t += int(cols[0])
            tx_t += int(cols[8])
    return rx_t, tx_t


def read_mem():
    mem = {}
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        k, v = line.split(":", 1)
        mem[k] = int(v.strip().split()[0]) * 1024
    total = mem.get("MemTotal", 1)
    avail = mem.get("MemAvailable", 0)
    used = max(0, total - avail)
    return used, total, round((used / total) * 100.0, 1)


def collect_temperatures():
    now = time.time()
    if now - TEMP_CACHE["ts"] < 25 and TEMP_CACHE["sensors"]:
        return TEMP_CACHE["sensors"], TEMP_CACHE["disks"]

    sensors = []
    seen = set()
    hwmon_base = Path("/sys/class/hwmon")
    if hwmon_base.exists():
        for h in sorted(hwmon_base.iterdir()):
            name_f = h / "name"
            chip = name_f.read_text(encoding="utf-8").strip() if name_f.exists() else h.name
            for tf in sorted(h.glob("temp*_input")):
                try:
                    val = int(tf.read_text(encoding="utf-8").strip()) / 1000.0
                    if val <= 0 or val > 130:
                        continue
                    lbl_f = h / tf.name.replace("_input", "_label")
                    lbl = lbl_f.read_text(encoding="utf-8").strip() if lbl_f.exists() else chip
                    key = f"{chip}:{lbl}"
                    if key in seen:
                        continue
                    seen.add(key)
                    sensors.append({"label": f"{lbl} ({chip})", "temp": round(val, 1)})
                except Exception:
                    pass

    disk_temps = {}
    rc, out, _ = run_cmd(["lsblk", "-dn", "-o", "NAME,TYPE"])
    if rc == 0 and out:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 2 or parts[1] != "disk":
                continue
            dev = parts[0]
            if dev.startswith(("loop", "sr", "zram", "md")):
                continue
            # -n standby verhindert zuverlaessig das Aufwecken schlafender SAS/SATA-Platten
            rc_s, sout, _ = run_cmd(["smartctl", "-n", "standby", "-A", f"/dev/{dev}"], timeout=6)
            if "STANDBY" in sout.upper():
                disk_temps[dev] = "Standby"
            else:
                m = re.search(
                    r"(?:Temperature_Celsius|Current Drive Temperature|Temperature:).*?(\d+)\s*(?:C|Celsius|\(|$)",
                    sout,
                    re.I,
                )
                if m:
                    tval = int(m.group(1))
                    if 5 <= tval <= 95:
                        disk_temps[dev] = f"{tval} C"
                        sensors.append({"label": f"Disk /dev/{dev}", "temp": float(tval)})

    TEMP_CACHE["ts"] = now
    TEMP_CACHE["sensors"] = sensors[:12]
    TEMP_CACHE["disks"] = disk_temps
    return TEMP_CACHE["sensors"], TEMP_CACHE["disks"]


def metrics_sampler():
    prev_idle, prev_total = read_cpu_times()
    prev_rx, prev_tx = read_net_bytes()
    prev_ts = time.time()
    while True:
        time.sleep(2)
        try:
            now = time.time()
            dt = max(0.5, now - prev_ts)
            idle, total = read_cpu_times()
            cpu_pct = round((1.0 - (max(0, idle - prev_idle) / max(1, total - prev_total))) * 100.0, 1)
            prev_idle, prev_total = idle, total
            rx, tx = read_net_bytes()
            rx_mb = round(max(0, rx - prev_rx) / dt / (1024 * 1024), 2)
            tx_mb = round(max(0, tx - prev_tx) / dt / (1024 * 1024), 2)
            prev_rx, prev_tx = rx, tx
            prev_ts = now
            _, _, ram_pct = read_mem()
            with METRICS_LOCK:
                METRICS_HISTORY.append(
                    {"ts": time.strftime("%H:%M:%S"), "cpu": cpu_pct, "ram": ram_pct, "rx": rx_mb, "tx": tx_mb}
                )
        except Exception:
            pass


def ensure_smb_include():
    SMB_L9_CONF.parent.mkdir(parents=True, exist_ok=True)
    if not SMB_L9_CONF.exists():
        SMB_L9_CONF.write_text("", encoding="utf-8")
    if SMB_CONF.exists():
        txt = SMB_CONF.read_text(encoding="utf-8")
        inc = f"include = {SMB_L9_CONF}"
        if inc not in txt:
            with SMB_CONF.open("a", encoding="utf-8") as f:
                f.write(f"\n{inc}\n")


def rebuild_shares_config():
    ensure_smb_include()
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM shares ORDER BY name").fetchall()

    smb_blocks = []
    nfs_lines = []
    for sh in rows:
        name = sh["name"]
        path = sh["path"]
        preset = sh["preset"] or "team"
        public = bool(sh["public"])
        ro = "yes" if sh["readonly"] else "no"
        shadow = bool(sh["shadow_copy"])
        users = json.loads(sh["users_json"] or "[]")
        Path(path).mkdir(parents=True, exist_ok=True)

        block = [
            f"[{name}]",
            f"   path = {path}",
            "   browseable = yes",
            f"   read only = {ro}",
        ]
        if preset == "private":
            block.extend(["   create mask = 0660", "   directory mask = 0770"])
        elif preset == "media_docker":
            block.extend(["   create mask = 0664", "   directory mask = 0775", "   force group = users"])
        else:
            block.extend(["   create mask = 0664", "   directory mask = 0775"])

        if public:
            block.append("   guest ok = yes")
            block.append("   force user = root")
        else:
            block.append("   guest ok = no")
            if users:
                block.append(f"   valid users = {' '.join(users)}")

        if shadow:
            block.extend(
                [
                    "   vfs objects = shadow_copy2",
                    "   shadow:snapdir = .zfs/snapshot",
                    "   shadow:sort = desc",
                    "   shadow:format = l9-%Y-%m-%d_%H%M%S",
                    "   shadow:localtime = yes",
                ]
            )
        smb_blocks.append("\n".join(block))

        if sh["nfs"]:
            opts = "ro,sync,no_subtree_check" if sh["readonly"] else "rw,sync,no_subtree_check,no_root_squash"
            nfs_lines.append(f"{path} *({opts})")

    SMB_L9_CONF.write_text("\n\n".join(smb_blocks) + ("\n" if smb_blocks else ""), encoding="utf-8")
    run_cmd(["systemctl", "restart", "smbd"])
    if nfs_lines or EXPORTS_FILE.exists():
        EXPORTS_FILE.write_text("\n".join(nfs_lines) + ("\n" if nfs_lines else ""), encoding="utf-8")
        run_cmd(["exportfs", "-ra"])


def rebuild_cron_schedules():
    lines = ["# Level9 NAS geplante Datensicherheits- und Backup-Routinen", "SHELL=/bin/bash", "PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin"]
    z_cron = get_setting("zfs_scrub_cron", "0 4 * * 0").strip()
    if z_cron:
        lines.append(f"{z_cron} root for p in $(zpool list -H -o name 2>/dev/null); do zpool scrub \"$p\"; done")
    s_cron = get_setting("snapraid_sync_cron", "0 5 * * 0").strip()
    if s_cron:
        lines.append(f"{s_cron} root [ -f /etc/snapraid.conf ] && snapraid sync >/var/log/l9-snapraid.log 2>&1")

    with db_conn() as conn:
        for j in conn.execute("SELECT * FROM cloud_jobs").fetchall():
            if j["schedule"]:
                lines.append(f"{j['schedule']} root rclone sync \"{j['source_path']}\" \"{j['remote_spec']}:{j['dest_path']}\" >/var/log/l9-rclone-{j['id']}.log 2>&1")
        for r in conn.execute("SELECT * FROM repl_jobs").fetchall():
            if r["schedule"]:
                lines.append(f"{r['schedule']} root syncoid --no-privilege-elevation \"{r['source_dataset']}\" \"{r['target_host']}:{r['target_dataset']}\" >/var/log/l9-repl-{r['id']}.log 2>&1")

    CRON_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(CRON_FILE, 0o644)
    except Exception:
        pass


def sync_system_from_db():
    with db_conn() as conn:
        for u in conn.execute("SELECT username, smb_pass FROM users").fetchall():
            run_cmd(["useradd", "-M", "-g", "users", "-s", "/usr/sbin/nologin", u["username"]])
            run_cmd(["smbpasswd", "-s", "-a", u["username"]], input_text=f"{u['smb_pass']}\n{u['smb_pass']}\n")
    rebuild_shares_config()
    rebuild_cron_schedules()


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("logged_in"):
            return jsonify({"error": "Nicht angemeldet"}), 401
        return fn(*args, **kwargs)

    return wrapper


def find_zfs_dataset_for_path(target_path):
    rc, out, _ = run_cmd(["zfs", "list", "-H", "-o", "name,mountpoint"])
    if rc != 0 or not out:
        return ""
    best_ds, best_len = "", -1
    tp = os.path.abspath(target_path)
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[1].startswith("/"):
            continue
        mp = os.path.abspath(parts[1])
        if (tp == mp or tp.startswith(mp + "/")) and len(mp) > best_len:
            best_ds, best_len = parts[0], len(mp)
    return best_ds


LOGIN_HTML = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Level9 NAS Login</title>
<style>
  body{margin:0;background:#0a0f1c;color:#e2e8f0;font-family:system-ui,-apple-system,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh}
  .card{background:#111a2e;border:1px solid #1e293b;border-radius:12px;padding:28px;width:90%;max-width:360px}
  h1{margin:0 0 6px;font-size:22px;color:#38bdf8}
  p{margin:0 0 18px;color:#94a3b8;font-size:13px}
  label{display:block;font-size:13px;color:#cbd5e1;margin-bottom:5px}
  input{width:100%;box-sizing:border-box;padding:9px 11px;border-radius:7px;border:1px solid #334155;background:#0a0f1c;color:#fff;margin-bottom:13px;font-size:14px}
  button{width:100%;padding:10px;border:none;border-radius:7px;background:#0284c7;color:#fff;font-weight:600;font-size:14px;cursor:pointer}
  button:hover{background:#0369a1}
  .err{color:#f87171;font-size:13px;margin-bottom:12px}
</style>
</head>
<body>
<div class="card">
  <h1>Level9 NAS v0.6</h1>
  <p>Debian 13 RAM-OS | ZFS, Cold Storage, KVM & Docker</p>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  <form method="post" action="/login">
    <label>Benutzername</label>
    <input name="username" value="admin" required>
    <label>Passwort</label>
    <input name="password" type="password" placeholder="Standard: level9" required>
    <button type="submit">Anmelden</button>
  </form>
</div>
</body>
</html>"""


APP_HTML = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Level9 NAS v0.6</title>
<style>
  :root{--bg:#0a0f1c;--sidebar:#0d1424;--panel:#111a2e;--border:#1e293b;--accent:#38bdf8;--accent2:#f97316;--text:#e2e8f0;--muted:#94a3b8;--ok:#22c55e;--warn:#f59e0b;--bad:#ef4444}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--text);font-family:system-ui,-apple-system,sans-serif;display:flex;min-height:100vh}
  .sidebar{width:255px;background:var(--sidebar);border-right:1px solid var(--border);padding:12px 10px;display:flex;flex-direction:column;gap:3px;flex-shrink:0}
  .brand{padding:8px 10px 12px;border-bottom:1px solid var(--border);margin-bottom:6px}
  .brand-title{font-size:19px;font-weight:800;color:var(--accent)}
  .brand-sub{font-size:11px;color:var(--muted);margin-top:2px}
  .sec-label{font-size:11px;text-transform:uppercase;letter-spacing:.7px;color:#64748b;padding:9px 10px 3px;font-weight:700}
  .nav-btn{background:transparent;border:none;color:var(--text);text-align:left;padding:8px 10px;border-radius:7px;cursor:pointer;font-size:13px;display:flex;justify-content:space-between;align-items:center}
  .nav-btn:hover,.nav-btn.active{background:#18243d;color:var(--accent)}
  .badge{font-size:11px;background:#1e293b;color:#cbd5e1;padding:1px 7px;border-radius:999px}
  .tree{margin-top:8px;border-top:1px solid var(--border);padding-top:8px;font-size:12px;color:var(--muted);overflow-y:auto;flex:1}
  .tree-item{padding:4px 7px;border-radius:5px;display:flex;align-items:center;gap:6px;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .tree-item:hover{background:#162036;color:#fff}
  .dot{width:8px;height:8px;border-radius:50%;display:inline-block;flex-shrink:0}
  .dot.ok{background:var(--ok)} .dot.bad{background:#475569}
  .main{flex:1;padding:16px 20px;overflow-x:auto}
  .topbar{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:14px;padding-bottom:10px;border-bottom:1px solid var(--border);flex-wrap:wrap}
  .grid4{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-bottom:14px}
  .grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px;margin-bottom:14px}
  .grid3{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
  .card{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:14px;margin-bottom:14px}
  .card h3{margin:0 0 10px;font-size:15px;color:#fff;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}
  .metric{font-size:22px;font-weight:700;color:var(--accent)}
  .sub{font-size:12px;color:var(--muted);margin-top:3px}
  .bar-wrap{height:7px;background:#1e293b;border-radius:999px;overflow:hidden;margin-top:6px}
  .bar-fill{height:100%;background:var(--accent)}
  .bar-fill.orange{background:var(--accent2)} .bar-fill.green{background:var(--ok)}
  canvas.chart{width:100%;height:145px;display:block;background:#0a0f1c;border:1px solid var(--border);border-radius:7px}
  table{width:100%;border-collapse:collapse;font-size:12.5px}
  th,td{text-align:left;padding:8px 7px;border-bottom:1px solid var(--border);vertical-align:middle}
  th{color:var(--muted);font-weight:600;font-size:11.5px;text-transform:uppercase}
  .pill{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}
  .ok{background:rgba(34,197,94,.16);color:#4ade80}
  .bad{background:rgba(239,68,68,.16);color:#f87171}
  .warn{background:rgba(245,158,11,.16);color:#fbbf24}
  .btn{background:#0284c7;color:#fff;border:none;border-radius:6px;padding:6px 11px;font-size:12.5px;cursor:pointer;font-weight:600}
  .btn:hover{background:#0369a1}
  .btn-sm{padding:4px 8px;font-size:11.5px}
  .btn-sec{background:#334155} .btn-sec:hover{background:#475569}
  .btn-orange{background:#ea580c} .btn-orange:hover{background:#c2410c}
  .btn-red{background:#dc2626} .btn-red:hover{background:#b91c1c}
  input,select,textarea{background:#0a0f1c;border:1px solid #334155;color:#fff;border-radius:6px;padding:7px 9px;font-size:12.5px;width:100%}
  textarea{font-family:ui-monospace,monospace;min-height:115px}
  .row{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end}
  .col{flex:1;min-width:155px}
  .path-grp{display:flex;gap:5px}
  .path-grp input{flex:1}
  .tab{display:none} .tab.active{display:block}
  .check-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(205px,1fr));gap:7px;margin:7px 0 10px}
  .check-box{background:#0a0f1c;border:1px solid #263449;border-radius:7px;padding:7px 9px;display:flex;align-items:center;gap:7px;font-size:12px;cursor:pointer}
  .check-box input{width:auto;margin:0}
  .temp-chip{background:#0a0f1c;border:1px solid var(--border);border-radius:8px;padding:8px 10px;display:flex;justify-content:space-between;align-items:center;font-size:12.5px}
  .app-card{background:#0a0f1c;border:1px solid #263449;border-radius:9px;padding:12px;display:flex;flex-direction:column;justify-content:space-between;gap:8px}
  .consumer-row{margin-bottom:9px}
  .consumer-head{display:flex;justify-content:space-between;font-size:12px;margin-bottom:3px}
  pre{background:#0a0f1c;border:1px solid var(--border);padding:10px;border-radius:7px;overflow-x:auto;font-size:11.5px;color:#cbd5e1;max-height:220px}
  .modal-bg{position:fixed;inset:0;background:rgba(0,0,0,.7);display:none;align-items:center;justify-content:center;z-index:80}
  .modal{background:var(--panel);border:1px solid #334155;border-radius:10px;padding:16px;width:92%;max-width:560px;max-height:85vh;display:flex;flex-direction:column;gap:10px}
  .exp-list{background:#0a0f1c;border:1px solid var(--border);border-radius:7px;overflow-y:auto;max-height:320px}
  .exp-row{padding:7px 10px;border-bottom:1px solid #162036;cursor:pointer;display:flex;justify-content:space-between;font-size:12.5px}
  .exp-row:hover{background:#18243d}
  .toast{position:fixed;right:16px;bottom:16px;background:#0f172a;border:1px solid var(--accent);padding:10px 14px;border-radius:8px;display:none;z-index:90;font-size:12.5px;max-width:420px}
  @media(max-width:860px){
    body{flex-direction:column}
    .sidebar{width:100%;flex-direction:row;overflow-x:auto;border-right:none;border-bottom:1px solid var(--border);padding:8px}
    .brand,.sec-label,.tree{display:none}
    .nav-btn{white-space:nowrap}
    .grid2{grid-template-columns:1fr}
  }
</style>
</head>
<body>
<aside class="sidebar">
  <div class="brand">
    <div class="brand-title">Level9 NAS</div>
    <div class="brand-sub">Debian 13 RAM-OS v0.6 | SQLite</div>
  </div>
  <div class="sec-label">Ueberblick</div>
  <button class="nav-btn active" onclick="showTab('dashboard',this)"><span>Dashboard & Sensoren</span></button>
  <div class="sec-label">Speicher & Daten</div>
  <button class="nav-btn" onclick="showTab('pools',this)"><span>Pools & ZFS Datasets</span><span class="badge" id="b-pools">0</span></button>
  <button class="nav-btn" onclick="showTab('disks',this)"><span>Laufwerke & Spindown</span><span class="badge" id="b-disks">0</span></button>
  <button class="nav-btn" onclick="showTab('shares',this)"><span>Freigaben, User & NVMe</span><span class="badge" id="b-shares">0</span></button>
  <div class="sec-label">Compute & Hardware</div>
  <button class="nav-btn" onclick="showTab('hardware',this)"><span>Hardware & Passthrough</span></button>
  <button class="nav-btn" onclick="showTab('docker',this)"><span>Docker & App-Katalog</span><span class="badge" id="b-docker">0</span></button>
  <button class="nav-btn" onclick="showTab('vms',this)"><span>VMs (KVM)</span><span class="badge" id="b-vms">0</span></button>
  <div class="sec-label">Sicherheit & Host</div>
  <button class="nav-btn" onclick="showTab('backups',this)"><span>Backups, Proxy & System</span></button>

  <div class="tree">
    <div class="sec-label" style="padding-top:0">Rechenzentrum / Node</div>
    <div id="resource-tree">Lade...</div>
  </div>
</aside>

<main class="main">
  <div class="topbar">
    <div>
      <strong id="hdr-host" style="font-size:18px">level9-nas</strong>
      <span id="hdr-mode" class="pill warn" style="margin-left:8px">Lade...</span>
      <span id="hdr-ip" class="sub" style="margin-left:8px"></span>
    </div>
    <div class="row">
      <button class="btn btn-sec btn-sm" onclick="refreshAll()">Aktualisieren</button>
      <a href="/logout" class="btn btn-red btn-sm" style="text-decoration:none">Logout</a>
    </div>
  </div>

  <!-- 1. DASHBOARD -->
  <section id="tab-dashboard" class="tab active">
    <div class="grid4">
      <div class="card">
        <div class="sub">CPU Auslastung</div>
        <div class="metric" id="m-cpu">0%</div>
        <div class="bar-wrap"><div id="bar-cpu" class="bar-fill" style="width:0%"></div></div>
        <div class="sub" id="m-load">Load: -</div>
      </div>
      <div class="card">
        <div class="sub">RAM (RAM-OS)</div>
        <div class="metric" id="m-ram">-</div>
        <div class="bar-wrap"><div id="bar-ram" class="bar-fill orange" style="width:0%"></div></div>
        <div class="sub" id="m-ram-sub">0%</div>
      </div>
      <div class="card">
        <div class="sub">Netzwerk (RX / TX)</div>
        <div class="metric" id="m-net">0 / 0 MB/s</div>
        <div class="sub" id="m-gov">Profil: -</div>
      </div>
      <div class="card">
        <div class="sub">Dienste & Config DB</div>
        <div class="metric" id="m-summary">-</div>
        <div class="sub" id="m-uptime">Laufzeit: -</div>
      </div>
    </div>

    <div class="card">
      <h3>Hardware-Temperaturen (CPU, NVMe, Board & aktive Platten) <span class="sub" style="margin:0">Schlafende HDDs werden nicht geweckt</span></h3>
      <div id="temps-grid" class="grid4" style="margin-bottom:0"></div>
    </div>

    <div class="grid2">
      <div class="card">
        <h3>CPU & RAM Verlauf <span class="sub" style="margin:0"><span style="color:#38bdf8">CPU %</span> | <span style="color:#f97316">RAM %</span></span></h3>
        <canvas id="chart-cpuram" class="chart"></canvas>
      </div>
      <div class="card">
        <h3>Netzwerk Durchsatz (MB/s) <span class="sub" style="margin:0"><span style="color:#22c55e">RX</span> | <span style="color:#a855f7">TX</span></span></h3>
        <canvas id="chart-net" class="chart"></canvas>
      </div>
    </div>

    <div class="grid2">
      <div class="card"><h3>Auslastung nach Docker-Containern</h3><div id="docker-consumers" class="sub">-</div></div>
      <div class="card"><h3>Top Prozesse & KVM-VMs</h3><div id="proc-consumers" class="sub">-</div></div>
    </div>
  </section>

  <!-- 2. POOLS & ZFS DATASETS -->
  <section id="tab-pools" class="tab">
    <div class="grid2">
      <div class="card">
        <h3>Fast Storage: ZFS Pools</h3>
        <table>
          <thead><tr><th>Pool</th><th>Groesse</th><th>Belegt</th><th>Status</th><th>Aktion</th></tr></thead>
          <tbody id="zfs-body"></tbody>
        </table>
        <pre id="zfs-status" style="margin-top:8px">Keine ZFS Pools vorhanden.</pre>
      </div>
      <div class="card">
        <h3>Cold Storage: mergerfs + SnapRAID</h3>
        <div id="cold-overview" class="sub" style="margin-bottom:10px">Kein Cold Storage aktiv.</div>
        <div class="row" style="margin-bottom:8px">
          <button class="btn btn-sm" onclick="coldAction('sync')">SnapRAID Sync</button>
          <button class="btn btn-sec btn-sm" onclick="coldAction('status')">Status</button>
          <button class="btn btn-sec btn-sm" onclick="coldAction('scrub')">Scrub</button>
        </div>
        <pre id="cold-log">Bereit.</pre>
      </div>
    </div>

    <div class="card">
      <h3>ZFS Datasets (Vorlagen, Quotas, Verschluesselung & Snapshots)</h3>
      <table>
        <thead><tr><th>Dataset</th><th>Mountpoint</th><th>Belegt / Quota</th><th>Kompression</th><th>Verschl.</th><th>Snapshots & Rollback</th></tr></thead>
        <tbody id="zfs-ds-body"></tbody>
      </table>
      <div class="row" style="margin-top:12px;border-top:1px solid var(--border);padding-top:12px">
        <div class="col"><label class="sub">Ziel-Pool</label><select id="ds-pool"></select></div>
        <div class="col"><label class="sub">Dataset-Name</label><input id="ds-name" placeholder="z.B. docker/jellyfin"></div>
        <div class="col">
          <label class="sub">Vorlage (TrueNAS-Style)</label>
          <select id="ds-preset">
            <option value="smb">SMB Freigabe (lz4, POSIX)</option>
            <option value="docker">Docker Apps (zstd, 128K)</option>
            <option value="vm">VM Images (lz4, 64K)</option>
            <option value="archive">Archiv / Medien (zstd, 1M)</option>
          </select>
        </div>
        <div class="col"><label class="sub">Quota (optional)</label><input id="ds-quota" placeholder="z.B. 500G oder leer"></div>
        <div class="col"><label class="sub">Passphrase (AES-256, opt.)</label><input id="ds-pass" type="password" placeholder="Leer = unverschluesselt"></div>
        <button class="btn" onclick="createDataset()">Dataset anlegen</button>
      </div>
    </div>

    <div class="grid2">
      <div class="card">
        <h3>Neuen ZFS Pool anlegen</h3>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Pool-Name</label><input id="zfs-name" placeholder="z.B. fastpool"></div>
          <div class="col">
            <label class="sub">RAID-Level</label>
            <select id="zfs-level">
              <option value="stripe">Einzelplatte / Stripe</option>
              <option value="mirror">Mirror (RAID 1)</option>
              <option value="raidz1">RAIDZ1 (ab 3 Platten)</option>
              <option value="raidz2">RAIDZ2 (ab 4 Platten)</option>
            </select>
          </div>
        </div>
        <div id="zfs-disk-checks" class="check-grid"></div>
        <button class="btn" onclick="createZfs()">ZFS Pool erstellen</button>
      </div>

      <div class="card">
        <h3>Cold Storage Array & Woechentliche Datensicherheit</h3>
        <div class="row" style="margin-bottom:8px">
          <div class="col">
            <label class="sub">Dateisystem</label>
            <select id="cold-fs"><option value="xfs">XFS</option><option value="ext4">ext4</option></select>
          </div>
          <div class="col"><label class="sub">Paritaetsplatte (SnapRAID)</label><select id="cold-parity"><option value="">Keine</option></select></div>
        </div>
        <div id="cold-disk-checks" class="check-grid"></div>
        <button class="btn btn-orange" onclick="createCold()">Cold Storage anlegen</button>

        <div class="row" style="margin-top:12px;border-top:1px solid var(--border);padding-top:10px">
          <div class="col"><label class="sub">ZFS Scrub (Cron)</label><input id="sched-zfs" placeholder="0 4 * * 0"></div>
          <div class="col"><label class="sub">SnapRAID Sync (Cron)</label><input id="sched-snapraid" placeholder="0 5 * * 0"></div>
          <button class="btn btn-sec" onclick="saveSchedules()">Zeitplaene sichern</button>
        </div>
      </div>
    </div>
  </section>

  <!-- 3. DISKS & SPINDOWN -->
  <section id="tab-disks" class="tab">
    <div class="card">
      <h3>SAS / SATA Spindown-Dienst (gespeichert in SQLite)</h3>
      <div class="row">
        <div class="col"><label class="sub">Status</label><select id="sd-enabled"><option value="true">Aktiviert</option><option value="false">Deaktiviert</option></select></div>
        <div class="col"><label class="sub">Idle-Timeout</label><select id="sd-timeout"><option value="15">15 Min.</option><option value="30">30 Min.</option><option value="60">60 Min.</option><option value="120">120 Min.</option></select></div>
        <button class="btn" onclick="saveSpindown()">Speichern</button>
      </div>
    </div>
    <div class="card">
      <h3>Erkannte Laufwerke</h3>
      <table>
        <thead><tr><th>Geraet</th><th>Modell</th><th>Typ</th><th>Groesse</th><th>Temp / Status</th><th>Verwendung</th><th>Aktion</th></tr></thead>
        <tbody id="disks-body"></tbody>
      </table>
    </div>
  </section>

  <!-- 4. FREIGABEN, BENUTZER & NVME-OF -->
  <section id="tab-shares" class="tab">
    <div class="grid2">
      <div class="card">
        <h3>NAS-Benutzer (SQLite + Samba)</h3>
        <div class="row" style="margin-bottom:10px">
          <div class="col"><label class="sub">Benutzername</label><input id="usr-name" placeholder="z.B. markus"></div>
          <div class="col"><label class="sub">Passwort</label><input id="usr-pass" type="password"></div>
          <button class="btn" onclick="addUser()">Anlegen</button>
        </div>
        <table>
          <thead><tr><th>Benutzer</th><th>Status</th><th>Aktion</th></tr></thead>
          <tbody id="users-body"></tbody>
        </table>
      </div>

      <div class="card">
        <h3>Neue Netzwerk-Freigabe (Presets + Windows Shadow Copies)</h3>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Freigabename</label><input id="sh-name" placeholder="z.B. Dokumente"></div>
          <div class="col">
            <label class="sub">Pfad</label>
            <div class="path-grp">
              <input id="sh-path" placeholder="/mnt/...">
              <button class="btn btn-sec btn-sm" onclick="openExplorer('sh-path','dir')">Baum</button>
            </div>
          </div>
        </div>
        <div class="row" style="margin-bottom:8px">
          <div class="col">
            <label class="sub">Rechte-Preset</label>
            <select id="sh-preset">
              <option value="private">Privat (0660 / 0770)</option>
              <option value="team">Familie / Team (0664 / 0775)</option>
              <option value="media_docker">Medien & Docker Apps (Gruppe users)</option>
            </select>
          </div>
          <div class="col">
            <label class="sub">Zugriff</label>
            <select id="sh-public"><option value="false">Benutzer-Login</option><option value="true">Oeffentlich (LAN)</option></select>
          </div>
          <div class="col">
            <label class="sub">Vorgaengerversionen (ZFS)</label>
            <select id="sh-shadow"><option value="true">Aktiv (Shadow Copies)</option><option value="false">Aus</option></select>
          </div>
        </div>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Schreiben</label><select id="sh-ro"><option value="false">Lesen & Schreiben</option><option value="true">Nur Lesen</option></select></div>
          <div class="col"><label class="sub">Protokolle</label><select id="sh-nfs"><option value="false">Nur SMB</option><option value="true">SMB + NFS</option></select></div>
        </div>
        <div id="share-user-checks" class="check-grid"></div>
        <button class="btn" onclick="addShare()">Freigabe erstellen</button>
      </div>
    </div>

    <div class="card">
      <h3>Aktive Freigaben</h3>
      <table>
        <thead><tr><th>Name</th><th>Pfad</th><th>Preset / Zugriff</th><th>Shadow Copies</th><th>Protokolle</th><th>Aktion</th></tr></thead>
        <tbody id="shares-body"></tbody>
      </table>
    </div>

    <div class="card">
      <h3>NVMe over TCP (Block-Storage ueber 10G LAN)</h3>
      <div class="row" style="margin-bottom:10px">
        <div class="col"><label class="sub">Target NQN</label><input id="nvme-nqn" placeholder="nqn.2026-11.local.level9:gaming"></div>
        <div class="col"><label class="sub">Block-Geraet / ZVOL</label><input id="nvme-dev" placeholder="/dev/zvol/fastpool/gaming"></div>
        <div class="col"><label class="sub">TCP Port</label><input id="nvme-port" type="number" value="4420"></div>
        <button class="btn" onclick="addNvmeTarget()">NVMe-oF Target anlegen</button>
      </div>
      <table>
        <thead><tr><th>NQN</th><th>Geraet</th><th>Port</th><th>Client-Befehl</th><th>Aktion</th></tr></thead>
        <tbody id="nvme-body"></tbody>
      </table>
    </div>
  </section>

  <!-- 5. HARDWARE & PASSTHROUGH -->
  <section id="tab-hardware" class="tab">
    <div class="card">
      <h3>PCIe Geraete & IOMMU-Gruppen (Zuweisung fuer VMs / Docker)</h3>
      <table>
        <thead><tr><th>PCI ID</th><th>IOMMU</th><th>Geraet</th><th>Treiber</th><th>Zuweisung</th></tr></thead>
        <tbody id="hw-pci-body"></tbody>
      </table>
    </div>
    <div class="card">
      <h3>USB Geraete (z.B. Zigbee-Stick, USV, Kartenleser)</h3>
      <pre id="hw-usb-pre">Lade USB-Geraete...</pre>
    </div>
  </section>

  <!-- 6. DOCKER & APP-KATALOG -->
  <section id="tab-docker" class="tab">
    <div class="card">
      <h3>Laufende & installierte Container (inkl. Auto-Snapshot-Update)</h3>
      <table>
        <thead><tr><th>Name</th><th>Image</th><th>Status</th><th>CPU</th><th>RAM</th><th>Aktionen</th></tr></thead>
        <tbody id="docker-body"></tbody>
      </table>
    </div>

    <div class="card">
      <h3>Open-Source App-Katalog (Compose + automatischer ZFS Pre-Update-Snapshot)</h3>
      <div id="app-catalog-grid" class="grid3"></div>
    </div>

    <div class="grid2">
      <div class="card">
        <h3>Einzelcontainer erstellen</h3>
        <div class="row" style="margin-