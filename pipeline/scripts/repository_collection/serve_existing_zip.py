"""Serve a finished archive through a temporary SSH tunnel inside Slurm."""
import ast
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit


def main():
    output = Path(os.environ['OSS4SG_PACKAGE_RUN'])
    previous = output.parent/'oss4sg-download-395-20261008-v1'
    state = json.loads((output/'status.json').read_text())
    assert state['state'] == 'ready' and state['projects'] == 300
    old = json.loads((previous/'config.json').read_text())
    config = {'filename':state['filename']}
    archive = output/state['filename']
    prefix = '/'+old['download_token']+'/'
    state.update(projects_total=300,projects_archived=300,expires_at=old['expires_at'])
    # Reuse the same bounded, range-capable handler already exercised by the package job.
    main_node = next(n for n in ast.parse((previous/'package_download.py').read_text()).body
                     if isinstance(n,ast.FunctionDef) and n.name == 'main')
    handler = next(n for n in main_node.body if isinstance(n,ast.ClassDef) and n.name == 'Handler')
    namespace = dict(globals(),state=state,config=config,archive=archive,prefix=prefix,output=output)
    exec(compile(ast.Module(body=[handler],type_ignores=[]),'<existing ZIP handler>','exec'),namespace)
    server = ThreadingHTTPServer(('127.0.0.1',0),namespace['Handler'])
    threading.Thread(target=server.serve_forever,daemon=True).start()
    stopped = threading.Event()
    signal.signal(signal.SIGTERM,lambda *_:stopped.set())
    signal.signal(signal.SIGINT,lambda *_:stopped.set())
    command=['ssh','-T','-o','IdentityAgent=none','-o','IdentityFile=/dev/null',
             '-o','StrictHostKeyChecking=accept-new','-o','UserKnownHostsFile='+str(output/'known-hosts'),
             '-o','BatchMode=yes','-o','ConnectTimeout=15','-o','ExitOnForwardFailure=yes',
             '-o','ServerAliveInterval=30','-o','ServerAliveCountMax=3',
             '-R','80:127.0.0.1:'+str(server.server_port),'nokey@localhost.run','--','--output','json']
    log=(output/'publisher.log').open('ab',buffering=0)
    tunnel=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=log)
    deadline=min(datetime.fromisoformat(old['expires_at']).timestamp(),time.time()+4*3600-60)
    last=None
    try:
        while not stopped.wait(2) and time.time()<deadline:
            if tunnel.poll() is not None:raise RuntimeError('Download tunnel exited; see publisher.log')
            urls=re.findall(r'https://[a-z0-9]+\.lhr\.life',(output/'publisher.log').read_text(errors='replace'))
            if urls and urls[-1]!=last:
                last=urls[-1]
                receipt={'url':last+prefix+archive.name,'status_url':last+prefix+'status',
                         'checksum_url':last+prefix+'SHA256SUMS.txt','archive_bytes':archive.stat().st_size,
                         'projects':300,'job_id':os.environ['SLURM_JOB_ID'],
                         'service_expires_at':datetime.fromtimestamp(deadline,timezone.utc).isoformat(),
                         'domain_is_temporary':True}
                (output/'download.json').write_text(json.dumps(receipt,indent=2)+'\n')
                print(json.dumps(receipt),flush=True)
    finally:
        tunnel.terminate()
        try:tunnel.wait(timeout=10)
        except subprocess.TimeoutExpired:tunnel.kill();tunnel.wait()
        server.shutdown();server.server_close();log.close()


if __name__=='__main__':
    main()
