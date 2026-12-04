#!/usr/bin/env python3
"""BC-250 experiment: commit VCN's RSMU block the way SEC_GASKET commits GC's, then read it.

Hypothesis (vcn-smu-re.md §5.4-5.5): per-IP RSMU block +0x234 is an access commit.
SEC_GASKET writes +0x234 = 1,0,1 to GC (0x0900B234 reads 1, block readable) but never
to VCN (0x0900C234); reading VCN's block on stock wedges the SMU.

Steps (each followed by an SMU liveness check; stops at the first failure):
  1. rw-r-r-0644 SMU unlock (BIOS P3.00 / SMU 0.58.6.0 only; fingerprint-checked).
  2. SMU-CPU stores (Q3 msg 0x28/0x29) to SMU-local 0x0100C234 <- 1, 0, 1
     (the SMU's own RSMU window; the GC reads proved it maps to SMN 0x0900xxxx).
     Restore the msg-0x28 pointer word 0x17E1C to its boot value 0x8B08.
  3. Read VCN's RSMU registers via the stock read path, +0x234 first, polls last,
     and print them next to the GC reference.

WRITE EXPERIMENT: can wedge the SMU (GPU dead, host up) -> cold power cycle.
The unlock persists until a cold power cycle. Default prints the plan and exits.
    sudo python3 smu-vcn-commit.py --i-am-at-the-power-button
"""
import os
import struct
import subprocess
import sys

from bc250_smu import Bc250Smu
from bc250_smu.errors import SmuError
import unlock as rw_unlock  # rw-r-r-0644/bc250-smu-unlock unlock.py (same directory)

GOV = "cyan-skillfish-governor-smu.service"
FINGERPRINT = {0x29CD4: bytes.fromhex("36410031efb40012400c180088a1c020"),
               0x27CD8: bytes.fromhex("364100ad02e531d9914fc08d0aad0298"),  # msg 0x29 handler
               0x17138: bytes.fromhex("08000009")}
PTR_WORD, PTR_BOOT = 0x17E1C, 0x8B08
COMMIT = [1, 0, 1]  # SEC_GASKET's sequence for every committed IP's +0x234
GC_REF = {0x234: 0x1, 0x004: 0x1, 0x008: 0x1, 0x1E4: 0, 0x1E8: 0, 0x1EC: 0,
          0x220: 0, 0x230: 0x7FF, 0x180: 0, 0x7BC: 0, 0x78C: 0}
READ_ORDER = [0x234, 0x004, 0x008, 0x1E4, 0x1E8, 0x1EC, 0x220, 0x230, 0x180, 0x7BC, 0x78C]


def local(smn):
    return 0x01000000 + (smn & 0xFFFFF)


def main() -> int:
    if os.geteuid() != 0:
        print("run as root", file=sys.stderr)
        return 1
    if "--i-am-at-the-power-button" not in sys.argv:
        print(__doc__)
        return 0
    sys.stdout.reconfigure(line_buffering=True)
    was_active = subprocess.run(["systemctl", "is-active", "-q", GOV]).returncode == 0
    subprocess.run(["systemctl", "stop", GOV], check=False)
    cfg_path = "/sys/bus/pci/devices/0000:00:00.0/config"
    with open(cfg_path, "rb") as f:
        f.seek(0xB8)
        saved_idx = f.read(4)
    smu = None

    def alive_or_stop(where):
        if not smu.alive():
            print(f"SMU stopped answering after {where} - stopping; cold power cycle needed")
            raise SystemExit(2)

    try:
        smu = Bc250Smu()
        alive_or_stop("start")
        for addr, want in FINGERPRINT.items():
            if smu.smu_read(addr, len(want) // 4) != want:
                print(f"fingerprint 0x{addr:05x} MISMATCH - stopping (not SMU 0.58.6.0)")
                return 1
        print("fingerprint OK (SMU 0.58.6.0)")

        # 1. unlock (no-op if already unlocked this boot)
        rw_unlock.unlock(smu)
        alive_or_stop("unlock")
        if smu.smu_read(0x7B3C)[0] != 0:
            print("debug gate still locked - stopping")
            return 1

        # 2. commit VCN's RSMU block like SEC_GASKET does for GC
        for i, v in enumerate(COMMIT):
            try:
                smu.smu_write32(local(0x0900C234), v)
            except SmuError as e:
                print(f"store #{i} 0x0900C234 <- {v}: FAILED ({e}) - stopping; cold power cycle needed")
                return 2
            print(f"store 0x0900C234 <- {v}: done")
            alive_or_stop(f"store #{i}")
        smu.smu_write32(PTR_WORD, PTR_BOOT)
        print(f"restored 0x{PTR_WORD:05x} = 0x{struct.unpack('<I', smu.smu_read(PTR_WORD))[0]:x}")

        # 3. read VCN's block (stock read path)
        for off in READ_ORDER:
            smn = 0x0900C000 + off
            try:
                v = struct.unpack("<I", smu.smu_read(local(smn), 1))[0]
            except SmuError as e:
                print(f"VCN 0x{smn:08x}: READ FAILED ({e}) - stopping; cold power cycle needed")
                return 2
            alive_or_stop(f"read 0x{smn:08x}")
            mark = "" if v == GC_REF[off] else "   <-- differs from GC"
            print(f"VCN 0x{smn:08x} = 0x{v:08x}   (GC 0x{GC_REF[off]:08x}){mark}")
        print("SMU alive after:", smu.alive())
        return 0
    finally:
        if smu is not None:
            smu.close()
        with open(cfg_path, "r+b") as f:
            f.seek(0xB8)
            f.write(saved_idx)
        if was_active:
            subprocess.run(["systemctl", "start", GOV], check=False)
        print(f"index restored; governor was_active={int(was_active)}")


if __name__ == "__main__":
    sys.exit(main())
