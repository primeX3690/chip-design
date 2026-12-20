#!/usr/bin/env bash
set -euo pipefail

swap_kib=$(awk '/^SwapTotal:/ { print $2 }' /proc/meminfo)
target_kib=$((4 * 1024 * 1024))
if ((swap_kib >= target_kib)); then
    swapon --show
    exit 0
fi

# A loop block device allows the backing file to live on a separate WSL drive.
backing=${1:?Pass an absolute path on a drive with at least 4 GiB available}
if [[ $EUID != 0 || $backing != /* || -e $backing ]]; then
    echo "Run as root with a new, absolute swap backing file path" >&2
    exit 1
fi
mkdir -p "$(dirname "$backing")"
dd if=/dev/zero of="$backing" bs=1M count="$(((target_kib - swap_kib + 1023) / 1024 + 1))" status=none
chmod 600 "$backing"
device=$(losetup --find --show "$backing")
if ! mkswap "$device" || ! swapon "$device"; then
    losetup -d "$device"
    exit 1
fi
swapon --show
free -m
