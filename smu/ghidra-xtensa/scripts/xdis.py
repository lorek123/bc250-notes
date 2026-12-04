# Usage: xdis.py <smu_sram.bin (PSP entry with 0x100 header stripped)> <lo_hex> <hi_hex>
import sys
from capstone import *
sr=open(sys.argv[1],'rb').read(); lo=int(sys.argv[2],16); hi=int(sys.argv[3],16)
md=Cs(CS_ARCH_XTENSA, CS_MODE_LITTLE_ENDIAN)  # needs capstone>=6
pc=lo
while pc<hi:
    ins=list(md.disasm(sr[pc:pc+4],pc,1))
    if not ins: print(f'{pc:#07x}: .byte {sr[pc]:#04x}'); pc+=1; continue
    i=ins[0]; print(f'{i.address:#07x}: {i.bytes.hex():8} {i.mnemonic:8} {i.op_str}'); pc+=i.size
