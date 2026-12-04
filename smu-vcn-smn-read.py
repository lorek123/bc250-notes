#!/usr/bin/env python3
"""BC-250: read VCN's own registers over SMN from the SMU side (dom6 powered).

VCN's SMN aperture = its register byte offsets (IP discovery bases 0x7800/0x7E00 dwords):
segment 0 at SMN 0x1E000, segment 1 at 0x1F800 (UVD_PGFSM_CONFIG 0x1F800, PGFSM_STATUS
0x1F804, POWER_STATUS 0x1F810, CC_UVD_HARVESTING 0x1F81C, UVD_STATUS 0x201BC,
UVD_VERSION 0x20F24; Linux vcn_2_0_0_offset.h, BASE_IDX 1). The SMU reaches SMN < 1 MiB
through its own window at local 0x01100000 + addr (FUN_000233e8: (a & 0xfffff) + 0x10ffe00
+ 0x200). Reads use the stock transfer-engine read (no unlock needed for reads).

Steps:
  1. fingerprint; validate the window: THM 0x59800 via SMU window vs host SMN read.
  2. if the rpc hook is not present this boot: unlock + rpc hook + dom6 power-up
     (WRITE step, same as smu-dom6-probe.py); else dom6 is already up from this boot.
  3. VCN reads over SMN via the SMU window, CC_UVD_HARVESTING first (PSP read it fine),
     UVD_VERSION last. Stops at the first failure.

Host-side SMN reads of VCN addresses hung the whole board before; this script never
does them (only the THM validation read goes through the host index pair).
RISK: SMU wedge -> cold power cycle. Default prints the plan.
    sudo python3 smu-vcn-smn-read.py --i-am-at-the-power-button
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
               0x17148: struct.pack("<I", 0x010FFE00),   # SMN window base literal
               0x1711C: struct.pack("<I", 0x000FFFFF)}
HOOK_SITE, HOOK_NEW = 0x1BA6E, bytes.fromhex("8663d9")
RPC_ADDR = 0x12000
RPC_BODY = bytes.fromhex(
    "52a12080551152d50152c580922500a2" "2501b22502c22503d22504e22505e009"
    "00c02000a2650682a05db08811c02000" "88082092908099a0c020006849a2a001"
    "c02000a906468b26")
VCN = [(0x1F81C, "CC_UVD_HARVESTING"), (0x1F810, "UVD_POWER_STATUS"), (0x1F804, "UVD_PGFSM_STATUS"),
       (0x1F800, "UVD_PGFSM_CONFIG"), (0x201BC, "UVD_STATUS"), (0x20F24, "UVD_VERSION")]


def smnwin(addr):
    return 0x01100000 + (addr & 0xFFFFF)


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

    def host_smn(addr):
        with open(cfg_path, "r+b") as f:
            f.seek(0xB8)
            f.write(struct.pack("<I", addr))
            f.seek(0xBC)
            return struct.unpack("<I", f.read(4))[0]

    try:
        smu = Bc250Smu()
        alive_or_stop("start")
        for addr, want in FINGERPRINT.items():
            if smu.smu_read(addr, len(want) // 4) != want:
                print(f"fingerprint 0x{addr:05x} MISMATCH - stopping (not SMU 0.58.6.0)")
                return 1
        print("fingerprint OK")

        h = host_smn(0x59800)
        s = struct.unpack("<I", smu.smu_read(smnwin(0x59800), 1))[0]
        alive_or_stop("window validation")
        same = abs((h >> 21) - (s >> 21)) <= 16  # CUR_TMP [31:21], 0.125 C/LSB; allow 2 C drift
        print(f"window check THM 0x59800: host 0x{h:08x}  smu-window 0x{s:08x}  -> {'MATCH' if same else 'MISMATCH'}")
        if not same:
            print("SMU window does not map SMN page 0 as assumed - stopping before any VCN read")
            return 1

        if smu.smu_read_bytes(HOOK_SITE, 3) == HOOK_NEW and smu.smu_read_bytes(RPC_ADDR, len(RPC_BODY)) == RPC_BODY:
            print("rpc hook present -> dom6 already powered this boot")
        else:
            print("fresh boot: unlock + rpc hook + dom6 power-up")
            rw_unlock.unlock(smu)
            alive_or_stop("unlock")
            for off in range(0, len(RPC_BODY), 4):
                smu.smu_write32(RPC_ADDR + off, struct.unpack_from("<I", RPC_BODY, off)[0])
            smu.smu_write_bytes(HOOK_SITE, HOOK_NEW)
            if smu.smu_read_bytes(HOOK_SITE, 3) != HOOK_NEW or smu.smu_read_bytes(RPC_ADDR, len(RPC_BODY)) != RPC_BODY:
                print("rpc install verify FAILED - stopping")
                return 1
            for fn, args in [(0x23B14, (6, 1)), (0x23744, (0x16,)), (0x23744, (0x17,)), (0x23744, (0x18,))]:
                print(f"rpc 0x{fn:05x}{args}: ret=0x{smu.call(fn, *args):x}")
                alive_or_stop(f"rpc 0x{fn:05x}")
            smu.smu_write32(0x17E1C, 0x8B08)
        rs = struct.unpack("<I", smu.smu_read(0x0100C004, 1))[0]
        alive_or_stop("RSMU check")
        print(f"VCN RSMU 0x0900C004 = 0x{rs:x} (dom6 up => readable)")

        for addr, name in VCN:
            try:
                v = struct.unpack("<I", smu.smu_read(smnwin(addr), 1))[0]
            except SmuError as e:
                print(f"VCN SMN 0x{addr:05x} {name}: READ FAILED ({e}) - stopping; cold power cycle needed")
                return 2
            alive_or_stop(f"read 0x{addr:05x}")
            print(f"VCN SMN 0x{addr:05x} {name:18s} = 0x{v:08x}")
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
