"""Run both local servers. Ctrl+C stops only processes started by this script."""
from pathlib import Path
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT=Path(__file__).resolve().parent
python=ROOT/'.venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
node=shutil.which('node')
if not node and os.name=='nt':
    bundled=Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
    if bundled.exists(): node=str(bundled)
if not python.exists() or not node or not (ROOT/'frontend/node_modules/express').exists():
    sys.exit('Run setup.cmd first (Windows), or install Python and Node dependencies as described in README.md.')
backend_port=int(os.getenv('BACKEND_PORT','8001'));frontend_port=int(os.getenv('PORT','3001'))
for port in [backend_port,frontend_port]:
    with socket.socket() as s:
        if s.connect_ex(('127.0.0.1',port))==0:
            sys.exit(f'Port {port} is already in use. Stop the old TaskFlow version or set PORT and BACKEND_PORT.')
processes=[]
try:
    processes.append(subprocess.Popen([str(python),'-m','uvicorn','main:app','--app-dir',str(ROOT/'backend'),'--host','127.0.0.1','--port',str(backend_port)],cwd=ROOT))
    env={**os.environ,'API_URL':f'http://127.0.0.1:{backend_port}','PORT':str(frontend_port)}
    processes.append(subprocess.Popen([node,str(ROOT/'frontend/server.js')],cwd=ROOT/'frontend',env=env))
    for _ in range(60):
        if any(p.poll() is not None for p in processes): raise RuntimeError('A server failed to start. See the error above.')
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{frontend_port}/api/health',timeout=1) as r:
                if r.status==200: break
        except (OSError,TimeoutError): time.sleep(.5)
    else: raise RuntimeError('Server startup timed out.')
    print(f'\nTaskFlow: http://localhost:{frontend_port}\nPress Ctrl+C to stop.\n',flush=True)
    webbrowser.open(f'http://localhost:{frontend_port}')
    while all(p.poll() is None for p in processes): time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    for p in processes:
        if p.poll() is None: p.terminate()
    for p in processes:
        try: p.wait(timeout=5)
        except subprocess.TimeoutExpired: p.kill()
