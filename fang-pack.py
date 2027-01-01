"""Build a disposable Mac pack. Only an explicitly requested, validated pack may be sealed."""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import signal
import subprocess
import tempfile
import sys
import zipfile

DEVICE = '521019d6c244082653b61a24c4ecaab3224fbc78'
CORE = '733ec93c4b6e41e9b08eef71c7062a9f4758418f'
UEFI = 'f8cd5789f33614fabee0901fbb512b050efbaa58'
SOURCE = 'https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos.git'
VERSION = '0.5.26'
BASE = '9780746aa0b88f324f20cb281204a0500f458a3d'
BASE_FILES = {
    'README.md', 'docs/BUILD.md', 'porting.toml', 'scripts/check-low-memory.py',
    'scripts/low_ddr.py', 'scripts/verify_liuqin_fd.py', 'variants/8gb/MemoryMapLib.c',
    'scripts/check-liuqin.py', 'scripts/liuqin_variant.py', 'scripts/build-mac.sh',
    'scripts/package.sh', 'variants/8gb.toml',
}
JOBS = '3'
RESERVE = 8  # GiB, in addition to the estimated next allocation


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def profile_pin(parent, profile):
    require(profile in ('base', 'daily'), 'Unknown build profile')
    profiles = json.loads((parent / 'profiles.json').read_bytes())
    require(set(profiles) == {'base', 'daily'}, 'Invalid profile manifest')
    pin = profiles[profile]
    require(set(pin) == {'source_commit', 'source_tree', 'patch_sha256', 'features'} and
            re.fullmatch('[a-f0-9]{40}', pin['source_tree']) and
            re.fullmatch('[a-f0-9]{40}', pin['source_commit']) and
            re.fullmatch('[a-f0-9]{64}', pin['patch_sha256']) and
            profiles['base']['patch_sha256'] != profiles['daily']['patch_sha256'],
            'Missing or ambiguous source pins')
    features = pin['features']
    daily = 'D01 D02 D03 D05 D06 D09 L01 L02 L03 L04 L05'.split()
    require(features == (daily if profile == 'daily' else []), 'Unexpected feature set')
    if profile == 'base':
        require(pin['source_commit'] == BASE and not features, 'Invalid base revision or features')
    else:
        require(pin['source_commit'] not in (BASE, DEVICE) and features, 'Daily source or features missing')
    patch = parent / (profile + '.patch')
    require(patch.is_file() and not patch.is_symlink() and patch.stat().st_size > 0 and
            file_hash(patch) == pin['patch_sha256'], 'Missing or incorrect source patch')
    return patch, pin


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


# Only reviewed public filenames and fixed signal names may leave the runner.
PUBLIC_SOURCES = set(b'''
    CpuFreqProbe.cpp CpuLevelPolicy.h InteractionControl.h InteractionInput.h InteractionInput.m
    InteractionMenu.m InteractionMenu.h InteractionMenuTest.c ThermalProbe.cpp TouchProbe.cpp
    LoginFirst.c LoginFirst.m PongAdrenoPlatform.cpp GopFramebuffer.cpp LiuqinRefresh.cpp
    LiuqinRefresh.c LiuqinRefresh.m NativeHidInput.cpp AdspProbe.cpp AppleARMBacklight.cpp
    BootDiagExport.c ButtonProbe.cpp HidInputProbe.cpp LegacyDisplayProbe.cpp LidClamshell.h
    LiuqinAppsSmmu.c LiuqinAppsSmmu.h LiuqinKeyboard.cpp LiuqinPanelRate.cpp LiuqinPenService.cpp
    LiuqinPenTracker.h LiuqinSleep.cpp LiuqinStatus.cpp PenChargeDecode.h ShengBattery.cpp
    ShengBattmgr.c ShengBattmgr.h TouchReload.h AbsentProbes.cpp AbsentProbes.c IOHIDEventService.h
    LiuqinStatus.h ThermalProbe.h IOLLEvent.h IOHIDParameter.h TargetConditionals.h IOHIDDevice.h
    IOHIDEvent.h IOHIDEventTypes.h IOHIDUsageTables.h IOHIDKeys.h LegacyDisplaySupport27.cpp
    NativeLegacyDisplay.cpp BacklightProbe.cpp KeyboardCover.cpp BluetoothProbe.cpp AudioProbe.cpp
'''.split())
ARCHIVES = b'''
    build-corecrypto-14 build-libpthread-kernel build-sheng-source-storage
    fetch-liuqin-adreno-firmware build-liuqin-adreno-kits build-adreno740-accelerator
    build-liuqin-ath11k build-liuqin-gop-display-27 build-fileset-release-reference
'''.split()
KERNEL_STEPS = {b'XNU': 'XNU', b'final XNU': 'final XNU',
                b'bootstrap pass for compile records and kernel headers': 'bootstrap',
                b'prepare storage headers': 'storage headers'}
for component in ('ArmDTPlatform', 'ArmCpu', 'ShengUfs', 'RamBlock', 'AppleKeyStoreState'):
    KERNEL_STEPS[b'component-' + component.encode()] = component
KERNEL_SIGNALS = ('undefined symbols', 'duplicate symbol', 'symbol(s) not found', 'file not found',
                  'no such file', 'no member named', 'undeclared identifier', 'unknown type name',
                  'no matching function', 'cannot initialize', 'incompatible', 'redefinition',
                  'conflicting types', 'ambiguous', 'expected expression', 'static assertion failed',
                  'unused-function', 'unused-variable', 'unused-parameter', 'unused-const-variable',
                  'implicit-function-declaration', 'implicit-int-conversion', 'sign-compare',
                  'missing-field-initializers', 'inconsistent-missing-override', 'deprecated-declarations',
                  'uninitialized', 'deprecated-volatile', 'vtable', 'discriminator', 'timeoutexpired', 'fatal error:', ': error:')


def report_positions(log, start, kernel):
    # UniXNU can deliberately fail its bootstrap link. Keep only the final substep.
    log.seek(start)
    step, hits, frames, signals, inputs = None, {}, {}, {}, {}
    while line := log.readline(65536):
        if kernel and line.startswith(b'== kernel: '):
            label = line[len(b'== kernel: '):].strip()
            step = KERNEL_STEPS.get(label, 'other')
            archive = re.fullmatch(rb'archive-[0-9]{2}-([a-z0-9-]+)', label)
            if archive and archive[1] in ARCHIVES:
                step = label.decode('ascii')
            continue
        if b'error:' in line and len(hits) < 12:
            match = re.search(rb'(?:^|/)([A-Za-z0-9]+\.[a-z]+):([0-9]{1,6}:[0-9]{1,6}): (?:fatal )?error:', line)
            if match and match[1] in PUBLIC_SOURCES:
                location = (match[1] + b':' + match[2]).decode('ascii')
                warning = re.search(rb'\[(?:-Werror,)?-W([a-z0-9-]+)\]', line)
                if warning and warning[1].decode('ascii') in KERNEL_SIGNALS:
                    location += ' [' + warning[1].decode('ascii') + ']'
                hits[location] = None
        if not kernel:
            continue
        if line.lstrip().startswith(b'File "') and len(frames) < 6:
            frame = re.match(rb'\s*File "(?:[^"\n]*/)?([a-z0-9-]+)\.py", line ([0-9]{1,6})\b', line)
            if frame and frame[1] in ARCHIVES:
                frames[(frame[1] + b'.py:' + frame[2]).decode('ascii')] = None
        if b'CalledProcessError:' in line or b'file not found' in line:
            for name in re.findall(rb'''(?:/|['"])([A-Za-z0-9]+\.(?:cpp|c|h|m))['"]''', line):
                if name in PUBLIC_SOURCES and len(inputs) < 4:
                    inputs[name.decode('ascii')] = None
        if b'CalledProcessError:' in line or line.startswith(b'+ ') or (b'-W' in line and b'error:' not in line):
            continue
        lower = line.lower()
        for signal_name in KERNEL_SIGNALS:
            if signal_name.encode() in lower:
                signals[signal_name] = None
    if step:
        print('Mac pack: kernel step: ' + step)
    for position in (*hits, *frames):
        print('Mac pack: location: ' + position)
    if inputs:
        print('Mac pack: known inputs: ' + ', '.join(inputs))
    if signals:
        print('Mac pack: kernel signals: ' + ', '.join(signals))


def diagnose(log, pack=False):
    # Never copy raw output, command arguments, paths or exception text to Actions.
    end = log.tell()
    start, part = 0, 'pack entry'
    if pack:
        log.seek(0)
        while line := log.readline(65536):
            # Bootstrap can fail at link time by design. Exclude it from both
            # the source locations and the generic tail once a later step starts.
            if part == 'kernel' and line.startswith(b'== kernel: '):
                start = log.tell() - len(line)
            marker = MARKERS.get(line.strip())
            if marker:
                start, part = log.tell(), marker
                print('Mac pack: entered ' + part)
    report_positions(log, start, part == 'kernel')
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


def seal(folder, target, age, recipient, names, provenance):
    require(folder.resolve() == folder.absolute() and not folder.is_symlink(), 'Unsafe source path')
    entries = {p.relative_to(folder).as_posix(): p for p in folder.rglob('*')}
    require(set(entries) == names == PACK_PATHS, 'Unexpected export layout')
    for path in entries.values():
        require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1, 'Unsafe entry')
    volume, record = entries['volume.bin'], entries['record.json']
    require(volume.stat().st_size == 256 * 2**20 and 0 < record.stat().st_size < 16384, 'Invalid payload')
    info = json.loads(record.read_bytes())
    require(info['seedless_sha256'] == file_hash(volume), 'Payload digest mismatch')
    info.update(provenance)
    record.write_text(json.dumps(info, sort_keys=True, separators=(',', ':')))
    require(record.stat().st_size < 16384, 'Receipt too large')
    firmware = entries['firmware.fd']
    require(firmware.stat().st_size == 3 << 20 and
            info['firmware_sha256'] == file_hash(firmware), 'Invalid 8 GB firmware')
    with tempfile.TemporaryFile() as spool:
        with zipfile.ZipFile(spool, 'w') as archive:
            for name in sorted(names):
                archive.write(entries[name], name)
        spool.seek(0)
        # Transfer receipt covers the exact ZIP, separately from the age ciphertext.
        plain = hashlib.sha256()
        for chunk in iter(lambda: spool.read(1 << 20), b''):
            plain.update(chunk)
        print('Plaintext ZIP SHA256:', plain.hexdigest())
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


def graphics(parent, command, enabled, expected_digest, provenance):
    cache = runpy.run_path(str(parent / 'gpu_cache.py'))
    work = Path('turnip-metal/work')
    bundle = work / 'TurnipMetal.bundle'
    stage('graphics tools', 1, *command, 'gpu_tools')
    require(not work.exists() and not work.is_symlink(), 'Unexpected graphics work directory')
    key = None
    hit = False
    if enabled:
        try:
            key = cache['fingerprint'](command[-1], provenance)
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
    return dict(gpu_cache_hit=hit, gpu_fingerprint=key.decode() if key else None)


def instrument_kernel(recipe):
    anchor = '    build_archives(ctx, env)\n'
    require(recipe.count(anchor) == 1, 'Unexpected kernel recipe')
    return recipe.replace(anchor, anchor + "    log('kernel: final XNU')\n")


def build(parent, recipient, profile):
    # Only fixed public sources. The build does not need Actions credentials or files.
    patch, pin = profile_pin(parent, profile)
    ci_commit = os.environ['GITHUB_SHA']
    require(re.fullmatch('[a-f0-9]{40}', ci_commit), 'Invalid CI revision')
    cache_enabled = os.environ.get('GPU_CACHE_ENABLED') == 'true'
    cache_digest = os.environ.get('GPU_CACHE_DIGEST')
    env = {key: os.environ[key] for key in ('HOME', 'PATH', 'TMPDIR', 'DEVELOPER_DIR')}
    os.environ.clear()
    os.environ.update(env, LANG='en_US.UTF-8', LIUQIN_RAM_GB='8', UNIXNU_PAGE_SIZE='16384',
                      QBT_MACOS_STANDARD_LE_LENGTH='1' if profile == 'daily' else '0',
                      UNIXNU_IPSW_JOBS=JOBS, GIT_TERMINAL_PROMPT='0', CARGO_BUILD_JOBS=JOBS)
    stage('init', 0, 'git', 'init', '-q', 'device')
    stage('fetch', 1, 'git', '-C', 'device', 'fetch', '--depth=1', '--no-tags', SOURCE, DEVICE)
    stage('checkout', 1, 'git', '-C', 'device', 'checkout', '-q', '--detach', 'FETCH_HEAD')
    revision('device', DEVICE)
    stage('profile sources', 0, 'git', '-C', 'device', 'apply', '--index', '--whitespace=error', patch)
    def git(*args):
        return subprocess.check_output(['git', '-C', 'device', *args], stderr=subprocess.DEVNULL).decode()
    changed = set(git('diff', '--cached', '--no-renames', '--name-only', '-z', DEVICE).split('\0')[:-1])
    require({'variants/8gb.toml', 'scripts/check-liuqin.py', 'variants/8gb/MemoryMapLib.c'} <= changed,
            'Missing CSOT or memory adaptations')
    if profile == 'base':
        require(changed <= BASE_FILES, 'Non-base source in base patch')
    else:
        require(changed - BASE_FILES, 'No daily source changes')
    require(git('write-tree').strip() == pin['source_tree'], 'Patched tree does not match reviewed source')
    provenance = dict(pin, profile=profile, version=VERSION, device_revision=DEVICE,
                      core_revision=CORE, uefi_revision=UEFI)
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
    verifier = ['tools/env/bin/python3', '-I', '-B', parent / 'verify_pack.py']
    stage('source profile', 0, *verifier, 'source')
    stage('low DDR', 0, 'tools/env/bin/python3', '-I', '-B', scripts / 'check-low-memory.py')
    if profile == 'daily':
        # Synthetic host tests only. No device data, firmware or authentication services.
        for suite in ('fingerprint', 'fingerprint-db', 'fingerprint-app'):
            stage(suite + ' host', 0, 'tools/env/bin/python3', '-I', '-B', scripts / f'check-{suite}-host.py')
    stage('sources', 8, *command, 'sources')
    revision('UniXNU', CORE)
    revision('uefi-sheng', UEFI)
    prepare_firmware(Path('device'), Path('uefi-sheng'))
    fw = Path('UniXNU/scripts/unixnu/firmware.py')
    fw.write_text(instrument('import sys\n' + fw.read_text(), FW_STEPS, python=True))
    # Build before downloading large images. Only the signed bundle is used later.
    gpu = graphics(parent, command, cache_enabled, cache_digest, provenance)
    stage('images', 30, *command, 'images')
    stage('prepare tables', 13.50, *command, 'prepare_ci')
    cli = Path('UniXNU/scripts/unixnu/cli.py')
    cli.write_text(instrument(cli.read_text(), CORE_STEPS, python=True))
    kernel = cli.with_name('kernel.py')
    kernel.write_text(instrument_kernel(kernel.read_text()))
    driver.write_text(instrument(driver.read_text(), PACK_STEPS))
    stage('Mac pack', 10, *command, 'pack', VERSION)
    stage('seedless volume', 1, *verifier, 'export', profile)
    seal(Path('export'), parent / 'sealed.age', parent / 'age/age', recipient, PACK_PATHS,
         dict(provenance, ci_commit=ci_commit, **gpu))


if __name__ == '__main__' and sys.argv[1:] == ['pins']:
    print(DEVICE, VERSION)
elif __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == 'verify':
    print(profile_pin(Path.cwd(), sys.argv[2])[1]['patch_sha256'])
elif __name__ == '__main__':
    require(len(sys.argv) == 3 and re.fullmatch('age1[a-z0-9]{58}', sys.argv[1]), 'Invalid build inputs')
    require(platform.system() == 'Darwin' and platform.machine() == 'arm64' and
            os.environ.get('GITHUB_ACTIONS') == 'true' and
            os.environ.get('CI_HOST_TYPE') == 'github-hosted', 'Requires a hosted arm64 Mac')
    try:
        os.environ.setdefault('TMPDIR', os.environ['RUNNER_TEMP'])
        parent = Path.cwd()
        with tempfile.TemporaryDirectory(dir=parent) as project:
            try:
                os.chdir(project)
                build(parent, sys.argv[1], sys.argv[2])
            finally:
                os.chdir(parent)
    except Exception as exc:
        raise SystemExit('Build or cleanup error: ' + type(exc).__name__) from None
