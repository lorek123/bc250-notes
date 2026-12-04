# usage: callers.py <sram.bin> <target_hex>...  -> callers with the l32r literals loaded just before
import sys,struct,bisect
sr=open(sys.argv[1],'rb').read(); w=lambda a: struct.unpack_from('<I',sr,a)[0]
ents=[a for a in range(0x800,len(sr)-3) if sr[a]==0x36 and sr[a+1]&0xf==1]
fn=lambda pc: ents[bisect.bisect_right(ents,pc)-1]
def call_t(pc):
    b0=sr[pc]
    if b0&0x0f==5 and (b0>>4)&3:
        off=(b0>>6)|(sr[pc+1]<<2)|(sr[pc+2]<<10)
        if off&0x20000: off-=0x40000
        return (pc&~3)+(off<<2)+4
def l32r(pc):
    if sr[pc]&0xf!=1: return None
    imm=sr[pc+1]|(sr[pc+2]<<8); t=((pc+3)&~3)+((imm-0x10000)<<2)
    return t if 0<=t<len(sr)-3 else None
T={int(x,16) for x in sys.argv[2:]}
for pc in range(len(sr)-3):
    t=call_t(pc)
    if t in T:
        lits=[hex(w(l)) for p in range(max(0,pc-24),pc) if (l:=l32r(p)) is not None and l%4==0]
        print(f'call {t:#x} @ {pc:#x} in fn {fn(pc):#x}  lits_before={lits}')
