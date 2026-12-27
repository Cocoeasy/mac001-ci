"""Seal verified mac001 outputs on the runner or receive them on the owner's machine."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = 'hfs-root-liuqin-mac001.simg'
BOOTS = ('shim-boot-liuqin-mac001.img', 'shim-boot-liuqin-mac001-hfs-init.img')
MANIFEST = 'manifest.json'
CHUNK = 4 << 20
PARTS = 4


def transfer(src, dst, digest, remaining=None):
    while remaining is None or remaining > 0:
        data = src.read(CHUNK if remaining is None else min(remaining, CHUNK))
        if not data:
            if remaining:
                raise EOFError('Image truncated')
            return
        digest.update(data)
        dst.write(data)
        if remaining is not None:
            remaining -= len(data)


def encrypt(command, path, src, digest, size):
    with subprocess.Popen([*command, '-o', path], stdin=subprocess.PIPE) as child:
        with child.stdin:
            transfer(src, child.stdin, digest, size)
        if child.wait():
            raise RuntimeError(f'Encryption failed for {path.name}')


def seal(age, dest, recipient):
    images = Path('images')
    dest.mkdir(mode=0o700)
    boot = dest / 'boot'
    boot.mkdir()
    command = [age, '-r', recipient]
    files = {}
    for name in BOOTS:
        digest = hashlib.sha256()
        with (images / name).open('rb') as src:
            encrypt(command, boot / (name + '.age'), src, digest, None)
            files[name] = {'bytes': src.tell(), 'sha256': digest.hexdigest()}
    # Each piece is an independent age file. No temporary plaintext copies.
    digest = hashlib.sha256()
    size = (images / ROOT).stat().st_size
    if size < PARTS:
        raise ValueError('Missing root image data')
    with (images / ROOT).open('rb') as src:
        for part in range(1, PARTS + 1):
            remaining = size * part // PARTS - src.tell()
            encrypt(command, dest / f'root-{part}.age', src, digest, remaining)
        if src.read(1):
            raise ValueError('Root image grew during delivery')
    files[ROOT] = {'bytes': size, 'sha256': digest.hexdigest()}
    manifest = dict(images=files, build=os.environ['GITHUB_SHA'], upstream=os.environ['UPSTREAM'],
                    run=os.environ['GITHUB_RUN_ID'], device='liuqin 8/128', os='27.3 26C5035r',
                    requires='dedicated 32 GiB hfs', hardware_tested=False, wifi=False,
                    bluetooth=False, data_reset_image=BOOTS[1])
    data = (json.dumps(manifest, indent=2) + '\n').encode()
    subprocess.run([*command, '-o', boot / (MANIFEST + '.age')], input=data, check=True)
    print('mac001 manifest SHA256', hashlib.sha256(data).hexdigest())


def receive(age, dest, identity, source, expected):
    # source follows the directory layout of `gh run download` (all artifacts).
    if dest.exists():
        raise FileExistsError(dest)
    command = [age, '-d', '-i', identity]
    boot = source / 'mac001-boot'
    data = subprocess.check_output([*command, boot / (MANIFEST + '.age')])
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('Manifest does not match the selected run')
    files = json.loads(data)['images']
    if set(files) != {ROOT, *BOOTS}:
        raise ValueError('Unexpected image set')
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / 'images'
        stage.mkdir()
        (stage / MANIFEST).write_bytes(data)
        paths = {name: [boot / (name + '.age')] for name in BOOTS}
        paths[ROOT] = [source / f'mac001-root-{i}' / f'root-{i}.age' for i in range(1, PARTS+1)]
        for name, parts in paths.items():
            info = files[name]
            digest = hashlib.sha256()
            with (stage / name).open('xb') as out:
                for part, path in enumerate(parts, 1):
                    with subprocess.Popen([*command, path], stdout=subprocess.PIPE) as child:
                        with child.stdout:
                            transfer(child.stdout, out, digest)
                        if child.wait():
                            raise RuntimeError(f'Cannot decrypt part {part} of {name}')
            if (stage / name).stat().st_size != info['bytes'] or digest.hexdigest() != info['sha256']:
                raise ValueError(f'Invalid image: {name}')
            print('Verified', name, info['bytes'], info['sha256'])
        stage.rename(dest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True)
    for function in (seal, receive):
        sub = modes.add_parser(function.__name__)
        sub.set_defaults(function=function)
        sub.add_argument('age', type=Path)
        sub.add_argument('dest', type=Path)
        if function == seal:
            sub.add_argument('recipient')
        else:
            sub.add_argument('identity', type=Path)
            sub.add_argument('source', type=Path)
            sub.add_argument('expected', help='Manifest SHA256 from the selected build log')
    options = vars(parser.parse_args())
    options.pop('function')(**options)
