"""Bundle an explicit saved-export snapshot and serve a temporary ZIP download.

Run inside Slurm. Reads exports once for packaging; no dataset verifier or
archive test/full re-reading pass. Only the explicit ZIP/status routes are public.
"""
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit
import zipfile


def atomic(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, indent=2) + '\n')
    temp.replace(path)


class DigestSink:
    """Unseekable ZIP sink: hash exactly the bytes written, without a second read."""
    def __init__(self, stream):
        self.stream, self.digest, self.position = stream, hashlib.sha256(), 0

    def write(self, data):
        n = self.stream.write(data)
        self.digest.update(memoryview(data)[:n])
        self.position += n
        return n

    def tell(self):
        return self.position

    def flush(self):
        self.stream.flush()


def package(config, output, update):
    local = Path(os.environ['SLURM_TMPDIR']) / config['filename']
    final = output / config['filename']
    file_count = 0
    source_bytes = 0
    with local.open('wb') as stream:
        sink = DigestSink(stream)
        with zipfile.ZipFile(sink, 'w', compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            archive.writestr('README.txt', config['readme'])
            archive.writestr('collection-snapshot.json', json.dumps(config['snapshot'], indent=2) + '\n')
            archive.writestr('repository-index.csv', (output/'repository-index.csv').read_text())
            for i, entry in enumerate(config['exports'], 1):
                folder = Path(entry['path'])
                name = entry['repository']
                update(state='packaging', current_repository=name, projects_archived=i-1)
                for source in folder.rglob('*'):
                    if source.is_symlink():
                        raise ValueError('Unexpected symlink in saved export')
                    if not source.is_file():
                        continue
                    relative = source.relative_to(folder)
                    member = 'repositories/' + name + '/' + relative.as_posix()
                    info = zipfile.ZipInfo.from_file(source, member)
                    info.compress_type = zipfile.ZIP_STORED
                    with source.open('rb') as original, archive.open(info, 'w', force_zip64=True) as target:
                        shutil.copyfileobj(original, target, 8 * 1024 * 1024)
                    file_count += 1
                    source_bytes += info.file_size
                update(projects_archived=i, files_archived=file_count, source_bytes=source_bytes,
                       archive_bytes=sink.position)
                print(json.dumps({'projects_archived':i, 'projects_total':len(config['exports']),
                                  'files_archived':file_count, 'archive_bytes':sink.position}), flush=True)
        sink.flush()
        os.fsync(stream.fileno())
        digest = sink.digest.hexdigest()
    update(state='saving_archive', archive_bytes=local.stat().st_size)
    partial = final.with_suffix('.zip.partial')
    shutil.copyfile(local, partial)
    with partial.open('rb') as stream:
        os.fsync(stream.fileno())
    partial.replace(final)
    local.unlink()
    (output/'SHA256SUMS.txt').write_text(digest + '  ' + final.name + '\n')
    update(state='ready', archive_bytes=final.stat().st_size, sha256=digest,
           projects_archived=len(config['exports']), files_archived=file_count,
           ready_at=datetime.now(timezone.utc).isoformat(), current_repository=None)


def main():
    if not os.environ.get('SLURM_JOB_ID'):
        raise RuntimeError('Run the packaging/download service inside Slurm')
    output = Path(os.environ['OSS4SG_PACKAGE_RUN'])
    config = json.loads((output/'config.json').read_text())
    state = {'job_id':os.environ['SLURM_JOB_ID'], 'state':'starting',
             'projects_total':len(config['exports']), 'projects_archived':0,
             'started_at':datetime.now(timezone.utc).isoformat(), 'expires_at':config['expires_at']}
    def update(**fields):
        state.update(fields, updated_at=datetime.now(timezone.utc).isoformat())
        atomic(output/'status.json', state)
    update()
    token = config['download_token']
    prefix = '/' + token + '/'
    archive = output/config['filename']
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *_):
            pass
        def small(self, code, body, kind='text/plain; charset=utf-8', head=False):
            self.send_response(code)
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Content-Type',kind)
            self.send_header('Cache-Control','no-store')
            self.send_header('Referrer-Policy','no-referrer')
            self.end_headers()
            if not head:self.wfile.write(body)
        def do_HEAD(self):
            self.get(True)
        def do_GET(self):
            self.get(False)
        def get(self, head):
            route=urlsplit(self.path)
            if route.query:
                return self.small(404,b'Not found',head=head)
            if route.path==prefix+'status':
                public={k:state.get(k) for k in ['state','projects_total','projects_archived','archive_bytes','expires_at']}
                return self.small(200,json.dumps(public).encode(),'application/json',head)
            if route.path==prefix+'SHA256SUMS.txt' and state.get('state')=='ready':
                return self.small(200,(output/'SHA256SUMS.txt').read_bytes(),head=head)
            if route.path!=prefix+config['filename']:
                return self.small(404,b'Not found',head=head)
            if state.get('state')!='ready':
                return self.small(503,b'Archive is being prepared. Try again shortly.',head=head)
            size=archive.stat().st_size
            start,end=0,size-1
            value=self.headers.get('Range')
            if value:
                match=re.fullmatch(r'bytes=(\d*)-(\d*)',value)
                if not match or not any(match.groups()):
                    return self.small(416,b'Unsupported byte range',head=head)
                left,right=match.groups()
                if left:
                    start=int(left);end=min(int(right),size-1) if right else size-1
                else:
                    start=max(0,size-int(right))
                if start>=size or start>end:
                    self.send_response(416);self.send_header('Content-Range',f'bytes */{size}')
                    self.send_header('Content-Length','0');self.end_headers();return
            self.send_response(206 if value else 200)
            self.send_header('Content-Type','application/zip')
            self.send_header('Content-Length',str(end-start+1))
            self.send_header('Content-Disposition','attachment; filename="'+config['filename']+'"')
            self.send_header('Accept-Ranges','bytes')
            self.send_header('ETag','"'+state['sha256']+'"')
            self.send_header('Cache-Control','private, no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            if value:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
            self.end_headers()
            if head:return
            try:
                with archive.open('rb') as stream:
                    stream.seek(start);remaining=end-start+1
                    while remaining:
                        block=stream.read(min(8*1024*1024,remaining))
                        if not block:break
                        self.wfile.write(block);remaining-=len(block)
            except (BrokenPipeError,ConnectionResetError):
                pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    stopping=threading.Event()
    def stop(*_):stopping.set()
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    log=(output/'cloudflared.log').open('ab',buffering=0)
    command=[str(output/'cloudflared'),'tunnel','--no-autoupdate','--protocol','http2',
             '--url','http://127.0.0.1:'+str(server.server_port),'--metrics','127.0.0.1:0']
    tunnel=subprocess.Popen(command,stdout=log,stderr=log)
    try:
        url=None
        for _ in range(90):
            if tunnel.poll() is not None:raise RuntimeError('Download tunnel exited; inspect its log')
            text=(output/'cloudflared.log').read_text(errors='replace')
            match=re.search(r'https://[a-z0-9-]+\.trycloudflare\.com',text)
            if match:url=match.group();break
            if stopping.wait(1):return
        if not url:raise RuntimeError('Download tunnel did not return a URL')
        link=url+prefix+config['filename']
        atomic(output/'download.json',{'url':link,'status_url':url+prefix+'status',
               'checksum_url':url+prefix+'SHA256SUMS.txt','expires_at':config['expires_at'],
               'projects':len(config['exports']),'filename':config['filename'],'job_id':os.environ['SLURM_JOB_ID']})
        update(download_url=link)
        package(config,output,update)
        deadline=datetime.fromisoformat(config['expires_at']).timestamp()
        while not stopping.wait(10) and time.time()<deadline:
            if tunnel.poll() is not None:raise RuntimeError('Download tunnel stopped')
    except Exception as exc:
        update(state='failed', error=type(exc).__name__+': '+str(exc))
        raise
    finally:
        tunnel.terminate()
        try:tunnel.wait(timeout=10)
        except subprocess.TimeoutExpired:tunnel.kill();tunnel.wait()
        server.shutdown();server.server_close();log.close()


if __name__=='__main__':
    main()
