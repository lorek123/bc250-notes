#!/usr/bin/env python3
"""BC-250: VCN's per-IP RSMU register firewall (vcn-psp-result.md, "Per-IP RSMU firewall").

SEC_GASKET group 0x201 programs, for 46 IPs (never VCN), an RSMU block region at +0x910..+0xB88:
default entry +0x910/+0x914, read mask +0x920 (0x1FF = all initiators), write mask +0x92C
(0x2FF), attr +0x930 (0x36), range entries from +0x934 (stride 0x24), enable bitmap +0xB80,
all inside a +0x234 <- 0 ... +0x234 <- 1 commit. Debug IPs get 0x101/0x201 (initiator 0 only).
Hypothesis: VCN's firewall sits at a PSP-only reset default, so SMU/host register accesses hang.

  --read     dom6 up (fresh boot: unlock + rpc hook + PLL6/clk 0x16-0x18, as smu-dom6-probe.py),
             then read the firewall offsets for GC (checks the decoding against the gasket), ATHUB
             (template) and VCN. No writes beyond the dom6 power-up.
  --program  as --read, then (only if VCN's read mask is not already 0x1FF) program VCN with the
             ATHUB-style defaults inside a +0x234 commit, read back, then read VCN registers via
             the SMU window (0x1F810 POWER_STATUS first, UVD_VERSION last). Stops at the first failure.

RISK: SMU wedge -> cold power cycle. Default prints the plan.
    sudo python3 smu-vcn-rsmufw.py --read    --i-am-at-the-power-button
    sudo python3 smu-vcn-rsmufw.py --program --i-am-at-the-power-button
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
GC, ATHUB, VCN = 0x0900B000, 0x09023000, 0x0900C000
# only offsets SEC_GASKET writes for GC (GC +0x90C read wedged the SMU, 2026-12-04); 0x910 first
OFFS = [0x910, 0x234, 0x914, 0x920, 0x92C, 0x930, 0x934, 0x938, 0x944, 0x950, 0x954, 0xB80]
# what SEC_GASKET leaves in GC (last write wins); used to check the decoding
GC_GASKET = {0x234: 0x1, 0x910: 0x4BFFFF, 0x914: 0x3FFFF, 0x920: 0x1FF, 0x92C: 0x2FF, 0x930: 0x36,
             0x934: 0x3E000, 0x938: 0x3FFFF, 0x944: 0x101, 0x950: 0x201, 0x954: 0x36, 0xB80: 0x7FF}
# ATHUB-style default entry, no ranges (SEC_GASKET's values for ATHUB/272/274), in gasket order
PROGRAM = [(0x234, 0x0), (0x910, 0x4BFFFF), (0x914, 0x3FFFF), (0x920, 0x1FF), (0x92C, 0x2FF),
           (0x930, 0x36), (0x234, 0x1)]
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
    mode = "--program" if "--program" in sys.argv else "--read" if "--read" in sys.argv else None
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

    def wr(addr, val, label):
        try:
            smu.smu_write32(addr, val)
        except SmuError as e:
            print(f"{label}: WRITE FAILED ({e}) - stopping; cold power cycle needed")
            raise SystemExit(2)
        alive_or_stop(label)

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

        print(f"VCN RSMU +0x004 = 0x{rd(local(VCN + 0x004), 'VCN +0x004'):x} (dom6 up => 1)")
        table = {}
        for name, base in (("GC", GC), ("ATHUB", ATHUB), ("VCN", VCN)):
            table[name] = {}
            for o in OFFS:
                table[name][o] = rd(local(base + o), f"{name} +0x{o:03x}")
                print(f"  {name} +0x{o:03x} = 0x{table[name][o]:08x}")
        print("offset      GC        ATHUB       VCN     (GC per gasket)")
        for o in OFFS:
            exp = GC_GASKET.get(o)
            mark = "" if exp is None or exp == table["GC"][o] else "  <-- GC differs from gasket"
            print(f"+0x{o:03x}  {table['GC'][o]:08x}  {table['ATHUB'][o]:08x}  {table['VCN'][o]:08x}"
                  f"   ({'-' if exp is None else f'{exp:08x}'}){mark}")
        vcn_rmask = table["VCN"][0x920]

        if mode == "--read":
            print(f"VCN read mask +0x920 = 0x{vcn_rmask:x}  (0x1ff => already open, lead closed; "
                  "0x101-like => PSP-only, run --program)")
            return 0
        if vcn_rmask == 0x1FF:
            print("VCN read mask already 0x1FF - firewall not the wall; no write made.")
            return 0

        for o, v in PROGRAM:
            wr(local(VCN + o), v, f"VCN +0x{o:03x} <- 0x{v:x}")
            print(f"VCN +0x{o:03x} <- 0x{v:08x}: done, readback 0x{rd(local(VCN + o), f'VCN +0x{o:03x} readback'):08x}")
        smu.smu_write32(0x17E1C, 0x8B08)

        for addr, name in VCN_REGS:
            v = rd(smnwin(addr), f"VCN SMN 0x{addr:05x} {name}")
            print(f"VCN SMN 0x{addr:05x} {name:18s} = 0x{v:08x}")
        print("RESULT: VCN register file readable from the SMU after programming its RSMU firewall. "
              "SMU alive:", smu.alive())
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
