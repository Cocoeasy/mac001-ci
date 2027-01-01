"""Verify the actual 8 GB build with the isolated toolchain Python 3.13."""
import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tomllib

DEVICE = Path('device')
OVERLAY = DEVICE / 'build/liuqin-device-8gb'
RUNTIME = Path('UniXNU/out/liuqin/macos-27.3-26C5035r/liuqin_macos/runtime')
CSOT = 'firmware/novatek/novatek_nt36532_m81_fw_csot.bin'
CSOT_SHA = '2582cf81d6eeb69b57cb8b18b2afe683e9cd7e20ed0be390e14ed75302b0c584'
VIDEO_SHA = 'e9a6d9198efe22646fa7becc638cda5da9e4f7949b9f12b57cfdaf2ec8732ab9'
TABLE_SHA = '9f061cd3ffe56b0240487e02e896dcc8289c2b3646125c4da6d8017dd3e81673'
PROTECTED = {
    CSOT: CSOT_SHA,
    'scripts/stage-liuqin-video-firmware.py': '9e2cc0ed3576a04fb9ea25c12f1f40b3fca8a09b0e80c2ca32703be56afcbc0f',
    'variants/8gb/MemoryMapLib.c': 'e278c0dda1e01cc5384c7fc23018e7794eb4b971e2e8769c7f0c57461d73b151',
    'scripts/low_ddr.py': '3101dc0d5b2587163349cee5dda806fcc8cde064b125fc01d3da812a6f501cf8',
    'scripts/verify_liuqin_fd.py': '2e6a7e4440de0e856647472537dd7aa3f02bc931f6b5b062719a18e022d503d2',
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_args(args):
    for expected in ('touch-fw=0', 'thermal=1', 'thermal-level=1', 'battery=1', 'dp=3',
                     'gpu-metal=1', 'gpu-dcvs=1', 'bluetooth=1'):
        prefix = expected.partition('=')[0] + '='
        require([a for a in args if a.startswith(prefix)] == [expected], 'Invalid board argument')
    require('memory-outside=0' not in args and not any(a.startswith('data-reset=') for a in args),
            'Unsafe ordinary boot arguments')


def check_board(board):
    runtime = board['payload']['runtime']
    require(board['firmware']['defines']['LIUQIN_RAM_GB'] == '8' and
            board['userdata']['last_lba'] == 30491642 and runtime['data_gib'] == 72 and
            board['payload']['adt']['owned_memory_size'] == '0x100000000' and
            runtime['gpu_backend'] == 'm2v' and runtime['gpu_addon'] is True and
            runtime['bluetooth_target'] == 'macos27' and
            runtime['firmware_tools'].count('scripts/stage-liuqin-video-firmware.py') == 1,
            'Unexpected board profile')
    check_args(board['payload']['kernel_args'])


def check_source():
    for name, sha in PROTECTED.items():
        require(digest(DEVICE / name) == sha, 'Protected source mismatch')
    variant = runpy.run_path(str(DEVICE / 'scripts/liuqin_variant.py'))
    board = variant['board_for'](DEVICE, '8')
    check_board(board)
    require(variant['touch_firmware_path'](DEVICE, '8') == DEVICE / CSOT, 'Wrong touch firmware')
    return board


def check_archive(info, profile):
    # Build reports also contain absolute paths. Record only archive evidence.
    report, = (p for p in Path('UniXNU').rglob('build-report.json') if p.parent.name == 'native-legacy-display')
    archive = report.with_name('libNativeLegacyDisplay.late.a')
    data = json.loads(report.read_bytes())
    require(digest(archive) == data['archive_sha256'] and CSOT_SHA in data['source_sha256'].values(),
            'Board archive or CSOT input mismatch')
    members = subprocess.check_output(['xcrun', 'ar', '-t', archive]).decode().splitlines()
    for stem in ('LiuqinVideo', 'LiuqinVideoToolbox', 'IrisMedia', 'VtHost', 'VtParavirt.late',
                 'QcomDwc3.late', 'UsbProbe', 'ShengDp', 'ShengExternalDisplay.late', 'LiuqinPanelRate',
                 'ThermalProbe', 'ThermalLevel.late', 'ShengBattery.late', 'ShengChargeAuth', 'BluetoothProbe'):
        require(members.count(stem + '.o') == 1, 'Missing or duplicate board object')
    daily = profile == 'daily'
    for obj in ('LiuqinPenService.late.o', 'pen-bindings.o', 'pen-addresses.o', 'AbsentProbes.o'):
        require(members.count(obj) == int(daily), 'Unexpected profile object: ' + obj)
    require(not any(name.startswith(('SlpiProbe', 'SlpiSensorsFs', 'ShengVirtualUvc', 'LiuqinCamera',
                                     'QcomCam', 'FingerprintProbe')) for name in members), 'Unapproved driver')
    components = dict(camera=False, pen=True, fingerprint=False, embedded_slpi_sha256=None)
    require(data.get('daily_components') == (components if daily else None), 'Wrong daily driver report')
    service = json.loads((RUNTIME / 'wifi-service.json').read_bytes())
    paths = set(service['files'])
    for path in ('bin/liuqin-pen-hud', 'daemons/LaunchAgents/org.liuqin.penhud.plist'):
        require((path in paths) == daily, 'Wrong stylus service profile')
    require(not any('liuqin.rotated' in p or 'liuqin-rotated' in p or 'biometricd' in p for p in paths),
            'Unexpected sensor or biometric agent')
    info['board_archive_sha256'] = data['archive_sha256']
    info['link_members_sha256'] = hashlib.sha256('\n'.join(members).encode()).hexdigest()
    info['link_member_count'] = len(members)


def export(profile):
    board = check_source()
    merged = OVERLAY / 'board.toml'
    require(tomllib.loads(merged.read_text()) == board and digest(OVERLAY / CSOT) == CSOT_SHA,
            'Wrong 8 GB overlay')
    compiled = OVERLAY / 'firmware/Platforms/Xiaomi/liuqinPkg/Library/MemoryMapLib/MemoryMapLib.c'
    require(compiled.read_bytes() == (DEVICE / 'variants/8gb/MemoryMapLib.c').read_bytes(),
            'Wrong 8 GB firmware overlay')
    require(digest(DEVICE / '.cache/firmware/liuqin-video/vpu20_4v.mbn') == VIDEO_SHA,
            'Video firmware mismatch')
    m = runpy.run_path('device/scripts/make-installer-pack.py')
    info, volume, parts = m['build_of'](Path('pack/base'), Path('pack/seed'))
    verify = runpy.run_path('device/scripts/verify_liuqin_fd.py')
    fd = parts['front.bin'][336:]
    require(verify['TABLE_SHA256'] == TABLE_SHA, 'Wrong memory table pin')
    info.update(firmware_sha256=verify['verify_fd'](fd), memory_map_sha256=TABLE_SHA, low_ddr_mib=991,
                data_gib=72, touch_fw=0, touch_firmware_sha256=CSOT_SHA, video_firmware_sha256=VIDEO_SHA,
                board_sha256=digest(merged), lock_sha256=digest(DEVICE / 'unixnu.lock'))
    check_archive(info, profile)
    bluetooth = json.loads((RUNTIME / 'bluetooth-service.json').read_bytes())
    # Only the upstream base component may omit the policy field.
    standard_le_length = bluetooth.get('standard_le_length', False)
    require(standard_le_length is (profile == 'daily') and bluetooth['built'] is True and
            bluetooth['target'] == 'arm64e-apple-macos27.0', 'Unexpected macOS Bluetooth policy')
    info['standard_le_length'] = standard_le_length
    info['type0_sha256'] = bluetooth['files']['lib/QcaBTType0.dylib']['sha256']
    info['service_reports'] = {p.name: digest(p) for p in sorted(RUNTIME.glob('*-service.json'))}
    p = m['payload']
    fat = p.Fat(volume)
    args = info['kernel_args'].split()
    check_args(args)
    require(not fat.read(p.SEED) and p.number_of(fat.read(p.TREE)) == 2 and len(volume) == 256 * 2**20 and
            set(re.findall(rb'touch-fw=(\d+)', volume)) == {b'0'} and 'gpu-turnip=1' in args and
            all(re.fullmatch('[0-9a-f]{64}', info[k]) for k in ('gpu_addon_sha256', 'trust_cache_sha256', 'type0_sha256')),
            'Unexpected 8 GB payload')
    info['seedless_sha256'] = m['sha'](volume)
    out = Path('export')
    out.mkdir()
    (out / 'firmware.fd').write_bytes(fd)
    (out / 'volume.bin').write_bytes(volume)
    (out / 'record.json').write_text(json.dumps(info))


if __name__ == '__main__':
    if sys.argv[1:] == ['source']:
        check_source()
    elif len(sys.argv) == 3 and sys.argv[1] == 'export' and sys.argv[2] in ('base', 'daily'):
        export(sys.argv[2])
    else:
        raise SystemExit('Expected source or export')
