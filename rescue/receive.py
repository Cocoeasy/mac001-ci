"""Listen only. Compare the complete RAM report with a host-held SHA-256 inventory."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time


def baseline(root, pinned):
    raw = (root/'manifest.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != pinned:
        raise ValueError('Unexpected local manifest')
    m = json.loads(raw)
    if m['device'] != 'liuqin' or m['model'] != '23046RP50C' or m['block_bytes'] != 4096:
        raise ValueError('Wrong device family')
    expected = {}
    for letter in 'abcdef':
        for side, size in [('front', 24576), ('end', 20480)]:
            name = f'sd{letter}-{side}.bin'
            buf = (root/name).read_bytes()
            digest = hashlib.sha256(buf).hexdigest()
            if len(buf) != size or m['files'][name]['sha256'] != digest:
                raise ValueError(name)
            expected[name] = digest
    return expected


def verify(line, expected):
    items = line.decode('ascii').split()
    if len(items) < 5 or items[0] != 'LQRO1':
        raise ValueError('Incomplete serial response')
    if items[1] != '0':
        raise ValueError('Probe failed at storage.h line '+items[1]+' gear/partitions/error delta '+' '.join(items[2:5]))
    if len(items) != 18 or sorted(items[5]) != list('abcdef') or not all(
            re.fullmatch('[a-f0-9]{64}', digest) for digest in items[6:]):
        raise ValueError('Invalid digest report')
    different = [name for (name, digest), actual in zip(expected.items(), items[6:], strict=True) if digest != actual]
    return dict(gear=items[2], partitions=int(items[3]), new_scsi_errors=int(items[4]),
                lun_letters=items[5], different=different, matched=12-len(different),
                passed=not different and items[2:5] == ['HS_GEAR3', '132', '0'])


def ports():
    from serial.tools import list_ports
    return [p.device for p in list_ports.comports() if
            (p.vid, p.pid, p.serial_number) == (0x1d6b, 0x0104, 'LIUQINRO01')]


def listen(expected, timeout=100):
    import serial
    end = time.monotonic()+timeout
    last = 'No matching USB serial port'
    while time.monotonic() < end:
        candidates = ports()
        if len(candidates) > 1:
            raise ValueError('Ambiguous USB device')
        if not candidates:
            time.sleep(0.4)
            continue
        try:
            with serial.Serial(candidates[0], 115200, timeout=1.5) as stream:
                last = 'Port found, no complete frame'
                previous = None
                while time.monotonic() < end:
                    line = stream.read_until(b'\n', 1536)
                    if line.startswith(b'LQRO1 ') and line.endswith(b'\n'):
                        if previous == line:
                            return verify(line, expected)
                        previous = line
        except serial.SerialException as e:
            last = str(e)
            time.sleep(0.4)
    raise TimeoutError(last)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('backup', type=Path)
    parser.add_argument('manifest_sha256')
    args = parser.parse_args()
    result = listen(baseline(args.backup, args.manifest_sha256))
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['passed'] else 1)
