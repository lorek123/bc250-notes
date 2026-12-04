# BC-250 VCN wake — offline SMU reverse engineering (started 2026-12-04)

Goal: rediscover the SMU-side VCN wake sequence holde/Angablade used (unpublished),
offline first, before any board experiment. Companion to `vcn-psp-result.md`.

All addresses below are **SMU SRAM addresses**: SRAM = blob offset − 0x100, because
the PSP entry has a 0x100-byte header. That's verified by rw-r-r-0644's boot-value
fixups (`0x17E1C = 0x8B08`), by daveconde's msg-0x61 slot (`0x776c`), and by
Shalasere's function addresses all landing on `entry` instructions.

## Verdict (2026-12-04)

**VCN on BC-250 can't be woken from the SMU or host side on stock firmware.**
With PLL 6 and VCN clocks on, VCN's RSMU block committed, and `+0x784` bit 0 = 0,
BC-250's VCN RSMU state matches GC and everything Van Gogh's `PowerUpVcn` sets
up (§5b). VCN's own register file still wedges the SMU (§5.10). On VG that state
is enough for the host driver to reach VCN, so the remaining isolation is below
the SMU, and `CC_UVD_HARVESTING = 3` per the PSP-side read points to a
fuse/PSP-level disable. Only PSP-context execution remains as a software route.
Follow-up (`vcn-psp-result.md`, "Status after the PSP pass"): the VCN RSMU
firewall is PSP-only, and no host command reaches an arbitrary PSP SMN write.
A dead VCN on this particular board (holde: ~4 of 9 boards power up) fits the
data equally well and can't be excluded without a second board.

## Summary (2026-12-04)

The wall is at the VCN core, and only the PSP reaches it. Measured on the
user's board (P3.00, SMU 0.58.6.0), with each step approved:

| Layer | State | Evidence |
|---|---|---|
| SMU firmware | plaintext Xtensa; VCN clock code and two VCN clock handlers present but unregistered | §1–4 |
| SMU config word `0x032000e8` | `0`, no bypass bits; the second core is alive and answers | §5.4 |
| VCN RSMU block `0x0900C000` | unreachable with dom6 off; with PLL 6 + clocks 0x16–0x18 on it reads like GC except `+0x234`; commit `1,0,1` latches | §5.8–5.9 |
| Fabric window `0x03A2011C/24/28` (donor values) | does not open the RSMU path (that was dom6) | §5.7 |
| VCN register file, SMN `0x1E000`/`0x1F800` | all-ones from the host; SMU-side read of `0x1F81C` **wedges** even after all of the above | §5.10 |
| VG `PowerUpVcn` diff: VCN RSMU `+0x784` bit 0 | already 0 on BC-250, same as GC | §5b |

Board scripts (`smu-*.py`) run as root from a directory holding rw-r-r-0644's
`bc250-smu-unlock` `bc250_smu/` package and `unlock.py` (BIOS P3.00 only).
Each checks the SMU 0.58.6.0 fingerprint first. Write steps need
`--i-am-at-the-power-button`.

Corrections to prior work:

- Q3 msg 0x98 writes a fixed `0xFF`.
- `FUN_0001dd74` is teardown, not release.
- "dom6 up" means PLL 6 (clocks), not the VCN power island.
- SEC_GASKET's "NBIO" `0x1F820`/`0x1F8A4` are VCN-private registers.

## 0. Overlap with prior work (read first)

`bc250-vcn-psp-findings` (cloned in the scratchpad, `research/memory/`) got
much of this before I did, including board tests on a board with the SMU unlock.
What it already established:

- **0x0900C234 is the VCN gasket-bank commit.** Applying the full 59-write donor
  gasket at runtime latched (commit = 1), **yet VCN MMIO still read all-ones**.
  The donor NBIF/IOHC/DF dataplane writes on top made no difference.
  So "PSP leaves `+0x234` closed" is not the missing piece.
- **SMU-side power works.** Manual dom6 power-up plus clock slots 0x16–0x18 via
  msg 0x61 are acknowledged. The island still reads all-ones, and that state
  re-arms at every cold boot.
- **No VCN DPM feature bit or `PowerUpVcn` message** exists in SMU 11.8.
  Msg 0x3C was a dead end; bit 17 is MGCG and wedges.
- **`FUN_0001dd74`** (the dead 29-entry `+0x230` clear) is found, unwired, and
  untested.
- **The `0x10D0` mailbox goes to a second SMU core, not the PSP.** The msg-0xFE
  proxy for SMN `0x5B000–0x5B7FF` is decoded. The receiver's code is absent:
  type 0x12 `SMU_OFF_CHIP_FW_2` is a near-empty stub (87 non-zero bytes in our
  3.00 image).
- **Remaining suspects (theirs):** island ISO/reset held outside the dom6
  sequencer; an unmapped firmware message; PSP-side isolation beyond the gasket.

**New in this note:** the SMU's own per-IP quiesce/restore sequence for UVD,
with its register order and values, and where it is triggered (§5, §5.1). It
is a concrete candidate for their "ISO/reset outside dom6". They had not mapped
`FUN_0001fcc0`/`FUN_0001fd60`, the island list `0x151e0`, or the IRQ handler
`0x1f4d8`.

## 1. The SMU firmware is NOT encrypted

The June "AES-encrypted" verdict in `bc250-smu-reverse-plan.md` came from loading
the blob as ARM. The SMU is Xtensa. Loaded as `Xtensa:LE:32:default` with the
header stripped, it is all plaintext code: **1280 functions** in Ghidra 12.1.3
(SMU 0.58.6.0 = the P3.00 board's 88.6.0).

- Ghidra project: `~/bc250/ghidra/smu-xtensa/bcsmu_sram.gpr`
- Exports: `smu/ghidra-xtensa/bc_smu_0586_sram.bin_{decompiled.c,functions.json,calls.json}`
- Ghidra mis-sizes many functions: it marks `FUN_00000ffc` (get message arg) as
  non-returning and truncates. Use Capstone ≥ 6 (Xtensa) for real disassembly:
  `smu/ghidra-xtensa/scripts/xdis.py <sram.bin> <lo> <hi>`.

## 2. Dispatch tables (static, in .data)

Entries are 8 bytes, `(flags, handler)`, with handler pointing at an `entry`
instruction. Bases were solved against rw-r-r-0644's named messages:

| Queue | Table base | Fit | Confidence |
|---|---|---|---|
| Q0 | 0x7068 | 35/35 named msgs | good |
| Q3 | 0x7460 | 100/100 named msgs; msg 0x61 slot = `0x776c` (matches daveconde) | high |
| Q1/Q2/Q4 | 0x7040 / 0x72d0 / 0x72e0 | ≤13 named msgs, tables overlap | **low**, re-derive from dispatcher code |

Handler helpers: `0xffc`/`0x1000` = get message argument, `0xfa8` = set status
(1 = OK, 0xFF = reject). Full map: `smu/ghidra-xtensa/dispatch-map.json`.

## 3. VCN clock control

- PLL descriptors (stride 0x48, `*(0x17434)`); **PLL 6 = SMN 0x6d000 block**.
- `FUN_00023b14(pll, on)`: PLL power state machine. It writes through
  `FUN_000233e8` (SMN write) and **busy-waits on status bits with no timeout**.
  That's why cold-calling it on a non-responding PLL wedges the SMU, as seen in
  Shalasere's `d=8` and `(0,0)` wedges.
- `FUN_0002362c(domain, level)`: clock-domain enable. It powers the domain's
  PLL if off, then sets the DFS divider. `FUN_00023744(domain)` calls it with the
  domain's default level.
- **VCN clock domains = 0x16, 0x17, 0x18** (all on PLL 6). The sibling group
  0x13/0x14/0x15 on PLL 5 is another engine (JPEG? unconfirmed).

## 4. The VCN code is present but unregistered (dead)

There are no `call` instructions to these functions and no stored pointers to
them anywhere in the image:

| Function | What it does |
|---|---|
| `0x24764` | VCN clocks off: gate domains 0x16/0x17/0x18, PLL 6 off |
| `0x24748` | Same for domains 0x13–0x15 / PLL 5 |
| `0x246a8` | PLL 7 on (its off counterpart `0x246c8` *is* live) |
| `0x23744` | Domain enable with defaults (no callers) |
| **`0x24780`** | **Orphaned message handler**: validate arg (sel<2, val<4), configure **domain 0x17**, status 1/0xFF |
| **`0x247b4`** | **Orphaned message handler**: same for **domain 0x16** |

In total, 123 handler-shaped functions are registered and **20 are orphaned**
(`smu/ghidra-xtensa/orphan-handlers.json`). No live message reaches VCN's
domains: every live call into the clock-domain code hardcodes another domain
(0xe, 0xf, 0x11, 0x19, or the SoC domain from a fixed struct).

**Interpretation:** the VCN clock/DPM messages were compiled in but removed from
the dispatch tables. That fits "VCN stripped in firmware" (holde, 23/10). It also
means they can be re-exposed by writing a handler pointer into a table slot
(daveconde's msg-0x61 technique), with no new code needed. But clocks alone are
**not sufficient**: Shalasere ran the equivalent clock-up via rpc and VCN
registers stayed dead. The missing piece is the power island or reset.

## 5. VCN's per-IP controller: the SMU's own bring-up includes UVD

The SMU drives every IP block through a per-IP controller at SMN
`0x0900_0000 + hw_id·0x1000` (UVD = hw_id 12, so `0x0900_C000`).

**Primitives.** A per-IP bring-up routine, `FUN_0001fcc0`, walks a list of
`(hw_id, instance, flags)` triples. For each block it:

- sends a mailbox request (msg 7);
- clears three mask registers at `+0x1e4/+0x1e8/+0x1ec`;
- writes `+0x220`;
- then acts on the flags:
  - flag 1: `+0x008` fields, then clear bits 0–1 at `+0x008` (`FUN_0001bf58`);
  - flag 2: **clear bit 0 at `+0x004`** (`FUN_0001bf84`);
  - flag 4: `+0x180`.

The finalize routine, `FUN_0001fd60`, polls `+0x7bc`/`+0x78c` until zero, with
no timeout. It then sets the bits back and restores the masks.

**The list.** The list the SMU itself uses, at `0x151e0`, is
`ATHUB, DCO, GC, **UVD**, HDP, OSSSYS`. The UVD entry has flags 3, so it gets the
`+0x008` and `+0x004` writes. Its sibling list, `0x151b0`, adds DCI.

**Who runs it.**

- `FUN_0001facc` runs the list when request bit 4 is set.
- It is called from `FUN_0001f4d8`. That is an **interrupt handler**,
  registered twice in the vector table at `0x8820`/`0x8834`. It reads request
  words at SMN-local `0x1f37e00+0x240/0x244/0x248`.
- Bits 0–3 dispatch through the function-pointer arrays at
  `0x15204/0x15208/0x1500c/0x15210`. (Earlier I read
  `0x15200–0x15260` as lists; they are pointer arrays.)
- The orphan `0x2003c` is a message-handler wrapper around the same
  sequence (6 entries, plus `FUN_0001ff18`/`FUN_0001fe98`).

**Inverse pair.** `fcc0` (quiesce) and `fd60` (restore) undo each other.
Per-IP register end state after `fd60` with UVD flags 3:

| Register | `fcc0` (quiesce) | `fd60` (restore, operating state) |
|---|---|---|
| `0x0900C1E4/1E8/1EC` | masks cleared | masks restored from IP state |
| `0x0900C008` | bits 2–3 = 1, bits 5–6 = 1, bits 0–1 = 0 | bits 2–3 = 0, **bits 0–1 = 01**, bits 5–6 = 0 |
| `0x0900C004` | **bit 0 = 0** | **bit 0 = 1** |
| poll | — | `0x0900C7BC` = 0 before the `+0x008` bits 2–3 write; `0x0900C78C` = 0 after it (no timeout) |
| `0x0900C180` | flag 4 only, not UVD | not UVD |

In `0x1facc`, a pulse at SMU-local `0x221ee00+0x204` sits between the two, plus
`FUN_0001db30`. So this is a quiesce → reset → restore wrapper, probably around
a GFX-island reset.

Cross-check: prior work found the PSP t28 body writes `1` to `0x0900C004` (their
"release" table). That matches `fd60`'s operating state of bit 0 = 1.

**So** VCN's per-IP bring-up is not stripped. It sits inside a whole-island
power-up shared with GFX. That island path looks like an RLC/power-request
interrupt (GFXOFF or BACO exit?). That's **unconfirmed**, and so is whether it
ever fires on a running board.

**PSP side, a correlation, not a proof.** SEC_GASKET writes `+0x234 = 1,0,1` to
the per-IP controller of 28 blocks, including GC, ATHUB, DCO, HDP, DCI and
CLKB. **It never writes UVD's (`0x0900_C234`).** Other blocks that get no
`+0x234` write either:

- some have long custom sequences (SMUIO, MMHUB, OSSSYS);
- some get nothing at all (MP1, PWR, AUDIO, XDMA, SDMA0).

Prior work saw that touching `0x0900_C004`, the register flag 2 clears, wedges
the SMU. Together these pointed to `0x0900_C234` as a candidate per-IP
enable bit that PSP leaves closed for VCN. **Superseded (§0):** prior work
identified it as the gasket-bank commit, committed it to 1 at runtime, and VCN
stayed all-ones.

### 5.1 Every SMU path into a per-IP controller (complete list)

I enumerated all callers of the per-IP primitives (`0x1bf58…0x1c13c`) and all
users of the per-IP base constants. Only three paths exist:

| Path | Touches UVD? | Live? |
|---|---|---|
| Island list `0x151e0`/`0x151b0`, via `0x1fa70/0x1fa9c/0x1faac/0x1fabc/0x1facc` | yes (flags 3) | only `0x1facc`, from IRQ `0x1f4d8`, request bit 4 |
| Orphan handler `0x2003c` (same list, plus extra steps) | yes | no |
| `FUN_0001dd74`: loop over 29 IPs at `0x150b0`, writing `0` to `+0x230` | yes (`0x0900_C230`) | **no**: no call, jump or pointer |

The `+0x0e0` helpers `0x1bfdc`/`0x1c09c` have no callers. **No path targets
UVD alone.** `+0x230` is next to the `+0x234` that SEC_GASKET writes, but the
SMU never touches `+0x234`.

### 5.2 The SMU asks another processor before touching a block

`FUN_000010d0(msg, args[2])` is an *outbound* mailbox at SMU-local
`0x01210600`:

- `+0x100`/`+0x104` = args, `+0x118` = command in bits 16–23;
- done when bit 31 sets;
- returns `-1` only if the mailbox is busy, and callers retry on that.

Its uses:

| msg | Sent by | Args |
|---|---|---|
| **7** | per-IP bring-up (`FUN_0001b460`), before touching each block | `(hw_id, instance)` |
| **6** | per-IP finalize (`FUN_0001b474`) | `(hw_id, instance)` |
| 8 | GC only (`FUN_0001b4f8(0xb, inst, 1)`) | |
| 0x19, 0xfd, 0xfe, 0xff | other places (0xff carries a `+0x244` value: error report?) | |

Messages 7 and 6 are skipped when bit 2 of SMU-local `0x031ffe00+0x2e8` is set
(`FUN_00029cd4(2)`).

**Correction:** this mailbox goes to a second SMU core, not the PSP (prior work
D-R1). Its firmware, type 0x12, is a near-empty stub on BC-250. **Risk:**
`FUN_000010d0` waits for completion with no timeout. If nothing services
msg 7/6 on this board, then calling `FUN_0001fcc0`/`FUN_0001fd60` while config
bit 2 is clear would hang the SMU at the first mailbox send.

**Not confirmed:**

- Nothing tells us which processor `0x01210600` reaches.
- No readable PSP blob references `0x0900xxxx`, as a literal or as a
  Thumb/ARM MOVW+MOVT pair. Checked TOS, DRIVER_ENTRIES, DEBUG_UNLOCK and ABL0–4.
- The PSP handler for these messages is probably in encrypted PSP code.

The response status is ignored (only busy is retried). So a refusal by itself
would not hang the SMU. The hang would come later, from the no-timeout polls of
`+0x7bc`/`+0x78c` in `FUN_0001fd60`, or from the access itself.

### 5.3 SMN write proxy and the config word

**The SMN write helper proxies a protected range.** `FUN_000233e8(addr, val)`
is the SMU's SMN write helper:

- if bit 4 of the config word below is set, it writes directly;
- otherwise, for `0x5b000 < addr <= 0x5b7ff`, it does not write. It forwards
  `(addr, val)` through the same outbound mailbox as **msg 0xfe**
  (`FUN_0001b514`).

Prior work decoded this as the second-core proxy window. What lives at SMN
`0x5b000–0x5b7ff` is unknown.

**Host mailbox mapping, for reference.** The SMU sees its host mailbox
(Q0–Q4 at `PTR 0x7000`) at local `0x03010aXX` = SMN `0x03b10aXX`.

**The config word** is SMU-local `0x031ffe00+0x2e8`, read through
`FUN_00029cd4(bit)`:

- The SMU **never writes it**; I checked every user of the base literal. So
  something outside the SMU sets it at boot (PSP or a hardware strap).
- Bits used:
  - **2**: skip the msg 7/6 per-IP requests;
  - **4**: write SMN directly with no PSP proxy;
  - **8**: skip validating a 0x49c-byte table copied in from DRAM
    (`FUN_0001bbbc`);
  - **9**: a handler (`FUN_000251b4`/`0x2522c`) returns OK immediately;
  - **0xd**: forces a check in `FUN_0002a6c0` to true;
  - **0xf**: skips a clock-register init in `FUN_0001b024`;
  - **5**: used in `FUN_0001e0fc`, not decoded.
- So this looks like a **debug/bypass word**. That fits PSP or DEBUG_UNLOCK
  setting it at boot.
- Bits 2 and 4 together look like "no second core / do it locally".
- Reading it needs either the SMU unlock (SRAM/SMN read messages) or knowing
  its SMN alias, which I haven't derived.

### 5.4 Live read of the config word (2026-12-04, user's board, P3.00)

`smu-cfgword-read.py` used the stock transfer-engine SRAM read: no unlock, no
writes, governor paused.

- Fingerprint words at `0x29cd4`, `0x10d0` and `0x17094` match the analysed
  0.58.6.0 image, so the offsets are right for this board.
- Debug gate `0x7B3C = 0x01`: stock and locked.
- **Config word `0x032000e8` = `0x00000000`.** Every bypass bit is clear:
  - bit 2 = 0, so per-IP bring-up/restore sends msg 7/6 to the second core;
  - bit 4 = 0, so SMN writes to `0x5b000–0x5b7ff` go through the msg-0xFE
    proxy.
- SMU alive afterwards; index restored; governor restarted.

**MMIO validated.** A second run had the Q3 test message leave `0x5EED0001`
in the Q3 arg register. Read back through the same path at SMU-local
`0x03010a88`, it returned `0x5eed0001`. So the stock transfer-engine read
returns live SMU-local MMIO, not just SRAM, and needs no unlock. The zero
config word is real.

**The second core is alive (third run).** Its mailbox at SMU-local
`0x01210700/704/718` read:

- `arg0=0x0005b22c`, `arg1=0x00000020`: the last request was a msg-0xFE
  proxied SMN write (`0x5b22c ← 0x20`, inside the `0x5b000–0x5b7ff` window);
- `status=0x80000000`: bit 31 = done, with the command cleared;
- pending flag 0.

The sender waits for bit 31 with no timeout, and the SMU is alive. So the
receiver serviced a request since boot, even though type 0x12 is a near-empty
stub in SPI; its code must come from elsewhere (ROM?). So msg 7/6 would be
answered, not hang. What it answers for UVD is unknown, and the SMU ignores the
status anyway.

**Earlier consequence (now softened):** do not call `FUN_0001fcc0`/`FUN_0001fd60` (or `0x1facc`/
`0x2003c`) on this board. They would send msg 7 to the second core and wait
forever if nothing answers. A test has to apply `fd60`'s UVD end state by
direct writes (§6 step 4), skipping msg 7/6.

### 5.5 What the community already tried on `0x0900C004`, and what is untested

`0x0900_0000 + hw_id·0x1000` are the per-IP **RSMU** blocks. Per the
prior-work Discord digest (firmware-audit.md, 2026-09-23 section):

- `0x0900C004` = `RSMU_COLD_RESETB_VCN`. On a working part the PSP writes 1
  during the VCN firmware load. That load is rejected on BC-250, so the reset
  is never released.
- rxl8819516 set `0x0900C004 = 1` via the SMU and replayed the PSP's
  5-entry table. VCN MMIO stayed all-ones.
- phish32786: the PSP reads `C004 = 1` fine, but a VCN PGFSM read hangs.

**Untested, per the records:** the rest of the SMU's own per-IP restore for
UVD:

- `0x0900C008` bits 0–1 → 01, bits 2–3 and 5–6 → 0;
- the masks at `+0x1E4/1E8/1EC`;
- the `fd60` handshake polls `+0x7BC/+0x78C`.

The first step is to read these on GC (live), which gives the operating
reference, then on VCN. That's `smu-rsmu-read.py` (read-only, stock SMU;
`--vcn` adds the VCN reads in risk order).

**GC reference, read on the user's board (2026-12-04).** Stock SMU, no
writes, SMU alive throughout. This confirms the SMU-local window `0x0100_0000`
reaches the RSMU bank at SMN `0x0900_0000`.

| GC reg | Value | Note |
|---|---|---|
| `0x0900B234` | `0x1` | as SEC_GASKET left it |
| `0x0900B004` | `0x1` | COLD_RESETB released |
| `0x0900B008` | `0x1` | bits 0–1 = 01, others 0: **exactly `fd60`'s operating state** |
| `0x0900B1E4/1E8/1EC` | `0` | |
| `0x0900B220` | `0` | |
| `0x0900B230` | `0x7FF` | non-zero on a live block, so `FUN_0001dd74` (writes 0) is *not* a bring-up step; more likely teardown |
| `0x0900B180` | `0` | |
| `0x0900B7BC/78C` | `0` | handshake idle |

So a live IP's RSMU sits at `004=1, 008=1, 230=0x7FF`.

**VCN read (`--vcn`, user-approved, 2026-12-04): the first read wedged the
SMU.** The GC reads all passed again. Then the SMU-CPU load of `0x0900C004`
(local `0x0100C004`) never returned: Q2 msg 0xA timed out, the GPU was dead,
and the host stayed up. A cold power cycle is needed.

- **On stock, VCN's RSMU block does not answer the SMU at all.** It's not just
  powered-down VCN logic: the per-IP controller itself is unreachable through
  the same window that serves GC.
- This fits prior work's lock 1, where the bank is not decoded until the gasket
  bank records are programmed and committed, and the PSP reading `C004` fine
  after that.
- **It also means the SMU's own island path would wedge on stock** if request
  bit 4 ever fired with UVD in the list. So it never fires in normal operation.
- **Any SMU-side restore of `C008` etc. therefore has to come after**
  making the bank reachable (msg-0x98 donor records + `0x0900C234` commit, as
  in prior work). Only then can `C004/C008/1E4–1EC/230/7BC/78C` be compared
  with GC.

### 5.6 Transports, and the `+0x234` commit hypothesis revisited

- **Q3 msg 0x98** (`0x280e0`, ungated) is not a general writer:
  - arg ≠ 0: SMN windowed write of **fixed `0xFF`** to `arg` (`FUN_00002a74(0, arg, 0xff, 2)`), then a readback (`FUN_000029f8`);
  - arg = 0: prints.

  It cannot program arbitrary bank values in 0.58.6.0.
- **Q3 msg 0x28/0x29** (gated by `0x7B3C`): 0x28 stores the pointer in SRAM
  `0x17E1C` (boot value `0x8B08`); 0x29 does `*ptr = value`, a plain SMU-CPU
  store with `memw`. After the unlock this reaches the RSMU window
  `0x0100xxxx`, the same instruction class as the SMU's own per-IP primitives.
- **Revisited:** GC's block is readable with `+0x234 = 1`, written `1,0,1` by
  SEC_GASKET. VCN's block hangs on its first read and never gets a `+0x234`
  write. Prior work could read the VCN bank after a commit. So `+0x234` looks
  like the per-IP **access commit**. It's not sufficient for VCN MMIO, as prior
  work showed, but it's a prerequisite for touching VCN's RSMU at all.
- **Prepared experiment, `smu-vcn-commit.py` (needs approval):** unlock, then
  `0x0100C234 ← 1,0,1` via 0x28/0x29, restore `0x17E1C`, then read VCN's RSMU
  set and diff it against GC. A readable block with `C008 ≠ 1` (or
  `C004 ≠ 1`, or `C230 ≠ 0x7FF`) would name the held state for the next
  experiment.

**Result (2026-12-04, user-approved run).** The unlock succeeded (P=0x0797C,
N=105, fixups applied, SMU alive). Then **the first store `0x0100C234 ← 1`
wedged the SMU** (Q3 msg 0x29 timeout). A cold power cycle is needed.

So on stock, VCN's RSMU block is unreachable from the SMU CPU for **both reads
and writes**, through the same window that serves GC. The `+0x234` commit is
not the first gate. The path *to* the block is closed upstream.

**Upstream candidates (SEC_GASKET, identical in all four BIOS images):**

- fabric/IOHC address-range firewall `0x03A2011C = 0x87FF` (records 672, 842);
- `0x03A20118/114 = 0x22222222`;
- `0x03A20120 = 0xFFFF0000`;
- mirror set `0x0322011C…0x032201D4`, with values `0x8000/0x80FF`,
  `0x8707/0x87FF`, `0x81FF` and base/limit pairs.

Prior work claims bit 12 of `0x03A2011C` exposes the VCN bank. That's
unverified; `0x87FF` doesn't even have bit 11 set, and GC (hw_id 11) is
reachable. Changing these alters fabric routing for every master. The failure
mode could be a whole-system hang, not just the SMU.

### 5.7 Fabric-window experiment (prepared, `smu-fabric-window.py`)

- **Transport.** Q3 0x2B stores the SMN address at SRAM `0x17E20` (boot
  `0x01340000`). 0x2C calls `FUN_00002a74(0, addr, value, 2)`, a real 32-bit
  windowed SMN write. 0x2A reads through the same window (`FUN_000029f8`).
- **Prior runtime attempts, re-read** (`docs/action-logs/2026-09-25-vcn-live-session.md`):
  - Session 3 wrote `0x3A2011C ← 0x107FF` via 0x2B/0x2C and the SMU survived.
    The 0x2A readback of `0x3A2011C` wedged. They checked only VCN MMIO
    (still all-ones), not the RSMU block.
  - Session 5 did "stage A via Q3 0x98", but 0x98 writes a fixed `0xFF` in
    0.58.6.0. That run very likely wrote `0xFF` to `0x3A2011C`, `0x3A20124`,
    `0x3A20128`, `0x3E810`, `0x3E814`, `0x1C780` and `0x1C784`, so it tested
    nothing about the donor values.
- **New observable:** reachability of VCN's RSMU block from the SMU. On stock,
  the first load wedges.
- **Stages** (cumulative, one per cold boot):
  1. `0x3A2011C ← 0x107FF`;
  2. add `0x3A20124 ← 0x10FFF` and `0x3A20128 ← 0xFFFF0000`;
  3. add `0x3E810 ← 6`.

  Each stage writes, restores the pointer slots, does a GC sanity read, then
  reads `0x0900C004` and the rest of the set, diffed against GC.
- **Stage 1 result (2026-12-04, user-approved):**
  - the unlock was OK;
  - `0x3A2011C ← 0x107FF` via 0x2B/0x2C completed, SMU alive, host fine;
  - pointer slots restored; GC sanity `0x0900B004 = 1`;
  - **the VCN RSMU read `0x0900C004` wedged the SMU** (Q2 0xA timeout).

  So `0x3A2011C` alone doesn't open the SMU's path to VCN's block. A cold
  power cycle is needed. Stage 2 is next.
- **Stage 2 result (2026-12-04, user-approved):**
  - all three writes completed (`0x3A2011C ← 0x107FF`,
    `0x3A20124 ← 0x10FFF`, `0x3A20128 ← 0xFFFF0000`), SMU alive, host fine;
  - GC sanity `0x0900B004 = 1`;
  - **the VCN RSMU read wedged again.**

  The donor `0x03A2` window pair doesn't open the SMU's path to VCN's block.
- **Not included:** the IOHC mirror `0x0322011C…`.
- **Pivot before stage 3.** Prior session 5 powered dom6 first, and only then
  could it read `0x0900C234` (=0). Every probe of ours left dom6 off. So the
  likelier gate on VCN's RSMU block is VCN's own power domain, not the fabric
  window. Prepared `smu-dom6-probe.py`:
  - unlock;
  - install **only** the rw-r-r-0644 rpc hook (stub `0x12000`, `j` at
    `0x1BA6E` = the msg-0x22 invalid-table error path; not the 54 8-core /
    metrics patches at `0x298xx`);
  - `FUN_00023b14(6,1)`, then `FUN_00023744(0x16/0x17/0x18)` (the
    community's `rpc_demo.py` power-up);
  - GC sanity read, then VCN RSMU reads with `C234` first, diffed vs GC.

  No fabric writes. It's higher risk to host
  routing; it'd be stage 4 only if 1–3 all fail.

### 5.8 RESULT: with dom6 powered, VCN's RSMU block is reachable (2026-12-04)

`smu-dom6-probe.py` (user-approved) did, in order:

- unlock;
- rpc hook only;
- `FUN_00023b14(6,1)` → ret `0x10ffe00`;
- `FUN_00023744(0x16/0x17/0x18)` → ret 0x16/0x17/0x18.

GC sanity OK; the SMU stayed alive. VCN RSMU vs GC:

| reg | VCN | GC |
|---|---|---|
| `+0x234` | **0x0** | **0x1** |
| `+0x004` COLD_RESETB | 0x1 | 0x1 |
| `+0x008` | 0x1 | 0x1 |
| `+0x1E4/1E8/1EC`, `+0x220`, `+0x180`, `+0x7BC`, `+0x78C` | 0 | 0 |
| `+0x230` | 0x7FF | 0x7FF |

**What it settles:**

- **VCN's RSMU block is inside VCN's power domain.** Every earlier wedge
  (§5.4, §5.6, stages 1–2) was dom6 being off. The fabric window was a red
  herring for this path.
- **Cold reset is already released and `+0x008` is already in the operating
  state** once dom6 is up. The SMU-restore candidate (§6 step 4) is moot.
- **The single RSMU difference from a live IP is `+0x234 = 0`**, the register
  SEC_GASKET writes `1,0,1` for every reachable IP but never for VCN.

**Next one-variable test:** in the same session state (dom6 up),
`0x0900C234 ← 1,0,1` via SMU-local store, read it back, and compare VCN MMIO
before and after.

### 5.9 RESULT: the `+0x234` commit latches, but VCN MMIO stays all-ones (2026-12-04)

`smu-vcn-commit2.py` (user-approved) ran in the same boot as §5.8 (dom6 up, hook
present):

- `0x0900C234 ← 1, 0, 1` via SMU-local stores; readbacks were 1, 0, 1.
- **Final VCN RSMU state now equals GC's in every register read**
  (`234=1, 004=1, 008=1, 230=0x7FF`, rest 0).
- Host debugfs `amdgpu_regs` reads of `UVD_PGFSM_CONFIG`/`STATUS` (`0x1F800`/
  `0x1F804`) and `UVD_VERSION` (`0x20F24`) are `0xFFFFFFFF` both before and
  after.
- No hang (dom6 up); SMU alive; host fine.

**Conclusion:**

- **The per-IP RSMU layer is not the wall.** Once dom6 is powered and `+0x234`
  committed, VCN's controller is indistinguishable from GC's.
- **The barrier is the host → VCN register path above the RSMU.** That's the
  NBIF/IOHC/DF routing for VCN's MMIO segments `0x7800`/`0x7E00`. Note that the
  third discovery base `0x02403000` ×4 = `0x0900C000` is exactly the RSMU block.
- This matches prior work's "arbiter all-ones" after a commit. The difference is
  that this time each layer below was verified directly.

**Next (offline first):**

- Find VCN's own SMN aperture and read `UVD_VERSION` from the **SMU** side.
  - Real value: the core is alive and only host routing is closed. The
    candidates are then the donor NBIF/IOHC/fabric-block writes: `0x0322…`,
    `0x1C7xx`, `0x090189xx`, `0x03E810`.
  - All-ones there too: VCN is isolated below the fabric.
- **Session state** after these runs: unlocked, rpc hook installed, dom6 up,
  `C234 = 1`. It lasts until a cold power cycle; do one before normal use.

### 5.10 VCN's SMN aperture (offline, 2026-12-04)

**Discovery table (IPDS).** Every IP lists MMIO dword bases plus its RSMU base
(`0x0240xxxx` dwords × 4 = `0x0900xxxx`). For the SMU-side IPs, **SMN address
= register byte offset**:

| IP | SMN base |
|---|---|
| THM | `0x59800` |
| SMUIO | `0x5a000` |
| CLKA inst 0 | `0x5b000` |
| FUSE | `0x5d000` |

CLKA inst 0 is exactly the second-core proxied window `0x5b000–0x5b7ff`, and
FUSE holds the `0x5d928` words.

**VCN:** dword bases `0x7800`/`0x7E00`/`0x02403000`, so
SMN `0x1E000` (seg 0), `0x1F800` (seg 1) and `0x0900C000` (RSMU, confirmed live
in §5.8).

**Named VCN registers** (Linux v6.8 `vcn_2_0_0_offset.h`, 467 regs, BASE_IDX 1):

| Register | SMN |
|---|---|
| `UVD_PGFSM_CONFIG` | `0x1F800` |
| `UVD_PGFSM_STATUS` | `0x1F804` |
| `UVD_POWER_STATUS` | `0x1F810` |
| `CC_UVD_HARVESTING` | `0x1F81C` |
| `UVD_STATUS` | `0x201BC` |
| `UVD_VERSION` | `0x20F24` |

**Corroboration:**

- Shalasere read `CC_UVD_HARVESTING = 3` at SMN `0x1F81C` from PSP context.
  Host-side SMN reads of it hung the whole board.
- **SEC_GASKET's "NBIO" writes `0x1F820 = 0x185103` and `0x1F8A4 = 0xB`, and
  the PSP VCN loader's `0x1F8A4 ← 1` / `0x1F8C4–D4 ← 0`, are VCN segment-1
  registers.** They sit at offsets 0x08, 0x29 and 0x31–0x35, which are holes in
  the public header (undocumented, VCN-private). `0x1F820` is right after
  `CC_UVD_HARVESTING`.

**SMU path:** `FUN_000233e8` maps SMN < 1 MiB to local `0x0110_0000 + addr`.
The SMU firmware itself has no VCN-segment literals.

**Prepared `smu-vcn-smn-read.py`:**

1. Validate the window: THM `0x59800` via the SMU window vs a host SMN read.
2. Ensure dom6 is up: reuse this boot's hook, else unlock + rpc + power-up.
3. Read VCN registers via the SMU window, `CC_UVD_HARVESTING` first,
   `UVD_VERSION` last. It never does host-side SMN reads of VCN.

**Result (2026-12-04, user-approved run, same boot as §5.8–5.9):**

- **Window validated:** THM `0x59800` read `0x71db0fef` via both the host SMN
  path and the SMU window `0x01159800`. So local `0x0110_0000 + a` = SMN `a`.
- VCN RSMU `0x0900C004 = 1` (dom6 up, `C234 = 1` from §5.9).
- **The first VCN register read over SMN, `CC_UVD_HARVESTING` (`0x1F81C`),
  wedged the SMU.**

**Conclusion:**

- **VCN's own register file is unreachable from the SMU as well as the host**,
  even with PLL 6 and clocks 0x16–0x18 on and the RSMU committed and in a
  GC-identical state.
- The isolation is at the VCN core: unpowered tiles, or a VCN-side isolation
  only the PSP drives. It is not in host routing.
- It matches phish32786 (the PSP can read `C004` but a PGFSM read hangs).
- `FUN_00023b14(6,1)` is the **PLL** power state machine. So "dom6 up" means
  clocks, not the VCN power island. Nothing we have powers the VCN tiles.
- The PSP itself writes VCN segment-1 registers at boot (`0x1F820`, `0x1F8A4`)
  and in its (rejected) VCN loader (`0x1F8A4`, `0x1F8C4–D4`). It has a route,
  or a moment, that the SMU and host don't.
- Software paths from the host/SMU side are exhausted on stock silicon.
  What's left needs PSP-context execution (the APCB/ABL CE line, or glitching).

## 5b. Van Gogh `PowerUpVcn` (2026-12-04)

**Image fix.** In the extracted VG blob, the code below `0x40000` sits 0x100 bytes
early. All 27 call targets from verified `0x4xxxx` handlers into the low region
land on `entry` only with a −0x100 shift. Earlier §5b reads of low VG addresses
were off by that shift. Fixed image: low region shifted +0x100, high region
kept. Ghidra exports are in the scratchpad (`gh/vgfx/`, 1834 functions).

**Driver queue.** VG's queue descriptors at `0x61AC` are triples (param, resp,
msg) = `C2PMSG_82/90/66`, as in BC-250's `0x700C`. Queue 0's table follows at
`0x6258`, with (handler, flags) entries and entry 0 null, the same layout as BC
`0x706C`. Check: msg 1 (`0x1CCDC`) returns arg + 1, so it's `TestMessage`.
The earlier `0x667C` and `0x6914` tables are metric getters.

| msg | Linux name | handler |
|---|---|---|
| 8 | `PowerDownVcn` | `0x30DE0` |
| 9 | `PowerUpVcn` | `0x30E54` |
| 0x26 | `PowerDownJpeg` | `0x30ECC` |
| 0x27 | `PowerUpJpeg` | `0x30F38` |

**What VG `PowerUpVcn` does** (decompiled):

1. If feature bit 0x30 is set and the chip byte is 0x91: `FUN_0004cfe4` ungates
   clocks 0xB and 0xA. That's VCLK/DCLK, the counterpart of BC's
   `FUN_00023744(0x16–0x18)`.
2. Busy timers and the RTOS lock `0x400`, which are bookkeeping.
3. Clears bit `0x800` in the "IP off" mask at `0x10828`. The activity monitor
   `0x25354` zeroes VCN's busy counter while it's set, so it's bookkeeping too.
4. **`*(0x0100C600 + 0x184) &= ~1`, i.e. VCN RSMU `0x0900C784` bit 0 ← 0.**
   It's the same store in all four VCN/JPEG handlers.
5. Sets the state flag and installs VCN DPM callbacks `0x30BE0`/`0x30C18`,
   which set the clock levels for domains 0xB/0xA.

**The VG SMU does not power VCN's tiles.** That matches the Linux VCN 2/3
driver, which powers them itself by writing `UVD_PGFSM_CONFIG`. So VG's host can
reach VCN's register file while the tiles are gated. The SMU's only VCN-specific
hardware write is step 4.

**BC-250 0.58.6.0 has no `+0x6xx/+0x7xx` RSMU base for any IP**, so
`0x0900C784` is never written there. Bit 0 is therefore whatever reset or the
PSP left. VG also has `+0x600` bases for GC, hw 0xE and DF; GC's power-up uses
`+0x234` bit 0 and polls `+0x7BC`.

**Candidate (one variable):** in the dom6-up state, read VCN and GC
`+0x780/+0x784/+0x788`. If VCN `+0x784` bit 0 = 1, clear it, then read VCN
registers over the SMU window (§5.10 observer). Script: `smu-vcn-784.py`.

**Result (2026-12-04, `--read`, fresh boot, user-approved):** dom6 power-up
returned as before (`0x10ffe00`, `0x16/0x17/0x18`).

| IP | `+0x780` | `+0x784` | `+0x788` |
|---|---|---|---|
| GC | `0x3` | `0x0` | `0x0` |
| VCN | `0x3` | `0x0` | `0x0` |

**VCN `+0x784` bit 0 is already 0, so the lead is closed and no write was
made.** With dom6 up and the §5.9 commit, BC-250's VCN RSMU block now matches
everything VG's `PowerUpVcn` establishes. VCN's register file still wedges the
SMU (§5.10). What's left is below the SMU's reach: VCN-core isolation set by
fuse/PSP (`CC_UVD_HARVESTING = 3` per the PSP-side read), not a missing SMU step.

## 5c. Corrections to prior labels

- Q3 msgs 0x2A/0x2B/0x2C are SMN read/write behind guard `0x7B3C`, not
  `PowerUpVcn`.
- Shalasere's `FN_PLL_POWER_SET=0x23b14` is correct. (An earlier version of this
  note said otherwise; that came from the 0x100 mis-basing.)
- `0x6d0f8` is a register in the PLL-6 descriptor (clock block), not a "PGFSM"
  power-gate FSM.

## 6. Next steps

The earlier §6 plan (per-IP restore via the SMU) is closed by §5.8: RSMU
`004`/`008` were already in the operating state. What's still open is what
powers or de-isolates the VCN tiles. Nothing we've found in the SMU does.

1. **Van Gogh `PowerUpVcn` (offline): done, §5b.** The VG SMU doesn't power
   the tiles; its one VCN-specific write is `0x0900C784` bit 0 ← 0, which BC-250
   never makes. Board test `smu-vcn-784.py --read`: bit 0 already 0, lead closed.
2. **SMU power-island driver (offline).** Find how 0.58.6.0 powers other
   islands (GFX/SDMA PGFSM, the RLC request IRQ `0x1f4d8`). Look for a dormant
   VCN instance of the same driver, as with the dead clock handlers in §4.
3. **Only with a concrete register from 1–2:** a one-variable board test in
   the dom6-up state (`smu-dom6-probe.py` setup), using
   `smu-vcn-smn-read.py`'s observer.
4. **PSP side** (APCB/ABL code exec, glitching): out of scope here; tracked by
   the community.
