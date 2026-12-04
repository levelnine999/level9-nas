#!/usr/bin/env bash
set -euo pipefail

DISTRO_NAME="Level9 NAS"
VERSION="0.6.0"
ISO_LABEL="LEVEL9_NAS"
BUILD_DIR="$(pwd)/output"
ROOTFS="${BUILD_DIR}/rootfs"
ISO_DIR="${BUILD_DIR}/iso"
ISO_FILE="${BUILD_DIR}/level9-nas-${VERSION}.iso"

if [[ $EUID -ne 0 ]]; then
  echo "Bitte als root oder mit sudo ausfuehren."
  exit 1
fi

if [[ ! -f "./webui/l9d.py" ]]; then
  echo "FEHLER: webui/l9d.py fehlt im Repository!"
  exit 1
fi

cleanup() {
  for mp in dev/pts dev proc sys; do
    if mountpoint -q "${ROOTFS}/${mp}" 2>/dev/null; then
      umount -lf "${ROOTFS}/${mp}" || true
    fi
  done
}
trap cleanup EXIT

echo "=== Baue ${DISTRO_NAME} ${VERSION} (Debian 13 Trixie) ==="
rm -rf "${BUILD_DIR}"
mkdir -p "${ROOTFS}" "${ISO_DIR}/boot/grub" "${ISO_DIR}/live"

# 1. Debian 13 Basis bauen (inkl. SQLite, rclone, Shadow-Copy VFS, Sensoren & Cron)
mmdebstrap \
  --variant=minbase \
  --architectures=amd64 \
  --components="main,contrib,non-free,non-free-firmware" \
  --include="linux-image-amd64,live-boot,systemd-sysv,initramfs-tools,openssh-server,sudo,curl,ca-certificates,gnupg,network-manager,vlan,bridge-utils,samba,samba-vfs-modules,nfs-kernel-server,qemu-kvm,libvirt-daemon-system,libvirt-clients,smartmontools,hdparm,sdparm,sg3-utils,nvme-cli,powertop,mergerfs,snapraid,restic,rclone,sqlite3,lm-sensors,cron,jq,ethtool,fatrace,caddy,whiptail,pciutils,usbutils,iproute2,nano,python3,python3-flask,gdisk,dosfstools,e2fsprogs,btrfs-progs,xfsprogs,mdadm,rsync,grub-common,grub2-common,grub-efi-amd64-bin,grub-pc-bin,efibootmgr" \
  trixie "${ROOTFS}" http://deb.debian.org/debian

# 2. Branding & Hostname
cat <<EOF > "${ROOTFS}/etc/os-release"
PRETTY_NAME="${DISTRO_NAME} ${VERSION} (Debian 13 Trixie)"
NAME="${DISTRO_NAME}"
VERSION_ID="${VERSION}"
VERSION="${VERSION} (Trixie)"
ID=level9nas
ID_LIKE=debian
HOME_URL="https://level9.local"
EOF

echo "level9-nas" > "${ROOTFS}/etc/hostname"

mkdir -p "${ROOTFS}/etc/ssh/sshd_config.d"
cat <<'EOF' > "${ROOTFS}/etc/ssh/sshd_config.d/99-level9.conf"
PermitRootLogin yes
EOF

# 3. RAM- & Stromspar-Optimierungen
mkdir -p "${ROOTFS}/etc/sysctl.d" "${ROOTFS}/etc/systemd/journald.conf.d"
cat <<'EOF' > "${ROOTFS}/etc/sysctl.d/99-level9-power.conf"
vm.dirty_writeback_centisecs = 1500
vm.swappiness = 1
kernel.nmi_watchdog = 0
EOF

cat <<'EOF' > "${ROOTFS}/etc/systemd/journald.conf.d/99-level9-ram.conf"
[Journal]
Storage=volatile
RuntimeMaxUse=100M
EOF

# 4. Level9 Web-UI (l9d) & Caddy Reverse-Proxy
mkdir -p "${ROOTFS}/opt/level9" "${ROOTFS}/etc/level9/stacks" "${ROOTFS}/var/lib/level9" "${ROOTFS}/usr/local/bin"
cp "./webui/l9d.py" "${ROOTFS}/opt/level9/l9d.py"
sed -i 's/\r$//' "${ROOTFS}/opt/level9/l9d.py"
chmod +x "${ROOTFS}/opt/level9/l9d.py"

cat <<'EOF' > "${ROOTFS}/etc/caddy/Caddyfile"
:80 {
    reverse_proxy 127.0.0.1:9000
}
EOF

cat <<'EOF' > "${ROOTFS}/etc/systemd/system/l9d.service"
[Unit]
Description=Level9 NAS Web UI & SQLite API Daemon
After=network-online.target l9-persist.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 /opt/level9/l9d.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

# 5. Atomare SQLite-Persistenz laden & sichern
cat <<'EOF' > "${ROOTFS}/usr/local/bin/l9-persist.sh"
#!/usr/bin/env bash
set -u
mkdir -p /mnt/l9-data

if ! mountpoint -q /mnt/l9-data; then
  if [[ -e /dev/disk/by-label/L9_DATA ]]; then
    mount /dev/disk/by-label/L9_DATA /mnt/l9-data || true
  elif zpool import -f -N l9sys >/dev/null 2>&1; then
    zfs mount l9sys/data >/dev/null 2>&1 || true
    mkdir -p /l9sys/data
    mount --bind /l9sys/data /mnt/l9-data || true
  fi
fi

if [[ -d /mnt/l9-data/config ]]; then
  [[ -f /mnt/l9-data/config/level9.db ]] && cp -a /mnt/l9-data/config/level9.db /etc/level9/level9.db
  [[ -d /mnt/l9-data/config/stacks ]] && cp -a /mnt/l9-data/config/stacks/. /etc/level9/stacks/ 2>/dev/null || true
  [[ -f /mnt/l9-data/config/mount-coldstorage.sh ]] && cp -a /mnt/l9-data/config/mount-coldstorage.sh /etc/level9/mount-coldstorage.sh
  [[ -f /mnt/l9-data/config/Caddyfile ]] && cp -a /mnt/l9-data/config/Caddyfile /etc/caddy/Caddyfile
  [[ -f /mnt/l9-data/config/l9-shares.conf ]] && cp -a /mnt/l9-data/config/l9-shares.conf /etc/samba/l9-shares.conf
  [[ -f /mnt/l9-data/config/snapraid.conf ]] && cp -a /mnt/l9-data/config/snapraid.conf /etc/snapraid.conf
  [[ -f /mnt/l9-data/config/exports ]] && cp -a /mnt/l9-data/config/exports /etc/exports
  [[ -f /mnt/l9-data/config/rclone.conf ]] && mkdir -p /root/.config/rclone && cp -a /mnt/l9-data/config/rclone.conf /root/.config/rclone/rclone.conf
  if [[ -f /mnt/l9-data/config/hostname ]]; then
    hostnamectl set-hostname "$(cat /mnt/l9-data/config/hostname)" 2>/dev/null || true
  fi
  [[ -x /etc/level9/mount-coldstorage.sh ]] && /etc/level9/mount-coldstorage.sh || true
fi
EOF
chmod +x "${ROOTFS}/usr/local/bin/l9-persist.sh"

cat <<'EOF' > "${ROOTFS}/usr/local/bin/l9-save-config"
#!/usr/bin/env bash
set -u
if mountpoint -q /mnt/l9-data; then
  mkdir -p /mnt/l9-data/config/stacks
  if [[ -f /etc/level9/level9.db ]]; then
    sqlite3 /etc/level9/level9.db ".backup '/mnt/l9-data/config/level9.db'" 2>/dev/null || cp -a /etc/level9/level9.db /mnt/l9-data/config/level9.db
  fi
  cp -a /etc/level9/stacks/. /mnt/l9-data/config/stacks/ 2>/dev/null || true
  [[ -f /etc/level9/mount-coldstorage.sh ]] && cp -a /etc/level9/mount-coldstorage.sh /mnt/l9-data/config/mount-coldstorage.sh
  [[ -f /etc/caddy/Caddyfile ]] && cp -a /etc/caddy/Caddyfile /mnt/l9-data/config/Caddyfile
  [[ -f /etc/samba/l9-shares.conf ]] && cp -a /etc/samba/l9-shares.conf /mnt/l9-data/config/l9-shares.conf
  [[ -f /etc/snapraid.conf ]] && cp -a /etc/snapraid.conf /mnt/l9-data/config/snapraid.conf
  [[ -f /etc/exports ]] && cp -a /etc/exports /mnt/l9-data/config/exports
  [[ -f /root/.config/rclone/rclone.conf ]] && cp -a /root/.config/rclone/rclone.conf /mnt/l9-data/config/rclone.conf
  hostname > /mnt/l9-data/config/hostname
  sync
fi
EOF
chmod +x "${ROOTFS}/usr/local/bin/l9-save-config"

cat <<'EOF' > "${ROOTFS}/etc/systemd/system/l9-persist.service"
[Unit]
Description=Level9 NAS Persistenz laden (SQLite + Configs)
After=local-fs.target zfs-import.target
Before=caddy.service l9d.service smbd.service l9-spindown.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/l9-persist.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

# 6. SAS/SATA Spindown-Daemon (liest Timeout direkt aus SQLite)
cat <<'EOF' > "${ROOTFS}/usr/local/bin/l9-spindown-daemon.sh"
#!/usr/bin/env bash
set -u

DB="/etc/level9/level9.db"
CHECK_INTERVAL=60
declare -A LAST_IO IDLE_SECS SPUN_DOWN

get_timeout_minutes() {
  local val="30"
  if [[ -f "$DB" ]]; then
    val=$(sqlite3 "$DB" "SELECT value FROM settings WHERE key='spindown_minutes';" 2>/dev/null || echo "30")
  fi
  [[ "$val" =~ ^[0-9]+$ ]] || val="30"
  echo "$val"
}

is_boot_disk() {
  lsblk -npo MOUNTPOINT "/dev/$1" 2>/dev/null | grep -Eq '^(/|/boot|/mnt/l9-data|/run/live/medium)$'
}

spin_down_disk() {
  local path="/dev/$1"
  if smartctl -i "$path" 2>/dev/null | grep -qi "Transport protocol:.*SAS"; then
    logger -t l9-spindown "Lege SAS-Platte ${path} schlafen (sdparm)"
    sdparm --flexible --command=stop "$path" >/dev/null 2>&1 || true
  else
    logger -t l9-spindown "Lege SATA-Platte ${path} schlafen (hdparm)"
    hdparm -y "$path" >/dev/null 2>&1 || true
  fi
}

logger -t l9-spindown "Level9 Spindown-Daemon gestartet (SQLite-gesteuert)"

while true; do
  IDLE_MINUTES=$(get_timeout_minutes)
  IDLE_LIMIT=$((IDLE_MINUTES * 60))

  for sysdev in /sys/block/sd*; do
    [[ -e "$sysdev" ]] || continue
    dev=$(basename "$sysdev")
    is_boot_disk "$dev" && continue
    io=$(awk '{print $3 + $7}' "${sysdev}/stat" 2>/dev/null || echo "0")
    if [[ -z "${LAST_IO[$dev]:-}" ]]; then
      LAST_IO[$dev]="$io"; IDLE_SECS[$dev]=0; SPUN_DOWN[$dev]=0; continue
    fi
    if [[ "$io" != "${LAST_IO[$dev]}" ]]; then
      LAST_IO[$dev]="$io"; IDLE_SECS[$dev]=0; SPUN_DOWN[$dev]=0
    else
      IDLE_SECS[$dev]=$(( IDLE_SECS[$dev] + CHECK_INTERVAL ))
      if (( IDLE_SECS[$dev] >= IDLE_LIMIT )) && (( SPUN_DOWN[$dev] == 0 )); then
        spin_down_disk "$dev"; SPUN_DOWN[$dev]=1
      fi
    fi
  done
  sleep "$CHECK_INTERVAL"
done
EOF
chmod +x "${ROOTFS}/usr/local/bin/l9-spindown-daemon.sh"

cat <<'EOF' > "${ROOTFS}/etc/systemd/system/l9-spindown.service"
[Unit]
Description=Level9 NAS SAS/SATA Spindown Daemon
After=local-fs.target l9-persist.service l9d.service

[Service]
Type=simple
ExecStart=/usr/local/bin/l9-spindown-daemon.sh
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

cat <<'EOF' > "${ROOTFS}/etc/systemd/system/l9-autospindown.service"
[Unit]
Description=Level9 Auto-Enable Spindown via Kernel Parameter
After=local-fs.target

[Service]
Type=oneshot
ExecStart=/bin/bash -c 'if grep -qw "l9.spindown=auto" /proc/cmdline; then systemctl enable --now l9-spindown.service; touch /var/lib/level9/.spindown-preselected; fi'

[Install]
WantedBy=multi-user.target
EOF

# 7. Dauerhafter Installer (SSD / USB / RAID 1 + Dateisystem-Auswahl)
cat <<'EOF' > "${ROOTFS}/usr/local/bin/l9-install"
#!/usr/bin/env bash
set -u

export NEWT_COLORS='root=,blue window=,lightgray border=black,lightgray textbox=black,lightgray button=white,blue'

part_path() {
  local disk="$1" num="$2"
  if [[ "$disk" =~ [0-9]$ ]]; then echo "${disk}p${num}"; else echo "${disk}${num}"; fi
}

if [[ ! -f /run/live/medium/live/filesystem.squashfs ]]; then
  whiptail --title "Installer" --msgbox "SquashFS-Quelle nicht gefunden. Bitte direkt von der Live-ISO starten." 10 66
  exit 1
fi

MODE=$(whiptail --title "Level9 NAS Installation" \
  --menu "Ziel fuer dauerhafte RAM-OS Installation waehlen:" 13 70 2 \
  "single" "Einzelne SSD / USB-Stick / Festplatte" \
  "raid1" "RAID 1 Mirror (2 Laufwerke fuer Ausfallsicherheit)" 3>&1 1>&2 2>&3) || exit 0

DISK_OPTS=()
while read -r name size tran model; do
  [[ "$name" =~ ^(loop|sr|zram|md) ]] && continue
  DISK_OPTS+=("/dev/${name}" "${size} | ${tran:-disk} | ${model:-Unbekannt}")
done < <(lsblk -dn -o NAME,SIZE,TRAN,MODEL)

if [[ ${#DISK_OPTS[@]} -lt 2 ]]; then
  whiptail --title "Keine Laufwerke" --msgbox "Es wurden keine geeigneten Ziellaufwerke gefunden." 9 60
  exit 1
fi

TARGETS=()
if [[ "$MODE" == "single" ]]; then
  D1=$(whiptail --title "Ziellaufwerk waehlen" --menu "Waehle die Ziel-SSD oder den USB-Stick:" 16 74 6 "${DISK_OPTS[@]}" 3>&1 1>&2 2>&3) || exit 0
  TARGETS=("$D1")
else
  CHECK_OPTS=()
  for ((i=0; i<${#DISK_OPTS[@]}; i+=2)); do
    CHECK_OPTS+=("${DISK_OPTS[i]}" "${DISK_OPTS[i+1]}" "OFF")
  done
  SELECTED=$(whiptail --title "RAID 1 Laufwerke waehlen" --checklist "Genau 2 Laufwerke mit Leertaste auswaehlen:" 16 74 6 "${CHECK_OPTS[@]}" 3>&1 1>&2 2>&3) || exit 0
  read -r -a TARGETS <<< "$(echo "$SELECTED" | tr -d '"')"
  if [[ ${#TARGETS[@]} -ne 2 ]]; then
    whiptail --title "Auswahlfehler" --msgbox "Fuer RAID 1 muessen genau 2 Laufwerke ausgewaehlt werden." 9 62
    exit 1
  fi
fi

FS_TYPE=$(whiptail --title "Dateisystem auswaehlen" \
  --radiolist "Dateisystem fuer die persistente SQLite- & Datenpartition:" 15 72 4 \
  "ext4" "Bewaehrter Linux-Standard" ON \
  "btrfs" "Copy-on-Write mit Snapshots" OFF \
  "xfs" "Performant fuer grosse Dateien" OFF \
  "zfs" "OpenZFS Pool 'l9sys' (bei RAID 1 ZFS-Mirror)" OFF 3>&1 1>&2 2>&3) || exit 0

whiptail --title "ACHTUNG: DATENLOESCHUNG" \
  --yesno "ALLE DATEN auf ${TARGETS[*]} (${MODE}, ${FS_TYPE}) werden unwiderruflich geloescht.\n\nInstallation jetzt starten?" 12 68 || exit 0

clear
DATA_PARTS=()
for D in "${TARGETS[@]}"; do
  wipefs -a "$D" || true
  sgdisk --zap-all "$D"
  sgdisk -n 1:0:+2M -t 1:ef02 -c 1:"BIOSBOOT" "$D"
  sgdisk -n 2:0:+2048M -t 2:ef00 -c 2:"L9_BOOT" "$D"
  sgdisk -n 3:0:0 -t 3:8300 -c 3:"L9_DATA" "$D"
  partprobe "$D" || true
  sleep 2
  mkfs.vfat -F 32 -n L9_BOOT "$(part_path "$D" 2)"
  DATA_PARTS+=("$(part_path "$D" 3)")
done

mkdir -p /mnt/l9-data
if [[ "$FS_TYPE" == "zfs" ]]; then
  if [[ "$MODE" == "raid1" ]]; then
    zpool create -f -o ashift=12 l9sys mirror "${DATA_PARTS[0]}" "${DATA_PARTS[1]}"
  else
    zpool create -f -o ashift=12 l9sys "${DATA_PARTS[0]}"
  fi
  zfs create l9sys/data
  mount --bind /l9sys/data /mnt/l9-data
else
  TARGET_DEV="${DATA_PARTS[0]}"
  if [[ "$MODE" == "raid1" ]]; then
    mdadm --stop /dev/md0 2>/dev/null || true
    yes | mdadm --create /dev/md0 --level=1 --raid-devices=2 --metadata=1.2 "${DATA_PARTS[0]}" "${DATA_PARTS[1]}"
    TARGET_DEV="/dev/md0"
  fi
  case "$FS_TYPE" in
    ext4)  mkfs.ext4 -F -L L9_DATA "$TARGET_DEV" ;;
    btrfs) mkfs.btrfs -f -L L9_DATA "$TARGET_DEV" ;;
    xfs)   mkfs.xfs -f -L L9_DATA "$TARGET_DEV" ;;
  esac
  mount "$TARGET_DEV" /mnt/l9-data
fi

/usr/local/bin/l9-save-config

KVER=$(uname -r)
mkdir -p /mnt/l9-boot
for D in "${TARGETS[@]}"; do
  mount "$(part_path "$D" 2)" /mnt/l9-boot
  mkdir -p /mnt/l9-boot/boot/grub /mnt/l9-boot/live
  cp "/boot/vmlinuz-${KVER}" /mnt/l9-boot/boot/vmlinuz
  cp "/boot/initrd.img-${KVER}" /mnt/l9-boot/boot/initrd.img
  cp /run/live/medium/live/filesystem.squashfs /mnt/l9-boot/live/filesystem.squashfs

  cat <<'GRUBCFG' > /mnt/l9-boot/boot/grub/grub.cfg
set default="0"
set timeout="5"
search --no-floppy --label L9_BOOT --set=root

menuentry "Level9 NAS 0.6.0 (RAM-OS + SQLite Persistenz)" {
    linux /boot/vmlinuz boot=live toram quiet pcie_aspm=force
    initrd /boot/initrd.img
}

menuentry "Level9 NAS 0.6.0 (RAM-OS + SAS/SATA Spindown direkt aktiv)" {
    linux /boot/vmlinuz boot=live toram quiet pcie_aspm=force l9.spindown=auto
    initrd /boot/initrd.img
}
GRUBCFG

  grub-install --target=x86_64-efi --efi-directory=/mnt/l9-boot --boot-directory=/mnt/l9-boot/boot --removable --no-nvram || true
  grub-install --target=i386-pc --boot-directory=/mnt/l9-boot/boot "$D" || true
  sync
  umount /mnt/l9-boot
done

whiptail --title "Installation erfolgreich" \
  --msgbox "Level9 NAS 0.6.0 wurde auf ${TARGETS[*]} (${MODE}, ${FS_TYPE}) installiert!\n\nISO/USB-Stick entfernen und neu starten." 11 66
EOF
chmod +x "${ROOTFS}/usr/local/bin/l9-install"

# 8. Interaktiver First-Boot Setup-Assistent
cat <<'EOF' > "${ROOTFS}/usr/local/bin/l9-setup"
#!/usr/bin/env bash
set -u

export NEWT_COLORS='root=,blue window=,lightgray border=black,lightgray textbox=black,lightgray button=white,blue'

whiptail --title "Level9 NAS Ersteinrichtung" \
  --msgbox "Willkommen bei Level9 NAS 0.6.0 (Debian 13 RAM-OS + SQLite).\n\nDu kannst das System jetzt auf SSD, USB oder RAID 1 installieren oder direkt im Live-Modus konfigurieren." 12 68

if [[ ! -d /mnt/l9-data/config ]] && [[ -f /run/live/medium/live/filesystem.squashfs ]]; then
  if whiptail --title "Installation auf SSD / USB / RAID" \
    --yesno "Moechtest du Level9 NAS jetzt dauerhaft auf eine SSD, einen USB-Stick oder ein RAID 1 installieren?" 10 68; then
    /usr/local/bin/l9-install
  fi
fi

if whiptail --title "SAS/SATA Spindown" --yesno "Automatischen SAS/SATA Spindown-Dienst aktivieren?" 10 62; then
  TIMEOUT=$(whiptail --title "Spindown Idle-Timeout" \
    --radiolist "Nach wie vielen Minuten ohne Zugriff sollen HDDs schlafen gehen?" 14 65 4 \
    "15" "15 Minuten" OFF \
    "30" "30 Minuten (Standard)" ON \
    "60" "60 Minuten" OFF \
    "120" "120 Minuten" OFF 3>&1 1>&2 2>&3)
  if [[ -n "${TIMEOUT:-}" ]]; then
    if [[ -f /etc/level9/level9.db ]]; then
      sqlite3 /etc/level9/level9.db "INSERT OR REPLACE INTO settings (key,value) VALUES ('spindown_minutes','${TIMEOUT}'),('spindown_enabled','1');"
    fi
    systemctl enable --now l9-spindown.service
    systemctl restart l9-spindown.service
  fi
else
  systemctl disable --now l9-spindown.service >/dev/null 2>&1 || true
fi

CURRENT_HOST=$(hostname)
NEW_HOST=$(whiptail --title "Hostname" --inputbox "Wie soll dein NAS heissen?" 10 60 "$CURRENT_HOST" 3>&1 1>&2 2>&3)
if [[ -n "${NEW_HOST:-}" && "$NEW_HOST" != "$CURRENT_HOST" ]]; then
  hostnamectl set-hostname "$NEW_HOST"
fi

if whiptail --title "Sicherheit" --yesno "Eigenes Root-Passwort vergeben? (Standard: level9)" 10 60; then
  clear
  passwd root
fi

/usr/local/bin/l9-save-config || true
mkdir -p /var/lib/level9
touch /var/lib/level9/.setup-done

IP_ADDR=$(hostname -I | awk '{print $1}')
whiptail --title "Level9 NAS 0.6.0 ist bereit" \
  --msgbox "Weboberflaeche: http://${IP_ADDR:-<IP-ADRESSE>}\nWeb-Login: admin / level9\n\nSpaetere Installation auf SSD/RAID: l9-install" 12 62
EOF
chmod +x "${ROOTFS}/usr/local/bin/l9-setup"

cat <<'EOF' > "${ROOTFS}/etc/profile.d/99-level9-firstboot.sh"
if [[ $(id -u) -eq 0 ]] && [[ -t 0 ]] && [[ ! -f /var/lib/level9/.setup-done ]]; then
  /usr/local/bin/l9-setup
fi
EOF

# 9. Chroot vorbereiten, ZFS, Sanoid/Syncoid & Docker installieren
mountpoint -q "${ROOTFS}/dev" || mount --bind /dev "${ROOTFS}/dev"
mountpoint -q "${ROOTFS}/dev/pts" || mount --bind /dev/pts "${ROOTFS}/dev/pts"
mountpoint -q "${ROOTFS}/proc" || mount -t proc proc "${ROOTFS}/proc"
mountpoint -q "${ROOTFS}/sys" || mount -t sysfs sys "${ROOTFS}/sys"

chroot "${ROOTFS}" /bin/bash -c '
  set -euo pipefail
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y linux-headers-amd64 zfs-dkms zfsutils-linux sanoid docker.io docker-compose

  KVER=$(ls /lib/modules | sort -V | tail -n1)
  echo "Baue DKMS-Module und Initramfs fuer Ziel-Kernel: ${KVER}"
  dkms autoinstall -k "${KVER}"
  update-initramfs -u -k "${KVER}"

  systemctl enable NetworkManager ssh docker caddy cron l9d l9-persist l9-autospindown
  echo "root:level9" | chpasswd

  apt-get clean
  rm -rf /var/lib/apt/lists/*
'

cleanup

# 10. Kernel, Initrd & SquashFS packen
cp "${ROOTFS}"/boot/vmlinuz-* "${ISO_DIR}/boot/vmlinuz"
cp "${ROOTFS}"/boot/initrd.img-* "${ISO_DIR}/boot/initrd.img"

echo "=== Packe hochkomprimiertes SquashFS (zstd) ==="
mksquashfs "${ROOTFS}" "${ISO_DIR}/live/filesystem.squashfs" \
  -comp zstd -Xcompression-level 15 -noappend

cat <<EOF > "${ISO_DIR}/boot/grub/grub.cfg"
set default="0"
set timeout="10"

menuentry "${DISTRO_NAME} ${VERSION} (RAM-OS + Installer & Web-UI)" {
    linux /boot/vmlinuz boot=live toram quiet pcie_aspm=force
    initrd /boot/initrd.img
}

menuentry "${DISTRO_NAME} ${VERSION} (RAM-OS + SAS/SATA Spindown direkt aktiv)" {
    linux /boot/vmlinuz boot=live toram quiet pcie_aspm=force l9.spindown=auto
    initrd /boot/initrd.img
}

menuentry "${DISTRO_NAME} ${VERSION} (Debug / Verbose Boot)" {
    linux /boot/vmlinuz boot=live toram
    initrd /boot/initrd.img
}
EOF

echo "=== Erstelle bootfaehige ISO: ${ISO_FILE} ==="
grub-mkrescue -o "${ISO_FILE}" "${ISO_DIR}" -- -volid "${ISO_LABEL}"

echo "=== FERTIG! ==="
ls -lh "${ISO_FILE}"
