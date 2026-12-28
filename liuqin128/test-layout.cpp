// Run against the same RootLayout.h used in the XNU build. Only GPT metadata
// and a single fake manifest block exist. Any other read is a test failure.
#include <cstdint>
#include <cstddef>
#include <initializer_list>
#include <cstring>
#include <cstdio>
#include <cstdlib>
#ifdef _WIN32
#define bzero(p,n) memset(p,0,n)
#endif
static const size_t kDataMax = 131072;
static const int kIOReturnSuccess = 0;
struct SHA256_CTX {};
// Tests stop at partition selection. No SHNGROOT digest should be requested.
static void SHA256_Init(SHA256_CTX *) { abort(); }
static void SHA256_Update(SHA256_CTX *, const void *, size_t) { abort(); }
static void SHA256_Final(uint8_t *, SHA256_CTX *) { abort(); }
static struct { const char *stage; uint64_t first,last; uint32_t magic0,magic1,manifest,windows; } gRootDiagnostic;
static uint8_t header[4096], entries[16384], secondary[4096], copyEntries[16384];
static unsigned failAt, commands;
static unsigned reads, count;
static uint64_t expected;
static int hostRead4k(int lun, uint64_t lba, uint32_t n, void *out) {
  if (lun) abort();
  if (++commands == failAt) return 1;
  if (lba == 1 && n == 1) memcpy(out,header,4096);
  else if (lba == 2 && n == (count+31)/32 && n <= 4) memcpy(out,entries,4096*n);
  else if (lba == 30491647 && n == 1) memcpy(out,secondary,4096);
  else if (lba == 30491643 && n == count/32 && n <= 4) memcpy(out,copyEntries,4096*n);
  else {
    ++reads;
    if (lba != expected || n != 1 || commands != 5) abort();
    memset(out,0,4096);
  }
  return 0;
}
#include "RootLayout.h"
static void put32(uint8_t *p, uint32_t v) { memcpy(p,&v,4); }
static void put64(uint8_t *p, uint64_t v) { memcpy(p,&v,8); }
static void entry(unsigned index, const char *name, uint64_t a, uint64_t b) {
  auto p = entries + index*128;
  p[0]=1; put64(p+32,a); put64(p+40,b);
  for (unsigned j=0; name[j]; ++j) p[56+2*j]=name[j];
}
static void check(const char *label, bool accept, uint64_t a, uint64_t b,
                  uint64_t androidEnd, uint64_t backup=30491647, const char *name="hfs",
                  bool duplicate=false, bool corrupt=false, const char *target="hfs", bool badHeader=false) {
  memset(header,0,sizeof header); memset(entries,0,sizeof entries);
  memcpy(header,"EFI PART",8); put32(header+8,65536); put32(header+12,92);
  put64(header+24,1); put64(header+32,backup); put64(header+40,6); put64(header+48,backup-5);
  put64(header+72,2); put32(header+80,count); put32(header+84,128);
  // Exercise the second block of entries, including the factory userdata slot.
  if (androidEnd) entry(34,"userdata",2758144,androidEnd);
  if (name) entry(35,name,a,b);
  if (duplicate) entry(2,"hfs",100,199);
  put32(header+88,rootCrc32(entries,count*128)); put32(header+16,rootCrc32(header,92,true));
  memcpy(secondary,header,sizeof header); memcpy(copyEntries,entries,sizeof entries);
  put64(secondary+24,backup); put64(secondary+32,1); put64(secondary+72,backup-4);
  put32(secondary+16,rootCrc32(secondary,92,true));
  if (corrupt) entries[count*128-1]^=1;
  if (badHeader) header[16]^=1;
  expected=a; reads=commands=failAt=0; RootLayout layout{}; const char *why="";
  bool ok=findRootLayout(&layout,&why,target);
  if (ok!=accept || reads!=unsigned(accept) || (ok && (layout.userdataFirst!=a || layout.userdataLast!=b))) {
    fprintf(stderr,"FAIL %s: selected=%d manifest reads=%u (%s)\n",label,ok,reads,why); exit(1);
  }
}
static void rejectMirror(const char *label, unsigned fault=0) {
  reads=commands=0; failAt=fault;
  RootLayout layout{}; const char *why="";
  if (findRootLayout(&layout,&why,"hfs") || reads || (fault && commands!=fault)) {
    fprintf(stderr,"FAIL %s: failure %u, manifest reads=%u\n",label,fault,reads); exit(1);
  }
}
static void suite() {
  check("aligned candidate",true,22102784,30491391,22102783);
  for (unsigned i=1; i<=4; ++i) rejectMirror("metadata I/O",i);
  for (unsigned field : {0u,8u,12u,16u,20u,24u,32u,40u,48u,56u,72u,80u,84u,88u}) {
    secondary[field]^=1;
    if (field!=16) put32(secondary+16,rootCrc32(secondary,92,true));
    rejectMirror("secondary header");
    secondary[field]^=1; put32(secondary+16,rootCrc32(secondary,92,true));
  }
  copyEntries[count*128-1]^=1;
  rejectMirror("last byte of backup array");
  put32(secondary+88,rootCrc32(copyEntries,count*128));
  put32(secondary+16,rootCrc32(secondary,92,true));
  rejectMirror("two internally valid arrays disagree");
  check("unmodified Android",false,0,0,30491642,30491647,nullptr);
  check("undersized",false,22000000,30388606,21999999);
  check("valid synthetic",true,22000000,30388607,21999999);
  check("relocated",true,20000000,28388607,19999999);
  check("missing Android",false,22000000,30388607,0);
  check("oversized",false,22000000,30388608,21999999);
  check("header CRC",false,22000000,30388607,21999999,30491647,"hfs",false,false,"hfs",true);
  check("wrong capacity",false,22000000,30388607,21999999,61731839);
  check("Android overlap",false,22000000,30388607,22000000);
  check("overrun",false,22103036,30491643,22103035);
  check("wrong disk",false,53343227,61731834,53343226,61731839);
  check("duplicate",false,22000000,30388607,21999999,30491647,"hfs",true);
  check("corrupt",false,22000000,30388607,21999999,30491647,"hfs",false,true);
  check("similar name",false,22000000,30388607,21999999,30491647,"hfs2");
  check("redirect",false,22000000,30388607,21999999,30491647,"hfs",false,false,"userdata");
}
int main() {
  count=64; suite();
  count=128; suite();
  count=63; check("unexpected count",false,22102784,30491391,22102783);
  count=96; check("unexpected count",false,22102784,30491391,22102783);
  puts("PASS liuqin 128 GB, dual GPT 64/128, rejected invalid GPTs before manifest access");
}
