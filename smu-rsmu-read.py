#!/usr/bin/env python3
"""Read-only compare of per-IP RSMU controller registers: GC (live) vs UVD/VCN.

Reads go through the stock transfer-engine SRAM/MMIO read (no unlock, no writes),
at SMU-local 0x01000000 + (SMN & 0xfffff) -- the window SMU 0.58.6.0 itself uses for
its per-IP primitives (FUN_0001bf58..0001c13c: base 0x00fffe00, +0x200).

RISK: GC reads are what the SMU does routinely. VCN (0x0900Cxxx) reads may hang the
SMU CPU if VCN's RSMU does not answer -> GPU dead until a cold power cycle. The script
checks SMU liveness after every read and stops at the first failure.

    sudo python3 smu-rsmu-read.py            # GC only (safe reference)
    sudo python3 smu-rsmu-read.py --vcn      # GC, then VCN registers in risk order
"""
import struct
import subprocess
import sys
import os

from bc250_smu import Bc250Smu
from bc250_smu.errors import SmuError

GOV = "cyan-skillfish-governor-smu.service"
FINGERPRINT = {0x29CD4: bytes.fromhex("36410031efb40012400c180088a1c020"),
               0x17138: bytes.fromhex("08000009")}  # per-IP base literal 0x09000008
# offsets from the SMU's per-IP code; GC (hw_id 0xB) first, then VCN (hw_id 0xC)
OFFS = [(0x234, "SEC_GASKET-written +0x234 (GC expect 1)"), (0x004, "COLD_RESETB (bit0)"),
        (0x008, "+0x008 (fd60: bits0-1=01, 2-3=0, 5-6=0)"), (0x1E4, "mask0"), (0x1E8, "mask1"),
        (0x1EC, "mask2"), (0x220, "+0x220"), (0x230, "+0x230 (dead clear target)"),
        (0x180, "+0x180 (flag4 only)"), (0x7BC, "poll A (fd60 waits ==0)"), (0x78C, "poll B (fd60 waits ==0)")]
# VCN order: C004 first (PSP/community already read it fine), polls last (most likely to hang)
VCN_ORDER = [0x004, 0x234, 0x008, 0x1E4, 0x1E8, 0x1EC, 0x220, 0x230, 0x180, 0x7BC, 0x78C]


def local(smn):
    return 0x01000000 + (smn & 0xFFFFF)


def main() -> int:
    if os.geteuid() != 0:
        print("run as root", file=sys.stderr)
        return 1
    do_vcn = "--vcn" in sys.argv
    was_active = subprocess.run(["systemctl", "is-active", "-q", GOV]).returncode == 0
    subprocess.run(["systemctl", "stop", GOV], check=False)
    cfg_path = "/sys/bus/pci/devices/0000:00:00.0/config"
    with open(cfg_path, "rb") as f:
        f.seek(0xB8)
        saved_idx = f.read(4)
    smu = None
    names = dict(OFFS)
    try:
        smu = Bc250Smu()
        if not smu.alive():
            print("SMU not answering - stopping")
            return 1
        for addr, want in FINGERPRINT.items():
            if smu.smu_read(addr, len(want) // 4) != want:
                print(f"fingerprint 0x{addr:05x} MISMATCH - stopping")
                return 1
        print("fingerprint OK (SMU 0.58.6.0)")
        plan = [(0xB, o) for o, _ in OFFS] + ([(0xC, o) for o in VCN_ORDER] if do_vcn else [])
        for hw, off in plan:
            smn = 0x09000000 + hw * 0x1000 + off
            tag = "GC " if hw == 0xB else "VCN"
            try:
                v = struct.unpack("<I", smu.smu_read(local(smn), 1))[0]
            except SmuError as e:
                print(f"{tag} 0x{smn:08x}: READ FAILED ({e}) - stopping; cold power cycle needed")
                return 2
            ok = smu.alive()
            print(f"{tag} 0x{smn:08x} = 0x{v:08x}   {names[off]}")
            if not ok:
                print("SMU stopped answering after this read - stopping; cold power cycle needed")
                return 2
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
