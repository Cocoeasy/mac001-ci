"""Build a disposable Mac pack. Only an explicitly requested, validated pack may be sealed."""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
import shutil
import signal
import subprocess
import tempfile
import sys
import zipfile

DEVICE = '21513f916333f6a1feddbf3757500447907b264b'
CORE = '733ec93c4b6e41e9b08eef71c7062a9f4758418f'
UEFI = 'f8cd5789f33614fabee0901fbb512b050efbaa58'
SOURCE = 'https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos.git'
VERSION = '0.4.10'
PATCH = 'd9bc27da9d1ff6cfa1dd63ffbc8fd48b6ed6ec8d8b3bbf2149bae2c3671ebadb'
JOBS = '3'
RESERVE = 8  # GiB, in addition to the estimated next allocation


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def free():
    return min(shutil.disk_usage(p).free for p in ('.', os.environ['TMPDIR'])) / 2**30


# Insert only stderr breadcrumbs in the temporary checkouts. Keep upstream
# commands, arguments, working directories, validation and exit handling intact.
PACK_STEPS = {
    'blank seed': '[ -f "$P/blank.dbr" ]',
    'seed templates': '[ -f "$P/seed/sizes.json" ]',
    'status app': 'bash "$DEVICE/scripts/build-status-app.sh"',
    'device package': 'cd "$DEVICE"; nice -n 10 bash scripts/package.sh',
    'boot check': 'after=$(shasum -a 256',
    'base copy': 'rm -rf "$P/base";',
}
CORE_STEPS = {
    'dependencies': "log('step deps')",
    'preflight': "log('step preflight')",
    'patches': "log('step patches')",
    'build setup': "log('step build')",
    'runtime': 'runtime.prepare(ctx,',
    'kernel': 'adreno_abi = kernel.build(ctx,',
    'prelink': 'kernel.prelink(ctx,',
    'package': 'package.build(ctx,',
    'payload': 'payload.build(ctx)',
    'firmware': 'firmware.build(ctx,',
    'boot image': "log('step pack')",
    'release verification': "log('step verify')",
}
FW_STEPS = {
    'firmware config': 'fw, config = uefi_config(ctx, uefi)',
    'firmware submodules': "run(['git', '-C', uefi, 'submodule',",
    'firmware preflight': "run(['python3', script,",
    'firmware defines': "defines = {'FD_BASE':",
    'firmware BaseTools': "run(['make', '-C', tools",
    'firmware environment': "conf = ctx.work / 'edk2-conf'",
    'firmware patches': "for patch in fw.get('patches',",
    'firmware EDK II': 'run(command, cwd=uefi,',
    'firmware output': 'fd = fd_path(ctx, uefi, target)',
}
MARKERS = {f'CI-PACK: {name}'.encode(): name for name in (*PACK_STEPS, *CORE_STEPS, *FW_STEPS)}


def instrument(text, steps, python=False):
    lines = text.splitlines(keepends=True)
    for name, prefix in steps.items():
        matches = [i for i, line in enumerate(lines) if line.lstrip().startswith(prefix)]
        require(len(matches) == 1, 'Unexpected recipe near ' + name)
        i = matches[0]
        indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
        marker = repr('CI-PACK: ' + name)
        command = (f'print({marker}, file=sys.stderr, flush=True)' if python
                   else f'echo {marker} >&2')
        lines.insert(i, indent + command + '\n')
    return ''.join(lines)


def prepare_firmware(device, uefi):
    # UniXNU reads this before the board preflight installs the full overlay.
    # Both variants share the config, not the platform memory map.
    relative = Path('Resources/Configs/liuqin.toml')
    source, dest = device / 'firmware' / relative, uefi / relative
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copyfile(source, dest)
    require(source.read_bytes() == dest.read_bytes(), 'Unexpected UEFI configuration')


def diagnose(log, pack=False):
    # Never copy raw output, command arguments, paths or exception text to Actions.
    end = log.tell()
    start, part = 0, 'pack entry'
    if pack:
        log.seek(0)
        while line := log.readline(65536):
            marker = MARKERS.get(line.strip())
            if marker:
                start, part = log.tell(), marker
                print('Mac pack: entered ' + part)
    log.seek(max(start, end - 131072))
    data = log.read().lower()
    if part.startswith('firmware'):
        # Inspect only the failed step, including EDK diagnostics before the tail.
        log.seek(start)
        known = ('missing file:', 'no such file', 'does not apply', 'file not found',
                 'error 000e', 'error 4000', 'error 7000', 'error f002', 'error 3000',
                 'undefined symbol', 'fatal error:', ': error:', 'missing or not',
                 'touch firmware identity mismatch', 'high dram map descriptor missing',
                 'build-liuqin-dtb.py failed', 'check-liuqin.py failed')
        while line := log.readline(65536):
            lower = line.lower()
            first = next((key for key in known if key.encode() in lower), None)
            if first:
                print('Mac pack: first firmware signal: ' + first)
                break
    elif pack:
        # Prefer the last diagnostic over unrelated progress text.
        data = b'\n'.join(data.splitlines()[-20:])
    signals = ('missing file:', 'missing or not', 'error 7000', 'error f002', ': error:',
               'no space left', 'out of memory', 'killed: 9', 'permission denied',
               'command not found', 'no such file', 'no module named', 'rate limit',
               'timed out', 'could not resolve', 'connection reset', 'not every tool',
               'does not apply', 'sha256 mismatch', 'checksum mismatch', 'not found', 'unsatisfiable',
               'filenotfounderror', 'calledprocesserror', 'keyerror', 'runtimeerror', 'oserror',
               'undefined symbols', 'ld: ', 'fatal error:', 'make: ***', 'build.py...',
               'firmware volume not found', 'kernel not found', 'configuration fragment missing',
               'build script missing', 'output missing', 'differs from the manifest',
               'the boot partition holds', 'kernel command line is', 'boot.img did not change',
               'the manifest differs', 'the payload differs', 'not in the ipsw',
               'not one for the installer', 'not a zip file', 'badzipfile', 'zstd:',
               'missing:', 'failed to solve', 'libmamba', 'rustup', 'curl: (22)',
               'fatal:', 'syntaxerror', 'typeerror', 'valueerror', 'assertionerror',
               'unbound variable', 'operation not permitted', 'cmake error', 'another digest',
               'missing: ipsw', 'missing: python3', 'missing: mcopy', 'missing: fastboot',
               'missing: uefi-toolchain', 'missing: rustup', 'mipadtools did not build',
               'hdiutil:', 'diskutil:', 'ninja: build stopped', 'xcrun: error',
               'http error 403', 'http error 404', 'http error 429', 'http error 503')
    summary = ', '.join(word for word in signals if word.encode() in data) or 'unclassified'
    return f'{part}: {summary}' if pack else summary


def stage(label, allocation, *cmd):
    before = low = free()
    print(f'{label}: start, {before:.2f} GiB free')
    require(before >= allocation + RESERVE, f'{label}: insufficient disk budget')
    with tempfile.TemporaryFile() as log:
        with subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, start_new_session=True) as child:
            samples = 0
            try:
                while True:
                    try:
                        code = child.wait(timeout=5)
                        break
                    except subprocess.TimeoutExpired:
                        available = free()
                        low = min(low, available)
                        require(low >= RESERVE, f'{label}: disk reserve reached')
                        samples += 1
                        if samples % 24 == 0:
                            print(f'{label}: running, {available:.2f} GiB free')
            finally:
                if child.poll() is None:
                    with suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGTERM)
                    with suppress(subprocess.TimeoutExpired):
                        child.wait(timeout=10)
                    # The shell may exit before its workers.
                    with suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGKILL)
        after = free()
        print(f'{label}: exit {code}, {after:.2f} GiB free, sampled minimum {min(low, after):.2f}')
        if code:
            summary = diagnose(log, pack=label == 'Mac pack')
            # Report line numbers only for known public source files.
            import re
            log.seek(0)
            seen = set()
            for line in iter(lambda: log.readline(65536), b''):
                match = re.search(rb'(CpuFreqProbe|LiuqinStatus|Interaction[A-Za-z]+|ThermalProbe|TouchProbe|LoginFirst|PongAdrenoPlatform|GopFramebuffer|LiuqinRefresh)\.(cpp|h|c|m):\d+:\d+: (fatal )?error:', line)
                if match and len(seen) < 12 and match[0] not in seen:
                    print(match[0].decode())
                    seen.add(match[0])
            raise SystemExit(f'{label}: {summary}')
        require(after >= RESERVE, f'{label}: disk reserve reached')


def revision(directory, expected):
    actual = subprocess.check_output(['git', '-C', directory, 'rev-parse', 'HEAD'],
                                     stderr=subprocess.DEVNULL).decode().strip()
    require(actual == expected, 'Source revision mismatch')


def adapt(text):
    # Keep the pinned script's tool environment. No edits to verification or firmware.
    def change(old, new, expected=1):
        nonlocal text
        require(text.count(old) == expected, 'Unexpected upstream build recipe')
        text = text.replace(old, new)

    require(f'CORE_REV={CORE} UEFI_REV={UEFI}' in text, 'Dependency revision mismatch')
    change('"$W/work" --jobs 8', f'"$W/work" --jobs {JOBS}')
    change(' JOBS=8 ', f' JOBS={JOBS} ')
    change('UNIXNU_IPSW_JOBS=8 ', f'UNIXNU_IPSW_JOBS={JOBS} ', expected=2)
    change('tools|sources|images|driver|system)', 'tools|sources|images|driver|prepare_ci|gpu_tools|system)')
    change('\ndriver() {', '\ngpu_tools() {')
    change('  PATH="$W/venv/bin:$PATH" python3', '''}
driver() {
  local W="$PROJ/turnip-metal"
  gpu_tools
  PATH="$W/venv/bin:$PATH" python3''')
    # Build a disposable boot through package(), no multi-RAM installer or userdata image.
    start = text.index('\npack() {')
    template = text.index('  mkdir -p "$P"', start)
    stop = text.index('  if [ "$(ram_gb)" != 12 ]; then', template)
    end = text.index('\ncase "${1:-}" in', start)
    return text[:start] + '''
pack() {
  local version=$1 P="$PROJ/pack" image="$PROJ/UniXNU/out/ipsw/26C5035r/141-22233-021.dmg"
  test "$(ram_gb)" = 8 && test -s "$image" || exit 1
''' + text[template:stop] + '''}
prepare_ci() {
  export UNIXNU_DEVICE="$DEVICE/build/liuqin-device-8gb"
  variant_device >/dev/null
  cd "$DEVICE"
  python3 scripts/prepare-macos-install.py --page-size 16k
}

''' + text[end:]


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


PACK_PATHS = {'volume.bin', 'record.json', 'firmware.fd'}


def export_volume():
    # Upstream validates the temporary identity, payload and seed, and clears its clusters.
    stage('seedless volume', 1, 'tools/env/bin/python3', '-I', '-B', '-c', '''
import json, runpy
from pathlib import Path
m = runpy.run_path('device/scripts/make-installer-pack.py')
info, volume, parts = m['build_of'](Path('pack/base'), Path('pack/seed'))
verify = runpy.run_path('device/scripts/verify_liuqin_fd.py')
fd = parts['front.bin'][336:]
info['firmware_sha256'] = verify['verify_fd'](fd)
info['memory_map_sha256'] = verify['TABLE_SHA256']
info['low_ddr_mib'] = 991
runtime = Path('UniXNU/out/liuqin/macos-27.3-26C5035r/liuqin_macos/runtime')
bluetooth = json.loads((runtime / 'bluetooth-service.json').read_bytes())
if bluetooth.get('standard_le_length') is not True:
    raise SystemExit('Missing macOS Bluetooth compatibility flag')
info['standard_le_length'] = True
info['type0_sha256'] = bluetooth['files']['lib/QcaBTType0.dylib']['sha256']
p = m['payload']
f = p.Fat(volume)
args = info['kernel_args'].split()
if (f.read(p.SEED) or p.number_of(f.read(p.TREE)) != 2 or len(volume) != 256 * 2**20 or
    'memory-outside=0' in args or 'gpu-turnip=1' not in args or [a for a in args if a.startswith('touch-fw=')] != ['touch-fw=1'] or
    not info['gpu_addon_sha256'] or not info['trust_cache_sha256']):
    raise SystemExit('Unexpected 8GB payload')
info['seedless_sha256'] = m['sha'](volume)
out = Path('export')
out.mkdir()
(out / 'firmware.fd').write_bytes(fd)
(out / 'volume.bin').write_bytes(volume)
(out / 'record.json').write_text(json.dumps(info))
''')


def seal(folder, target, age, recipient, names):
    require(folder.resolve() == folder.absolute() and not folder.is_symlink(), 'Unsafe source path')
    entries = {p.relative_to(folder).as_posix(): p for p in folder.rglob('*')}
    require(set(entries) == names == PACK_PATHS, 'Unexpected export layout')
    for path in entries.values():
        require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1, 'Unsafe entry')
    volume, record = entries['volume.bin'], entries['record.json']
    require(volume.stat().st_size == 256 * 2**20 and 0 < record.stat().st_size < 16384 and
            json.loads(record.read_bytes())['seedless_sha256'] == file_hash(volume), 'Invalid payload')
    firmware = entries['firmware.fd']
    require(firmware.stat().st_size == 3 << 20 and
            json.loads(record.read_bytes())['firmware_sha256'] == file_hash(firmware), 'Invalid 8 GB firmware')
    with tempfile.TemporaryFile() as spool:
        with zipfile.ZipFile(spool, 'w') as archive:
            for name in sorted(names):
                archive.write(entries[name], name)
        spool.seek(0)
        with target.open('xb') as encrypted:
            subprocess.run([age, '-r', recipient], stdin=spool, stdout=encrypted, check=True)
    print('Sealed SHA256:', file_hash(target))


def prepare_mtools(parent):
    # Finish this dependency before the parallel jobs start populating tools/env.
    # Use the upstream version and prefix; install-links builds the FAT commands
    # without depending on documentation generators. Keep the upstream PATH check.
    source = 'mtools-4.0.49'
    archive = parent / (source + '.tar.gz')
    prefix = Path('tools/mtools').resolve()
    require(archive.is_file() and not archive.is_symlink(), 'Missing or unsafe mtools archive')
    require(file_hash(archive) == '10cd1111da87bf2400a380c1639a6cba8bfb937a24f9c51f5f88d393ae5f6f76',
            'mtools archive digest mismatch')
    stage('mtools extract', 1, '/usr/bin/tar', '-xzf', archive)
    def run(label, *args):
        stage('mtools ' + label, 1, '/bin/bash', '-ec',
              'export PATH=/usr/bin:/bin:/usr/sbin:/sbin; cd "$1"; shift; exec "$@"',
              'mtools', source, *args)
    run('configure', './configure', '--prefix=' + str(prefix), '--disable-floppyd')
    run('compile', 'make', '-j' + str(JOBS), 'mtools')
    run('install', 'make', 'install-links')
    run('verify mcopy', prefix / 'bin/mcopy', '-V')


def graphics(parent, command, enabled, expected_digest):
    cache = runpy.run_path(str(parent / 'gpu_cache.py'))
    work = Path('turnip-metal/work')
    bundle = work / 'TurnipMetal.bundle'
    stage('graphics tools', 1, *command, 'gpu_tools')
    require(not work.exists() and not work.is_symlink(), 'Unexpected graphics work directory')
    key = None
    hit = False
    if enabled:
        try:
            key = cache['fingerprint'](command[-1])
            with tempfile.TemporaryDirectory(dir=work.parent) as tmp:
                candidate = Path(tmp) / bundle.name
                if (expected_digest and cache['restore'](parent / 'gpu-in.zip', key, candidate, expected_digest)
                        and cache['signed'](candidate)):
                    work.mkdir()
                    candidate.rename(bundle)
                    hit = True
                    print('GPU cache: verified hit')
        except (OSError, ValueError, KeyError, subprocess.SubprocessError, zipfile.BadZipFile):
            print('GPU cache: invalid or unavailable')
    if not hit:
        if work.exists():
            work.rmdir()
        print('GPU cache: building from source')
        with tempfile.TemporaryDirectory(dir='.') as tmp:
            scratch = Path(tmp).resolve()
            work.symlink_to(scratch, target_is_directory=True)
            pins = cache['llvm_inputs'](parent, scratch)
            stage('graphics', 10, *command, 'driver')
            work.unlink()
            work.mkdir()
            (scratch / bundle.name).rename(bundle)
            try:
                cache['save_llvm'](parent, scratch, pins)
            except OSError:
                print('LLVM cache: save skipped')
    stage('driver verification', 0, 'codesign', '--verify', '--strict', bundle)
    if key and not hit:
        try:
            cache['save'](parent / 'gpu-new.zip', key, bundle)
        except (OSError, ValueError, zipfile.BadZipFile):
            print('GPU cache: save skipped')


def build(parent, recipient):
    # Only fixed public sources. The build does not need Actions credentials or files.
    cache_enabled = os.environ.get('GPU_CACHE_ENABLED') == 'true'
    cache_digest = os.environ.get('GPU_CACHE_DIGEST')
    env = {key: os.environ[key] for key in ('HOME', 'PATH', 'TMPDIR', 'DEVELOPER_DIR')}
    os.environ.clear()
    os.environ.update(env, LANG='en_US.UTF-8', LIUQIN_RAM_GB='8', UNIXNU_PAGE_SIZE='16384',
                      QBT_MACOS_STANDARD_LE_LENGTH='1', UNIXNU_IPSW_JOBS=JOBS, GIT_TERMINAL_PROMPT='0', CARGO_BUILD_JOBS=JOBS)
    stage('init', 0, 'git', 'init', '-q', 'device')
    stage('fetch', 1, 'git', '-C', 'device', 'fetch', '--depth=1', '--no-tags', SOURCE, DEVICE)
    stage('checkout', 1, 'git', '-C', 'device', 'checkout', '-q', '--detach', 'FETCH_HEAD')
    revision('device', DEVICE)
    patch = parent / 'interaction-build.patch'
    require(file_hash(patch) == PATCH, 'Wrong source patch')
    stage('interaction sources', 0, 'git', '-C', 'device', 'apply', '--index', '--whitespace=error', patch)
    scripts = Path('device/scripts')
    driver = scripts / 'build-ci.sh'
    driver.write_text(adapt((scripts / 'build-mac.sh').read_text()))
    # Keep the root-owned seed builder from writing bytecode into the workspace.
    prepare = scripts / 'prepare-macos-install.py'
    recipe = prepare.read_text()
    old = "['sudo', sys.executable,"
    require(recipe.count(old) == 1, 'Unexpected seed recipe')
    prepare.write_text(recipe.replace(old, "['sudo', '/usr/bin/env', 'PYTHONDONTWRITEBYTECODE=1', sys.executable,"))
    command = ['/bin/bash', driver]
    prepare_mtools(parent)
    stage('tools', 6, *command, 'tools')
    stage('low DDR', 0, 'tools/env/bin/python3', '-I', '-B', scripts / 'check-low-memory.py')
    stage('sources', 8, *command, 'sources')
    revision('UniXNU', CORE)
    revision('uefi-sheng', UEFI)
    prepare_firmware(Path('device'), Path('uefi-sheng'))
    fw = Path('UniXNU/scripts/unixnu/firmware.py')
    fw.write_text(instrument('import sys\n' + fw.read_text(), FW_STEPS, python=True))
    # Build before downloading large images. Only the signed bundle is used later.
    graphics(parent, command, cache_enabled, cache_digest)
    stage('images', 30, *command, 'images')
    stage('prepare tables', 13.50, *command, 'prepare_ci')
    cli = Path('UniXNU/scripts/unixnu/cli.py')
    cli.write_text(instrument(cli.read_text(), CORE_STEPS, python=True))
    driver.write_text(instrument(driver.read_text(), PACK_STEPS))
    stage('Mac pack', 10, *command, 'pack', VERSION)
    stage('variant check', 0, 'tools/env/bin/python3', '-I', '-c', '''
import tomllib
from pathlib import Path
overlay = Path('device/build/liuqin-device-8gb')
board = tomllib.loads((overlay / 'board.toml').read_text())
compiled = overlay / 'firmware/Platforms/Xiaomi/liuqinPkg/Library/MemoryMapLib/MemoryMapLib.c'
if compiled.read_bytes() != Path('device/variants/8gb/MemoryMapLib.c').read_bytes():
    raise SystemExit('Wrong 8 GB firmware overlay')
if not (board['firmware']['defines']['LIUQIN_RAM_GB'] == '8' and
        board['userdata']['last_lba'] == 30491642 and
        board['payload']['runtime']['data_gib'] == 80 and
        board['payload']['adt']['owned_memory_size'] == '0x100000000'):
    raise SystemExit(1)
''')
    export_volume()
    seal(Path('export'), parent / 'sealed.age', parent / 'age/age', recipient, PACK_PATHS)


if __name__ == '__main__' and sys.argv[1:] == ['pins']:
    print(DEVICE, VERSION)
elif __name__ == '__main__':
    require(platform.system() == 'Darwin' and platform.machine() == 'arm64' and
            os.environ.get('GITHUB_ACTIONS') == 'true' and
            os.environ.get('CI_HOST_TYPE') == 'github-hosted', 'Requires a hosted arm64 Mac')
    try:
        os.environ.setdefault('TMPDIR', os.environ['RUNNER_TEMP'])
        parent = Path.cwd()
        with tempfile.TemporaryDirectory(dir=parent) as project:
            try:
                os.chdir(project)
                build(parent, sys.argv[1] if len(sys.argv) == 2 else '')
            finally:
                os.chdir(parent)
    except Exception as exc:
        raise SystemExit('Build or cleanup error: ' + type(exc).__name__) from None
