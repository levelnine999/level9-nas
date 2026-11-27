#!/usr/bin/env bash
set -euo pipefail

DISTRO_NAME="Level9 NAS"
VERSION="0.1.0"
ISO_LABEL="LEVEL9_NAS"
BUILD_DIR="$(pwd)/output"
ROOTFS="${BUILD_DIR}/rootfs"
ISO_DIR="${BUILD_DIR}/iso"
ISO_FILE="${BUILD_DIR}/level9-nas-${VERSION}.iso"

if [[ $EUID -ne 0 ]]; then
  echo "Bitte als root oder mit sudo ausfuehren."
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

# 1. Debian 13 Basis bauen
mmdebstrap \
  --variant=minbase \
  --architectures=amd64 \
  --components="main,contrib,non-free,non-free-firmware" \
  --include="linux-image-amd64,live-boot,systemd-sysv,initramfs-tools,openssh-server,sudo,curl,ca-certificates,gnupg,network-manager,vlan,bridge-utils,samba,nfs-kernel-server,qemu-kvm,libvirt-daemon-system,smartmontools,hdparm,sdparm,sg3-utils,nvme-cli,powertop,mergerfs,snapraid,restic,jq,ethtool,fatrace,caddy,whiptail,pciutils,usbutils,iproute2,nano" \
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

# SSH Root Login fuer den Erststart erlauben
mkdir -p "${ROOTFS}/etc/ssh/sshd_config.d"
cat <<'EOF' > "${ROOTFS}/etc/ssh/sshd_config.d/99-level9.conf"
PermitRootLogin yes
EOF

# 3. RAM- & Stromspar-Optimierungen (Debian 13 nutzt /etc/sysctl.d/)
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

# 4. Konfigurationsordner & SAS/SATA Spindown-Daemon anlegen
mkdir -p "${ROOTFS}/etc/level9" "${ROOTFS}/var/lib/level9" "${ROOTFS}/usr/local/bin"

cat <<'EOF' > "${ROOTFS}/etc/level9/spindown.conf"
# Idle-Zeit in Minuten bis Platten schlafen gelegt werden
IDLE_MINUTES=30
# Pruefintervall in Sekunden
CHECK_INTERVAL=60
EOF

cat <<'EOF' > "${ROOTFS}/usr/local/bin/l9-spindown-daemon.sh"
#!/usr/bin/env bash
set -u

CONF="/etc/level9/spindown.conf"
[[ -f "$CONF" ]] && source "$CONF"
IDLE_MINUTES="${IDLE_MINUTES:-30}"
CHECK_INTERVAL="${CHECK_INTERVAL:-60}"
IDLE_LIMIT=$((IDLE_MINUTES * 60))

declare -A LAST_IO
declare -A IDLE_SECS
declare -A SPUN_DOWN

is_boot_disk() {
  local dev="$1"
  lsblk -npo MOUNTPOINT "/dev/${dev}" 2>/dev/null | grep -Eq '^(/|/boot|/run/live/medium)$'
}

spin_down_disk() {
  local dev="$1"
  local path="/dev/${dev}"
  # Zuverlaessige Unterscheidung von echten SAS-Platten vs. SATA an SAS-HBA
  if smartctl -i "$path" 2>/dev/null | grep -qi "Transport protocol:.*SAS"; then
    logger -t l9-spindown "Lege SAS-Platte ${path} schlafen (sdparm)"
    sdparm --flexible --command=stop "$path" >/dev/null 2>&1 || true
  else
    logger -t l9-spindown "Lege SATA-Platte ${path} schlafen (hdparm)"
    hdparm -y "$path" >/dev/null 2>&1 || true
  fi
}

logger -t l9-spindown "Level9 Spindown-Daemon gestartet (Timeout: ${IDLE_MINUTES} Min.)"

while true; do
  for sysdev in /sys/block/sd*; do
    [[ -e "$sysdev" ]] || continue
    dev=$(basename "$sysdev")

    if is_boot_disk "$dev"; then
      continue
    fi

    # Gelesene + geschriebene Sektoren aus /sys/block/<dev>/stat
    io=$(awk '{print $3 + $7}' "${sysdev}/stat" 2>/dev/null || echo "0")

    if [[ -z "${LAST_IO[$dev]:-}" ]]; then
      LAST_IO[$dev]="$io"
      IDLE_SECS[$dev]=0
      SPUN_DOWN[$dev]=0
      continue
    fi

    if [[ "$io" != "${LAST_IO[$dev]}" ]]; then
      LAST_IO[$dev]="$io"
      IDLE_SECS[$dev]=0
      SPUN_DOWN[$dev]=0
    else
      IDLE_SECS[$dev]=$(( IDLE_SECS[$dev] + CHECK_INTERVAL ))
      if (( IDLE_SECS[$dev] >= IDLE_LIMIT )) && (( SPUN_DOWN[$dev] == 0 )); then
        spin_down_disk "$dev"
        SPUN_DOWN[$dev]=1
      fi
    fi
  done
  sleep "$CHECK_INTERVAL"
done
EOF
chmod +x "${ROOTFS}/usr/local/bin/l9-spindown-daemon.sh"

# Systemd Service fuer den Spindown-Daemon
cat <<'EOF' > "${ROOTFS}/etc/systemd/system/l9-spindown.service"
[Unit]
Description=Level9 NAS SAS/SATA Spindown Daemon
After=local-fs.target

[Service]
Type=simple
ExecStart=/usr/local/bin/l9-spindown-daemon.sh
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

# Automatische Aktivierung falls im GRUB-Menue "Auto-Spindown" gewaehlt wurde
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

# 5. Interaktiver First-Boot Setup-Assistent (l9-setup)
cat <<'EOF' > "${ROOTFS}/usr/local/bin/l9-setup"
#!/usr/bin/env bash
set -u

export NEWT_COLORS='root=,blue window=,lightgray border=black,lightgray textbox=black,lightgray button=white,blue'

whiptail --title "Level9 NAS Ersteinrichtung" \
  --msgbox "Willkommen bei Level9 NAS (Debian 13 RAM-OS).\n\nDieser Assistent richtet die wichtigsten Grundeinstellungen ein. Du kannst ihn jederzeit spaeter wieder mit 'l9-setup' starten." 12 65

# 1. Spindown-Option abfragen
if [[ -f /var/lib/level9/.spindown-preselected ]]; then
  DEFAULT_MSG="Der SAS/SATA Spindown-Dienst wurde bereits ueber das Bootmenue aktiviert.\n\nMoechtest du das Idle-Timeout jetzt anpassen?"
else
  DEFAULT_MSG="Moechtest du den automatischen SAS/SATA Spindown-Dienst jetzt installieren und aktivieren?\n\n(Erkennt echte SAS-Platten via sdparm und SATA-Platten via hdparm, laesst das Boot-Medium in Ruhe.)"
fi

if whiptail --title "SAS/SATA Spindown" --yesno "$DEFAULT_MSG" 12 68; then
  TIMEOUT=$(whiptail --title "Spindown Idle-Timeout" \
    --radiolist "Nach wie vielen Minuten ohne Zugriff sollen Festplatten schlafen gehen?" 14 65 4 \
    "15" "15 Minuten (Aggressiv stromsparend)" OFF \
    "30" "30 Minuten (Empfohlener Standard)" ON \
    "60" "60 Minuten (Schonend fuer haeufige Zugriffe)" OFF \
    "120" "120 Minuten (Sehr konservativ)" OFF 3>&1 1>&2 2>&3)

  if [[ -n "${TIMEOUT:-}" ]]; then
    cat <<CONF > /etc/level9/spindown.conf
IDLE_MINUTES=${TIMEOUT}
CHECK_INTERVAL=60
CONF
    systemctl enable --now l9-spindown.service
    whiptail --title "Spindown aktiviert" \
      --msgbox "Der SAS/SATA Spindown-Dienst laeuft ab sofort mit einem Timeout von ${TIMEOUT} Minuten.\n\nStatus pruefen: systemctl status l9-spindown" 10 62
  fi
else
  systemctl disable --now l9-spindown.service >/dev/null 2>&1 || true
fi

# 2. Optional Hostname aendern
CURRENT_HOST=$(hostname)
NEW_HOST=$(whiptail --title "Hostname" --inputbox "Wie soll dein NAS im Netzwerk heissen?" 10 60 "$CURRENT_HOST" 3>&1 1>&2 2>&3)
if [[ -n "${NEW_HOST:-}" && "$NEW_HOST" != "$CURRENT_HOST" ]]; then
  hostnamectl set-hostname "$NEW_HOST"
fi

# 3. Optional Root-Passwort aendern
if whiptail --title "Sicherheit" --yesno "Das Standard-Passwort lautet 'level9'. Moechtest du jetzt ein eigenes Root-Passwort vergeben?" 10 65; then
  clear
  passwd root
fi

mkdir -p /var/lib/level9
touch /var/lib/level9/.setup-done

IP_ADDR=$(hostname -I | awk '{print $1}')
whiptail --title "Einrichtung abgeschlossen" \
  --msgbox "Level9 NAS ist startklar!\n\nAktuelle IP: ${IP_ADDR:-Keine IP per DHCP}\nZFS, Docker Compose, Samba, NFS, KVM & Caddy sind vorinstalliert.\n\nHinweis: Im reinen Live-ISO-Modus liegen Aenderungen im RAM." 13 66
EOF
chmod +x "${ROOTFS}/usr/local/bin/l9-setup"

# Beim ersten Root-Login automatisch l9-setup oeffnen
cat <<'EOF' > "${ROOTFS}/etc/profile.d/99-level9-firstboot.sh"
if [[ $(id -u) -eq 0 ]] && [[ -t 0 ]] && [[ ! -f /var/lib/level9/.setup-done ]]; then
  /usr/local/bin/l9-setup
fi
EOF

# 6. Chroot vorbereiten, ZFS & Docker installieren und gegen den Ziel-Kernel bauen
mount --bind /dev "${ROOTFS}/dev"
mount --bind /dev/pts "${ROOTFS}/dev/pts"
mount -t proc proc "${ROOTFS}/proc"
mount -t sysfs sys "${ROOTFS}/sys"

chroot "${ROOTFS}" /bin/bash -c '
  set -euo pipefail
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y linux-headers-amd64 zfs-dkms zfsutils-linux docker.io docker-compose

  # Exakte Kernel-Version im Chroot ermitteln (nicht den Host-Kernel nehmen!)
  KVER=$(ls /lib/modules | sort -V | tail -n1)
  echo "Baue DKMS-Module und Initramfs fuer Ziel-Kernel: ${KVER}"
  dkms autoinstall -k "${KVER}"
  update-initramfs -u -k "${KVER}"

  systemctl enable NetworkManager ssh docker l9-autospindown.service
  echo "root:level9" | chpasswd

  apt-get clean
  rm -rf /var/lib/apt/lists/*
'

cleanup

# 7. Kernel, Initrd & SquashFS zusammenstellen
cp "${ROOTFS}"/boot/vmlinuz-* "${ISO_DIR}/boot/vmlinuz"
cp "${ROOTFS}"/boot/initrd.img-* "${ISO_DIR}/boot/initrd.img"

echo "=== Packe hochkomprimiertes SquashFS (zstd) ==="
mksquashfs "${ROOTFS}" "${ISO_DIR}/live/filesystem.squashfs" \
  -comp zstd -Xcompression-level 15 -noappend

# 8. GRUB Bootmenue mit normalem Start und direkter Spindown-Auswahl
cat <<EOF > "${ISO_DIR}/boot/grub/grub.cfg"
set default="0"
set timeout="10"

menuentry "${DISTRO_NAME} ${VERSION} (RAM-OS + Setup-Assistent)" {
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

# 9. Fertige Hybrid-ISO (UEFI + BIOS) erstellen
echo "=== Erstelle bootfaehige ISO: ${ISO_FILE} ==="
grub-mkrescue -o "${ISO_FILE}" "${ISO_DIR}" -- -volid "${ISO_LABEL}"

echo "=== FERTIG! ==="
ls -lh "${ISO_FILE}"