"""Apply the 8/128 host-build profile to a disposable pinned upstream tree."""
from hashlib import sha1
from pathlib import Path
import tomllib

# Recorded LUN0 size on the 128 GB liuqin. Capacity is not free space.
LUN_BLOCKS = 30_491_648
LAST_USABLE = LUN_BLOCKS - 6
BLOCK = 4096
HFS_BLOCKS = (32 << 30) // BLOCK
UFS = Path('device/drivers/ShengUfs')
BOARD = Path('device/board.toml')
VERIFY = Path('scripts/verify-hfs-mac001.py')
BUILDER = Path('core/UniXNU/scripts/unixnu/userdata.py')


def pinned(path, oid):
    text = path.read_text(encoding='utf8')
    data = text.encode()
    if sha1(f'blob {len(data)}\0'.encode() + data).hexdigest() != oid:
        raise ValueError(f'Unexpected upstream source: {path}')
    return text


def replace(text, before, after):
    if text.count(before) != 1:
        raise ValueError(f'Unexpected upstream context: {before}')
    return text.replace(before, after)


def image_profile():
    board = pinned(BOARD, 'd2a96c535563f540eb6c737ebdbcb1bef2f978c1')

    # Express capacity without assigning even a placeholder disk LBA.
    builder = pinned(BUILDER, '1459267543cf017340ced37da84dd8fa5c3d736d')
    builder = replace(builder, "(spec['last_lba'] - spec['first_lba'] + 1)", "spec['partition_blocks']")
    compile(builder, str(BUILDER), 'exec')
    begin = board.index('# Measured from the iPadOS')
    end = board.index('[components]', begin)
    board = board[:begin] + f'''# Partition-relative image offsets only. Never use as disk LBAs.
partition = "hfs"
partition_blocks = {HFS_BLOCKS}
lba_bytes = {BLOCK}

''' + board[end:]
    # The public source lacks the required board firmware and WPA binaries.
    for flag in ('wifi=1', 'bluetooth=1', 'log-bluetooth=2'):
        board = replace(board, f'"{flag}"', f'"{flag[:-1]}0"')
    # The FAT staging volume is disposable. Leave room for the packed 14 GiB seed.
    board = replace(board, 'size_mib = 256', 'size_mib = 1024')
    profile = tomllib.loads(board)
    if profile['payload']['runtime']['data_gib'] != 14 or 'ufsroot=hfs' not in profile['payload']['kernel_args']:
        raise ValueError('Unsupported boot profile')

    return board, builder


def storage_driver():
    root = pinned(UFS / 'RootLayout.h', '0e546cb1b27ae75812237f6cfc3fc7e40aba1a8c')
    driver = pinned(UFS / 'NativeUfs.cpp', 'cfda8f6cd6fddc94f33b1d175890f547614fbabd')
    # The same predicate gates the manifest, Data overlay and log/export paths.
    policy = f'''// liuqin 8/128. Only the dedicated GPT entry can select the root.
static bool mac001HfsRange (const char *name, uint64_t start, uint64_t end)
{{
  return name && !strcmp (name, "hfs") && start >= 2758144ULL &&
         end >= start && end <= {LAST_USABLE}ULL && end - start + 1 == {HFS_BLOCKS}ULL;
}}

'''
    dual = Path(__file__).with_name('DualGpt.h').read_text(encoding='utf8')
    root = root[:root.index('// Find the partition named')] + policy + dual + '\n' + root[root.index('static bool findRootLayout'):]
    root = replace(root, 'const char *target = "userdata"', 'const char *target')
    root = replace(root, 'if (!target) target = "userdata";',
                   'if (!target || strcmp (target, "hfs")) { *why = "only hfs is allowed"; return false; }')
    begin = root.index('  if (hostRead4k (0, 1, 1, gScratch)')
    end = root.index('  bool found = false;', begin)
    root = root[:begin] + '''  if (mac001ReadGpt (gScratch, why)) return false;
  const uint8_t *primary = gScratch + 4 * 4096;
  const uint64_t first = le64 (primary + 40), last = le64 (primary + 48);
  const uint32_t count = le32 (primary + 80);
  layout->gptHeaderCrc = le32 (primary + 16);
  layout->gptEntriesCrc = le32 (primary + 88);
  layout->gptEntriesLba = le64 (primary + 72);
  layout->gptEntryCount = count;
  uint64_t androidLast = 0;
''' + root[end:]
    root = replace(root, '    bool match = entry[56', '''    static const uint8_t androidName[] = {'u',0,'s',0,'e',0,'r',0,'d',0,'a',0,'t',0,'a',0,0,0};
    if (!memcmp (entry + 56, androidName, sizeof (androidName))) {
      if (androidLast || entryFirst != 2758144ULL) {
        *why = "unexpected Android userdata";
        return false;
      }
      androidLast = entryLast;
    }
    bool match = entry[56''')
    root = replace(root, '  gRootDiagnostic.first = layout->userdataFirst;', '''  if (!androidLast || androidLast >= layout->userdataFirst ||
      !mac001HfsRange (target, layout->userdataFirst, layout->userdataLast)) {
    *why = "unexpected liuqin 128 GB hfs range";
    return false;
  }
  gRootDiagnostic.first = layout->userdataFirst;''')
    # Slot 0 is still dedicated to initialization here. Check the device itself
    # before publishing readiness, independently of what the GPT reports.
    driver = replace(driver, '      gHost.ready = true;\n      hostEnableInterrupt ();', f'''      gRootDiagnostic.stage = "LUN 0 capacity";
      const uint8_t capacity[10] = {{ 0x25 }}; // SCSI READ CAPACITY(10)
      if (hostScsi (0, capacity, 10, true, 8, 500000, &scsi) != kIOReturnSuccess ||
          loadBe32 (ufsSlot (0).data) != {LUN_BLOCKS-1}U ||
          loadBe32 (ufsSlot (0).data + 4) != {BLOCK}U) {{
        gHost.ready = false;
        *why = "unexpected liuqin 128 GB LUN 0 capacity";
        return false;
      }}
      gHost.ready = true;
      hostEnableInterrupt ();''')
    for gap in (' ', '\n           '):
        driver = replace(driver, 'strcmp(rootPartitionName(), "hfs") || gStoreGeometry.first != 53343227ULL ||'
                         + gap + 'gStoreGeometry.last != 61731834ULL',
                         '!mac001HfsRange (rootPartitionName (), gStoreGeometry.first, gStoreGeometry.last)')
    # Data already calls this before opening and again after initialization.
    # Give the log/export path its own check. Neither may reuse root I/O scratch.
    begin = driver.index('// Re-read the GPT header and entry array')
    end = driver.index('// Root window requests', begin)
    driver = driver[:begin] + driver[end:]
    before_log = driver.index('// Returns 1 with the window\'s first absolute')
    driver = driver[:before_log] + '''extern "C" unsigned native_ufs_store_gpt_check (void)
{
  if (!gStoreGeometry.valid || !gHost.ready) return 1;
  uint8_t *work = static_cast<uint8_t *> (IOMallocData (kMacGptBytes));
  if (!work) return 10;
  const char *why = "";
  unsigned status = mac001ReadGpt (work, &why);
  const uint8_t *primary = work + 4 * 4096;
  if (!status && (le32 (primary + 16) != gStoreGeometry.headerCrc ||
                  le32 (primary + 88) != gStoreGeometry.entriesCrc ||
                  le64 (primary + 72) != gStoreGeometry.entriesLba ||
                  le32 (primary + 80) != gStoreGeometry.entryCount)) status = 11;
  IOFreeData (work, kMacGptBytes);
  return status;
}

''' + driver[before_log:]
    driver = replace(driver, '  else if (gLogRegionBlocks) reason = "already open";', '''  else if (gLogRegionBlocks) reason = "already open";
  else if (native_ufs_store_gpt_check ()) reason = "GPT changed before log open";''')
    return root, driver


def host_verifier():
    verify = pinned(VERIFY, '1f4c54c9e6cffbf1623af5b5838613a7f854c0b1')
    verify = replace(verify, 'HFS_FIRST, HFS_LAST, LBA = 53343227, 61731834, 4096',
                     f'HFS_FIRST, HFS_LAST, LBA = 0, {HFS_BLOCKS-1}, {BLOCK}')
    verify = verify.replace('overlay window: LBA', 'overlay window: partition-relative LBA')
    verify = replace(verify, '    payload = data[rstart:rstart + rsize]', '''    assert data[:8] == b'ANDROID!' and struct.unpack_from('<II', data, 36) == (4096, 2)
    assert ksize and rsize and struct.unpack_from('<I', data, 24)[0] == 0
    dtb = (HERE / 'firmware/liuqin-abl.dtb').read_bytes()
    assert struct.unpack_from('<I', data, 1648)[0] == len(dtb) > 0
    dtb_start = rstart + (rsize + page - 1) // page * page
    assert data[dtb_start:dtb_start+len(dtb)] == dtb
    payload = data[rstart:rstart + rsize]
    variant = 'init' if expect_reset else 'main'
    work = HERE / 'build/mac001' / variant
    assert len(payload) == rsize and payload == (work / 'liuqin-mac001-payload.bin').read_bytes()
    kernel = (work / 'payload/kernel.macho').read_bytes()''')
    verify = replace(verify, 'def check_boot(name, expect_reset):', '''def check_profile(kernel, payload, segs, virt_base, kernel_end):
    # mkpayload_v3 places ADT and the non-kernel pieces after kernel_end.
    for marker in (b'unexpected liuqin 128 GB hfs range', b'liuqin 128 GB backup GPT mismatch',
                   b'GPT changed before log open'):
        assert marker in kernel, marker
        assert any(virt_base <= vm and vm + vs <= kernel_end and 0 < fs <= vs
                   and off + fs <= len(payload) and payload.find(marker, off, off + fs) >= 0
                   for vm, vs, off, fs in segs), marker


def check_boot(name, expect_reset):''')
    verify = replace(verify, '    adt_blob = next(', '''    check_profile(kernel, payload, segs, virt_base, kernel_end)
    adt_blob = next(''')
    verify = replace(verify, "    assert 'data-reset=2' not in args", '''    assert len(cmdline) <= 1000
    assert not any(a.split('=', 1)[0] == 'ufs-bench' for a in args)
    for key, value in [('ufsroot', 'hfs'), ('data-persist', '2'), ('wifi', '0'),
                       ('bluetooth', '0'), ('log-bluetooth', '0')]:
        assert [a for a in cmdline.split() if a.startswith(key + '=')] == [key + '=' + value]
    assert [a for a in cmdline.split() if a.startswith('data-reset=')] == (['data-reset=1'] if expect_reset else [])
    assert 'data-reset=2' not in args''')
    compile(verify, str(VERIFY), 'exec')
    return verify


def prepare():
    board, builder = image_profile()
    root, driver = storage_driver()
    verify = host_verifier()
    for path, text in [(BOARD, board), (BUILDER, builder), (UFS/'RootLayout.h', root), (UFS/'NativeUfs.cpp', driver), (VERIFY, verify)]:
        path.write_text(text, encoding='utf8', newline='\n')
    print('liuqin 8/128 host profile, dynamic 32 GiB hfs, no device access, radios disabled')


if __name__ == '__main__':
    prepare()
