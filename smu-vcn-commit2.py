#!/usr/bin/env python3
"""BC-250 experiment: with dom6 up, commit VCN's RSMU +0x234 like SEC_GASKET does for GC.

Finding (vcn-smu-re.md §5.8): with dom6 powered, VCN's RSMU block matches a live IP (GC)
in every register except +0x234 (VCN 0, GC 1). SEC_GASKET writes +0x234 = 1,0,1 to every
reachable IP and never to VCN. One variable: write 0x0900C234 <- 1,0,1, then compare VCN
MMIO (host debugfs amdgpu_regs) before and after.

Steps (SMU liveness checked after each; stops at the first failure):
  1. fingerprint; unlock (no-op if already unlocked this boot).
  2. if the rpc hook is not installed this boot: install it and power dom6
     (FUN_00023b14(6,1), FUN_00023744(0x16..0x18)); else dom6 is already up from this boot.
  3. RSMU read 0x0900C234 (expect 0) and VCN MMIO baseline.
  4. SMU-local stores 0x0900C234 <- 1, 0, 1 (msg 0x28/0x29); restore 0x17E1C.
  5. RSMU readback of 0x0900C234 + 0x004/0x008, then VCN MMIO again.

WRITE EXPERIMENT: SMU wedge -> cold power cycle; a host MMIO read of an isolated VCN
can hang the whole machine (it did before dom6 in July; returned all-ones with dom6 up).
    sudo python3 smu-vcn-commit2.py --i-am-at-the-power-button
"""
import glob
import os
import struct
import subprocess
import sys

from bc250_smu import Bc250Smu
from bc250_smu.errors import SmuError
import unlock as rw_unlock

GOV = "cyan-skillfish-governor-smu.service"
HOOK_SITE, HOOK_NEW = 0x1BA6E, bytes.fromhex("8663d9")
RPC_ADDR = 0x12000
RPC_BODY = bytes.fromhex(
    "52a12080551152d50152c580922500a2" "2501b22502c22503d22504e22505e009"
    "00c02000a2650682a05db08811c02000" "88082092908099a0c020006849a2a001"
    "c02000a906468b26")
FINGERPRINT = {0x29CD4: bytes.fromhex("36410031efb40012400c180088a1c020"),
               0x27CD8: bytes.fromhex("364100ad02e531d9914fc08d0aad0298"),
               0x17138: bytes.fromhex("08000009")}
# byte offsets in the GPU MMIO BAR (VCN 2.0 discovery bases 0x7800/0x7E00, audited list)
MMIO = [(0x1F800, "UVD_PGFSM_CONFIG"), (0x1F804, "UVD_PGFSM_STATUS"), (0x20F24, "UVD_VERSION")]
COMMIT = [1, 0, 1]


def local(smn):
    return 0x01000000 + (smn & 0xFFFFF)


def regs_path():
    for d in sorted(glob.glob("/sys/kernel/debug/dri/*")):
        try:
            if "amdgpu" in open(os.path.join(d, "name")).read() and os.path.exists(d + "/amdgpu_regs"):
                return d + "/amdgpu_regs"
        except OSError:
            pass
    return None


def mmio_read(path, off):
    fd = os.open(path, os.O_RDONLY)
    try:
        return struct.unpack("<I", os.pread(fd, 4, off))[0]
    finally:
        os.close(fd)


def main() -> int:
    if os.geteuid() != 0:
        print("run as root", file=sys.stderr)
        return 1
    if "--i-am-at-the-power-button" not in sys.argv:
        print(__doc__)
        return 0
    sys.stdout.reconfigure(line_buffering=True)
    rp = regs_path()
    if rp is None:
        print("no amdgpu debugfs amdgpu_regs found - stopping")
        return 1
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

    def rsmu(off):
        v = struct.unpack("<I", smu.smu_read(local(0x0900C000 + off), 1))[0]
        alive_or_stop(f"RSMU read +0x{off:03x}")
        return v

    def mmio_snapshot(tag):
        for off, name in MMIO:
            print(f"  [{tag}] {name:18s} @0x{off:05x} = 0x{mmio_read(rp, off):08x}")

    try:
        smu = Bc250Smu()
        alive_or_stop("start")
        for addr, want in FINGERPRINT.items():
            if smu.smu_read(addr, len(want) // 4) != want:
                print(f"fingerprint 0x{addr:05x} MISMATCH - stopping (not SMU 0.58.6.0)")
                return 1
        print(f"fingerprint OK; regs file {rp}")
        rw_unlock.unlock(smu)
        alive_or_stop("unlock")

        if smu.smu_read_bytes(HOOK_SITE, 3) == HOOK_NEW and smu.smu_read_bytes(RPC_ADDR, len(RPC_BODY)) == RPC_BODY:
            print("rpc hook present -> same boot as the dom6 power-up; not repeating it")
        else:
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

        print(f"VCN RSMU +0x234 before = 0x{rsmu(0x234):08x} (+0x004 0x{rsmu(0x004):x}, +0x008 0x{rsmu(0x008):x})")
        mmio_snapshot("before")

        for i, v in enumerate(COMMIT):
            try:
                smu.smu_write32(local(0x0900C234), v)
            except SmuError as e:
                print(f"store #{i} 0x0900C234 <- {v}: FAILED ({e}) - stopping; cold power cycle needed")
                return 2
            alive_or_stop(f"store #{i}")
            print(f"store 0x0900C234 <- {v}: done, readback 0x{rsmu(0x234):08x}")
        smu.smu_write32(0x17E1C, 0x8B08)

        print(f"VCN RSMU after: +0x234 0x{rsmu(0x234):08x}, +0x004 0x{rsmu(0x004):x}, +0x008 0x{rsmu(0x008):x}")
        mmio_snapshot("after")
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
