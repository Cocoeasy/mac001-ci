// Run against the same RootLayout.h used in the XNU build. Only GPT metadata
// and a single fake manifest block exist. Any other read is a test failure.
#include <cstdint>
#include <cstddef>
#include <cstring>
#include <cstdio>
#include <cstdlib>
#ifdef _WIN32
#define bzero(p,n) memset(p,0,n)
#endif
static const size_t kDataMax = 4096 * 64;
static const int kIOReturnSuccess = 0;
struct SHA256_CTX {};
// Tests stop at partition selection. No SHNGROOT digest should be requested.
static void SHA256_Init(SHA256_CTX *) { abort(); }
static void SHA256_Update(SHA256_CTX *, const void *, size_t) { abort(); }
static void SHA256_Final(uint8_t *, SHA256_CTX *) { abort(); }
static struct { const char *stage; uint64_t first,last; uint32_t magic0,magic1,manifest,windows; } gRootDiagnostic;
static uint8_t header[4096], entries[16384];
static unsigned reads, count;
static uint64_t expected;
static int hostRead4k(int lun, uint64_t lba, uint32_t n, void *out) {
  if (lun) abort();
  if (lba == 1 && n == 1) memcpy(out,header,4096);
  else if (lba == 2 && n == (count+31)/32 && n <= 4) memcpy(out,entries,4096*n);
  else {
    ++reads;
    if (lba != expected || n != 1) return 1;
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
  if (corrupt) entries[count*128-1]^=1;
  if (badHeader) header[16]^=1;
  expected=a; reads=0; RootLayout layout{}; const char *why="";
  bool ok=findRootLayout(&layout,&why,target);
  if (ok!=accept || reads!=unsigned(accept) || (ok && (layout.userdataFirst!=a || layout.userdataLast!=b))) {
    fprintf(stderr,"FAIL %s: selected=%d manifest reads=%u (%s)\n",label,ok,reads,why); exit(1);
  }
}
static void suite() {
  check("aligned candidate",true,22102784,30491391,22102783);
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
  puts("PASS liuqin 128 GB, 64/128 GPT entries, rejected invalid GPTs before manifest access");
}
