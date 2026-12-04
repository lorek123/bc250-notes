#!/usr/bin/env python3
"""Read-only probe of the BC-250 SMU config word (SMU-local 0x031ffe00+0x2e8).

Uses only the stock (ungated) transfer-engine SRAM read from Shalasere-era
rw-r-r-0644/bc250-smu-unlock (`Bc250Smu.smu_read`, Q2 msg 0xA sub 0x1F + 0x14),
the same path unlock.py uses *before* unlocking. NO exploit, NO SMN writes,
NO VCN (0x0900Cxxx) access. Governor is paused; the 00:00.0 0xB8 index is restored.

Run as root from a directory that contains the `bc250_smu` package:
    sudo python3 smu-cfgword-read.py
"""
import os
import struct
import subprocess
import sys

from bc250_smu import Bc250Smu

GOV = "cyan-skillfish-governor-smu.service"
CFG = 0x031FFE00 + 0x2E8  # read by FUN_00029cd4(bit) in SMU 0.58.6.0 (BIOS P3.00)

# Expected bytes from the offline SMU 0.58.6.0 image (SRAM = blob - 0x100).
FINGERPRINT = {
    0x29CD4: bytes.fromhex("36410031efb40012400c180088a1c020"),  # FUN_00029cd4
    0x010D0: bytes.fromhex("364100a1b6fe251901a1b3fec0200082"),  # FUN_000010d0
    0x17094: bytes.fromhex("00fe1f03"),                          # literal 0x031ffe00
}
BITS = {2: "skip msg 7/6 per-IP requests to 2nd core", 4: "direct SMN write (no 0xFE proxy)",
        5: "FUN_0001e0fc (undecoded)", 8: "skip DRAM table validation",
        9: "handler 0x251b4 early-OK", 13: "force check in 0x2a6c0", 15: "skip clock init 0x1b024"}


def main() -> int:
    if os.geteuid() != 0:
        print("run as root", file=sys.stderr)
        return 1
    was_active = subprocess.run(["systemctl", "is-active", "-q", GOV]).returncode == 0
    subprocess.run(["systemctl", "stop", GOV], check=False)
    cfg_path = "/sys/bus/pci/devices/0000:00:00.0/config"
    with open(cfg_path, "rb") as f:
        f.seek(0xB8)
        saved_idx = f.read(4)
    smu = None
    try:
        smu = Bc250Smu()
        if not smu.alive():
            print("SMU not answering the test message - stopping, nothing read")
            return 1
        for addr, want in FINGERPRINT.items():
            got = smu.smu_read(addr, len(want) // 4)
            ok = got == want
            print(f"fingerprint 0x{addr:05x}: {'OK' if ok else 'MISMATCH ' + got.hex()}")
            if not ok:
                print("SMU firmware differs from the analysed 0.58.6.0 image - stopping")
                return 1
        gate = smu.smu_read(0x7B3C)[0]
        print(f"debug gate byte 0x7B3C = 0x{gate:02x} ({'locked/stock' if gate else 'already unlocked'})")
        # MMIO sanity: the Q3 test message leaves arg+1 in the Q3 arg register
        # (SMN 0x03b10a88), which the SMU sees at local 0x03010a88 (its own mailbox table).
        smu.test_message(0x5EED0000)
        echo = struct.unpack("<I", smu.smu_read(0x03010A88, 1))[0]
        print(f"MMIO check: local 0x03010a88 = 0x{echo:08x} "
              f"({'OK, path reads live registers' if echo == 0x5EED0001 else 'UNEXPECTED, MMIO reads not trustworthy'})")
        word = struct.unpack("<I", smu.smu_read(CFG, 1))[0]
        print(f"CONFIG WORD (SMU-local 0x{CFG:08x}) = 0x{word:08x}")
        for b, meaning in BITS.items():
            print(f"  bit {b:2d} = {(word >> b) & 1}   {meaning}")
        # Outbound (second-core) mailbox used by FUN_000010d0: base 0x01210600,
        # args +0x100/+0x104, cmd/status +0x118 (bit31 = done/idle, cmd in bits 16-23),
        # SRAM 0x7AD4 = "send in progress" flag. Same register class the SMU reads itself.
        a0, a1 = struct.unpack("<II", smu.smu_read(0x01210700, 2))
        st = struct.unpack("<I", smu.smu_read(0x01210718, 1))[0]
        pend = smu.smu_read(0x7AD4, 1)[0]
        print(f"2nd-core mailbox: arg0=0x{a0:08x} arg1=0x{a1:08x} status=0x{st:08x} "
              f"(bit31={st >> 31}, cmd=0x{(st >> 16) & 0xff:02x}, low16=0x{st & 0xffff:04x}) pending_flag={pend}")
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
        print(f"index restored to 0x{struct.unpack('<I', saved_idx)[0]:08x}; governor was_active={int(was_active)}")


if __name__ == "__main__":
    sys.exit(main())
