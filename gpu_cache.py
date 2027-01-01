"""Disposable Mac build: cache pinned public LLVM inputs and one authenticated GPU bundle."""
import hashlib
import json
from pathlib import Path
import shutil
import stat
import subprocess
import zipfile


MANIFEST = 'b1d4815a7ca50c6f1c8188fb2c5a292c157b471614b7f171344e12505bc3c9ec'
LLVM = {'llvm', 'cmake', 'third-party'}
FILES = ('Info.plist', 'MacOS/TurnipMetal', 'Resources/libAdrenoCompiler.dylib',
         'Resources/compiler.identity', '_CodeSignature/CodeResources')
LIMIT = 128 << 20


def regular(path, limit=LIMIT):
    s = path.lstat()
    return stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and 0 < s.st_size <= limit


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def llvm_inputs(parent, scratch):
    # Keep only the three *original*, digest-checked public downloads until the
    # scratch directory goes away. Never restore extracted trees or stamp files.
    manifest = Path('device/userland/metal/build/sources.json')
    recipe = Path('device/scripts/build-turnip-metal.py')
    source = recipe.read_text()
    unlink = '        archive.unlink()\n        stamp.write_text(digest)'
    if digest(manifest) != MANIFEST or source.count(unlink) != 1:
        print('LLVM cache: recipe changed, using upstream downloads')
        return {}
    pins = json.loads(manifest.read_bytes())['llvm']['sha256']
    if set(pins) != LLVM:
        return {}
    recipe.write_text(source.replace(unlink, '        stamp.write_text(digest)'))
    local = scratch / 'llvm'
    local.mkdir()
    cache = parent / 'llvm-public'
    if cache.is_dir() and not cache.is_symlink():
        for name, wanted in pins.items():
            path = cache / (name + '.tar.xz')
            try:
                if regular(path, 256 << 20) and digest(path) == wanted:
                    shutil.copyfile(path, local / path.name)
            except OSError:
                (local / path.name).unlink(missing_ok=True)
    restored = len(list(local.glob('*.tar.xz')))
    print(f'LLVM cache: {restored}/3 verified downloads')
    return pins if restored < len(pins) else {}


def save_llvm(parent, scratch, pins):
    if set(pins) != LLVM:
        return
    cache = parent / 'llvm-public'
    cache.mkdir(exist_ok=True)
    if cache.is_symlink() or not cache.is_dir():
        return
    for name, wanted in pins.items():
        path = scratch / 'llvm' / (name + '.tar.xz')
        if not regular(path, 256 << 20) or digest(path) != wanted:
            return
        path.replace(cache / path.name)
    (parent / 'llvm-ready').touch(exist_ok=False)


def fingerprint(driver, provenance):
    # The Actions key locates candidates. The authenticated archive must match
    # the actual patched GPU sources and resolved tools, not just a branch name.
    h = hashlib.sha256()

    def add(data):
        h.update(len(data).to_bytes(8, 'big') + data)

    add(json.dumps(provenance, sort_keys=True, separators=(',', ':')).encode())
    for cmd in (['xcodebuild', '-version'], ['xcrun', '--sdk', 'iphoneos', '--show-sdk-build-version'], ['xcrun', '--sdk', 'macosx', '--show-sdk-build-version'],
                ['xcrun', 'clang', '--version'], ['sw_vers', '-buildVersion'], ['uname', '-m'],
                ['turnip-metal/venv/bin/python3', '-m', 'pip', 'freeze', '--all']):
        add(subprocess.check_output(cmd, stderr=subprocess.DEVNULL))
    records = sorted(Path('tools/env/conda-meta').glob('*.json'))
    if not records:
        raise ValueError('No resolved toolchain')
    for record in records:
        add(record.name.encode())
        checksum = json.loads(record.read_bytes()).get('sha256')
        if not isinstance(checksum, str) or len(checksum) != 64:
            raise ValueError('Missing tool checksum')
        add(checksum.encode())
    paths = [Path(driver), Path(__file__), Path(__file__).with_name('fang-pack.py')]
    paths.extend(Path('device') / name for name in (
        'scripts/build-turnip-metal.py', 'unixnu.lock', 'feeds.toml', 'board.toml',
        'variants/8gb.toml', 'configs/liuqin_macos_defconfig'))
    if not all(p.is_file() for p in paths):
        raise ValueError('Incomplete build configuration')
    for folder in ('device/userland/metal', 'device/drivers/LiuqinGpu', 'device/drivers/LiuqinAdreno',
                   'device/patches'):
        if not Path(folder).is_dir():
            raise ValueError('Missing GPU inputs')
        paths.extend(sorted(Path(folder).rglob('*')))
    for path in paths:
        if path.is_symlink():
            raise ValueError('Unexpected linked input')
        if path.is_file():
            add((path.name if path.is_absolute() else path.as_posix()).encode())
            add(path.read_bytes())
    return h.hexdigest().encode()


def restore(archive, key, bundle, expected_digest):
    # Bind the staged ZIP to the bytes authenticated by the isolated Node step.
    if not archive.exists() or not regular(archive) or digest(archive) != expected_digest:
        return False
    with zipfile.ZipFile(archive) as z:
        if z.comment != key or sorted(z.namelist()) != sorted(FILES):
            return False
        for entry in z.infolist():
            if entry.compress_type != zipfile.ZIP_STORED or not 0 < entry.file_size <= LIMIT:
                return False
            dest = bundle / 'Contents' / entry.filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open('xb') as out:
                out.write(z.read(entry))
            dest.chmod(0o755 if entry.filename.startswith('MacOS/') or dest.suffix == '.dylib' else 0o644)
    return True


def save(archive, key, bundle):
    contents = bundle / 'Contents'
    if contents.is_symlink() or bundle.is_symlink():
        return
    paths = list(contents.rglob('*'))
    if any(p.is_symlink() for p in paths) or sorted(p.relative_to(contents).as_posix()
            for p in paths if not p.is_dir()) != sorted(FILES):
        return
    if not all(regular(contents / name) for name in FILES):
        return
    tmp = archive.with_suffix('.tmp')
    with zipfile.ZipFile(tmp, 'x') as z:
        z.comment = key
        for name in FILES:
            z.write(contents / name, name)
    if regular(tmp):
        tmp.replace(archive)


def signed(bundle):
    for path in (bundle / 'Contents/Resources/libAdrenoCompiler.dylib', bundle):
        if subprocess.run(['codesign', '--verify', '--strict', path], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode:
            return False
    return True
