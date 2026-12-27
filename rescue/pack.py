"""Offline only. Assemble a fresh Android v2 image. Never copy installer userspace."""
import gzip
import hashlib
from pathlib import Path
import struct
import subprocess
import sys

BOARD = 'cf6944fe01ab094b44af5ac55a6429b9d60e8915'
LINUX = 'dc6ab6956db52588e23c08cd8632b72dba9114e3'
CI = 'f0a49e8c35a198ccfa5dbbfb041552a88c95e01e'
REF = '47c1c566712e55888efc0104cf1a02588a30e7ff28baeec98f317b09b76ce60c'
DTB = '4ea3bf6feeed35852fb8e7680e4e2edc86ffe572ae3792ef780fd8a4a088b488'
SRC = Path(__file__).resolve().parent


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pad(data, size=4096):
    return data + bytes(-len(data) % size)


def ramdisk(elf):
    check(elf[:7] == b'\x7fELF\x02\x01\x01' and struct.unpack_from('<HH', elf, 16) == (2, 183), 'static ARM64 ELF')
    off, = struct.unpack_from('<Q', elf, 32)
    step, count = struct.unpack_from('<HH', elf, 54)
    types = {struct.unpack_from('<I', elf, off+i*step)[0] for i in range(count)}
    check(1 in types and not types & {2, 3}, 'PT_LOAD, no interpreter or dynamic loader')
    out = b''
    for ino, (name, mode, data) in enumerate([
            ('dev', 0o40755, b''), ('proc', 0o40555, b''), ('sys', 0o40555, b''),
            ('init', 0o100700, elf), ('TRAILER!!!', 0, b'')], 1):
        fields = (ino, mode, 0, 0, 2 if mode & 0o40000 else 1, 0, len(data), 0, 0, 0, 0, len(name)+1, 0)
        hdr = '070701'+''.join(f'{x:08x}' for x in fields)
        out += pad((hdr+name+'\0').encode(), 4)+pad(data, 4)
    return gzip.compress(pad(out, 512), mtime=0)


def assemble(kernel, rd, dt):
    h = bytearray(4096)
    struct.pack_into('<8s10I', h, 0, b'ANDROID!', len(kernel), 0x8000, len(rd), 0x1000000,
                     0, 0, 0x100, 4096, 2, 0)
    struct.pack_into('<IQIIQ', h, 1632, 0, 0, 1660, len(dt), 0x1f00000)
    ident = hashlib.sha1()  # mandated by the Android boot header format
    for b in (kernel, rd, b'', b'', dt):
        ident.update(b+struct.pack('<I', len(b)))
    h[576:596] = ident.digest()
    return bytes(h)+pad(kernel)+pad(rd)+pad(dt)


def device_tree(reference):
    check(sha(reference) == REF, 'unknown board release')
    dt = reference[58748928:58748928+226922]
    check(sha(dt) == DTB and dt.startswith(b'\xd0\x0d\xfe\xed'), 'DTB')
    check(reference == assemble(reference[4096:4096+18143450], reference[18149376:18149376+40599077], dt), 'reference round trip')
    # Same length and offsets. Avoid indefinite waits if /init fails or panics.
    before = b'rootwait panic=0 qcom_q6v5_pas.slpi_auto_boot=0'
    check(dt.count(before) == 1, 'unexpected bootargs')
    return dt.replace(before, before.replace(b'rootwait panic=0', b'ro       panic=8'))


def validate_kernel(folder):
    files = {}
    for line in (folder/'SHA256SUMS').read_text().splitlines():
        digest, name = line.split()
        check(name in ('Image.gz', 'kernel.config', 'sm8475-xiaomi-liuqin.dtb', 'revisions'), 'unexpected artifact')
        files[name] = (folder/name).read_bytes()
        check(sha(files[name]) == digest, name)
    check(len(files) == 4 and files['revisions'].decode().splitlines() == [BOARD, LINUX, CI], 'pinned revisions')
    kernel = files['Image.gz']
    raw = gzip.decompress(kernel)
    check(raw[56:60] == b'ARMd' and b'KLUDG4UHGC-B0E1' in raw, 'missing board fix')
    embedded = gzip.decompress(raw[raw.index(b'IKCFG_ST')+8:raw.index(b'IKCFG_ED')])
    check(embedded == files['kernel.config'], 'kernel config mismatch')
    cfg = set(embedded.decode().splitlines())
    for opt in ('USB_DWC3_QCOM USB_DWC3_DUAL_ROLE USB_CONFIGFS_ACM USB_ROLE_SWITCH DEVTMPFS '
                'BLK_DEV_INITRD RD_GZIP BLK_DEV_SD SCSI_UFS_QCOM PHY_QCOM_QMP_UFS '
                'NVMEM_REBOOT_MODE POWER_RESET_QCOM_PON EFI_PARTITION USB_F_ACM CONFIGFS_FS').split():
        check(f'CONFIG_{opt}=y' in cfg, opt)
    for opt in ('INITRAMFS_SOURCE', 'EXTRA_FIRMWARE', 'CMDLINE'):
        check(f'CONFIG_{opt}=""' in cfg, opt)
    check('CONFIG_BLK_DEV_MD=y' not in cfg, 'automatic RAID')
    return kernel


def build(zig, folder):
    def run(*args):
        subprocess.run([zig, *args], check=True, cwd=SRC)
    check(subprocess.check_output([zig, 'version']).strip() == b'0.14.1', 'zig toolchain')
    obj = folder/'hash.o'
    exe = folder/'rescue-init'
    run('build-obj', 'hash.zig', '-target', 'aarch64-linux-musl', '-O', 'ReleaseSmall',
        '-fno-stack-protector', '-femit-bin='+str(obj))
    run('cc', '-target', 'aarch64-linux-musl', '-Os', '-Wall', '-Wextra', '-Werror',
        '-static', '-s', '-o', exe, 'init.c', obj)
    return exe.read_bytes()


if __name__ == '__main__':
    ref, kernel_dir, zig_path, target = (Path(a).resolve() for a in sys.argv[1:])
    tree = device_tree(ref.read_bytes())
    image = assemble(validate_kernel(kernel_dir), ramdisk(build(zig_path, ref.parent)), tree)
    check(len(image) < 64*1024*1024, 'image size')
    with target.open('xb') as f:
        f.write(image)
    print(sha(image), len(image), target.name)
