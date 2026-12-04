#!/usr/bin/env python3
"""BC-250 experiment: power VCN's domain the community way, then probe VCN's RSMU block.

Hypothesis: VCN's per-IP RSMU block (SMN 0x0900Cxxx) sits in VCN's power domain, so
every access wedges while the domain is off. Prior work read 0x0900C234 (=0) only
after powering dom6; all our probes so far left it off.

Steps (SMU liveness checked after each; stops at the first failure):
  1. fingerprint SMU 0.58.6.0 incl. the rpc hook site; unlock (rw-r-r-0644).
  2. install ONLY the rw-r-r-0644 rpc hook (stub at 0x12000, `j 0x12000` at 0x1BA6E,
     the msg-0x22 invalid-table error path) -- not the 8-core/metrics patches.
  3. rpc: FUN_00023b14(6, 1) (PLL 6 on), FUN_00023744(0x16/0x17/0x18) (VCN clock
     domains on) -- the community's proven VCN power-up (rpc_demo.py).
  4. restore the msg-0x28 pointer slot, GC sanity read, then VCN RSMU reads:
     0x0900C234 first (the one prior work read after dom6), then the rest, diffed vs GC.

No fabric/SMN writes. rpc hook and domain state last until a cold power cycle.
WRITE EXPERIMENT: SMU wedge (GPU dead) -> cold power cycle. Default prints the plan.
    sudo python3 smu-dom6-probe.py --i-am-at-the-power-button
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
               0x23B14: None,  # filled below from the image check (entry instr)
               0x17138: bytes.fromhex("08000009")}
HOOK_SITE, HOOK_ORIG, HOOK_NEW = 0x1BA6E, bytes.fromhex("ad02b2"), bytes.fromhex("8663d9")
RPC_BODY = bytes.fromhex(
    "52a12080551152d50152c580922500a2" "2501b22502c22503d22504e22505e009"
    "00c02000a2650682a05db08811c02000" "88082092908099a0c020006849a2a001"
    "c02000a906468b26")
RPC_ADDR = 0x12000
FN_PLL_POWER_SET, FN_CLK_DOMAIN_UNGATE = 0x23B14, 0x23744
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
            if want is None:
                continue
            if smu.smu_read(addr, len(want) // 4) != want:
                print(f"fingerprint 0x{addr:05x} MISMATCH - stopping (not SMU 0.58.6.0)")
                return 1
        if smu.smu_read(0x23B14)[0] != 0x36:
            print("FUN_00023b14 is not an entry instruction - stopping")
            return 1
        hook_now = smu.smu_read_bytes(HOOK_SITE, 3)
        body_now = smu.smu_read_bytes(RPC_ADDR, len(RPC_BODY))
        if hook_now not in (HOOK_ORIG, HOOK_NEW) or (body_now != RPC_BODY and any(body_now)):
            print(f"rpc sites unexpected (hook {hook_now.hex()}, body not zero/rpc) - stopping")
            return 1
        print("fingerprint OK (SMU 0.58.6.0); rpc sites as expected")

        rw_unlock.unlock(smu)
        alive_or_stop("unlock")
        if smu.smu_read(0x7B3C)[0] != 0:
            print("debug gate still locked - stopping")
            return 1

        if body_now != RPC_BODY:
            for off in range(0, len(RPC_BODY), 4):
                smu.smu_write32(RPC_ADDR + off, struct.unpack_from("<I", RPC_BODY, off)[0])
        if smu.smu_read_bytes(RPC_ADDR, len(RPC_BODY)) != RPC_BODY:
            print("rpc body verify FAILED - stopping (hook not installed)")
            return 1
        if hook_now != HOOK_NEW:
            smu.smu_write_bytes(HOOK_SITE, HOOK_NEW)
        if smu.smu_read_bytes(HOOK_SITE, 3) != HOOK_NEW:
            print("hook verify FAILED - stopping")
            return 1
        alive_or_stop("rpc install")
        print("rpc hook installed")

        for fn, args, name in [(FN_PLL_POWER_SET, (6, 1), "PLL6 on"),
                               (FN_CLK_DOMAIN_UNGATE, (0x16,), "clk dom 0x16"),
                               (FN_CLK_DOMAIN_UNGATE, (0x17,), "clk dom 0x17"),
                               (FN_CLK_DOMAIN_UNGATE, (0x18,), "clk dom 0x18")]:
            try:
                ret = smu.call(fn, *args)
            except SmuError as e:
                print(f"rpc {name}: FAILED ({e}) - stopping; cold power cycle needed")
                return 2
            print(f"rpc {name}: ret=0x{ret:x}")
            alive_or_stop(name)
        smu.smu_write32(0x17E1C, 0x8B08)

        gc = struct.unpack("<I", smu.smu_read(local(0x0900B004), 1))[0]
        alive_or_stop("GC sanity read")
        print(f"GC  0x0900b004 = 0x{gc:08x} (expect 0x1)")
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
        print("RESULT: with dom6 powered, VCN's RSMU block is reachable. SMU alive:", smu.alive())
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
