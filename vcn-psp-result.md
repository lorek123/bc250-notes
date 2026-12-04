# BC-250 VCN / PSP Firmware — Cross-BIOS Analysis (2026-12-04)

## Outcome: no signed BC-250 BIOS changes the VCN picture

Every PSP-side input that gates VCN is **byte-identical** across all four
BC-250 images we hold (P2.00, P3.00 chipset-menu, live SPI dump of P3.00,
P5.00 "Robin5.00"). No official BIOS ships the VCN signing key, and none omits
the VCN lock writes. Flashing any of these signed BC-250 BIOSes cannot unlock VCN.

Builds on (and re-checks) `Shalasere/bc250-vcn-research` (which compared only
3.00 images against a Steam Deck BIOS) and MastaG's parked
`bc250-vcn.patch` / `bc250-vcn-fw` in `MastaG/linux-cachyos-bc250`.

---

## Where the "PSP won't accept the blob" problem actually sits

| Stage | Gate | Status |
|---|---|---|
| PSP accepts `LOAD_IP_FW` type 13 | TOS key DB needs a usage-6 key | **Missing in every BC-250 BIOS** (below). Transient injection with an interposer works (community, 09-11); a permanent KDB edit fails to POST because the outer RSA signature breaks. |
| Driver loads fw without PSP | `AMDGPU_FW_LOAD_DIRECT` path | **Works.** Shalasere `vcn_direct`, MastaG PS5 port: amdgpu fully initialises. |
| VCN block powers up | No stock SMU message wakes it; `CC_UVD_HARVESTING`=3; SEC_GASKET DF-ACL. (Shalasere's "PowerUpVcn 0x2A/0x2B → PREREQ" is a misreading: in this SMU, Q3 0x2A–0x2C are the gated *SMN read/write* messages, closed until the rw-r-r-0644 Q2-0x23 unlock clears guard word 0x7B3C.) | **Wall on stock firmware.** The first VCN MMIO read hangs (MastaG) or returns 0xFFFFFFFF (Shalasere). holde reports waking it via SMU pokes on some boards. |

Making PSP accept the blob persistently across reboots is not worth pursuing:
it needs an AMD-signed KDB, which no BIOS has. Even when PSP accepted it
(transient injection), the VCPU never ran. Direct-load already makes PSP
acceptance unnecessary.

---

## PSP directory across BIOS versions

Tool: `psptool` (pip), `-E -n` / `-X -n -u`. Code/config entries are
`verified, sha256_ok`; the key entries show `key_missing(FFC8)` (their root
key is fused on-die, not in the image), and APCB/APOB are unsigned.
Identity below is by sha256 of the extracted entry.

| Entry | 2.00 | 3.00 / dump | 5.00 |
|---|---|---|---|
| PSP_FW_TRUSTED_OS~0x2 | 0.1C.0.2 | same | **0.1C.0.3** |
| SMU_OFFCHIP_FW~0x8 / ~0x12 | 0.58.6.0 | same | **0.58.7.1** |
| DEBUG_UNLOCK~0x13 | 29.1C.0.1 | same | **29.1C.0.3** |
| DRIVER_ENTRIES~0x28 | 0.1C.0.2 | same | **0.1C.0.3** |
| ABL0–4 | 21.11.9.0 | **21.11.26.0** | **22.4.6.0** |
| **HARDWARE_IP_CONFIG~0x20** | 0.0.0.1 | identical bytes | identical bytes |
| **SEC_GASKET~0x24** | B.51.0.16 | identical bytes | identical bytes |
| **TOS_SECURITY_POLICY~0x45** | B.51.1.16 | identical bytes | identical bytes |
| **TOS_PUBLIC_KEY~0x51** (TOS KDB) | 1 | identical bytes | identical bytes |
| BL_PUBLIC_KEY~0x50, UMC_FW, FW_XHCI, SEC_DBG key | as listed | identical | identical |

### Key databases (`$KDB`)

- **TOS KDB** (TOS_PUBLIC_KEY): usages **10, 17, 44** only. No usage 6, so a
  VCN fw-type-13 load has no key to verify against. Same in all four images.
- **BL KDB** (BL_PUBLIC_KEY): usages 14, 32, 30, 42, 47, 31, 44, 35. No usage 6.
- The third `$KDB` hit (inside DRIVER_ENTRIES) is the magic constant in PSP
  code, not a key table.
- Steam Deck usage-6 key IDs (`c37290c3…`, `70ec3e2d…`): 0 hits in any image.

### SEC_GASKET~0x24

Reproduces Shalasere exactly: 926 (addr, value) tuples (842 unique) from entry
+0x1060. Low-SMN writes include `0x1f8a4=0xb`, `0x1f820=0x185103`,
`0x3e810=0`, and 12 × `0x3e814`. Identical in all four images, so this lock has shipped since
at least P2.00.

### HARDWARE_IP_CONFIG = IP discovery table (`IPDS`)

The UVD entry: hw_id 0x0C, VCN **2.0.3**, **harvest = 0**, bases
`0x7800 / 0x7E00 / 0x02403000`, and the `HARV` table is all zeros. The live
board agrees (`ip_discovery/die/0/UVD/0/harvest = 0x0`).

This resolves part of the contradiction in prior docs: "harvest=0" (09-06/09-14)
and `CC_UVD_HARVESTING`=3 (09-11, community live read; not re-read here because
VCN-aperture reads hang) are observations at different layers. The discovery
table tells the driver the block exists; the runtime register and the
SEC_GASKET writes are what gate it. The separate SMN `0x5d928` "UVD_DISABLE"
claim (09-30) is unproven; see below.

---

## Live board (P3.00, Bazzite, 7.2.15-ogc1.1)

| Read | Value |
|---|---|
| IP discovery UVD/0 | 2.0.3, harvest 0x0, bases 0x7800 0x7E00 0x02403000 |
| `/lib/firmware/amdgpu` | navi10/renoir/vangogh VCN fw present; no `vcn_2_0_3` / `ps5_vcn` |
| SMN 0x5d920 | 0x00000000 |
| SMN 0x5d924 | 0x00000007 |
| SMN 0x5d928 | **0x000010C6** (bit 1 set) |
| SMN 0x5d92c | 0x00000000 |
| SMN 0x5d930 / 0x5d93c | 0x000010C6 (mirrors) |

The reads used the host index pair 00:00.0 0xB8/0xBC, with the governor paused
and the index restored afterwards. All three passes were stable, and the board
stayed healthy (no kernel warnings).

**Matches Shalasere's board exactly** (`0x5d924=0x7`, `0x5d928=0x10C6` +
mirrors). This is two boards with the same value. What the value *means* is
**unproven**; see the next section.

### Is SMN 0x5d928 bit 1 "UVD_DISABLE"? Not provable with what we have

Attempted proof: find firmware that reads `0x5d928` and acts on a bit.

- **Source of the claim:** an unattributed tip in Shalasere's 09-30 notes. It
  borrows bit 1 from `CC_UVD_HARVESTING.UVD_DISABLE` in Linux
  `vcn_2_0_0_sh_mask.h`, a *different* register. No public header or kernel
  code we could find defines SMN `0x5d928` (GitHub code search: only BC-250
  community notes; AMD's fuse map is not public).
- **Contested:** uhthomas (community guide, 30/09) read the same `0x10c6` and
  says the three disable bits are **clear**. The guide also calls
  `CC_UVD_HARVESTING=3` a firmware-written latch, not an efuse mirror.
  `m2jgh8tg7r-bot/bc250-vcn-linux-research` (paused 2026-11-30) records it as
  "UNPROVEN, interpretations disagree".
- **No readable consumer:** every plaintext blob in all four images (TOS,
  DRIVER_ENTRIES, ABL0–4 decompressed, SMU cleartext, SEC_GASKET, IPDS) has
  zero references to `0x5d928/924/930/93c` or `0x5db24`. That covers literal
  constants (all blobs) and Thumb-2 MOVW/MOVT pairs (ARM blobs). The `0x5d000`
  literal hits are false positives: in ABL2 it is a PSP-SRAM pointer used by
  "Mem Phase 2 / UMC FW load to SRAM"; in the SMU it sits in a pool of what
  look like SMU-local pointers; one more is a misaligned match inside the
  `$PSP` directory header. Any
  real reader is in the on-die PSP boot ROM, the encrypted PSP_BL, or the
  encrypted SMU code, none of which we can read.
- **The value shape argues against a simple disable flag.** `0x10C6` sets
  bits 1, 2, 6, 7 and 12, and is stored three times. That looks like a
  redundantly stored multi-field config word. It is identical on two boards,
  while VCN health reportedly varies per board (holde: 4 of 9 power up). So
  it is more likely a SKU constant than a per-die VCN-defect flag.

**Decisive test (cheap, needs another board):** read `0x5d928` on a board
whose VCN is known to power up (holde's working units). If it also reads
`0x10C6`, bit 1 is not a VCN disable. A different value with bit 1 clear
would make the claim credible. `smn-fuse-read.sh` in this repo (host
0xB8/0xBC, governor paused, index restored) is safe to hand out.

---

## Corrections to prior work

- Steam Deck is **Van Gogh**, not Cyan Skillfish. It has a different SoC and
  PSP key chain, so "Deck lacks the SEC_GASKET writes" is not a same-silicon
  comparison. The correct same-silicon comparison is this one (BC-250 2.00 /
  3.00 / 5.00), and it shows no variation.
- See the harvest-layer note above.

## Community counter-evidence (not yet reproducible)

holde reports VCN H.264 encode **working** on some BC-250s (04/10/2026),
using an unpublished, self-signed closed AMD driver plus "a slightly tweaked
BIOS". It doesn't survive a reboot, and only about 4 of 9 boards' VCN blocks
power up at all. Dead blocks hang on any register read, which matches
MastaG's two boards. If that holds, the policy lock is passable from boot
firmware on healthy silicon, and some boards are also physically bad. So the
lock is *not* proven absolute, but no public, signed path exists either.

## PSP-side VCN accesses (offline, 2026-12-04)

Sources:
- `DRIVER_ENTRIES` 0.1C.0.3, load base `0xE00000` (header `+0x100`);
- the board's `SEC_GASKET`.

All PSP VCN register accesses are plain SMN writes through kernel syscall
`SVC 0x7C (addr, value, size)` (`FUN_000171a4`). It's the same SMN bus the SMU
uses.

| Where | Trigger | Writes |
|---|---|---|
| `SEC_GASKET~0x24` | every boot | `0x1F8A4 ← 0xB`, `0x1F820 ← 0x185103` (the only VCN pairs) |
| `FUN_0000ff9c` via `FUN_0000ffd8` | driver command `0xFFFF0005` (dispatcher `FUN_0000bc5c`, call at `0xC380`); internal PSP event, likely a boot stage, not proven | `0x0900C004 ← 1`, `0x1F8A4 ← 1`, `0x1F8C4/C8/CC/D0/D4 ← 0` (table at `0xE188D8`) |
| `FUN_0000e978`, fw type `0xD` | VCN firmware load: protected-region (TMR) setup | `0x1F820 ← 0x185103`, region config `0x37`/`0xC22` |
| `FUN_0000fbe8` case `0xD`, `FUN_0000d054` (save/restore) | VCN firmware load/restore | `0x0900C004 ← 1` |

**Reading:**

- On a stock boot the PSP's VCN register setup already runs: the gasket, and
  `C004 = 1`, which we read on the board. Only the firmware-load steps are
  skipped, because they're gated by the missing usage-6 key.
- So "PSP code exec, then replay what the PSP does" adds nothing by itself.
- PhishMaster's reported PSP-context success (`UVD_VERSION 0x0002001B`,
  `PGFSM_STATUS 0x00200000`, `POWER_STATUS 0x801`; secondhand, not reproduced)
  ran the **PGFSM power-up from PSP context**. If it's true, the PSP's SMN
  accesses reach VCN's always-on registers where the SMU's wedge (§5.10 of
  `vcn-smu-re.md`). That would be an initiator or timing difference.
- The plaintext trusted OS's `SVC 0x7C` handler is the next place to look for
  that difference.

## Boot access-control tables decoded (offline, 2026-12-04)

`SEC_GASKET` body = groups of `(id, count)` plus `(addr, value)` pairs:

| Group | Pairs | Content |
|---|---|---|
| `0x201` | 1230 | per-IP RSMU blocks, plus `0x1F8A4`/`0x1F820` and `0xD428–0xD454` |
| `0x203` | 31 | `0x0322xxxx` |
| `0x210` | 13 | `0x3E810/0x3E814` |
| `0x280` | 100 | |
| `0x281` | 31 | |

`TOS_SECURITY_POLICY` repeats `0x210`/`0x280`/`0x281`.

- **`0x3E810/0x3E814` are `GRBM_CAM_INDEX`/`GRBM_CAM_DATA`** (GC 10.1, base
  index 1, dword `0x5A04/0x5A05`). That's graphics' register-remap CAM. Each word
  is `REMAPADDR<<16 | ADDR` and maps user-mode aliases onto the real
  registers, e.g. `0xC240 VGT_ESGS_RING_SIZE_UMD → 0x2232 VGT_ESGS_RING_SIZE`
  and `0xC440 SPI_CONFIG_CNTL_REMAP → 0x2440`. **Unrelated to VCN.** The donor's
  `0x3E810 ← 6` is a CAM slot index. Prior labels ("VCN mailbox", "binds
  VCN_SEG0/1 to the fabric", "activates VCN domains") are wrong.
- **`0x0322011C+8k` / `0x03A2011C+8k`: SMN-level permission tables**, 25 slots
  of (permissions, `hi<<16 | lo` range in 64 KiB pages).
  - `0x322` gives `0x87FF` to `0x0000–0x00FF`, i.e. SMN `0x0–0xFFFFFF`,
    which includes VCN `0x1E000–0x21FFF`.
  - `0x3A2` slot 0 gives `0x87FF` to everything.
  - **The SMN layer doesn't single out VCN.**
- **Per-IP RSMU register firewall** (group `0x201`, 46 IPs, **never VCN
  `0x0900C`**). Inside a `+0x234 ← 0 … ← 1` commit:

  | Field | Meaning |
  |---|---|
  | `+0x910/+0x914` | default entry: `0x4BFFFF` plus `0x3FFFF` for big host-visible IPs, `0x1FFF` for small ones |
  | `+0x920` | read mask: `0x1FF` all; `0x107` for THM/CLK/SMUIO/NBIF; `0x101` for DFX/DBGU/DAP |
  | `+0x92C` | write mask: `0x2FF`/`0x207`/`0x201` |
  | `+0x930` | `0x36` |
  | `+0x934 + 0x24·n` | range entries: `lo`, `hi`, rmask, wmask, attr |
  | `+0xB80` | entry-enable bitmap: GC `0x7FF`, 11 ranges |

  - ATHUB, 272 and 274 get only the default entry (`0x1FF/0x2FF`, `B80 = 0`).
  - The masks behave like per-initiator bitmaps. Initiator 0 is presumably
    the PSP, since debug blocks are restricted to it.
- **The PSP driver's VCN load does not program it.** `FUN_00017338`'s "region
  config" is DF `0x1C880/0x1C884` (TMR DRAM protection, 23 slots).
- **Hypothesis:** VCN's RSMU firewall sits at a reset default that admits only
  initiator 0 (PSP). That would explain SMU/host hangs on VCN registers, and
  PhishMaster's PSP-context success.
- **`--read` run 1 (2026-12-04, dom6 up, same boot as the `+0x784` read):**
  - VCN `+0x004 = 1`;
  - GC `+0x234` read OK;
  - **GC `+0x90C` wedged the SMU.** The gasket writes `+0x90C` for only one IP.
  - Either `+0x90C` is unimplemented on GC, or the firewall region is
    SMU-inaccessible, which would mean PSP-only configuration.
  - Run 2 reads only gasket-written offsets, `+0x910` first.
- **`--read` run 2 (fresh boot, dom6 up):** **GC `+0x910` wedged the SMU** as
  well. The RSMU firewall region is not accessible to the SMU even on a live
  IP, so it can only be configured by the PSP (initiator 0, as SEC_GASKET
  does). **The SMU-side route to VCN is closed.** `--program` can't work and
  was not run.
- **Host → PSP software route, audited** (DRIVER_ENTRIES 0.1C.0.3, every
  `SVC 0x7C` site; `scratchpad/scripts/svcsites.py`):
  - Constant-address sites: VCN `C004`/`0x1F8A4`/`0x1F820`, GC `0x0900B808`,
    `B810`, `B240`, DF TMR `0x1C880`.
  - The only list-driven writer reachable from a host command is
    `FUN_0000a720`, in the `LOAD_IP_FW` handler `FUN_0000da94`. It runs for
    fw type `0x16` (`RLC_RESTORE_LIST_SRM_CNTL`) after `FUN_00016e74`'s
    hash + RSA check (`FUN_00009d60`). There's no type bypass;
    `FUN_00013630` is an empty stub.
  - `FUN_0000eda8`, `FUN_0000e074` and `FUN_0000676c`/`11108`/`10104` take
    PSP-internal data.
  - **No host-controlled SMN write exists in the PSP driver.**
- **Test:** `smu-vcn-rsmufw.py`.
  - `--read` dumps GC/ATHUB/VCN `+0x234…+0xB88`; GC must match the gasket,
    which validates the decoding.
  - `--program` applies the ATHUB template to VCN in a commit, then reads VCN
    registers via the SMU window.

## Status after the PSP pass (2026-12-04)

The best-supported model:

1. VCN's per-IP RSMU register firewall is never programmed, so it sits at its
   reset default.
2. Only the PSP can program it.
3. Nothing the host can send makes the PSP do it, short of a signed blob.

Everything else checked out or was ruled out:

- power: dom6, clocks;
- the RSMU commit and `+0x784`;
- the SMN tables;
- the GRBM CAM.

**Two explanations fit equally; one board can't separate them.**

1. A PSP-only firewall, the model above. It's inferred from the gasket and
   policy tables, not proven.
2. This board's VCN is dead or disabled. holde (only public working result,
   unpublished): "out of the 9 I have, only 4 have a block that even power
   up", and dead blocks "are so off that it will just hang if you look at the
   registers" (09/10/2026). thelamer disputes the rate.

Both predict hanging register reads. Everything that responds (RSMU block,
clocks) sits outside the VCN core.

**Discriminator:** the same safe sequence on a second board (dom6 power-up,
then an SMU-side read of `0x1F81C`, i.e. `smu-vcn-smn-read.py`). Until then,
PSP-exec work on this board risks being spent on a dead block.

Remaining routes need PSP-context code (APCB/ABL parser bug, glitching) or a
signed AMD blob that happens to contain the right writes.

## What's left (all outside software reach)

- PSP code execution (e.g. a weaponised APCB/ABL bug) to clear the policy
  from inside the fabric, or hardware voltage glitching (PSPReverse).
- A different-SKU signed image with the same PSP root key (Oberon/PS5 or 4700S
  kit) that lacks the lock. Unverified whether any exists or would be accepted.
- Direct-load driver code stays ready if any of the above lands.
