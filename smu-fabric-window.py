#!/usr/bin/env python3
"""BC-250 experiment: does the donor fabric window make VCN's RSMU block reachable?

Background (vcn-smu-re.md §5.4-5.6):
  * stock: SMU-local loads/stores to VCN's RSMU block (SMN 0x0900Cxxx via local
    0x0100Cxxx) wedge the SMU, while GC's block (0x0900Bxxx) reads fine;
  * SEC_GASKET (all four BIOSes) writes 0x03A2011C=0x87FF, 0x03A20124=0, 0x03E810=0;
    a Cezanne donor writes 0x107FF / 0x10FFF (+0x03A20128=0xFFFF0000) / 6.
  * prior work wrote 0x3A2011C<-0x107FF at runtime (SMU survived) but only checked
    VCN MMIO, never the RSMU block; its later "stage A via Q3 0x98" run most likely
    wrote 0xFF everywhere (0x98 writes a fixed 0xFF in SMU 0.58.6.0).

Stages are cumulative; run one stage per cold boot, lowest first:
  1: 0x03A2011C <- 0x000107FF
  2: + 0x03A20124 <- 0x00010FFF, 0x03A20128 <- 0xFFFF0000
  3: + 0x0003E810 <- 0x00000006
Writes use the unlocked Q3 0x2B/0x2C (FUN_00002a74 32-bit SMN write, real value).
Fabric registers are NOT read back (prior work: 0x2A read of 0x3A2011C wedges).

Observable: after the writes, GC RSMU sanity read, then VCN RSMU 0x0900C004 read
(stock: wedge). Readable => that stage's window gates SMU access to VCN's block;
the rest of the block is then read and diffed against the GC reference.

WRITE EXPERIMENT: SMU wedge (GPU dead) or, worse, a whole-system hang if fabric
routing for other masters changes -> cold power cycle. Default prints the plan.
    sudo python3 smu-fabric-window.py --stage 1 --i-am-at-the-power-button
"""
import os
import struct
import subprocess
import sys

from bc250_smu import Bc250Smu
from bc250_smu.errors import SmuError
import unlock as rw_unlock

GOV = "cyan-skillfish-governor-smu.service"
FINGERPRINT = {0x29CD4: bytes.fromhex("36410031efb40012400c180088a1c020"),
               0x27D1C: bytes.fromhex("364100ad02a52dd9813ec00c1ba918ad"),  # msg 0x2B
               0x27D34: bytes.fromhex("364100ad02252cd9b138c0cd0a0c2d0c"),  # msg 0x2C
               0x17138: bytes.fromhex("08000009")}
# msg 0x2B / 0x28 pointer slots; 0x17E1C LAST (restoring any word via 0x28 rewrites 0x17E1C)
BOOT_WORDS = {0x17E20: 0x01340000, 0x17E1C: 0x00008B08}
STAGES = {1: [(0x03A2011C, 0x000107FF)],
          2: [(0x03A20124, 0x00010FFF), (0x03A20128, 0xFFFF0000)],
          3: [(0x0003E810, 0x00000006)]}
GC_REF = {0x234: 0x1, 0x004: 0x1, 0x008: 0x1, 0x1E4: 0, 0x1E8: 0, 0x1EC: 0,
          0x220: 0, 0x230: 0x7FF, 0x180: 0, 0x7BC: 0, 0x78C: 0}
READ_ORDER = [0x004, 0x234, 0x008, 0x1E4, 0x1E8, 0x1EC, 0x220, 0x230, 0x180, 0x7BC, 0x78C]


def local(smn):
    return 0x01000000 + (smn & 0xFFFFF)


def main() -> int:
    if os.geteuid() != 0:
        print("run as root", file=sys.stderr)
        return 1
    stage = None
    if "--stage" in sys.argv:
        stage = int(sys.argv[sys.argv.index("--stage") + 1])
    if stage not in STAGES or "--i-am-at-the-power-button" not in sys.argv:
        print(__doc__)
        return 0
    writes = [w for s in sorted(STAGES) if s <= stage for w in STAGES[s]]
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
        print(f"fingerprint OK (SMU 0.58.6.0); stage {stage}: "
              + ", ".join(f"0x{a:08x}<-0x{v:08x}" for a, v in writes))

        rw_unlock.unlock(smu)
        alive_or_stop("unlock")
        if smu.smu_read(0x7B3C)[0] != 0:
            print("debug gate still locked - stopping")
            return 1

        for a, v in writes:
            try:
                smu.smn_write32(a, v)
            except SmuError as e:
                print(f"SMN write 0x{a:08x} <- 0x{v:08x}: FAILED ({e}) - stopping; cold power cycle needed")
                return 2
            print(f"SMN write 0x{a:08x} <- 0x{v:08x}: done")
            alive_or_stop(f"write 0x{a:08x}")
        for a, v in BOOT_WORDS.items():
            smu.smu_write32(a, v)
        print("restored pointer slots:",
              ", ".join(f"0x{a:05x}=0x{struct.unpack('<I', smu.smu_read(a))[0]:x}" for a in BOOT_WORDS))

        gc = struct.unpack("<I", smu.smu_read(local(0x0900B004), 1))[0]
        alive_or_stop("GC sanity read")
        print(f"GC  0x0900b004 = 0x{gc:08x} (expect 0x1)")

        for off in READ_ORDER:
            smn = 0x0900C000 + off
            try:
                v = struct.unpack("<I", smu.smu_read(local(smn), 1))[0]
            except SmuError as e:
                print(f"VCN 0x{smn:08x}: READ FAILED ({e}) - stage {stage} does NOT open the block; "
                      "cold power cycle needed")
                return 2
            alive_or_stop(f"read 0x{smn:08x}")
            mark = "" if v == GC_REF[off] else "   <-- differs from GC"
            print(f"VCN 0x{smn:08x} = 0x{v:08x}   (GC 0x{GC_REF[off]:08x}){mark}")
        print(f"RESULT: stage {stage} makes VCN's RSMU block reachable. SMU alive:", smu.alive())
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
