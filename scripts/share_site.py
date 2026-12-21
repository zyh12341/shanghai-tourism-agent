"""Keep the local website, restricted gateway and free SSH tunnel running."""
from __future__ import annotations

import os
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT/'.cache/public'
CHILDREN = []
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def ngrok_environment():
    # The free ngrok agent connects directly. Inheriting a launcher HTTP proxy
    # would require a different ngrok plan. Leave every other process alone.
    proxy_keys = {'http_proxy', 'https_proxy', 'all_proxy', 'http_proxy_env', 'https_proxy_env'}
    return {key: value for key, value in os.environ.items() if key.lower() not in proxy_keys}


def terminate_child(child):
    if child.poll() is not None:
        return
    if os.name == 'nt':
        # A Windows venv python launcher has another Python child. Stop only
        # the tree this supervisor created, including that launcher child.
        subprocess.run(['taskkill.exe', '/PID', str(child.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=NO_WINDOW)
    else:
        child.terminate()


def stop_children():
    for child in reversed(CHILDREN):
        terminate_child(child)
    for child in CHILDREN:
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()


def spawn(args, **kwargs):
    child = subprocess.Popen(args, cwd=ROOT, creationflags=NO_WINDOW, **kwargs)
    CHILDREN.append(child)
    return child


def healthy(client, port):
    try:
        path = '/api/gateway-ready' if port == 8002 else '/api/health'
        r = client.get(f'http://127.0.0.1:{port}{path}')
        if r.status_code != 200:
            return None
        info = r.json()
        if port == 8002 and info.get('gateway') != 'shanghai-reader':
            return None
        return info
    except (httpx.HTTPError, ValueError):
        return None


def ensure_server(client, module, port):
    health = healthy(client, port)
    if health:
        if health.get('mode') != 'live':
            raise RuntimeError(f'Port {port} is not running live mode')
        print(f'Using running {module} on {port}', flush=True)
        return
    log = (CACHE/f'{module}.log').open('a', encoding='utf-8')
    child = spawn([sys.executable, '-u', '-m', 'uvicorn', f'{module}:app',
                   '--host', '127.0.0.1', '--port', str(port), '--no-access-log'],
                  stdout=log, stderr=subprocess.STDOUT)
    for _ in range(120):
        if child.poll() is not None:
            raise RuntimeError(f'{module} stopped. See {log.name}')
        health = healthy(client, port)
        if health:
            if health.get('mode') != 'live':
                raise RuntimeError('APP_MODE must be live in the existing .env')
            return
        time.sleep(1)
    raise RuntimeError(f'{module} did not become ready')


def host_key(ssh_keyscan, ssh_keygen):
    known = CACHE/'known_hosts'
    # Official ED25519 fingerprint at https://localhost.run/docs/security
    expected = 'SHA256:pG6qrBxubYfWa1Zadu/V0NUgjEDiBds/7e2xzte/QNM'
    if not known.exists() or not known.stat().st_size:
        result = subprocess.run([ssh_keyscan, '-T', '15', '-t', 'ed25519', 'localhost.run'],
                                capture_output=True, text=True, creationflags=NO_WINDOW)
        known.write_text(result.stdout, encoding='ascii')
    result = subprocess.run([ssh_keygen, '-lf', str(known)], capture_output=True,
                            text=True, creationflags=NO_WINDOW)
    if result.returncode or expected not in result.stdout:
        raise RuntimeError('Tunnel host key differs from the published fingerprint')
    return known


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    stop_file = CACHE/'stop'
    if '--stop' in sys.argv:
        stop_file.touch()
        print('Stopping website sharing. Dify is kept running.', flush=True)
        return
    use_ngrok = '--ngrok' in sys.argv or (CACHE/'ngrok.yml').exists()
    ssh = shutil.which('ssh')
    if not use_ngrok and not ssh:
        raise RuntimeError('Windows OpenSSH Client is required')
    if use_ngrok and not (CACHE/'ngrok.yml').exists():
        raise RuntimeError('Run ConfigureNgrok.bat once to authorize the fixed website')
    lock_path = CACHE/'share.lock'
    lock = lock_path.open('a+b')
    if os.name == 'nt':
        import msvcrt
        try:
            # Reading a byte already locked by another Windows process also
            # raises PermissionError. Check size without reading that byte.
            if lock_path.stat().st_size == 0:
                lock.write(b'1'); lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print('Website sharing is already running. See Website-Address.txt.', flush=True)
            lock.close()
            return
    stop_file.unlink(missing_ok=True)
    (CACHE/'supervisor.pid').write_text(str(os.getpid()), encoding='ascii')
    shutting_down = threading.Event()
    def watch_stop():
        while not stop_file.exists() and not shutting_down.wait(1):
            pass
        if shutting_down.is_set():
            return
        for child in reversed(CHILDREN):
            terminate_child(child)
    threading.Thread(target=watch_stop, daemon=True).start()
    known = None if use_ngrok else host_key(shutil.which('ssh-keyscan'), shutil.which('ssh-keygen'))
    try:
        with httpx.Client(timeout=3, trust_env=False) as client:
            ensure_server(client, 'public_web', 8002)
    except BaseException:
        shutting_down.set()
        stop_children()
        raise
    def watch_servers():
        # Recover an Agent/gateway crash without rotating or restarting ngrok.
        with httpx.Client(timeout=3, trust_env=False) as client:
            while not shutting_down.is_set():
                if stop_file.exists():
                    return
                for module, port in (('public_web', 8002), ('main', 8001)):
                    if shutting_down.is_set() or stop_file.exists():
                        return
                    if healthy(client, port):
                        continue
                    try:
                        print(f'Recovering local {module} on {port}', flush=True)
                        ensure_server(client, module, port)
                    except Exception:
                        print(f'Local {module} is not ready; retrying shortly', flush=True)
                shutting_down.wait(15)
    threading.Thread(target=watch_servers, daemon=True).start()
    print('Public gateway ready. Connecting HTTPS tunnel...', flush=True)
    command = [ssh, '-F', 'none', '-T', '-o', 'BatchMode=yes',
               '-o', 'IdentitiesOnly=yes', '-o', 'IdentityFile=none',
               '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=20',
               '-o', 'ServerAliveInterval=20', '-o', 'ServerAliveCountMax=3',
               '-o', 'StrictHostKeyChecking=yes', '-o', f'UserKnownHostsFile={known}',
               '-R', '80:127.0.0.1:8002', 'nokey@localhost.run']
    if use_ngrok:
        command = [str(CACHE/'bin/ngrok.exe'), 'http', 'http://127.0.0.1:8002',
                   '--config', str(CACHE/'ngrok.yml'), '--log', 'stdout', '--log-format', 'json']
    try:
        while not stop_file.exists():
            child = spawn(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding='utf-8', errors='replace',
                          env=ngrok_environment() if use_ngrok else None)
            for line in child.stdout:
                clean = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', line).strip()
                with (CACHE/'tunnel.log').open('a', encoding='utf-8') as log:
                    log.write(clean+'\n')
                urls = []
                if use_ngrok:
                    try:
                        entry = json.loads(clean)
                        url = entry.get('url', '')
                        if entry.get('msg') == 'started tunnel' and url.startswith('https://'):
                            urls = [url]
                    except ValueError:
                        pass
                else:
                    urls = re.findall(r'https://[a-zA-Z0-9.-]+', clean)
                for url in urls:
                    if not use_ngrok and (not re.fullmatch(r'https://(?:[a-z0-9-]+(?:\.app)?\.lhr\.life|[a-z0-9-]+\.localhost\.run)', url) or url == 'https://admin.localhost.run'):
                        continue
                    (CACHE/'url.txt').write_text(url, encoding='utf-8')
                    with (ROOT/'Website-Address.txt').open('w', encoding='utf-8') as f:
                        f.write('上海漫游公网地址 / Shanghai Guide public URL\n\n'+url+'\n\n'
                                '电脑、Dify、Agent 和分享程序须保持运行。\n'
                                + ('ngrok账号开发域名，重启后可继续使用。\n' if use_ngrok else '免费地址可能变化，请以本文件最新地址为准。\n'))
                    print('PUBLIC WEBSITE: '+url, flush=True)
            if not stop_file.exists():
                print('Tunnel disconnected. Reconnecting in 10 seconds...', flush=True)
                for _ in range(10):
                    if stop_file.exists():
                        break
                    time.sleep(1)
    finally:
        shutting_down.set()
        stop_children()
        lock.close()
        (CACHE/'url.txt').unlink(missing_ok=True)
        (ROOT/'Website-Address.txt').write_text('Website sharing is stopped. Run ShareWebsite.bat to share again.\n', encoding='utf-8')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print(str(error), file=sys.stderr, flush=True)
        sys.exit(1)
