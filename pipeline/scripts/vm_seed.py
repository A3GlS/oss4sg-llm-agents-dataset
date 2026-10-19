#!/usr/bin/env python3
"""Generate the two-file NoCloud cidata ISO without a root mount or ISO utilities."""
from datetime import datetime, timezone
from pathlib import Path
import struct

USER_DATA = '''#cloud-config
preserve_hostname: false
disable_root: true
ssh_pwauth: false
users:
  - name: agent
    shell: /bin/bash
    groups: [sudo]
    sudo: ALL=(ALL) NOPASSWD:ALL
    lock_passwd: true
write_files:
  - path: /etc/systemd/system/serial-getty@ttyS0.service.d/override.conf
    permissions: '0644'
    content: |
      [Service]
      ExecStart=
      ExecStart=-/sbin/agetty --autologin agent --noclear --keep-baud 115200,57600,38400,9600 - $TERM
  - path: /home/agent/.bashrc
    owner: agent:agent
    permissions: '0644'
    defer: true
    content: |
      export PS1='VM$ '
      export TERM=dumb
package_update: true
package_upgrade: false
packages:
  - python3
  - python3-venv
  - python3-pip
  - git
  - curl
  - ca-certificates
  - ripgrep
  - jq
  - cloud-guest-utils
  - e2fsprogs
runcmd:
  - [mkdir, -p, /home/agent/workspace]
  - [chown, agent:agent, /home/agent/workspace]
  - [systemctl, daemon-reload]
  - [systemctl, enable, --now, serial-getty@ttyS0.service]
  - [systemctl, restart, serial-getty@ttyS0.service]
'''
BLOCK = 2048


def both16(value):
    return struct.pack('<H', value) + struct.pack('>H', value)


def both32(value):
    return struct.pack('<I', value) + struct.pack('>I', value)


def iso_bytes(name, user_data=USER_DATA):
    """ISO9660 level-1 directory plus Rock Ridge exact lowercase filenames.

    No boot sector is needed: QEMU exposes this read-only as a data CD/disk.
    Names visible to cloud-init are precisely user-data and meta-data.
    """
    date = datetime.now(timezone.utc)
    short_date = bytes((date.year - 1900, date.month, date.day, date.hour, date.minute, date.second, 0))
    files = [(b'USER_DAT.;1', b'user-data', user_data.encode()),
             (b'META_DAT.;1', b'meta-data',
              f'instance-id: study-{name}-baseline-v2\nlocal-hostname: study-{name}\n'.encode())]
    root_sector, next_sector = 20, 21
    locations = []
    for iso_name, rr_name, content in files:
        locations.append((iso_name, rr_name, content, next_sector))
        next_sector += max(1, (len(content) + BLOCK - 1) // BLOCK)

    def record(identifier, sector, size, directory=False, system_use=b''):
        length = 33 + len(identifier) + (1 if len(identifier) % 2 == 0 else 0) + len(system_use)
        result = bytes((length, 0)) + both32(sector) + both32(size) + short_date
        result += bytes((2 if directory else 0, 0, 0)) + both16(1) + bytes((len(identifier),)) + identifier
        if len(identifier) % 2 == 0:
            result += b'\0'
        return result + system_use

    # SUSP SP/ER announces Rock Ridge; NM records preserve the hyphens exactly.
    er_identifier = b'RRIP_1991A'
    er = b'ER' + bytes((8 + len(er_identifier), 1, len(er_identifier), 0, 0, 1)) + er_identifier
    root = record(b'\0', root_sector, BLOCK, True, b'SP\x07\x01\xbe\xef\x00' + er)
    root += record(b'\1', root_sector, BLOCK, True)
    for iso_name, rr_name, content, sector in locations:
        nm = b'NM' + bytes((5 + len(rr_name), 1, 0)) + rr_name
        root += record(iso_name, sector, len(content), system_use=nm)
    if len(root) > BLOCK:
        raise ValueError('NoCloud root directory does not fit one ISO sector.')
    path_le = bytes((1, 0)) + struct.pack('<I', root_sector) + struct.pack('<H', 1) + b'\0\0'
    path_be = bytes((1, 0)) + struct.pack('>I', root_sector) + struct.pack('>H', 1) + b'\0\0'
    pvd = bytearray(BLOCK)
    pvd[:8] = b'\x01CD001\x01\x00'
    pvd[8:40] = b'OSS4SG'.ljust(32)
    pvd[40:72] = b'CIDATA'.ljust(32)
    pvd[80:88] = both32(next_sector)
    pvd[120:124] = both16(1)
    pvd[124:128] = both16(1)
    pvd[128:132] = both16(BLOCK)
    pvd[132:140] = both32(len(path_le))
    pvd[140:144] = struct.pack('<I', 18)
    pvd[148:152] = struct.pack('>I', 19)
    pvd[156:190] = record(b'\0', root_sector, BLOCK, True)
    pvd[190:318] = b'OSS4SG NOCLOUD'.ljust(128)
    for begin, end in ((318, 446), (446, 574), (574, 702), (702, 739), (739, 776), (776, 813)):
        pvd[begin:end] = b' '.ljust(end - begin)
    full_date = date.strftime('%Y%m%d%H%M%S').encode() + b'00\0'
    for begin in (813, 830, 847, 864):
        pvd[begin:begin + 17] = full_date
    pvd[881] = 1
    output = bytearray(next_sector * BLOCK)
    output[16 * BLOCK:17 * BLOCK] = pvd
    output[17 * BLOCK:17 * BLOCK + 7] = b'\xffCD001\x01'
    output[18 * BLOCK:18 * BLOCK + len(path_le)] = path_le
    output[19 * BLOCK:19 * BLOCK + len(path_be)] = path_be
    output[root_sector * BLOCK:root_sector * BLOCK + len(root)] = root
    for _, _, content, sector in locations:
        output[sector * BLOCK:sector * BLOCK + len(content)] = content
    return bytes(output)


def prepare_seed(name, destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        return destination
    temporary = destination.with_suffix('.iso.tmp')
    temporary.write_bytes(iso_bytes(name))
    temporary.chmod(0o600)
    temporary.replace(destination)
    return destination
