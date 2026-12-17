"""Enter the account token locally. Never send it to chat or commit it."""
from pathlib import Path
import getpass
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT/'.cache/public'


def main():
    print('Register/sign in at https://dashboard.ngrok.com/signup')
    print('Open Your Authtoken in the dashboard. Paste it below (input is hidden).')
    token = getpass.getpass('ngrok Authtoken: ').strip()
    if len(token) < 15 or any(c.isspace() for c in token):
        raise ValueError('The token is empty or invalid. Nothing was changed.')
    config = {'version': '3', 'agent': {'authtoken': token, 'web_addr': '127.0.0.1:4040'}}
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE/'ngrok.yml'
    # JSON is valid YAML and avoids accidental quoting of token characters.
    path.write_text(json.dumps(config), encoding='utf-8')
    result = subprocess.run([str(CACHE/'bin/ngrok.exe'), 'config', 'check', '--config', str(path)],
                            capture_output=True, text=True)
    if result.returncode:
        print('ngrok configuration check failed. Please retry with the correct account token.')
        return 1
    (CACHE/'stop').unlink(missing_ok=True)
    print('Local authorization saved. Automatic sharing will start when Dify is ready.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt):
        print('Authorization cancelled.')
