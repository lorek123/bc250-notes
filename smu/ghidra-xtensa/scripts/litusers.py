# usage: litusers.py <sram.bin> <literal_pool_addr_hex>... -> functions that l32r-load that pool slot
import sys,bisect
sr=open(sys.argv[1],'rb').read()
ents=[a for a in range(0x800,len(sr)-3) if sr[a]==0x36 and sr[a+1]&0xf==1]
fn=lambda pc: ents[bisect.bisect_right(ents,pc)-1]
T={int(x,16) for x in sys.argv[2:]}
for pc in range(len(sr)-3):
    if sr[pc]&0xf!=1: continue
    imm=sr[pc+1]|(sr[pc+2]<<8); t=((pc+3)&~3)+((imm-0x10000)<<2)
    if t in T: print(f'l32r [{t:#x}] @ {pc:#x} in fn {fn(pc):#x}')
