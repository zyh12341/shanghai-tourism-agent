"""Logon supervisor. Waits for Dify and explicit local ngrok authorization."""
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT/'.cache/public'


def dify_ready(client):
    try:
        response = client.get('http://localhost/console/api/ping')
        return response.status_code == 200 and response.json().get('result') == 'pong'
    except (httpx.HTTPError, ValueError):
        return False


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    log = (CACHE/'auto-share.log').open('a', encoding='utf-8', buffering=1)
    sys.stdout = sys.stderr = log
    lock = (CACHE/'auto-share.lock').open('a+b')
    if os.name == 'nt':
        import msvcrt
        try:
            if (CACHE/'auto-share.lock').stat().st_size == 0:
                lock.write(b'1'); lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return
    print('Automatic sharing enabled. Waiting for ngrok authorization.', flush=True)
    # On a new Windows sign-in, resume normal operation. StopSharing.bat still
    # suppresses restarts for the rest of that sign-in session.
    (CACHE/'stop').unlink(missing_ok=True)
    with httpx.Client(timeout=3, trust_env=False) as client:
        while True:
            if (CACHE/'stop').exists() or not (CACHE/'ngrok.yml').exists():
                time.sleep(5)
                continue
            print('Dify ready at launch:', dify_ready(client), flush=True)
            worker = subprocess.Popen([sys.executable, '-u', str(ROOT/'scripts/share_site.py'), '--ngrok'],
                cwd=ROOT, stdout=log, stderr=log,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            worker.wait()
            time.sleep(15)


if __name__ == '__main__':
    main()
