"""Finish the first N repositories of a stopped, stored, streaming ZIP.

This reads ZIP headers/descriptors, without reopening exports or checking payloads.
The original packaging process must be stopped before running this inside Slurm.
"""
import csv
import hashlib
import io
import json
import mmap
import os
from pathlib import Path
import struct
import sys
import zipfile


def prefix_entries(path, allowed):
    entries, seen, pos = [], set(), 0
    with path.open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        while pos + 30 <= len(data):
            fields = struct.unpack_from('<4s5H3I2H', data, pos)
            sig, version, flags, method, tm, dt, crc, compressed, size, nl, el = fields
            if sig != b'PK\x03\x04':
                raise ValueError('Expected local ZIP header at ' + str(pos))
            name = data[pos+30:pos+30+nl].decode('utf-8' if flags & 2048 else 'cp437')
            repository = '/'.join(name.split('/')[1:3]) if name.startswith('repositories/') else None
            if repository and repository not in allowed:
                if seen != allowed:
                    raise ValueError('Requested repositories are not a complete prefix')
                return pos, entries
            if method != zipfile.ZIP_STORED:
                raise ValueError('Recovery requires stored ZIP members')
            start = pos + 30 + nl + el
            if flags & 8:
                wide = compressed == 0xffffffff or size == 0xffffffff
                fmt = '<4sIQQ' if wide else '<4sIII'
                length = struct.calcsize(fmt)
                offset = start
                while True:
                    offset = data.find(b'PK\x07\x08', offset)
                    if offset < 0 or offset + length > len(data):
                        raise ValueError('Complete data descriptor missing')
                    _, crc, compressed, size = struct.unpack_from(fmt, data, offset)
                    if compressed == size == offset - start:
                        break
                    offset += 4
                end = offset + length
            else:
                end = start + compressed
            if repository:
                seen.add(repository)
                date = (1980+(dt>>9), (dt>>5)&15, dt&31, tm>>11, (tm>>5)&63, (tm&31)*2)
                info = zipfile.ZipInfo(name, date)
                info.compress_type = method
                info.flag_bits = flags
                info.CRC, info.compress_size, info.file_size = crc, compressed, size
                info.header_offset = pos
                info.external_attr = 0o100644 << 16
                entries.append(info)
            pos = end
    raise ValueError('No following repository boundary found')


def main():
    old, output, count = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
    output.mkdir(parents=True, exist_ok=True)
    config = json.loads((old/'config.json').read_text())
    stopped = json.loads((old/'switch-to-300.json').read_text())
    exports = config['exports'][:count]
    filename = 'oss4sg-' + str(count) + '-projects-20261008.zip'
    partial = Path(stopped['tmpdir']) / config['filename']
    allowed = {e['repository'] for e in exports}
    boundary, entries = prefix_entries(partial, allowed)
    (output/'status.json').write_text(json.dumps({'state':'finishing_zip','projects':count,'retained_zip_bytes':boundary,'files':len(entries)},indent=2)+'\n')
    snapshot = dict(config['snapshot'])
    snapshot.update(saved_exports=count, export_receipts=[e['receipt'] for e in exports], scope='First '+str(count)+' saved exports in the frozen 395-export snapshot')
    rows = list(csv.DictReader(io.StringIO((old/'repository-index.csv').read_text())))
    rows = [row for row in rows if (row.get('repository') or row.get('repository_key')) in allowed]
    if len(rows) != count:
        raise ValueError('Index must contain exactly the requested repositories')
    text = io.StringIO(newline='')
    writer = csv.DictWriter(text, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    readme = 'OSS4SG saved exports: '+str(count)+' repositories.\n\nEach repository is under repositories/<owner>/<repository>/.\nThe index lists included repositories and original export locations.\nThese are saved exports, not verified data. Original exports remain unchanged.\nThe snapshot covers the first '+str(count)+' exports from the frozen 395-export download request.\n'
    with partial.open('r+b') as stream:
        stream.truncate(boundary); stream.seek(boundary)
        with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            archive.filelist = entries
            archive.NameToInfo = {i.filename:i for i in entries}
            archive.writestr('README.txt',readme)
            archive.writestr('collection-snapshot.json',json.dumps(snapshot,indent=2)+'\n')
            archive.writestr('repository-index.csv',text.getvalue())
        stream.flush(); os.fsync(stream.fileno())
    (output/'repository-index.csv').write_text(text.getvalue())
    (output/'collection-snapshot.json').write_text(json.dumps(snapshot,indent=2)+'\n')
    (output/'status.json').write_text(json.dumps({'state':'saving_archive','projects':count,'archive_bytes':partial.stat().st_size},indent=2)+'\n')
    final = output/filename
    digest = hashlib.sha256()
    with partial.open('rb') as source, final.with_suffix('.zip.partial').open('wb') as target:
        while True:
            block = source.read(8*1024*1024)
            if not block:break
            target.write(block); digest.update(block)
        target.flush(); os.fsync(target.fileno())
    final.with_suffix('.zip.partial').replace(final)
    (output/'SHA256SUMS.txt').write_text(digest.hexdigest()+'  '+filename+'\n')
    status = {'state':'ready','projects':count,'archive_bytes':final.stat().st_size,'sha256':digest.hexdigest(),'filename':filename,'files':len(entries),'source_job':'12322322','recovered_existing_packaging':True}
    (output/'status.json').write_text(json.dumps(status,indent=2)+'\n')
    print(json.dumps(status),flush=True)


if __name__ == '__main__':
    main()
