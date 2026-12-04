#!/usr/bin/env python3
"""BC-250: Van Gogh's PowerUpVcn RSMU write, VCN +0x784 bit 0 (vcn-smu-re.md §5b).

VG's PowerUpVcn/PowerDownVcn/PowerUp/DownJpeg all do `*(0x0100C784) &= ~1` (VCN RSMU
SMN 0x0900C784). It is VG's only VCN-specific hardware write; the tiles are powered by
the host driver through UVD_PGFSM_CONFIG. BC-250 SMU 0.58.6.0 never touches +0x784.

  --read   dom6 up (fresh boot: unlock + rpc hook + PLL6/clk 0x16-0x18, as smu-dom6-probe.py),
           then read GC and VCN RSMU +0x780/+0x784/+0x788. No VCN writes.
  --clear  as --read, then if VCN +0x784 bit 0 is set: write it with bit 0 cleared, read
           back, and read VCN's register file via the SMU window (0x1F810 POWER_STATUS first,
           UVD_VERSION last; the §5.10 observer). Stops at the first failure.

RISK: SMU wedge -> cold power cycle. Default prints the plan.
    sudo python3 smu-vcn-784.py --read  --i-am-at-the-power-button
    sudo python3 smu-vcn-784.py --clear --i-am-at-the-power-button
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
               0x17148: struct.pack("<I", 0x010FFE00),
               0x17138: bytes.fromhex("08000009")}
HOOK_SITE, HOOK_NEW = 0x1BA6E, bytes.fromhex("8663d9")
RPC_ADDR = 0x12000
RPC_BODY = bytes.fromhex(
    "52a12080551152d50152c580922500a2" "2501b22502c22503d22504e22505e009"
    "00c02000a2650682a05db08811c02000" "88082092908099a0c020006849a2a001"
    "c02000a906468b26")
OFFS = [0x780, 0x784, 0x788]
VCN_REGS = [(0x1F810, "UVD_POWER_STATUS"), (0x1F804, "UVD_PGFSM_STATUS"), (0x1F81C, "CC_UVD_HARVESTING"),
            (0x201BC, "UVD_STATUS"), (0x20F24, "UVD_VERSION")]


def local(smn):
    return 0x01000000 + (smn & 0xFFFFF)


def smnwin(addr):
    return 0x01100000 + (addr & 0xFFFFF)


def main() -> int:
    if os.geteuid() != 0:
        print("run as root", file=sys.stderr)
        return 1
    mode = "--clear" if "--clear" in sys.argv else "--read" if "--read" in sys.argv else None
    if mode is None or "--i-am-at-the-power-button" not in sys.argv:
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

    def rd(addr, label):
        try:
            v = struct.unpack("<I", smu.smu_read(addr, 1))[0]
        except SmuError as e:
            print(f"{label}: READ FAILED ({e}) - stopping; cold power cycle needed")
            raise SystemExit(2)
        alive_or_stop(label)
        return v

    try:
        smu = Bc250Smu()
        alive_or_stop("start")
        for addr, want in FINGERPRINT.items():
            if smu.smu_read(addr, len(want) // 4) != want:
                print(f"fingerprint 0x{addr:05x} MISMATCH - stopping (not SMU 0.58.6.0)")
                return 1
        print(f"fingerprint OK; mode {mode}")

        if smu.smu_read_bytes(HOOK_SITE, 3) == HOOK_NEW and smu.smu_read_bytes(RPC_ADDR, len(RPC_BODY)) == RPC_BODY:
            print("rpc hook present -> dom6 already powered this boot")
        else:
            print("fresh boot: unlock + rpc hook + dom6 power-up")
            rw_unlock.unlock(smu)
            alive_or_stop("unlock")
            if smu.smu_read(0x7B3C)[0] != 0:
                print("debug gate still locked - stopping")
                return 1
            for off in range(0, len(RPC_BODY), 4):
                smu.smu_write32(RPC_ADDR + off, struct.unpack_from("<I", RPC_BODY, off)[0])
            smu.smu_write_bytes(HOOK_SITE, HOOK_NEW)
            if smu.smu_read_bytes(HOOK_SITE, 3) != HOOK_NEW or smu.smu_read_bytes(RPC_ADDR, len(RPC_BODY)) != RPC_BODY:
                print("rpc install verify FAILED - stopping")
                return 1
            for fn, args in [(0x23B14, (6, 1)), (0x23744, (0x16,)), (0x23744, (0x17,)), (0x23744, (0x18,))]:
                try:
                    ret = smu.call(fn, *args)
                except SmuError as e:
                    print(f"rpc 0x{fn:05x}{args}: FAILED ({e}) - stopping; cold power cycle needed")
                    return 2
                print(f"rpc 0x{fn:05x}{args}: ret=0x{ret:x}")
                alive_or_stop(f"rpc 0x{fn:05x}")
            smu.smu_write32(0x17E1C, 0x8B08)

        print(f"VCN RSMU +0x004 = 0x{rd(local(0x0900C004), 'VCN +0x004'):x} (dom6 up => 1)")
        for ip, base in (("GC ", 0x0900B000), ("VCN", 0x0900C000)):
            vals = [rd(local(base + o), f"{ip} +0x{o:03x}") for o in OFFS]
            print(f"{ip} RSMU " + "  ".join(f"+0x{o:03x}=0x{v:08x}" for o, v in zip(OFFS, vals)))
        v784 = rd(local(0x0900C784), "VCN +0x784")

        if mode == "--read":
            print(f"VCN +0x784 bit 0 = {v784 & 1}  (1 => the --clear run is meaningful; 0 => lead closed)")
            return 0
        if not v784 & 1:
            print("VCN +0x784 bit 0 already 0 - nothing to clear; lead closed. No write made.")
            return 0

        try:
            smu.smu_write32(local(0x0900C784), v784 & ~1)
        except SmuError as e:
            print(f"store 0x0900C784 <- 0x{v784 & ~1:08x}: FAILED ({e}) - stopping; cold power cycle needed")
            return 2
        alive_or_stop("store +0x784")
        smu.smu_write32(0x17E1C, 0x8B08)
        print(f"store 0x0900C784 <- 0x{v784 & ~1:08x}: done, readback 0x{rd(local(0x0900C784), 'VCN +0x784 readback'):08x}")

        for addr, name in VCN_REGS:
            v = rd(smnwin(addr), f"VCN SMN 0x{addr:05x} {name}")
            print(f"VCN SMN 0x{addr:05x} {name:18s} = 0x{v:08x}")
        print("RESULT: VCN register file readable from the SMU after +0x784 bit 0 clear. SMU alive:", smu.alive())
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
