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
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Name</label><input id="dc-name" placeholder="mein-app"></div>
          <div class="col"><label class="sub">Image</label><input id="dc-image" placeholder="nginx:alpine"></div>
        </div>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Ports</label><input id="dc-ports" placeholder="8088:80"></div>
          <div class="col"><label class="sub">Volumes (Host:Container)</label><input id="dc-vols" placeholder="/mnt/fastpool/app:/data"></div>
        </div>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Env-Variablen</label><input id="dc-env" placeholder="TZ=Europe/Berlin"></div>
          <div class="col"><label class="sub">Device (z.B. /dev/dri)</label><input id="dc-dev" placeholder="optional"></div>
          <button class="btn" onclick="createContainer()">Starten</button>
        </div>
      </div>

      <div class="card">
        <h3>Eigener Docker Compose Stack</h3>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><input id="stack-name" placeholder="Stack-Name"></div>
          <button class="btn btn-orange" onclick="deployStack()">Compose Up</button>
        </div>
        <textarea id="stack-yaml" placeholder="services:
  whoami:
    image: traefik/whoami
    ports:
      - '8081:80'
    restart: unless-stopped"></textarea>
      </div>
    </div>
  </section>

  <!-- 7. VMS -->
  <section id="tab-vms" class="tab">
    <div class="card">
      <h3>KVM Virtuelle Maschinen</h3>
      <table>
        <thead><tr><th>Name</th><th>Status</th><th>vCPU</th><th>RAM</th><th>VNC</th><th>Steuerung</th></tr></thead>
        <tbody id="vm-body"></tbody>
      </table>
    </div>
    <div class="card">
      <h3>Neue VM anlegen</h3>
      <div class="row" style="margin-bottom:8px">
        <div class="col"><label class="sub">VM-Name</label><input id="vm-name" placeholder="debian-vm"></div>
        <div class="col"><label class="sub">vCPU Kerne</label><input id="vm-cpus" type="number" value="2" min="1" max="32"></div>
        <div class="col">
          <label class="sub">CPU-Typ</label>
          <select id="vm-cputype">
            <option value="host-passthrough">host-passthrough (Maximale Leistung)</option>
            <option value="host-model">host-model (Kompatibel)</option>
          </select>
        </div>
        <div class="col"><label class="sub">RAM (MB)</label><input id="vm-ram" type="number" value="2048" step="512"></div>
      </div>
      <div class="row" style="margin-bottom:8px">
        <div class="col"><label class="sub">Disk (GB)</label><input id="vm-disk" type="number" value="32"></div>
        <div class="col">
          <label class="sub">Speicherordner</label>
          <div class="path-grp">
            <input id="vm-dir" value="/var/lib/libvirt/images">
            <button class="btn btn-sec btn-sm" onclick="openExplorer('vm-dir','dir')">Baum</button>
          </div>
        </div>
        <div class="col">
          <label class="sub">ISO-Datei (optional)</label>
          <div class="path-grp">
            <input id="vm-iso" placeholder="/var/lib/libvirt/images/debian.iso">
            <button class="btn btn-sec btn-sm" onclick="openExplorer('vm-iso','iso')">ISO</button>
          </div>
        </div>
        <button class="btn" onclick="createVm()">VM erstellen & starten</button>
      </div>
    </div>
  </section>

  <!-- 8. BACKUPS, PROXY & SYSTEM -->
  <section id="tab-backups" class="tab">
    <div class="grid2">
      <div class="card">
        <h3>Cloud Sync (rclone Offsite-Backup)</h3>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Job-Name</label><input id="cloud-name" placeholder="Hetzner-Docs"></div>
          <div class="col"><label class="sub">rclone Remote</label><input id="cloud-remote" placeholder="hetzner (aus rclone config)"></div>
        </div>
        <div class="row" style="margin-bottom:8px">
          <div class="col">
            <label class="sub">Lokaler Quellpfad</label>
            <div class="path-grp">
              <input id="cloud-src" placeholder="/mnt/fastpool/dokumente">
              <button class="btn btn-sec btn-sm" onclick="openExplorer('cloud-src','dir')">Baum</button>
            </div>
          </div>
          <div class="col"><label class="sub">Zielordner Remote</label><input id="cloud-dst" placeholder="/backup/dokumente"></div>
          <div class="col"><label class="sub">Cron-Plan</label><input id="cloud-sched" value="0 3 * * *"></div>
          <button class="btn" onclick="addCloudJob()">Anlegen</button>
        </div>
        <table>
          <thead><tr><th>Job</th><th>Quelle -> Ziel</th><th>Plan</th><th>Aktion</th></tr></thead>
          <tbody id="cloud-body"></tbody>
        </table>
      </div>

      <div class="card">
        <h3>ZFS-Replikation per SSH (syncoid)</h3>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Job-Name</label><input id="repl-name" placeholder="Offsite-NAS"></div>
          <div class="col"><label class="sub">Quell-Dataset</label><input id="repl-src" placeholder="fastpool/dokumente"></div>
        </div>
        <div class="row" style="margin-bottom:8px">
          <div class="col"><label class="sub">Ziel-Host (SSH)</label><input id="repl-host" placeholder="root@192.168.2.50"></div>
          <div class="col"><label class="sub">Ziel-Dataset</label><input id="repl-dst" placeholder="backuppool/dokumente"></div>
          <div class="col"><label class="sub">Cron-Plan</label><input id="repl-sched" value="30 3 * * *"></div>
          <button class="btn" onclick="addReplJob()">Anlegen</button>
        </div>
        <table>
          <thead><tr><th>Job</th><th>Dataset -> Ziel</th><th>Plan</th><th>Aktion</th></tr></thead>
          <tbody id="repl-body"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <h3>Backup- & Replikations-Protokoll</h3>
      <pre id="backup-log">Bereit.</pre>
    </div>

    <div class="grid2">
      <div class="card">
        <h3>SQLite Konfiguration sichern & wiederherstellen (1-Klick)</h3>
        <p class="sub">Alle Benutzer, Freigaben, Zeitplaene, Backup-Jobs und Einstellungen stecken in einer einzigen SQLite-Datei.</p>
        <div class="row" style="margin-top:10px">
          <a href="/api/config/export" class="btn" style="text-decoration:none">level9.db herunterladen</a>
          <input id="cfg-file" type="file" accept=".db" style="max-width:240px">
          <button class="btn btn-orange" onclick="importConfig()">Backup einspielen</button>
        </div>
      </div>

      <div class="card">
        <h3>CPU-Energieprofil & Host</h3>
        <div class="row" style="margin-bottom:10px">
          <div class="col">
            <select id="gov-select">
              <option value="powersave">powersave (Stromsparend)</option>
              <option value="schedutil">schedutil (Ausgewogen)</option>
              <option value="ondemand">ondemand (Dynamisch)</option>
              <option value="performance">performance (Leistung)</option>
            </select>
          </div>
          <button class="btn" onclick="setGovernor()">Setzen</button>
          <button class="btn btn-sec" onclick="sysPower('reboot')">Neustart</button>
          <button class="btn btn-red" onclick="sysPower('poweroff')">Herunterfahren</button>
        </div>
      </div>
    </div>

    <div class="grid2">
      <div class="card">
        <h3>Systemdienste</h3>
        <table>
          <thead><tr><th>Dienst</th><th>Status</th><th>Aktion</th></tr></thead>
          <tbody id="svc-body"></tbody>
        </table>
      </div>
      <div class="card">
        <h3>Caddy Reverse-Proxy (/etc/caddy/Caddyfile)</h3>
        <textarea id="caddy-text"></textarea>
        <div style="margin-top:8px"><button class="btn" onclick="saveCaddy()">Pruefen & neu laden</button></div>
      </div>
    </div>
  </section>
</main>

<!-- EXPLORER MODAL -->
<div id="exp-modal" class="modal-bg">
  <div class="modal">
    <div style="display:flex;justify-content:space-between;align-items:center">
      <strong>Pfad-Explorer</strong>
      <button class="btn btn-sec btn-sm" onclick="closeExplorer()">Schliessen</button>
    </div>
    <div class="row">
      <input id="exp-path" readonly style="flex:1">
      <button class="btn btn-sec btn-sm" onclick="expUp()">Ebene hoch</button>
    </div>
    <div id="exp-list" class="exp-list"></div>
    <div class="row">
      <input id="exp-newdir" placeholder="Neuer Ordnername" style="flex:1">
      <button class="btn btn-sec btn-sm" onclick="expMkdir()">+ Ordner</button>
      <button class="btn btn-sm" onclick="expPick()">Pfad uebernehmen</button>
    </div>
  </div>
</div>

<!-- APP INSTALL MODAL -->
<div id="app-modal" class="modal-bg">
  <div class="modal">
    <div style="display:flex;justify-content:space-between;align-items:center">
      <strong id="app-m-title">App installieren</strong>
      <button class="btn btn-sec btn-sm" onclick="document.getElementById('app-modal').style.display='none'">Abbrechen</button>
    </div>
    <input type="hidden" id="app-m-id">
    <div><label class="sub">Stack- / Container-Name</label><input id="app-m-name"></div>
    <div><label class="sub">Web-Port</label><input id="app-m-port" type="number"></div>
    <div>
      <label class="sub">App-Datenpfad (am besten auf ZFS-Dataset fuer Auto-Snapshots)</label>
      <div class="path-grp">
        <input id="app-m-data" placeholder="/mnt/fastpool/docker/app">
        <button class="btn btn-sec btn-sm" onclick="openExplorer('app-m-data','dir')">Baum</button>
      </div>
    </div>
    <div>
      <label class="sub">Medien- / Datenordner (optional)</label>
      <div class="path-grp">
        <input id="app-m-media" value="/mnt/coldstorage">
        <button class="btn btn-sec btn-sm" onclick="openExplorer('app-m-media','dir')">Baum</button>
      </div>
    </div>
    <button class="btn" onclick="installCatalogApp()">Installieren & starten</button>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
let expTarget = null, expMode = 'dir', expCurrent = '/mnt';

function toast(msg){const t=document.getElementById('toast');t.textContent=msg||'Fertig';t.style.display='block';setTimeout(()=>t.style.display='none',4000);}
function showTab(id,btn){
  document.querySelectorAll('.tab').forEach(e=>e.classList.remove('active'));
  document.querySelectorAll('.nav-btn').forEach(e=>e.classList.remove('active'));
  document.getElementById('tab-'+id).classList.add('active');
  if(btn) btn.classList.add('active');
  if(id==='dashboard') loadMetrics();
}
async function api(url,opts){
  const r=await fetch(url,opts);
  if(r.status===401){location.href='/login';return null;}
  return r.json();
}

/* EXPLORER */
function openExplorer(inputId, mode){
  expTarget=inputId; expMode=mode||'dir';
  const cur=document.getElementById(inputId).value.trim();
  expCurrent=(cur && cur.startsWith('/'))?cur:'/mnt';
  document.getElementById('exp-modal').style.display='flex';
  expNav(expCurrent);
}
function closeExplorer(){document.getElementById('exp-modal').style.display='none';}
async function expNav(path){
  const d=await api('/api/fs/list?path='+encodeURIComponent(path)+'&mode='+encodeURIComponent(expMode));
  if(!d||d.error){if(path!=='/') return expNav('/'); return;}
  expCurrent=d.path;
  document.getElementById('exp-path').value=d.path;
  const rows=d.entries.map(e=>{
    if(e.is_dir) return `<div class="exp-row" onclick="expNav('${e.path.replace(/'/g,"\\'")}')"><span>[DIR] ${e.name}</span><span class="sub">Oeffnen</span></div>`;
    return `<div class="exp-row" style="color:#fbbf24" onclick="expSelectFile('${e.path.replace(/'/g,"\\'")}')"><span>[ISO] ${e.name}</span><span>${e.size}</span></div>`;
  }).join('');
  document.getElementById('exp-list').innerHTML=rows||'<div class="exp-row sub">Ordner ist leer</div>';
}
function expUp(){
  if(expCurrent==='/'||!expCurrent) return;
  const p=expCurrent.replace(/\/+$/,'').split('/').slice(0,-1).join('/')||'/';
  expNav(p);
}
function expSelectFile(p){document.getElementById(expTarget).value=p; closeExplorer();}
function expPick(){document.getElementById(expTarget).value=expCurrent; closeExplorer();}
async function expMkdir(){
  const name=document.getElementById('exp-newdir').value.trim();
  if(!name) return;
  const r=await api('/api/fs/mkdir',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({parent:expCurrent,name})});
  toast(r.message||r.error);
  document.getElementById('exp-newdir').value='';
  expNav(expCurrent);
}

/* CHARTS */
function drawChart(id,series,maxVal,unit){
  const c=document.getElementById(id); if(!c) return;
  const w=c.clientWidth||380, h=c.clientHeight||145;
  c.width=w; c.height=h;
  const ctx=c.getContext('2d'); ctx.clearRect(0,0,w,h);
  const pL=36,pR=8,pT=10,pB=16,gw=w-pL-pR,gh=h-pT-pB;
  ctx.strokeStyle='#1e293b'; ctx.fillStyle='#64748b'; ctx.font='11px system-ui';
  for(let i=0;i<=4;i++){
    const y=pT+(gh/4)*i;
    ctx.beginPath(); ctx.moveTo(pL,y); ctx.lineTo(w-pR,y); ctx.stroke();
    ctx.fillText((maxVal*(1-i/4)).toFixed(maxVal>=10?0:1)+unit,3,y+4);
  }
  series.forEach(s=>{
    if(s.data.length<2) return;
    ctx.beginPath();
    s.data.forEach((v,i)=>{
      const x=pL+(i/(s.data.length-1))*gw;
      const y=pT+gh-(Math.min(maxVal,Math.max(0,v))/maxVal)*gh;
      if(i===0) ctx.moveTo(x,y); else ctx.lineTo(x,y);
    });
    ctx.strokeStyle=s.color; ctx.lineWidth=2; ctx.stroke();
    ctx.lineTo(pL+gw,pT+gh); ctx.lineTo(pL,pT+gh); ctx.closePath();
    ctx.fillStyle=s.fill; ctx.fill();
  });
}

async function loadMetrics(){
  const d=await api('/api/metrics'); if(!d) return;
  document.getElementById('hdr-host').textContent=d.hostname;
  document.getElementById('hdr-ip').textContent='IP: '+d.ips;
  const m=document.getElementById('hdr-mode');
  m.textContent=d.persistent?'Installiert (RAM-OS + SQLite)':'Live-Modus (RAM-OS)';
  m.className='pill '+(d.persistent?'ok':'warn');
  const last=d.history[d.history.length-1]||{cpu:0,ram:d.ram_pct,rx:0,tx:0};
  document.getElementById('m-cpu').textContent=last.cpu+'%';
  document.getElementById('bar-cpu').style.width=Math.min(100,last.cpu)+'%';
  document.getElementById('m-load').textContent='Load: '+d.load+' | '+d.kernel;
  document.getElementById('m-ram').textContent=d.ram_used+' / '+d.ram_total;
  document.getElementById('bar-ram').style.width=Math.min(100,d.ram_pct)+'%';
  document.getElementById('m-ram-sub').textContent='Belegung: '+d.ram_pct+'%';
  document.getElementById('m-net').textContent=last.rx+' / '+last.tx+' MB/s';
  document.getElementById('m-gov').textContent='CPU: '+d.governor+' | Spindown: '+(d.spindown_active?'An':'Aus');
  document.getElementById('m-summary').textContent=d.docker_count+' Docker | '+d.vm_count+' VMs';
  document.getElementById('m-uptime').textContent='Laufzeit: '+d.uptime;

  document.getElementById('temps-grid').innerHTML=d.temps.map(t=>{
    const cls=t.temp>=75?'bad':(t.temp>=55?'warn':'ok');
    return `<div class="temp-chip"><span>${t.label}</span><span class="pill ${cls}">${t.temp} C</span></div>`;
  }).join('')||'<div class="sub">Keine Hardware-Sensoren verfuegbar (z.B. in VM).</div>';

  drawChart('chart-cpuram',[
    {data:d.history.map(x=>x.cpu),color:'#38bdf8',fill:'rgba(56,189,248,0.14)'},
    {data:d.history.map(x=>x.ram),color:'#f97316',fill:'rgba(249,115,22,0.10)'}
  ],100,'%');
  const mx=Math.max(1,...d.history.map(x=>Math.max(x.rx,x.tx)))*1.2;
  drawChart('chart-net',[
    {data:d.history.map(x=>x.rx),color:'#22c55e',fill:'rgba(34,197,94,0.14)'},
    {data:d.history.map(x=>x.tx),color:'#a855f7',fill:'rgba(168,85,247,0.10)'}
  ],mx,'');

  document.getElementById('docker-consumers').innerHTML=d.docker_stats.length?d.docker_stats.map(c=>{
    const cpu=parseFloat(String(c.CPUPerc).replace('%',''))||0;
    return `<div class="consumer-row"><div class="consumer-head"><strong>${c.Name}</strong><span>CPU ${c.CPUPerc} | RAM ${c.MemUsage}</span></div><div class="bar-wrap"><div class="bar-fill" style="width:${Math.min(100,cpu)}%"></div></div></div>`;
  }).join(''):'<span class="sub">Keine laufenden Container.</span>';

  document.getElementById('proc-consumers').innerHTML=d.top_procs.map(p=>`<div class="consumer-row"><div class="consumer-head"><strong>${p.cmd}</strong><span>CPU ${p.cpu}% | RAM ${p.mem}%</span></div><div class="bar-wrap"><div class="bar-fill orange" style="width:${Math.min(100,p.cpu)}%"></div></div></div>`).join('');
}

async function loadPools(){
  const d=await api('/api/pools'); if(!d) return;
  document.getElementById('b-pools').textContent=d.zfs_pools.length+(d.cold.active?1:0);
  document.getElementById('sched-zfs').value=d.zfs_scrub_cron||'0 4 * * 0';
  document.getElementById('sched-snapraid').value=d.snapraid_sync_cron||'0 5 * * 0';

  document.getElementById('zfs-body').innerHTML=d.zfs_pools.map(p=>`<tr>
    <td><strong>${p.name}</strong></td><td>${p.size}</td><td>${p.alloc} (${p.cap})</td>
    <td><span class="pill ${p.health==='ONLINE'?'ok':'warn'}">${p.health}</span></td>
    <td><button class="btn btn-sec btn-sm" onclick="zfsScrub('${p.name}')">Scrub</button></td>
  </tr>`).join('')||'<tr><td colspan="5">Keine ZFS Pools</td></tr>';
  document.getElementById('zfs-status').textContent=d.zfs_status||'Keine ZFS Pools aktiv.';

  document.getElementById('ds-pool').innerHTML=d.zfs_pools.map(p=>`<option value="${p.name}">${p.name}</option>`).join('')||'<option value="">Kein Pool</option>';
  document.getElementById('zfs-ds-body').innerHTML=d.datasets.map(ds=>`<tr>
    <td><strong>${ds.name}</strong></td><td><code>${ds.mountpoint}</code></td>
    <td>${ds.used} / ${ds.quota==='none'?'unbegrenzt':ds.quota}</td>
    <td>${ds.compression}</td>
    <td>${ds.encryption!=='off'?'<span class="pill ok">AES-256</span>':'Nein'}</td>
    <td>
      <button class="btn btn-sm" onclick="dsSnap('${ds.name}')">Snapshot</button>
      ${ds.last_snap?`<button class="btn btn-orange btn-sm" onclick="dsRollback('${ds.last_snap}')">Rollback</button>`:''}
    </td>
  </tr>`).join('')||'<tr><td colspan="6">Keine Datasets vorhanden</td></tr>';

  const co=document.getElementById('cold-overview');
  co.innerHTML=d.cold.active?`<strong>Mountpoint:</strong> <code>${d.cold.mountpoint}</code> <span class="pill ok">Aktiv</span><br>Belegt: ${d.cold.used} / ${d.cold.total} (${d.cold.pct}%)<br>Daten: ${d.cold.data_disks.join(', ')} | Paritaet: ${d.cold.parity_disk||'Keine'}`:'Kein Cold Storage Array aktiv.';
}
async function zfsScrub(pool){const r=await api('/api/zfs/scrub',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pool})}); toast(r.message||r.error);}
async function createDataset(){
  const r=await api('/api/zfs/dataset/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    pool:document.getElementById('ds-pool').value,
    name:document.getElementById('ds-name').value.trim(),
    preset:document.getElementById('ds-preset').value,
    quota:document.getElementById('ds-quota').value.trim(),
    passphrase:document.getElementById('ds-pass').value
  })});
  toast(r.message||r.error); loadPools();
}
async function dsSnap(ds){
  const r=await api('/api/zfs/dataset/snapshot',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dataset:ds})});
  toast(r.message||r.error); loadPools();
}
async function dsRollback(snap){
  if(!confirm('Dataset wirklich auf Snapshot '+snap+' zuruecksetzen?')) return;
  const r=await api('/api/zfs/dataset/rollback',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({snapshot:snap})});
  toast(r.message||r.error); loadPools();
}
async function createZfs(){
  const disks=[...document.querySelectorAll('.zfs-chk:checked')].map(e=>e.value);
  const name=document.getElementById('zfs-name').value.trim();
  if(!name||!disks.length) return toast('Name und Platten waehlen.');
  if(!confirm('Alle Daten auf '+disks.join(', ')+' werden geloescht!')) return;
  const r=await api('/api/zfs/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,level:document.getElementById('zfs-level').value,disks})});
  toast(r.message||r.error); loadPools(); loadDisks(); loadTree();
}
async function createCold(){
  const data_disks=[...document.querySelectorAll('.cold-chk:checked')].map(e=>e.value);
  const parity_disk=document.getElementById('cold-parity').value;
  if(!data_disks.length) return toast('Mindestens eine Datenplatte waehlen.');
  if(!confirm('Gewaehlte Platten werden formatiert!')) return;
  const r=await api('/api/cold/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({data_disks,parity_disk,fs_type:document.getElementById('cold-fs').value})});
  toast(r.message||r.error); loadPools(); loadDisks(); loadTree();
}
async function coldAction(action){
  toast('Starte SnapRAID '+action+'...');
  const r=await api('/api/cold/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})});
  document.getElementById('cold-log').textContent=r.output||r.error;
}
async function saveSchedules(){
  const r=await api('/api/schedules/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    zfs_scrub_cron:document.getElementById('sched-zfs').value.trim(),
    snapraid_sync_cron:document.getElementById('sched-snapraid').value.trim()
  })});
  toast(r.message||r.error);
}

async function loadDisks(){
  const d=await api('/api/disks'); if(!d) return;
  document.getElementById('b-disks').textContent=d.disks.length;
  document.getElementById('sd-enabled').value=d.spindown_active?'true':'false';
  document.getElementById('sd-timeout').value=String(d.idle_minutes||30);
  document.getElementById('disks-body').innerHTML=d.disks.map(x=>`<tr>
    <td><code>/dev/${x.name}</code></td><td>${x.model||'-'}</td>
    <td>${(x.tran||'disk').toUpperCase()} ${x.rota?'(HDD)':'(Flash)'}</td>
    <td>${x.size_h}</td><td>${x.temp||'-'}</td>
    <td>${x.busy?'<span class="pill warn">Belegt</span>':'<span class="pill ok">Frei</span>'}</td>
    <td>${x.rota&&!x.busy?`<button class="btn btn-sec btn-sm" onclick="spinNow('${x.name}')">Standby</button>`:'-'}</td>
  </tr>`).join('');
  const free=d.disks.filter(x=>!x.busy);
  const mk=(cls)=>free.map(x=>`<label class="check-box"><input type="checkbox" class="${cls}" value="/dev/${x.name}"><span><strong>/dev/${x.name}</strong> (${x.size_h})</span></label>`).join('')||'<span class="sub">Keine freien Platten</span>';
  document.getElementById('zfs-disk-checks').innerHTML=mk('zfs-chk');
  document.getElementById('cold-disk-checks').innerHTML=mk('cold-chk');
  document.getElementById('cold-parity').innerHTML='<option value="">Keine</option>'+free.map(x=>`<option value="/dev/${x.name}">/dev/${x.name} (${x.size_h})</option>`).join('');
}
async function spinNow(dev){const r=await api('/api/disks/spindown',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({device:dev})}); toast(r.message||r.error);}
async function saveSpindown(){
  const r=await api('/api/spindown/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled:document.getElementById('sd-enabled').value==='true',idle_minutes:parseInt(document.getElementById('sd-timeout').value,10)})});
  toast(r.message||r.error);
}

async function loadShares(){
  const d=await api('/api/shares'); if(!d) return;
  document.getElementById('b-shares').textContent=d.shares.length;
  document.getElementById('users-body').innerHTML=d.users.map(u=>`<tr><td><strong>${u}</strong></td><td><span class="pill ok">Aktiv</span></td><td><button class="btn btn-red btn-sm" onclick="delUser('${u}')">Del</button></td></tr>`).join('')||'<tr><td colspan="3">Keine Benutzer</td></tr>';
  document.getElementById('share-user-checks').innerHTML=d.users.map(u=>`<label class="check-box"><input type="checkbox" class="sh-usr-chk" value="${u}"><span>${u}</span></label>`).join('')||'<span class="sub">Zuerst Benutzer anlegen oder Gastzugriff waehlen.</span>';
  document.getElementById('shares-body').innerHTML=d.shares.map(s=>`<tr>
    <td><strong>${s.name}</strong></td><td><code>${s.path}</code></td>
    <td>${s.preset} | ${s.public?'Oeffentlich':(s.users.join(', ')||'keine')} ${s.readonly?'(RO)':'(RW)'}</td>
    <td>${s.shadow_copy?'<span class="pill ok">Aktiv</span>':'Aus'}</td>
    <td>SMB${s.nfs?' + NFS':''}</td>
    <td><button class="btn btn-red btn-sm" onclick="delShare('${s.name}')">Entfernen</button></td>
  </tr>`).join('')||'<tr><td colspan="6">Keine Freigaben</td></tr>';
  document.getElementById('nvme-body').innerHTML=d.nvme.map(n=>`<tr>
    <td><code>${n.nqn}</code></td><td><code>${n.device}</code></td><td>${n.port}</td>
    <td><code>nvme connect -t tcp -a ${d.ip} -s ${n.port} -n ${n.nqn}</code></td>
    <td><button class="btn btn-red btn-sm" onclick="delNvmeTarget('${n.nqn}')">Del</button></td>
  </tr>`).join('')||'<tr><td colspan="5">Keine NVMe-oF Targets</td></tr>';
  document.getElementById('caddy-text').value=d.caddyfile||'';
}
async function addUser(){
  const r=await api('/api/users/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:document.getElementById('usr-name').value.trim(),password:document.getElementById('usr-pass').value})});
  toast(r.message||r.error); document.getElementById('usr-name').value=''; document.getElementById('usr-pass').value=''; loadShares();
}
async function delUser(u){const r=await api('/api/users/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:u})}); toast(r.message||r.error); loadShares();}
async function addShare(){
  const users=[...document.querySelectorAll('.sh-usr-chk:checked')].map(e=>e.value);
  const r=await api('/api/shares/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    name:document.getElementById('sh-name').value.trim(), path:document.getElementById('sh-path').value.trim(),
    preset:document.getElementById('sh-preset').value, public:document.getElementById('sh-public').value==='true',
    readonly:document.getElementById('sh-ro').value==='true', nfs:document.getElementById('sh-nfs').value==='true',
    shadow_copy:document.getElementById('sh-shadow').value==='true', users
  })});
  toast(r.message||r.error); loadShares();
}
async function delShare(n){const r=await api('/api/shares/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n})}); toast(r.message||r.error); loadShares();}
async function addNvmeTarget(){
  const r=await api('/api/nvme/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    nqn:document.getElementById('nvme-nqn').value.trim(), device:document.getElementById('nvme-dev').value.trim(), port:parseInt(document.getElementById('nvme-port').value,10)
  })});
  toast(r.message||r.error); loadShares();
}
async function delNvmeTarget(nqn){const r=await api('/api/nvme/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({nqn})}); toast(r.message||r.error); loadShares();}

async function loadHardware(){
  const d=await api('/api/hardware'); if(!d) return;
  document.getElementById('hw-pci-body').innerHTML=d.pci.map(p=>`<tr>
    <td><code>${p.addr}</code></td><td>${p.iommu}</td><td>${p.desc}</td><td>${p.driver}</td>
    <td>
      <select onchange="assignHw('${p.addr}',this.value)" style="width:auto">
        <option value="host" ${p.mode==='host'?'selected':''}>Host</option>
        <option value="vm" ${p.mode==='vm'?'selected':''}>VM (VFIO)</option>
        <option value="docker" ${p.mode==='docker'?'selected':''}>Docker</option>
      </select>
    </td>
  </tr>`).join('');
  document.getElementById('hw-usb-pre').textContent=d.usb||'Keine USB-Geraete';
}
async function assignHw(addr,mode){
  const r=await api('/api/hardware/assign',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({addr,mode})});
  toast(r.message||r.error);
}

async function loadDocker(){
  const d=await api('/api/docker'); if(!d) return;
  document.getElementById('b-docker').textContent=d.containers.length;
  document.getElementById('docker-body').innerHTML=d.containers.map(c=>`<tr>
    <td><strong>${c.Names}</strong></td><td>${c.Image}</td>
    <td><span class="pill ${String(c.Status).startsWith('Up')?'ok':'bad'}">${c.Status}</span></td>
    <td>${c.cpu||'-'}</td><td>${c.mem||'-'}</td>
    <td>
      <button class="btn btn-sm" onclick="dockerAct('${c.Names}','start')">Start</button>
      <button class="btn btn-sec btn-sm" onclick="dockerAct('${c.Names}','stop')">Stop</button>
      ${c.managed?`<button class="btn btn-orange btn-sm" onclick="appUpdate('${c.Names}')">Update+Snap</button>`:''}
      ${c.last_snap?`<button class="btn btn-sec btn-sm" onclick="appRollback('${c.Names}')">Rollback</button>`:''}
      <button class="btn btn-red btn-sm" onclick="dockerAct('${c.Names}','rm')">Del</button>
    </td>
  </tr>`).join('')||'<tr><td colspan="6">Keine Container</td></tr>';

  document.getElementById('app-catalog-grid').innerHTML=d.catalog.map(a=>`<div class="app-card">
    <div><span class="pill ok">${a.cat}</span> <strong style="margin-left:6px">${a.name}</strong><div class="sub" style="margin-top:6px">${a.desc}</div></div>
    <button class="btn btn-sm" onclick="openAppModal('${a.id}','${a.name}',${a.port})">Installieren (Port ${a.port})</button>
  </div>`).join('');
}
function openAppModal(id,name,port){
  document.getElementById('app-m-id').value=id;
  document.getElementById('app-m-title').textContent=name+' installieren';
  document.getElementById('app-m-name').value=id;
  document.getElementById('app-m-port').value=port;
  document.getElementById('app-m-data').value='/mnt/fastpool/docker/'+id;
  document.getElementById('app-modal').style.display='flex';
}
async function installCatalogApp(){
  toast('Deploye App aus Katalog...');
  const r=await api('/api/apps/install',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    template_id:document.getElementById('app-m-id').value,
    name:document.getElementById('app-m-name').value.trim(),
    port:parseInt(document.getElementById('app-m-port').value,10),
    data_path:document.getElementById('app-m-data').value.trim(),
    media_path:document.getElementById('app-m-media').value.trim()
  })});
  document.getElementById('app-modal').style.display='none';
  toast(r.message||r.error); loadDocker(); loadTree();
}
async function appUpdate(name){
  toast('Ziehe ZFS-Snapshot und aktualisiere '+name+'...');
  const r=await api('/api/apps/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});
  toast(r.message||r.error); loadDocker();
}
async function appRollback(name){
  if(!confirm('App '+name+' inkl. ZFS-Dataset auf Stand vor dem Update zurueckrollen?')) return;
  const r=await api('/api/apps/rollback',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});
  toast(r.message||r.error); loadDocker();
}
async function dockerAct(name,action){
  if(action==='rm'&&!confirm('Container '+name+' entfernen?')) return;
  const r=await api('/api/docker/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,action})});
  toast(r.message||r.error); loadDocker(); loadTree();
}
async function createContainer(){
  const r=await api('/api/docker/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    name:document.getElementById('dc-name').value.trim(), image:document.getElementById('dc-image').value.trim(),
    ports:document.getElementById('dc-ports').value.trim(), volumes:document.getElementById('dc-vols').value.trim(),
    env:document.getElementById('dc-env').value.trim(), device:document.getElementById('dc-dev').value.trim()
  })});
  toast(r.message||r.error); loadDocker(); loadTree();
}
async function deployStack(){
  const r=await api('/api/docker/deploy',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:document.getElementById('stack-name').value.trim(),yaml:document.getElementById('stack-yaml').value})});
  toast(r.message||r.error); loadDocker(); loadTree();
}

async function loadVms(){
  const d=await api('/api/vms'); if(!d) return;
  document.getElementById('b-vms').textContent=d.vms.length;
  document.getElementById('vm-body').innerHTML=d.vms.map(v=>`<tr>
    <td><strong>${v.name}</strong></td><td><span class="pill ${v.state==='running'?'ok':'bad'}">${v.state}</span></td>
    <td>${v.cpus}</td><td>${v.ram_mb} MB</td><td><code>${v.vnc}</code></td>
    <td>
      <button class="btn btn-sm" onclick="vmAct('${v.name}','start')">Start</button>
      <button class="btn btn-sec btn-sm" onclick="vmAct('${v.name}','shutdown')">Stop</button>
      <button class="btn btn-red btn-sm" onclick="vmAct('${v.name}','undefine')">Del</button>
    </td>
  </tr>`).join('')||'<tr><td colspan="6">Keine VMs</td></tr>';
}
async function createVm(){
  const r=await api('/api/vms/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    name:document.getElementById('vm-name').value.trim(), cpus:parseInt(document.getElementById('vm-cpus').value,10),
    cpu_mode:document.getElementById('vm-cputype').value, ram_mb:parseInt(document.getElementById('vm-ram').value,10),
    disk_gb:parseInt(document.getElementById('vm-disk').value,10), disk_dir:document.getElementById('vm-dir').value.trim(),
    iso:document.getElementById('vm-iso').value.trim()
  })});
  toast(r.message||r.error); loadVms(); loadTree();
}
async function vmAct(n,a){const r=await api('/api/vms/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n,action:a})}); toast(r.message||r.error); loadVms(); loadTree();}

async function loadBackupsAndSystem(){
  const b=await api('/api/backups'); if(b){
    document.getElementById('cloud-body').innerHTML=b.cloud.map(j=>`<tr>
      <td><strong>${j.name}</strong><div class="sub">${j.last_status}</div></td>
      <td><code>${j.source_path}</code> -> <code>${j.remote_spec}:${j.dest_path}</code></td><td>${j.schedule}</td>
      <td><button class="btn btn-sm" onclick="runCloud(${j.id})">Sync</button> <button class="btn btn-red btn-sm" onclick="delCloud(${j.id})">Del</button></td>
    </tr>`).join('')||'<tr><td colspan="4">Keine Cloud-Sync Jobs</td></tr>';
    document.getElementById('repl-body').innerHTML=b.repl.map(r=>`<tr>
      <td><strong>${r.name}</strong><div class="sub">${r.last_status}</div></td>
      <td><code>${r.source_dataset}</code> -> <code>${r.target_host}:${r.target_dataset}</code></td><td>${r.schedule}</td>
      <td><button class="btn btn-sm" onclick="runRepl(${r.id})">Start</button> <button class="btn btn-red btn-sm" onclick="delRepl(${r.id})">Del</button></td>
    </tr>`).join('')||'<tr><td colspan="4">Keine ZFS-Replikationen</td></tr>';
  }
  const s=await api('/api/services'); if(s){
    document.getElementById('svc-body').innerHTML=s.services.map(x=>`<tr>
      <td><strong>${x.name}</strong></td><td><span class="pill ${x.active?'ok':'bad'}">${x.active?'Aktiv':'Aus'}</span></td>
      <td><button class="btn btn-sm" onclick="svcAct('${x.name}','start')">Start</button> <button class="btn btn-sec btn-sm" onclick="svcAct('${x.name}','restart')">Restart</button> <button class="btn btn-red btn-sm" onclick="svcAct('${x.name}','stop')">Stop</button></td>
    </tr>`).join('');
  }
}
async function addCloudJob(){
  const r=await api('/api/backups/cloud/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    name:document.getElementById('cloud-name').value.trim(), remote_spec:document.getElementById('cloud-remote').value.trim(),
    source_path:document.getElementById('cloud-src').value.trim(), dest_path:document.getElementById('cloud-dst').value.trim(),
    schedule:document.getElementById('cloud-sched').value.trim()
  })});
  toast(r.message||r.error); loadBackupsAndSystem();
}
async function runCloud(id){toast('rclone Sync laeuft...'); const r=await api('/api/backups/cloud/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}); document.getElementById('backup-log').textContent=r.output||r.error; loadBackupsAndSystem();}
async function delCloud(id){await api('/api/backups/cloud/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}); loadBackupsAndSystem();}
async function addReplJob(){
  const r=await api('/api/backups/repl/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    name:document.getElementById('repl-name').value.trim(), source_dataset:document.getElementById('repl-src').value.trim(),
    target_host:document.getElementById('repl-host').value.trim(), target_dataset:document.getElementById('repl-dst').value.trim(),
    schedule:document.getElementById('repl-sched').value.trim()
  })});
  toast(r.message||r.error); loadBackupsAndSystem();
}
async function runRepl(id){toast('syncoid Replikation laeuft...'); const r=await api('/api/backups/repl/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}); document.getElementById('backup-log').textContent=r.output||r.error; loadBackupsAndSystem();}
async function delRepl(id){await api('/api/backups/repl/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}); loadBackupsAndSystem();}

async function importConfig(){
  const f=document.getElementById('cfg-file').files[0];
  if(!f) return toast('Bitte eine .db Datei auswaehlen.');
  const fd=new FormData(); fd.append('file',f);
  const r=await fetch('/api/config/import',{method:'POST',body:fd}).then(x=>x.json());
  toast(r.message||r.error); refreshAll();
}
async function svcAct(n,a){const r=await api('/api/services/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n,action:a})}); toast(r.message||r.error); loadBackupsAndSystem();}
async function saveCaddy(){const r=await api('/api/proxy/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({caddyfile:document.getElementById('caddy-text').value})}); toast(r.message||r.error);}
async function setGovernor(){const r=await api('/api/power/governor',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({governor:document.getElementById('gov-select').value})}); toast(r.message||r.error); loadMetrics();}
async function sysPower(a){if(!confirm('Server wirklich '+a+'?')) return; const r=await api('/api/system/power',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:a})}); toast(r.message||r.error);}

async function loadTree(){
  const d=await api('/api/tree'); if(!d) return;
  let h='';
  d.pools.forEach(p=>h+=`<div class="tree-item" onclick="showTab('pools')"><span class="dot ok"></span>Pool: ${p}</div>`);
  d.vms.forEach(v=>h+=`<div class="tree-item" onclick="showTab('vms')"><span class="dot ${v.running?'ok':'bad'}"></span>VM: ${v.name}</div>`);
  d.containers.forEach(c=>h+=`<div class="tree-item" onclick="showTab('docker')"><span class="dot ${c.running?'ok':'bad'}"></span>App: ${c.name}</div>`);
  document.getElementById('resource-tree').innerHTML=h||'<span style="padding:6px">Keine Ressourcen</span>';
}

function refreshAll(){loadMetrics();loadPools();loadDisks();loadShares();loadHardware();loadDocker();loadVms();loadBackupsAndSystem();loadTree();}
refreshAll();
setInterval(loadMetrics, 3000);
</script>
</body>
</html>"""


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        if request.form.get("username") == "admin" and request.form.get("password") == get_setting("admin_pass", "level9"):
            session["logged_in"] = True
            return redirect("/")
        error = "Falscher Benutzername oder falsches Passwort."
    return render_template_string(LOGIN_HTML, error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.route("/")
def index():
    if not session.get("logged_in"):
        return redirect("/login")
    return render_template_string(APP_HTML)


@app.route("/api/fs/list")
@login_required
def api_fs_list():
    req_path = request.args.get("path", "/mnt")
    mode = request.args.get("mode", "dir")
    p = Path(req_path)
    if not p.exists() or not p.is_dir():
        p = Path("/")
    entries = []
    try:
        for item in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if item.is_dir():
                entries.append({"name": item.name, "path": str(item), "is_dir": True, "size": ""})
            elif mode == "iso" and item.suffix.lower() == ".iso":
                entries.append({"name": item.name, "path": str(item), "is_dir": False, "size": human_size(item.stat().st_size)})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"path": str(p), "entries": entries})


@app.route("/api/fs/mkdir", methods=["POST"])
@login_required
def api_fs_mkdir():
    data = request.json or {}
    parent = data.get("parent", "/mnt")
    name = data.get("name", "")
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", name):
        return jsonify({"error": "Ungueltiger Ordnername"}), 400
    target = Path(parent) / name
    target.mkdir(parents=True, exist_ok=True)
    return jsonify({"message": f"Ordner {target} angelegt."})


@app.route("/api/metrics")
@login_required
def api_metrics():
    used, total, pct = read_mem()
    load = " ".join(Path("/proc/loadavg").read_text(encoding="utf-8").split()[:3])
    gov_p = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    gov = gov_p.read_text(encoding="utf-8").strip() if gov_p.exists() else "Standard"
    _, host, _ = run_cmd(["hostname"])
    _, kernel, _ = run_cmd(["uname", "-r"])
    _, ips, _ = run_cmd(["hostname", "-I"])
    _, up, _ = run_cmd(["uptime", "-p"])
    rc_sd, _, _ = run_cmd(["systemctl", "is-active", "l9-spindown"])
    _, dout, _ = run_cmd(["docker", "ps", "-q"])
    _, vout, _ = run_cmd(["virsh", "list", "--all", "--name"])
    temps, _ = collect_temperatures()

    dstats = []
    rc_ds, ds_out, _ = run_cmd(["docker", "stats", "--no-stream", "--format", "{{json .}}"], timeout=8)
    if rc_ds == 0 and ds_out:
        for line in ds_out.splitlines():
            try:
                dstats.append(json.loads(line))
            except Exception:
                pass

    procs = []
    _, ps_out, _ = run_cmd(["ps", "-eo", "comm,%cpu,%mem", "--sort=-%cpu", "--no-headers"])
    for line in ps_out.splitlines()[:6]:
        p = line.split()
        if len(p) >= 3:
            procs.append({"cmd": p[0], "cpu": float(p[1]), "mem": float(p[2])})

    with METRICS_LOCK:
        hist = list(METRICS_HISTORY) or [{"ts": time.strftime("%H:%M:%S"), "cpu": 0.0, "ram": pct, "rx": 0.0, "tx": 0.0}]

    return jsonify(
        {
            "hostname": host or "level9-nas",
            "kernel": kernel,
            "ips": ips or "-",
            "uptime": up.replace("up ", ""),
            "ram_used": human_size(used),
            "ram_total": human_size(total),
            "ram_pct": pct,
            "load": load,
            "governor": gov,
            "spindown_active": rc_sd == 0,
            "persistent": Path("/mnt/l9-data/config").exists(),
            "docker_count": len([x for x in dout.splitlines() if x]),
            "vm_count": len([x for x in vout.splitlines() if x]),
            "history": hist,
            "temps": temps,
            "docker_stats": dstats,
            "top_procs": procs,
        }
    )


@app.route("/api/tree")
@login_required
def api_tree():
    pools = []
    rc, zout, _ = run_cmd(["zpool", "list", "-H", "-o", "name"])
    if rc == 0 and zout:
        pools.extend([x for x in zout.splitlines() if x])
    if Path("/mnt/coldstorage").is_mount():
        pools.append("ColdStorage")
    vms = []
    rc, vout, _ = run_cmd(["virsh", "list", "--all"])
    if rc == 0 and vout:
        for line in vout.splitlines()[2:]:
            p = line.split()
            if len(p) >= 3:
                vms.append({"name": p[1], "running": p[2] == "running"})
    containers = []
    rc, dout, _ = run_cmd(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.State}}"])
    if rc == 0 and dout:
        for line in dout.splitlines():
            p = line.split("\t")
            if len(p) == 2:
                containers.append({"name": p[0], "running": p[1] == "running"})
    return jsonify({"pools": pools, "vms": vms, "containers": containers})


@app.route("/api/pools")
@login_required
def api_pools():
    rc, out, _ = run_cmd(["zpool", "list", "-H", "-o", "name,size,alloc,cap,health"])
    zpools = []
    if rc == 0 and out:
        for line in out.splitlines():
            p = line.split("\t")
            if len(p) >= 5:
                zpools.append({"name": p[0], "size": p[1], "alloc": p[2], "cap": p[3], "health": p[4]})
    _, zstatus, _ = run_cmd(["zpool", "status"])

    snaps = {}
    rc_sn, sn_out, _ = run_cmd(["zfs", "list", "-H", "-t", "snapshot", "-o", "name", "-s", "creation"])
    if rc_sn == 0 and sn_out:
        for s in sn_out.splitlines():
            if "@" in s:
                ds_name = s.split("@", 1)[0]
                snaps[ds_name] = s

    datasets = []
    rc_d, d_out, _ = run_cmd(["zfs", "list", "-H", "-o", "name,mountpoint,used,quota,compression,encryption"])
    if rc_d == 0 and d_out:
        for line in d_out.splitlines():
            p = line.split("\t")
            if len(p) >= 6:
                datasets.append(
                    {
                        "name": p[0],
                        "mountpoint": p[1],
                        "used": p[2],
                        "quota": p[3],
                        "compression": p[4],
                        "encryption": p[5],
                        "last_snap": snaps.get(p[0], ""),
                    }
                )

    cold_cfg = json.loads(get_setting("cold_config", "{}") or "{}")
    cold = {"active": False}
    mp = cold_cfg.get("mountpoint", "/mnt/coldstorage")
    if Path(mp).is_mount():
        u = shutil.disk_usage(mp)
        cold = {
            "active": True,
            "mountpoint": mp,
            "total": human_size(u.total),
            "used": human_size(u.used),
            "pct": round((u.used / max(1, u.total)) * 100.0, 1),
            "data_disks": cold_cfg.get("data_disks", []),
            "parity_disk": cold_cfg.get("parity_disk", ""),
        }
    return jsonify(
        {
            "zfs_pools": zpools,
            "zfs_status": zstatus,
            "datasets": datasets,
            "cold": cold,
            "zfs_scrub_cron": get_setting("zfs_scrub_cron", "0 4 * * 0"),
            "snapraid_sync_cron": get_setting("snapraid_sync_cron", "0 5 * * 0"),
        }
    )


@app.route("/api/zfs/scrub", methods=["POST"])
@login_required
def api_zfs_scrub():
    pool = (request.json or {}).get("pool", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", pool):
        return jsonify({"error": "Ungueltiger Pool"}), 400
    rc, _, err = run_cmd(["zpool", "scrub", pool])
    return jsonify({"message": f"Scrub fuer '{pool}' gestartet."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/zfs/dataset/create", methods=["POST"])
@login_required
def api_ds_create():
    data = request.json or {}
    pool = data.get("pool", "")
    name = data.get("name", "").strip("/")
    preset = data.get("preset", "smb")
    quota = data.get("quota", "").strip()
    pw = data.get("passphrase", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", pool) or not re.fullmatch(r"[a-zA-Z0-9/_-]+", name):
        return jsonify({"error": "Ungueltiger Pool- oder Dataset-Name"}), 400

    full = f"{pool}/{name}"
    cmd = ["zfs", "create", "-p", "-o", "atime=off"]
    if preset == "smb":
        cmd.extend(["-o", "compression=lz4", "-o", "acltype=posix", "-o", "xattr=sa"])
    elif preset == "docker":
        cmd.extend(["-o", "compression=zstd", "-o", "recordsize=128K"])
    elif preset == "vm":
        cmd.extend(["-o", "compression=lz4", "-o", "recordsize=64K"])
    else:
        cmd.extend(["-o", "compression=zstd", "-o", "recordsize=1M"])

    if quota and re.fullmatch(r"\d+[KMGT]?", quota, re.I):
        cmd.extend(["-o", f"quota={quota}"])

    inp = None
    if pw:
        if len(pw) < 8:
            return jsonify({"error": "ZFS Passphrase braucht mindestens 8 Zeichen"}), 400
        cmd.extend(["-o", "encryption=aes-256-gcm", "-o", "keyformat=passphrase", "-o", "keylocation=prompt"])
        inp = f"{pw}\n{pw}\n"

    cmd.append(full)
    rc, _, err = run_cmd(cmd, input_text=inp, timeout=30)
    if rc != 0:
        return jsonify({"error": err or "Dataset konnte nicht erstellt werden"}), 500
    return jsonify({"message": f"ZFS Dataset '{full}' erstellt."})


@app.route("/api/zfs/dataset/snapshot", methods=["POST"])
@login_required
def api_ds_snap():
    ds = (request.json or {}).get("dataset", "")
    if not re.fullmatch(r"[a-zA-Z0-9/_-]+", ds):
        return jsonify({"error": "Ungueltiges Dataset"}), 400
    snap = f"{ds}@l9-{time.strftime('%Y-%m-%d_%H%M%S')}"
    rc, _, err = run_cmd(["zfs", "snapshot", snap])
    return jsonify({"message": f"Snapshot {snap} erstellt."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/zfs/dataset/rollback", methods=["POST"])
@login_required
def api_ds_rollback():
    snap = (request.json or {}).get("snapshot", "")
    if not re.fullmatch(r"[a-zA-Z0-9/_-]+@[a-zA-Z0-9._-]+", snap):
        return jsonify({"error": "Ungueltiger Snapshot"}), 400
    rc, _, err = run_cmd(["zfs", "rollback", "-r", snap])
    return jsonify({"message": f"Rollback auf {snap} abgeschlossen."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/zfs/create", methods=["POST"])
@login_required
def api_zfs_create():
    data = request.json or {}
    name = data.get("name", "")
    level = data.get("level", "stripe")
    disks = data.get("disks", [])
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,30}", name):
        return jsonify({"error": "Ungueltiger Pool-Name"}), 400
    if not disks or any(not re.fullmatch(r"/dev/[a-zA-Z0-9]+", d) for d in disks):
        return jsonify({"error": "Ungueltige Laufwerke"}), 400
    cmd = ["zpool", "create", "-f", "-o", "ashift=12", "-m", f"/mnt/{name}", name]
    if level in ("mirror", "raidz1", "raidz2"):
        cmd.append(level)
    cmd.extend(disks)
    rc, _, err = run_cmd(cmd, timeout=60)
    return jsonify({"message": f"ZFS Pool '{name}' unter /mnt/{name} erstellt."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/cold/create", methods=["POST"])
@login_required
def api_cold_create():
    data = request.json or {}
    data_disks = data.get("data_disks", [])
    parity_disk = data.get("parity_disk", "")
    fs_type = data.get("fs_type", "xfs")
    if fs_type not in ("xfs", "ext4") or not data_disks:
        return jsonify({"error": "Mindestens eine Datenplatte erforderlich"}), 400
    all_disks = list(data_disks) + ([parity_disk] if parity_disk else [])
    if any(not re.fullmatch(r"/dev/[a-zA-Z0-9]+", d) for d in all_disks):
        return jsonify({"error": "Ungueltige Laufwerke"}), 400

    mount_lines = ["#!/usr/bin/env bash", "set -e"]
    snap_lines = ["# Level9 NAS SnapRAID"]
    data_mounts = []
    base = Path("/mnt/l9-disks")
    base.mkdir(parents=True, exist_ok=True)
    cold_mp = Path("/mnt/coldstorage")
    cold_mp.mkdir(parents=True, exist_ok=True)
    run_cmd(["umount", str(cold_mp)])

    def fmt_mount(dev, label, target):
        run_cmd(["umount", str(target)])
        run_cmd(["wipefs", "-a", dev])
        cmd = ["mkfs.xfs", "-f", "-L", label, dev] if fs_type == "xfs" else ["mkfs.ext4", "-F", "-L", label, dev]
        rc, _, err = run_cmd(cmd, timeout=90)
        if rc != 0:
            return err
        target.mkdir(parents=True, exist_ok=True)
        rc, _, err = run_cmd(["mount", dev, str(target)])
        if rc != 0:
            return err
        mount_lines.append(f"mkdir -p {target} && mount LABEL={label} {target} || true")
        return None

    for idx, dev in enumerate(data_disks, start=1):
        t = base / f"disk{idx}"
        err = fmt_mount(dev, f"L9_COLD_{idx}", t)
        if err:
            return jsonify({"error": err}), 500
        data_mounts.append(str(t))
        snap_lines.extend([f"data d{idx} {t}/", f"content {t}/.snapraid.content"])

    if parity_disk:
        pt = base / "parity"
        err = fmt_mount(parity_disk, "L9_PARITY", pt)
        if err:
            return jsonify({"error": err}), 500
        snap_lines.insert(1, f"parity {pt}/snapraid.parity")

    snap_lines.extend(["content /var/lib/level9/snapraid.content", "exclude *.unrecoverable", "exclude /tmp/", "exclude /lost+found/"])
    SNAPRAID_CONF.write_text("\n".join(snap_lines) + "\n", encoding="utf-8")

    src = ":".join(data_mounts)
    opts = "defaults,allow_other,use_ino,category.create=mfs,minfreespace=20G,fsname=level9_cold"
    rc, _, err = run_cmd(["mergerfs", "-o", opts, src, str(cold_mp)])
    if rc != 0:
        return jsonify({"error": err}), 500

    mount_lines.extend([f"mkdir -p {cold_mp}", f"mergerfs -o {opts} {src} {cold_mp} || true"])
    COLD_SCRIPT.write_text("\n".join(mount_lines) + "\n", encoding="utf-8")
    COLD_SCRIPT.chmod(0o755)
    set_setting("cold_config", json.dumps({"mountpoint": str(cold_mp), "data_disks": data_disks, "parity_disk": parity_disk, "fs_type": fs_type}))
    save_persist()
    return jsonify({"message": "Cold Storage Array unter /mnt/coldstorage aktiv."})


@app.route("/api/cold/action", methods=["POST"])
@login_required
def api_cold_action():
    action = (request.json or {}).get("action", "")
    if action not in ("sync", "status", "scrub") or not SNAPRAID_CONF.exists():
        return jsonify({"error": "SnapRAID nicht konfiguriert oder Aktion ungueltig"}), 400
    rc, out, err = run_cmd(["snapraid", action], timeout=300)
    return jsonify({"output": (out + "\n" + err).strip() or f"Fertig (Code {rc})"})


@app.route("/api/schedules/save", methods=["POST"])
@login_required
def api_schedules_save():
    data = request.json or {}
    set_setting("zfs_scrub_cron", data.get("zfs_scrub_cron", "0 4 * * 0"))
    set_setting("snapraid_sync_cron", data.get("snapraid_sync_cron", "0 5 * * 0"))
    rebuild_cron_schedules()
    save_persist()
    return jsonify({"message": "Datensicherheits-Zeitplaene in SQLite & Cron gespeichert."})


@app.route("/api/disks")
@login_required
def api_disks():
    _, dtemps = collect_temperatures()
    rc, out, _ = run_cmd(["lsblk", "-J", "-b", "-o", "NAME,SIZE,MODEL,TRAN,ROTA,MOUNTPOINT,FSTYPE"])
    disks = []
    if rc == 0 and out:
        for b in json.loads(out).get("blockdevices", []):
            name = b.get("name", "")
            if name.startswith(("loop", "sr", "zram", "md")):
                continue
            busy = bool(b.get("mountpoint")) or b.get("fstype") == "zfs_member"
            for ch in b.get("children", []) or []:
                if ch.get("mountpoint") or ch.get("fstype") in ("zfs_member", "linux_raid_member"):
                    busy = True
            disks.append(
                {
                    "name": name,
                    "model": (b.get("model") or "").strip(),
                    "tran": b.get("tran") or "",
                    "rota": bool(b.get("rota")),
                    "size_h": human_size(int(b.get("size") or 0)),
                    "temp": dtemps.get(name, "-"),
                    "busy": busy,
                }
            )
    rc_sd, _, _ = run_cmd(["systemctl", "is-active", "l9-spindown"])
    return jsonify({"disks": disks, "spindown_active": rc_sd == 0, "idle_minutes": int(get_setting("spindown_minutes", "30"))})


@app.route("/api/disks/spindown", methods=["POST"])
@login_required
def api_disk_spindown():
    dev = (request.json or {}).get("device", "")
    if not re.fullmatch(r"[a-z0-9]+", dev):
        return jsonify({"error": "Ungueltiges Geraet"}), 400
    path = f"/dev/{dev}"
    _, info, _ = run_cmd(["smartctl", "-i", path])
    if "Transport protocol:" in info and "SAS" in info:
        rc, _, err = run_cmd(["sdparm", "--flexible", "--command=stop", path])
        tool = "sdparm (SAS)"
    else:
        rc, _, err = run_cmd(["hdparm", "-y", path])
        tool = "hdparm (SATA)"
    return jsonify({"message": f"{path} per {tool} schlafen gelegt."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/spindown/config", methods=["POST"])
@login_required
def api_spindown_config():
    data = request.json or {}
    enabled = bool(data.get("enabled", True))
    idle_min = max(5, min(720, int(data.get("idle_minutes", 30))))
    set_setting("spindown_enabled", "1" if enabled else "0")
    set_setting("spindown_minutes", str(idle_min))
    if enabled:
        run_cmd(["systemctl", "enable", "--now", "l9-spindown.service"])
        run_cmd(["systemctl", "restart", "l9-spindown.service"])
    else:
        run_cmd(["systemctl", "disable", "--now", "l9-spindown.service"])
    save_persist()
    return jsonify({"message": "Spindown in SQLite gespeichert."})


@app.route("/api/shares")
@login_required
def api_shares():
    with db_conn() as conn:
        users = [r["username"] for r in conn.execute("SELECT username FROM users ORDER BY username").fetchall()]
        shares = []
        for r in conn.execute("SELECT * FROM shares ORDER BY name").fetchall():
            shares.append(
                {
                    "name": r["name"],
                    "path": r["path"],
                    "preset": r["preset"],
                    "public": bool(r["public"]),
                    "readonly": bool(r["readonly"]),
                    "nfs": bool(r["nfs"]),
                    "shadow_copy": bool(r["shadow_copy"]),
                    "users": json.loads(r["users_json"] or "[]"),
                }
            )
        nvme = [dict(r) for r in conn.execute("SELECT * FROM nvme_targets ORDER BY nqn").fetchall()]
    _, ip_out, _ = run_cmd(["hostname", "-I"])
    ip = (ip_out.split() or ["<SERVER-IP>"])[0]
    caddy = CADDY_FILE.read_text(encoding="utf-8") if CADDY_FILE.exists() else ""
    return jsonify({"users": users, "shares": shares, "nvme": nvme, "ip": ip, "caddyfile": caddy})


@app.route("/api/users/add", methods=["POST"])
@login_required
def api_user_add():
    data = request.json or {}
    u, pw = data.get("username", ""), data.get("password", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{1,28}", u) or len(pw) < 4:
        return jsonify({"error": "Benutzername (Kleinbuchstaben) & Passwort (min. 4 Zeichen) noetig"}), 400
    run_cmd(["useradd", "-M", "-g", "users", "-s", "/usr/sbin/nologin", u])
    rc, _, err = run_cmd(["smbpasswd", "-s", "-a", u], input_text=f"{pw}\n{pw}\n")
    if rc != 0:
        return jsonify({"error": err}), 500
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO users (username, smb_pass) VALUES (?, ?)", (u, pw))
    save_persist()
    return jsonify({"message": f"Benutzer '{u}' gespeichert."})


@app.route("/api/users/delete", methods=["POST"])
@login_required
def api_user_del():
    u = (request.json or {}).get("username", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{1,28}", u):
        return jsonify({"error": "Ungueltiger Benutzer"}), 400
    run_cmd(["smbpasswd", "-x", u])
    run_cmd(["userdel", u])
    with db_conn() as conn:
        conn.execute("DELETE FROM users WHERE username=?", (u,))
    save_persist()
    return jsonify({"message": f"Benutzer '{u}' entfernt."})


@app.route("/api/shares/add", methods=["POST"])
@login_required
def api_share_add():
    d = request.json or {}
    name, path = d.get("name", ""), d.get("path", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", name) or not path.startswith("/"):
        return jsonify({"error": "Ungueltiger Name oder Pfad"}), 400
    with db_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO shares (name, path, preset, public, readonly, nfs, shadow_copy, users_json) VALUES (?,?,?,?,?,?,?,?)",
            (
                name,
                path,
                d.get("preset", "team"),
                int(bool(d.get("public"))),
                int(bool(d.get("readonly"))),
                int(bool(d.get("nfs"))),
                int(bool(d.get("shadow_copy", True))),
                json.dumps(d.get("users", [])),
            ),
        )
    rebuild_shares_config()
    save_persist()
    return jsonify({"message": f"Freigabe '{name}' eingerichtet."})


@app.route("/api/shares/delete", methods=["POST"])
@login_required
def api_share_del():
    name = (request.json or {}).get("name", "")
    with db_conn() as conn:
        conn.execute("DELETE FROM shares WHERE name=?", (name,))
    rebuild_shares_config()
    save_persist()
    return jsonify({"message": f"Freigabe '{name}' entfernt."})


@app.route("/api/nvme/add", methods=["POST"])
@login_required
def api_nvme_add():
    d = request.json or {}
    nqn, dev = d.get("nqn", ""), d.get("device", "")
    port = int(d.get("port", 4420))
    if not re.fullmatch(r"[a-zA-Z0-9.:_-]{5,120}", nqn) or not dev.startswith("/dev/"):
        return jsonify({"error": "Gueltiger NQN und /dev/... Pfad noetig"}), 400
    run_cmd(["modprobe", "nvmet"])
    run_cmd(["modprobe", "nvmet-tcp"])
    sub = Path(f"/sys/kernel/config/nvmet/subsystems/{nqn}")
    if Path("/sys/kernel/config/nvmet").exists():
        try:
            sub.mkdir(parents=True, exist_ok=True)
            (sub / "attr_allow_any_host").write_text("1", encoding="utf-8")
            ns = sub / "namespaces/1"
            ns.mkdir(parents=True, exist_ok=True)
            (ns / "device_path").write_text(dev, encoding="utf-8")
            (ns / "enable").write_text("1", encoding="utf-8")
            pdir = Path(f"/sys/kernel/config/nvmet/ports/1")
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "addr_trtype").write_text("tcp", encoding="utf-8")
            (pdir / "addr_adrfam").write_text("ipv4", encoding="utf-8")
            (pdir / "addr_traddr").write_text("0.0.0.0", encoding="utf-8")
            (pdir / "addr_trsvcid").write_text(str(port), encoding="utf-8")
            link = pdir / "subsystems" / nqn
            if not link.exists():
                link.symlink_to(sub)
        except Exception as exc:
            return jsonify({"error": f"NVMe-oF Kernel-Fehler: {exc}"}), 500
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO nvme_targets (nqn, device, port, active) VALUES (?,?,?,1)", (nqn, dev, port))
    save_persist()
    return jsonify({"message": f"NVMe-oF Target {nqn} eingerichtet."})


@app.route("/api/nvme/delete", methods=["POST"])
@login_required
def api_nvme_del():
    nqn = (request.json or {}).get("nqn", "")
    with db_conn() as conn:
        conn.execute("DELETE FROM nvme_targets WHERE nqn=?", (nqn,))
    save_persist()
    return jsonify({"message": f"NVMe-oF Target {nqn} entfernt."})


@app.route("/api/hardware")
@login_required
def api_hardware():
    assigns = json.loads(get_setting("hw_assignments", "{}") or "{}")
    pci = []
    rc, out, _ = run_cmd(["lspci", "-D"])
    if rc == 0 and out:
        for line in out.splitlines():
            parts = line.split(" ", 1)
            if len(parts) < 2:
                continue
            addr, desc = parts[0], parts[1]
            grp_p = Path(f"/sys/bus/pci/devices/{addr}/iommu_group")
            grp = grp_p.resolve().name if grp_p.exists() else "-"
            drv_p = Path(f"/sys/bus/pci/devices/{addr}/driver")
            drv = drv_p.resolve().name if drv_p.exists() else "-"
            pci.append({"addr": addr, "iommu": grp, "desc": desc, "driver": drv, "mode": assigns.get(addr, "host")})
    _, usb, _ = run_cmd(["lsusb"])
    return jsonify({"pci": pci[:40], "usb": usb})


@app.route("/api/hardware/assign", methods=["POST"])
@login_required
def api_hw_assign():
    d = request.json or {}
    addr, mode = d.get("addr", ""), d.get("mode", "host")
    if mode not in ("host", "vm", "docker"):
        return jsonify({"error": "Ungueltiger Modus"}), 400
    assigns = json.loads(get_setting("hw_assignments", "{}") or "{}")
    assigns[addr] = mode
    set_setting("hw_assignments", json.dumps(assigns))
    save_persist()
    return jsonify({"message": f"{addr} auf Modus '{mode}' gespeichert."})


@app.route("/api/docker")
@login_required
def api_docker():
    stats_map = {}
    rc_s, sout, _ = run_cmd(["docker", "stats", "--no-stream", "--format", "{{json .}}"], timeout=8)
    if rc_s == 0 and sout:
        for line in sout.splitlines():
            try:
                st = json.loads(line)
                stats_map[st.get("Name")] = st
            except Exception:
                pass
    with db_conn() as conn:
        deps = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM app_deployments").fetchall()}
    rc, out, _ = run_cmd(["docker", "ps", "-a", "--format", "{{json .}}"])
    containers = []
    if rc == 0 and out:
        for line in out.splitlines():
            try:
                c = json.loads(line)
                n = c.get("Names", "")
                st = stats_map.get(n, {})
                c["cpu"] = st.get("CPUPerc", "-")
                c["mem"] = st.get("MemUsage", "-")
                c["managed"] = n in deps
                c["last_snap"] = deps.get(n, {}).get("last_snapshot", "")
                containers.append(c)
            except Exception:
                pass
    return jsonify({"containers": containers, "catalog": [{k: v for k, v in a.items() if k != "compose"} for a in APP_CATALOG]})


@app.route("/api/apps/install", methods=["POST"])
@login_required
def api_app_install():
    d = request.json or {}
    tid = d.get("template_id", "")
    name = d.get("name", "")
    port = int(d.get("port", 8080))
    data_path = d.get("data_path", "").strip()
    media_path = d.get("media_path", "/mnt/coldstorage").strip() or "/mnt/coldstorage"
    tpl = next((a for a in APP_CATALOG if a["id"] == tid), None)
    if not tpl or not re.fullmatch(r"[a-zA-Z0-9_-]{2,32}", name) or not data_path.startswith("/"):
        return jsonify({"error": "Ungueltige App-Parameter"}), 400

    Path(data_path).mkdir(parents=True, exist_ok=True)
    Path(media_path).mkdir(parents=True, exist_ok=True)
    sdir = STACKS_DIR / name
    sdir.mkdir(parents=True, exist_ok=True)
    cfile = sdir / "compose.yaml"
    cfile.write_text(tpl["compose"].format(name=name, port=port, data=data_path, media=media_path), encoding="utf-8")

    rc, out, err = run_cmd(["docker", "compose", "-f", str(cfile), "up", "-d"], timeout=240)
    if rc != 0:
        return jsonify({"error": err or out}), 500

    ds = find_zfs_dataset_for_path(data_path)
    with db_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_deployments (name, template_id, dataset, compose_path, last_snapshot) VALUES (?,?,?,?,?)",
            (name, tid, ds, str(cfile), ""),
        )
    save_persist()
    msg = f"App '{name}' gestartet."
    if ds:
        msg += f" ZFS-Dataset '{ds}' fuer Auto-Snapshots erkannt."
    return jsonify({"message": msg})


@app.route("/api/apps/update", methods=["POST"])
@login_required
def api_app_update():
    name = (request.json or {}).get("name", "")
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM app_deployments WHERE name=?", (name,)).fetchone()
    if not row:
        return jsonify({"error": "App nicht im Katalog-Manager registriert"}), 404
    snap_name = ""
    if row["dataset"]:
        snap_name = f"{row['dataset']}@l9-preupdate-{time.strftime('%Y%m%d-%H%M%S')}"
        run_cmd(["zfs", "snapshot", snap_name])
    run_cmd(["docker", "compose", "-f", row["compose_path"], "pull"], timeout=240)
    rc, out, err = run_cmd(["docker", "compose", "-f", row["compose_path"], "up", "-d"], timeout=180)
    if rc != 0:
        return jsonify({"error": err or out}), 500
    with db_conn() as conn:
        conn.execute("UPDATE app_deployments SET last_snapshot=? WHERE name=?", (snap_name, name))
    save_persist()
    return jsonify({"message": f"'{name}' aktualisiert." + (f" Snapshot {snap_name} gesichert." if snap_name else "")})


@app.route("/api/apps/rollback", methods=["POST"])
@login_required
def api_app_rollback():
    name = (request.json or {}).get("name", "")
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM app_deployments WHERE name=?", (name,)).fetchone()
    if not row or not row["last_snapshot"]:
        return jsonify({"error": "Kein ZFS-Snapshot fuer Rollback vorhanden"}), 400
    run_cmd(["docker", "compose", "-f", row["compose_path"], "down"], timeout=60)
    rc, _, err = run_cmd(["zfs", "rollback", "-r", row["last_snapshot"]], timeout=60)
    if rc != 0:
        return jsonify({"error": f"ZFS Rollback Fehler: {err}"}), 500
    run_cmd(["docker", "compose", "-f", row["compose_path"], "up", "-d"], timeout=120)
    return jsonify({"message": f"Rollback von '{name}' auf {row['last_snapshot']} abgeschlossen."})


@app.route("/api/docker/create", methods=["POST"])
@login_required
def api_docker_create():
    d = request.json or {}
    name, image = d.get("name", ""), d.get("image", "")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name) or not re.fullmatch(r"[a-zA-Z0-9_.:/-]+", image):
        return jsonify({"error": "Name und Image erforderlich"}), 400
    cmd = ["docker", "run", "-d", "--name", name, "--restart", "unless-stopped"]
    for p in [x.strip() for x in d.get("ports", "").split(",") if x.strip()]:
        cmd.extend(["-p", p])
    for v in [x.strip() for x in d.get("volumes", "").split(",") if x.strip()]:
        cmd.extend(["-v", v])
    for e in [x.strip() for x in d.get("env", "").split(",") if x.strip()]:
        cmd.extend(["-e", e])
    if d.get("device", "").strip().startswith("/dev/"):
        cmd.extend(["--device", d["device"].strip()])
    cmd.append(image)
    rc, _, err = run_cmd(cmd, timeout=180)
    return jsonify({"message": f"Container '{name}' gestartet."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/docker/action", methods=["POST"])
@login_required
def api_docker_action():
    d = request.json or {}
    name, action = d.get("name", ""), d.get("action", "")
    if action not in ("start", "stop", "restart", "rm") or not re.fullmatch(r"[a-zA-Z0-9_.-]+", name):
        return jsonify({"error": "Ungueltige Aktion"}), 400
    cmd = ["docker", "rm", "-f", name] if action == "rm" else ["docker", action, name]
    rc, _, err = run_cmd(cmd, timeout=30)
    return jsonify({"message": f"Container {name}: {action}."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/docker/deploy", methods=["POST"])
@login_required
def api_docker_deploy():
    d = request.json or {}
    name, yml = d.get("name", ""), d.get("yaml", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or not yml.strip():
        return jsonify({"error": "Stack-Name und YAML noetig"}), 400
    sdir = STACKS_DIR / name
    sdir.mkdir(parents=True, exist_ok=True)
    cfile = sdir / "compose.yaml"
    cfile.write_text(yml, encoding="utf-8")
    rc, out, err = run_cmd(["docker", "compose", "-f", str(cfile), "up", "-d"], timeout=180)
    save_persist()
    return jsonify({"message": f"Stack '{name}' gestartet."}) if rc == 0 else (jsonify({"error": err or out}), 500)


@app.route("/api/vms")
@login_required
def api_vms():
    rc, out, _ = run_cmd(["virsh", "list", "--all"])
    vms = []
    if rc == 0 and out:
        for line in out.splitlines()[2:]:
            p = line.split()
            if len(p) < 3:
                continue
            name = p[1]
            _, info, _ = run_cmd(["virsh", "dominfo", name])
            cpus = re.search(r"CPU\(s\):\s+(\d+)", info)
            mem = re.search(r"Max memory:\s+(\d+)", info)
            _, vnc, _ = run_cmd(["virsh", "vncdisplay", name])
            vms.append({"name": name, "state": " ".join(p[2:]), "cpus": cpus.group(1) if cpus else "-", "ram_mb": int(mem.group(1)) // 1024 if mem else 0, "vnc": vnc if vnc.startswith(":") else "-"})
    return jsonify({"vms": vms})


@app.route("/api/vms/create", methods=["POST"])
@login_required
def api_vm_create():
    d = request.json or {}
    name = d.get("name", "")
    cpus = max(1, min(32, int(d.get("cpus", 2))))
    cpu_mode = d.get("cpu_mode", "host-passthrough")
    if cpu_mode not in ("host-passthrough", "host-model"):
        cpu_mode = "host-passthrough"
    ram_mb = max(512, min(131072, int(d.get("ram_mb", 2048))))
    disk_gb = max(4, min(4000, int(d.get("disk_gb", 32))))
    disk_dir = d.get("disk_dir", "/var/lib/libvirt/images").strip() or "/var/lib/libvirt/images"
    iso = d.get("iso", "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", name) or not disk_dir.startswith("/"):
        return jsonify({"error": "Ungueltiger VM-Name oder Ordner"}), 400
    if iso and not Path(iso).is_file():
        return jsonify({"error": f"ISO nicht gefunden: {iso}"}), 400
    Path(disk_dir).mkdir(parents=True, exist_ok=True)
    disk_path = Path(disk_dir) / f"{name}.qcow2"
    rc, _, err = run_cmd(["qemu-img", "create", "-f", "qcow2", str(disk_path), f"{disk_gb}G"])
    if rc != 0:
        return jsonify({"error": err}), 500
    dom_type = "kvm" if Path("/dev/kvm").exists() else "qemu"
    cdrom = f"<disk type='file' device='cdrom'><driver name='qemu' type='raw'/><source file='{iso}'/><target dev='sda' bus='sata'/><readonly/></disk>" if iso else ""
    xml = f"""<domain type='{dom_type}'><name>{name}</name><memory unit='MiB'>{ram_mb}</memory><vcpu>{cpus}</vcpu>
<os><type arch='x86_64' machine='q35'>hvm</type><boot dev='cdrom'/><boot dev='hd'/></os>
<features><acpi/><apic/></features><cpu mode='{cpu_mode}'/>
<devices><emulator>/usr/bin/qemu-system-x86_64</emulator>
<disk type='file' device='disk'><driver name='qemu' type='qcow2'/><source file='{disk_path}'/><target dev='vda' bus='virtio'/></disk>{cdrom}
<interface type='user'><model type='virtio'/></interface>
<graphics type='vnc' port='-1' autoport='yes' listen='0.0.0.0'/><video><model type='qxl'/></video><input type='tablet' bus='usb'/></devices></domain>"""
    xp = Path(f"/tmp/vm-{name}.xml")
    xp.write_text(xml, encoding="utf-8")
    rc, _, err = run_cmd(["virsh", "define", str(xp)])
    if rc != 0:
        return jsonify({"error": err}), 500
    run_cmd(["virsh", "start", name])
    return jsonify({"message": f"VM '{name}' erstellt und gestartet."})


@app.route("/api/vms/action", methods=["POST"])
@login_required
def api_vms_action():
    d = request.json or {}
    name, action = d.get("name", ""), d.get("action", "")
    if action not in ("start", "shutdown", "destroy", "undefine") or not re.fullmatch(r"[a-zA-Z0-9_.-]+", name):
        return jsonify({"error": "Ungueltige Aktion"}), 400
    rc, _, err = run_cmd(["virsh", action, name])
    return jsonify({"message": f"VM {name}: {action}."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/backups")
@login_required
def api_backups():
    with db_conn() as conn:
        cloud = [dict(r) for r in conn.execute("SELECT * FROM cloud_jobs ORDER BY id DESC").fetchall()]
        repl = [dict(r) for r in conn.execute("SELECT * FROM repl_jobs ORDER BY id DESC").fetchall()]
    return jsonify({"cloud": cloud, "repl": repl})


@app.route("/api/backups/cloud/add", methods=["POST"])
@login_required
def api_cloud_add():
    d = request.json or {}
    if not d.get("name") or not d.get("remote_spec") or not str(d.get("source_path", "")).startswith("/"):
        return jsonify({"error": "Name, Remote und Quellpfad erforderlich"}), 400
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO cloud_jobs (name, remote_spec, source_path, dest_path, schedule) VALUES (?,?,?,?,?)",
            (d["name"], d["remote_spec"], d["source_path"], d.get("dest_path", "/"), d.get("schedule", "0 3 * * *")),
        )
    rebuild_cron_schedules()
    save_persist()
    return jsonify({"message": "Cloud-Sync Job gespeichert."})


@app.route("/api/backups/cloud/run", methods=["POST"])
@login_required
def api_cloud_run():
    jid = int((request.json or {}).get("id", 0))
    with db_conn() as conn:
        j = conn.execute("SELECT * FROM cloud_jobs WHERE id=?", (jid,)).fetchone()
    if not j:
        return jsonify({"error": "Job nicht gefunden"}), 404
    rc, out, err = run_cmd(["rclone", "sync", j["source_path"], f"{j['remote_spec']}:{j['dest_path']}", "--stats-one-line"], timeout=300)
    status = f"OK ({time.strftime('%H:%M')})" if rc == 0 else f"Fehler ({time.strftime('%H:%M')})"
    with db_conn() as conn:
        conn.execute("UPDATE cloud_jobs SET last_status=? WHERE id=?", (status, jid))
    return jsonify({"output": (out + "\n" + err).strip() or status})


@app.route("/api/backups/cloud/delete", methods=["POST"])
@login_required
def api_cloud_del():
    jid = int((request.json or {}).get("id", 0))
    with db_conn() as conn:
        conn.execute("DELETE FROM cloud_jobs WHERE id=?", (jid,))
    rebuild_cron_schedules()
    save_persist()
    return jsonify({"message": "Job entfernt."})


@app.route("/api/backups/repl/add", methods=["POST"])
@login_required
def api_repl_add():
    d = request.json or {}
    if not d.get("name") or not d.get("source_dataset") or not d.get("target_host") or not d.get("target_dataset"):
        return jsonify({"error": "Alle Felder erforderlich"}), 400
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO repl_jobs (name, source_dataset, target_host, target_dataset, schedule) VALUES (?,?,?,?,?)",
            (d["name"], d["source_dataset"], d["target_host"], d["target_dataset"], d.get("schedule", "30 3 * * *")),
        )
    rebuild_cron_schedules()
    save_persist()
    return jsonify({"message": "ZFS-Replikations-Job gespeichert."})


@app.route("/api/backups/repl/run", methods=["POST"])
@login_required
def api_repl_run():
    jid = int((request.json or {}).get("id", 0))
    with db_conn() as conn:
        r = conn.execute("SELECT * FROM repl_jobs WHERE id=?", (jid,)).fetchone()
    if not r:
        return jsonify({"error": "Job nicht gefunden"}), 404
    rc, out, err = run_cmd(["syncoid", "--no-privilege-elevation", r["source_dataset"], f"{r['target_host']}:{r['target_dataset']}"], timeout=300)
    status = f"OK ({time.strftime('%H:%M')})" if rc == 0 else f"Fehler ({time.strftime('%H:%M')})"
    with db_conn() as conn:
        conn.execute("UPDATE repl_jobs SET last_status=? WHERE id=?", (status, jid))
    return jsonify({"output": (out + "\n" + err).strip() or status})


@app.route("/api/backups/repl/delete", methods=["POST"])
@login_required
def api_repl_del():
    jid = int((request.json or {}).get("id", 0))
    with db_conn() as conn:
        conn.execute("DELETE FROM repl_jobs WHERE id=?", (jid,))
    rebuild_cron_schedules()
    save_persist()
    return jsonify({"message": "Replikation entfernt."})


@app.route("/api/config/export")
@login_required
def api_cfg_export():
    tmp = Path("/tmp/level9-nas-config.db")
    with db_conn() as src, sqlite3.connect(str(tmp)) as dst:
        src.backup(dst)
    return send_file(str(tmp), as_attachment=True, download_name="level9-nas-config.db")


@app.route("/api/config/import", methods=["POST"])
@login_required
def api_cfg_import():
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "Keine Datei hochgeladen"}), 400
    raw = f.read()
    if not raw.startswith(b"SQLite format 3\x00"):
        return jsonify({"error": "Datei ist keine gueltige SQLite-Datenbank"}), 400
    DB_FILE.write_bytes(raw)
    os.chmod(DB_FILE, 0o600)
    init_db()
    sync_system_from_db()
    save_persist()
    return jsonify({"message": "Konfiguration eingespielt, Benutzer, Shares & Zeitplaene wiederhergestellt."})


@app.route("/api/proxy/save", methods=["POST"])
@login_required
def api_proxy_save():
    text = (request.json or {}).get("caddyfile", "")
    if "127.0.0.1:9000" not in text:
        return jsonify({"error": "Route zu 127.0.0.1:9000 muss erhalten bleiben."}), 400
    tmp = Path("/tmp/Caddyfile.test")
    tmp.write_text(text, encoding="utf-8")
    rc, _, err = run_cmd(["caddy", "validate", "--config", str(tmp)])
    if rc != 0:
        return jsonify({"error": f"Caddy-Fehler: {err}"}), 400
    CADDY_FILE.write_text(text, encoding="utf-8")
    run_cmd(["systemctl", "reload", "caddy"])
    save_persist()
    return jsonify({"message": "Caddyfile gespeichert und neu geladen."})


@app.route("/api/services")
@login_required
def api_services():
    return jsonify({"services": [{"name": s, "active": run_cmd(["systemctl", "is-active", s])[0] == 0} for s in ALLOWED_SERVICES]})


@app.route("/api/services/action", methods=["POST"])
@login_required
def api_service_action():
    d = request.json or {}
    svc, action = d.get("name", ""), d.get("action", "")
    if svc not in ALLOWED_SERVICES or action not in ("start", "stop", "restart"):
        return jsonify({"error": "Nicht erlaubt"}), 400
    rc, _, err = run_cmd(["systemctl", action, svc])
    return jsonify({"message": f"{svc}: {action}."}) if rc == 0 else (jsonify({"error": err}), 500)


@app.route("/api/power/governor", methods=["POST"])
@login_required
def api_governor():
    gov = (request.json or {}).get("governor", "")
    if gov not in ("powersave", "schedutil", "ondemand", "performance"):
        return jsonify({"error": "Ungueltiges Profil"}), 400
    n = 0
    for p in Path("/sys/devices/system/cpu").glob("cpu*/cpufreq/scaling_governor"):
        try:
            p.write_text(gov, encoding="utf-8")
            n += 1
        except Exception:
            pass
    return jsonify({"message": f"Profil '{gov}' auf {n} Kernen aktiv."}) if n else (jsonify({"error": "Nicht unterstuetzt"}), 400)


@app.route("/api/system/power", methods=["POST"])
@login_required
def api_sys_power():
    action = (request.json or {}).get("action", "")
    if action not in ("reboot", "poweroff"):
        return jsonify({"error": "Ungueltige Aktion"}), 400
    subprocess.Popen(["systemctl", action])
    return jsonify({"message": f"System fuehrt {action} aus..."})


init_db()
sync_system_from_db()
threading.Thread(target=metrics_sampler, daemon=True).start()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=9000, threaded=True)
