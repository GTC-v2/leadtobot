"""Read-only Telegram connection check. Never prints tokens or request URLs."""
import argparse
import os
from pathlib import Path
import time
import urllib.request

from bot import ApiError, Telegram, load_env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', default='.env.crypto')
    args = parser.parse_args()
    config = Path(args.env_file)
    if not config.is_file():
        raise SystemExit('Configuration file not found. Supply --env-file with your current config.')
    load_env(config, override=True)
    token = os.environ.get('BOT_TOKEN', '').strip()
    if not token:
        raise SystemExit('No BOT_TOKEN found in the selected configuration.')
    api = Telegram(token)
    print('Read-only getMe checks; no messages sent or leads changed.')
    print('HTTPS proxy configured:', bool(urllib.request.getproxies().get('https')))
    for i in range(1, 4):
        start = time.monotonic()
        try:
            api.call('getMe')
            print(f'Check {i}: OK in {time.monotonic() - start:.2f}s')
        except ApiError as e:
            print(f'Check {i}: FAILED in {time.monotonic() - start:.2f}s; code {e.code}; {e.reason}')


if __name__ == '__main__':
    main()
