#!/usr/bin/env bash
# Read-only SMN reads of the suspected UVD-disable fuse mirror region (BC-250).
# Host SMN index/data pair on 00:00.0 (0xB8 index, 0xBC data) — the method Shalasere used.
# Governor is paused so its SMU traffic can't race the index register; index is restored after.
# Deliberately does NOT touch 0x1f8xx, 0x0900c004 or any VCN MMIO (those wedge SMU / hang fabric).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
GOV=cyan-skillfish-governor-smu.service
was_active=0; systemctl is-active -q "$GOV" && was_active=1
restore() {
  setpci -s 00:00.0 0xB8.L="$saved" || true
  if [ "$was_active" = 1 ]; then systemctl start "$GOV"; fi
}
systemctl stop "$GOV" 2>/dev/null || true
saved=$(setpci -s 00:00.0 0xB8.L)
trap restore EXIT
for pass in 1 2 3; do
  for a in 5d920 5d924 5d928 5d92c 5d930 5d93c; do
    setpci -s 00:00.0 0xB8.L=$a
    echo "pass$pass SMN 0x$a = 0x$(setpci -s 00:00.0 0xBC.L)"
  done
done
echo "index restored to 0x$saved; governor was_active=$was_active"
