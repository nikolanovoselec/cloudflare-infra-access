#!/usr/bin/env python3
"""One Wrangler deploy with Container rollout disabled and a verified cleanup."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

from run_once import Attempt, HERE, MODULES, Stop, interrupted, now, require


def api_events(output, worker_url):
    """Keep only fixed route labels and non-secret response fields from Wrangler debug output."""
    output = re.sub(r'\x1b\[[0-9;]*m', '', output)
    for request in output.split('-- START CF API REQUEST: ')[1:]:
        method, _, url = request.splitlines()[0].partition(' ')
        url = url.strip().split('?', 1)[0]
        if method not in ('GET', 'PUT', 'POST', 'PATCH', 'DELETE'):
            continue
        status = re.search(r'(?m)^\s*-- START CF API RESPONSE:[^\n]*\b([1-5]\d\d)\s*$', request)
        if not status:
            continue
        header_block = request[status.end():].split('RESPONSE:', 1)[0]
        ray = re.search(r'"cf-ray"\s*:\s*"([a-fA-F0-9]+-[A-Z]{3})"', header_block)
        date = re.search(r'"date"\s*:\s*"([A-Za-z]{3}, \d{2} [A-Za-z]{3} \d{4} \d\d:\d\d:\d\d GMT)"', header_block)
        upload = (method, url) in [('PUT', worker_url), ('POST', worker_url + '/versions')]
        yield {'stage': 'worker-upload' if upload else 'wrangler-other-api',
               'method': method, 'status': int(status[1]),
               'cf_ray': ray[1] if ray else None, 'http_date': date[1] if date else None}


def deploy(attempt, executable):
    account = os.environ.get('CLOUDFLARE_ACCOUNT_ID', '')
    require(re.fullmatch(r'[0-9a-fA-F]{32}', account), 'Missing or invalid CLOUDFLARE_ACCOUNT_ID')
    require(attempt.api_token and attempt.api_token not in {'CF_TOKEN', 'codeflare-oauth', 'codeflare-enterprise'},
            'Missing dedicated CLOUDFLARE_API_TOKEN')
    attempt.api = f'https://api.cloudflare.com/client/v4/accounts/{account}'
    absent, _, _ = attempt.readback_worker('worker-absence-before')
    require(absent, 'Fresh Worker name absence not verified')
    config = json.loads('\n'.join(line for line in (HERE / 'wrangler.jsonc').read_text().splitlines()
                                  if not line.lstrip().startswith('//')))
    require(config.get('workers_dev') is False and config.get('preview_urls') is False
            and not any(k in config for k in ('route', 'routes', 'triggers', 'env', 'assets', 'account_id', 'vars')),
            'Manifest must not enable an endpoint, trigger, or runtime credentials')
    config['name'] = attempt.name
    config['containers'][0]['name'] = attempt.name
    config['unsafe']['metadata'] = {'annotations': {'workers/tag': attempt.owner}, 'tags': [attempt.owner]}
    with tempfile.TemporaryDirectory(prefix='infra-wrangler-') as folder:
        work = Path(folder)
        for name in MODULES:
            shutil.copyfile(HERE / name, work / name)
        (work / 'wrangler.json').write_text(json.dumps(config))
        env = dict(os.environ, CI='true', WRANGLER_SEND_METRICS='false', WRANGLER_LOG='debug',
                   WRANGLER_WRITE_LOGS='false', WRANGLER_LOG_PATH=str(work / 'wrangler.log'))
        attempt.state['wrangler_invoked'] = True
        attempt.save()
        result = subprocess.run([executable, 'deploy', '--config', 'wrangler.json', '--no-autoconfig',
                                 '--containers-rollout', 'none'], cwd=work, env=env,
                                capture_output=True, text=True, errors='replace', timeout=150)
    output = result.stdout + '\n' + result.stderr
    events = list(api_events(output, attempt.api + attempt.path))
    codes = sorted({int(code) for code in re.findall(r'\[code: (\d{1,8})\]', output)})
    uploads = [event for event in events if event['stage'] == 'worker-upload']
    attempt.state.update(wrangler_exit=result.returncode, api_error_codes=codes, upload_responses=uploads)
    for event in events:
        if event['stage'] == 'worker-upload' or event['status'] >= 400:
            print(f"{event['stage']}: {event['method']} HTTP {event['status']}; "
                  f"CF Ray {event['cf_ray'] or 'not captured'}; {event['http_date'] or 'no response timestamp'}")
    print('Wrangler API error codes:', ', '.join(map(str, codes)) or 'none captured')
    require(result.returncode == 0, 'Wrangler failed; see recorded upload response and API error codes')
    _, owned, _ = attempt.readback_worker('worker-ownership')
    require(owned, 'Wrangler returned success but Worker ownership was not verified')
    _, body, ok = attempt.call('subdomain-after-upload', attempt.path + '/subdomain')
    require(ok and body['result'].get('enabled') is False and body['result'].get('previews_enabled') is False,
            'Worker and preview URLs not verified disabled')
    attempt.state['endpoints_disabled'] = True
    attempt.state['result'] = 'Wrangler deployment admitted with no public endpoints or Container rollout'


def main():
    if len(sys.argv) != 3 or sys.argv[1] != '--authorized-wrangler-deploy' or not Path(sys.argv[2]).is_absolute():
        sys.exit('No action. Provide --authorized-wrangler-deploy and an absolute Wrangler binary path.')
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    attempt = Attempt('wrangler')
    try:
        deploy(attempt, sys.argv[2])
    except Stop as error:
        attempt.state['result'] = str(error)
    except (Exception, KeyboardInterrupt) as error:
        attempt.state['result'] = 'Safety or transport stop: ' + type(error).__name__
    finally:
        if attempt.state.get('wrangler_invoked'):
            try:
                attempt.cleanup_worker()
            except (Exception, KeyboardInterrupt) as error:
                attempt.state['cleanup_worker_error'] = type(error).__name__
        attempt.state['finished_at'] = now()
        attempt.save()
    print('Result:', attempt.state['result'])
    print('Temporary Worker:', attempt.name)
    print('Worker absence verified:', attempt.state.get('worker_absent_after') is True)
    return 0 if all(attempt.state.get(k) is True for k in ('endpoints_disabled', 'worker_absent_after')) else 1


if __name__ == '__main__':
    sys.exit(main())
