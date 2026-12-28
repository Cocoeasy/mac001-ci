// Injected into RootLayout.h for the 8/128 profile. The first four blocks
// hold the primary array for the existing bounds, overlap and name checks.
static constexpr size_t kMacGptBytes = 9 * 4096;
static_assert(sizeof(gScratch) >= kMacGptBytes, "GPT scratch too small");

static unsigned mac001ReadGpt (uint8_t *work, const char **why)
{
  // LUN 0 has a four-block reservation on each side even for 64 entries.
  constexpr uint64_t last = 30491647ULL;
  uint8_t *primary = work + 4 * 4096;
  uint8_t *mirror = primary + 4096;
  *why = "GPT header read";
  if (hostRead4k (0, 1, 1, primary) != kIOReturnSuccess) return 2;
  *why = "GPT header CRC/revision or geometry";
  const uint32_t count = le32 (primary + 80);
  if (memcmp (primary, "EFI PART", 8) || le32 (primary + 8) != 0x10000 ||
      le32 (primary + 12) != 92 || le32 (primary + 20) ||
      rootCrc32 (primary, 92, true) != le32 (primary + 16) ||
      le64 (primary + 24) != 1 || le64 (primary + 32) != last ||
      le64 (primary + 40) != 6 || le64 (primary + 48) != last - 5 ||
      le64 (primary + 72) != 2 || (count != 64 && count != 128) ||
      le32 (primary + 84) != 128) return 3;
  const uint32_t blocks = count / 32;
  *why = "GPT entries read";
  if (hostRead4k (0, 2, blocks, work) != kIOReturnSuccess) return 4;
  *why = "GPT entries CRC";
  if (rootCrc32 (work, count * 128) != le32 (primary + 88)) return 5;

  *why = "liuqin 128 GB backup GPT read";
  if (hostRead4k (0, last, 1, mirror) != kIOReturnSuccess) return 6;
  // Compare signature, revision, size, usable range, disk GUID and array
  // description. Only the two addresses, table location and header CRC differ.
  *why = "liuqin 128 GB backup GPT mismatch";
  if (memcmp (primary, mirror, 16) || le32 (mirror + 20) ||
      le64 (mirror + 24) != last || le64 (mirror + 32) != 1 ||
      memcmp (primary + 40, mirror + 40, 32) || le64 (mirror + 72) != last - 4 ||
      memcmp (primary + 80, mirror + 80, 12) ||
      rootCrc32 (mirror, 92, true) != le32 (mirror + 16)) return 7;
  *why = "backup GPT entries read";
  if (hostRead4k (0, last - 4, blocks, mirror) != kIOReturnSuccess) return 8;
  *why = "backup GPT entries mismatch";
  if (rootCrc32 (mirror, count * 128) != le32 (primary + 88) ||
      memcmp (work, mirror, count * 128)) return 9;
  *why = "";
  return 0;
}
