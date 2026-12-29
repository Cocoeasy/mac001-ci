"""Build a disposable Mac pack. Only an explicitly requested, validated pack may be sealed."""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import tempfile
import sys
import zipfile

DEVICE = 'e2381adf2239e251fda1be57365df6799e0df867'
CORE = '733ec93c4b6e41e9b08eef71c7062a9f4758418f'
UEFI = 'f8cd5789f33614fabee0901fbb512b050efbaa58'
SOURCE = 'https://github.com/fangjiejiee/xiaomi-pad-6pro-2-macos.git'
VERSION = '0.1.7'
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
    'installer assembly': 'python3 "$DEVICE/scripts/make-installer-pack.py"',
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
    change('tools|sources|images|driver|system)', 'tools|sources|images|driver|prepare_ci|system)')
    start = text.index('\nsystem() {')
    end = text.index('\ncase "${1:-}" in', start)
    return text[:start] + '''
prepare_ci() {
  export UNIXNU_DEVICE="$DEVICE/build/liuqin-device-8gb"
  variant_device >/dev/null
  cd "$DEVICE"
  python3 scripts/prepare-macos-install.py --page-size 16k
}

system() {
  export UNIXNU_DEVICE="$DEVICE/build/liuqin-device-8gb"
  cd "$DEVICE"
  python3 scripts/build-userdata-macos.py --page-size 16k
  test -s "$WORK/userdata/userdata-root.img"
  test -s "$WORK/userdata/userdata-root.json"
}
''' + text[end:]


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def verify_pack(folder):
    info = json.loads((folder / 'pack.json').read_bytes())
    # This PR's description lives in [board], not the pack's top-level label.
    args = info['kernel_args'].split()
    require(info['version'] == VERSION and 'gpu-turnip=1' in args and
            [arg for arg in args if arg.startswith('touch-fw=')] == ['touch-fw=1'],
            'Wrong pack version, driver or touch variant')
    require('26C5035r' in info['name'], 'Wrong OS build')
    require([w['name'] for w in info['system']['windows']] == ['OS', 'SystemOS', 'App'],
            'Incomplete system layout')
    require(set(info['files']) == PACK_FILES,
            'Missing pack inputs')
    for name, digest in info['files'].items():
        require(Path(name).name == name and file_hash(folder / name) == digest,
                'Invalid pack file')
    seed = json.loads((folder / 'seed/sizes.json').read_bytes())
    require(set(seed['sizes']) == {str(n) for n in range(24, 481, 4)}, 'Incomplete Data templates')
    stage('template check', 0, 'tools/env/bin/python3', '-I', '-B', '-c', '''
import sys
from pathlib import Path
sys.path.insert(0, str(Path('device/installer/tablet').resolve()))
from seed import for_size
for gib in range(24, 481, 4):
    if for_size(Path(sys.argv[1]), gib)[1] != gib * 2**30:
        raise SystemExit(1)
''', folder / 'seed')
    print('Validated: 8GB/128GB Mac pack, 3 windows, 115 templates.')


PACK_FILES = {'front.bin', 'manifest.bin', 'page.bin', 'payload.zst', 'tail.dtb'}
PACK_PATHS = PACK_FILES | {'pack.json', 'seed/seed.dbr', 'seed/sizes.bin', 'seed/sizes.json'}


def seal(folder, target, age, recipient, names):
    require(folder.resolve() == folder.absolute() and not folder.is_symlink(), 'Unsafe source path')
    entries = {p.relative_to(folder).as_posix(): p for p in folder.rglob('*')}
    directories = {'seed'} if names == PACK_PATHS else set()
    require(set(entries) == names | directories, 'Unexpected export layout')
    for name, path in entries.items():
        require(not path.is_symlink() and (path.is_dir() if name in directories else
                path.is_file() and path.stat().st_nlink == 1 and path.stat().st_size > 0), 'Unsafe export entry')
    require(sum(entries[n].stat().st_size for n in names) < 512 * 2**20, 'Export too large')
    if names == PACK_PATHS:
        require(set(json.loads(entries['pack.json'].read_bytes())['files']) == PACK_FILES, 'Unexpected pack hashes')
    else:
        about = json.loads(entries['base.json'].read_bytes())
        image = entries['base.img']
        require(about['version'] == VERSION and about['size'] == image.stat().st_size and
                about['sha256'] == file_hash(image), 'Invalid Linux base')
    with tempfile.TemporaryFile() as spool:
        with zipfile.ZipFile(spool, 'w') as archive:
            for name in sorted(names):
                archive.write(entries[name], name)
        spool.seek(0)
        with target.open('xb') as encrypted:
            subprocess.run([age, '-r', recipient], stdin=spool, stdout=encrypted, check=True)
    print('Sealed SHA256:', file_hash(target))


def build(parent, recipient):
    # Only fixed public sources. The build does not need Actions credentials or files.
    env = {key: os.environ[key] for key in ('HOME', 'PATH', 'TMPDIR', 'DEVELOPER_DIR')}
    os.environ.clear()
    os.environ.update(env, LANG='en_US.UTF-8', LIUQIN_RAM_GB='8', UNIXNU_PAGE_SIZE='16384',
                      UNIXNU_IPSW_JOBS=JOBS, GIT_TERMINAL_PROMPT='0', CARGO_BUILD_JOBS=JOBS)
    stage('init', 0, 'git', 'init', '-q', 'device')
    stage('fetch', 1, 'git', '-C', 'device', 'fetch', '--depth=1', '--no-tags', SOURCE, DEVICE)
    stage('checkout', 1, 'git', '-C', 'device', 'checkout', '-q', '--detach', 'FETCH_HEAD')
    revision('device', DEVICE)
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
    stage('tools', 6, *command, 'tools')
    stage('sources', 8, *command, 'sources')
    revision('UniXNU', CORE)
    revision('uefi-sheng', UEFI)
    prepare_firmware(Path('device'), Path('uefi-sheng'))
    fw = Path('UniXNU/scripts/unixnu/firmware.py')
    fw.write_text(instrument('import sys\n' + fw.read_text(), FW_STEPS, python=True))
    # Build before downloading large images. Only the signed bundle is used later.
    with tempfile.TemporaryDirectory(dir='.') as tmp:
        work = Path('turnip-metal/work')
        scratch = Path(tmp).resolve()
        work.parent.mkdir()
        work.symlink_to(scratch, target_is_directory=True)
        stage('graphics', 10, *command, 'driver')
        work.unlink()
        work.mkdir()
        (scratch / 'TurnipMetal.bundle').rename(work / 'TurnipMetal.bundle')
    stage('driver verification', 0, 'codesign', '--verify', '--strict', work / 'TurnipMetal.bundle')
    stage('images', 30, *command, 'images')
    stage('prepare tables', 13.50, *command, 'prepare_ci')
    stage('root image', 16.40, *command, 'system')
    cli = Path('UniXNU/scripts/unixnu/cli.py')
    cli.write_text(instrument(cli.read_text(), CORE_STEPS, python=True))
    driver.write_text(instrument(driver.read_text(), PACK_STEPS))
    stage('Mac pack', 10, *command, 'pack', VERSION)
    stage('variant check', 0, 'tools/env/bin/python3', '-I', '-c', '''
import tomllib
from pathlib import Path
board = tomllib.loads(Path('device/build/liuqin-device-8gb/board.toml').read_text())
if not (board['firmware']['defines']['LIUQIN_RAM_GB'] == '8' and
        board['userdata']['last_lba'] == 30491642 and
        board['payload']['runtime']['data_gib'] == 80 and
        board['payload']['adt']['owned_memory_size'] == '0x100000000'):
    raise SystemExit(1)
''')
    folder = Path('pack') / VERSION
    verify_pack(folder)
    if recipient:
        seal(folder, parent / 'sealed.age', parent / 'age/age', recipient, PACK_PATHS)


if __name__ == '__main__' and sys.argv[1:] == ['pins']:
    print(DEVICE, VERSION)
elif __name__ == '__main__' and sys.argv[1:2] == ['linux']:
    seal(Path('linux-base'), Path('sealed.age'), Path('age/age'), sys.argv[2], {'base.img', 'base.json'})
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
