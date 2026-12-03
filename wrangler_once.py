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


VALIDATION_DETAILS = (
    (r'no such module|cannot (?:find|resolve) module|module not found', 'unresolved module'),
    (r'does not provide an export|no matching export|not exported', 'missing module export'),
    (r'\bReferenceError\b[^\n]*\bis not defined\b', 'undefined reference'),
    (r'\bSyntaxError\b', 'syntax error'),
    (r'\bTypeError\b', 'type error'),
    (r'startup[^\n]*CPU time', 'startup CPU limit'),
    (r'startup[^\n]*memory', 'startup memory limit'),
    (r'\bbindings?\b[^\n]*(?:invalid|unsupported|not allowed|not found|must|unknown)|(?:invalid|unsupported|unknown)\s+binding', 'binding configuration'),
    (r'\bmigration\b|\bnew_sqlite_classes\b', 'Durable Object migration'),
    (r'\bcompatibility (?:date|flag)\b|\bcompatibility_(?:date|flags)\b', 'compatibility configuration'),
    (r'\bscheduling_policy\b|\bcontainer application\b', 'Container application configuration'),
)
PUBLIC_SOURCE = re.compile(r'(?<![\w.-])(' + '|'.join(map(re.escape, MODULES)) + r'):(\d{1,5}):(\d{1,5})\b')
PUBLIC_BINDINGS = re.compile(r'\b(GATEWAY_IDENTITY|PROBE)\b')


def response_errors(text):
    # The raw response may contain private values. Emit only numeric codes and fixed labels.
    try:
        body = json.loads(text)
    except ValueError:
        return []
    errors = body.get('errors') if isinstance(body, dict) else None
    if not isinstance(errors, list):
        return []
    result = []

    def collect(entries, validation=False, depth=0):
        for error in entries[:16]:
            if not isinstance(error, dict) or type(code := error.get('code')) is not int:
                continue
            item = {'code': code}
            is_validation = validation or code == 10021
            message = error.get('message')
            if is_validation and isinstance(message, str):
                detail = next((label for pattern, label in VALIDATION_DETAILS if re.search(pattern, message, re.I)), None)
                if detail:
                    item['validation'] = detail
                if location := PUBLIC_SOURCE.search(message):
                    item['source'] = ':'.join(location.groups())
                if detail == 'binding configuration' and (binding := PUBLIC_BINDINGS.search(message)):
                    item['binding'] = binding[1]
            result.append(item)
            chain = error.get('error_chain')
            if isinstance(chain, list) and depth < 2:
                collect(chain, is_validation, depth + 1)

    collect(errors)
    return result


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
        response = request[status.end():].split('-- END CF API RESPONSE', 1)[0]
        header_block, _, body = response.partition('RESPONSE:')
        ray = re.search(r'"cf-ray"\s*:\s*"([a-fA-F0-9]+-[A-Z]{3})"', header_block)
        date = re.search(r'"date"\s*:\s*"([A-Za-z]{3}, \d{2} [A-Za-z]{3} \d{4} \d\d:\d\d:\d\d GMT)"', header_block)
        upload = (method, url) in [('PUT', worker_url), ('POST', worker_url + '/versions')]
        event = {'stage': 'worker-upload' if upload else 'wrangler-other-api',
                 'method': method, 'status': int(status[1]),
                 'cf_ray': ray[1] if ray else None, 'http_date': date[1] if date else None}
        if upload and (errors := response_errors(body)):
            event['errors'] = errors
        yield event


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
        # Wrangler hides even response headers by default. Keep the detailed trace in memory only.
        env = dict(os.environ, CI='true', WRANGLER_SEND_METRICS='false', WRANGLER_LOG='debug',
                   WRANGLER_LOG_SANITIZE='false', WRANGLER_WRITE_LOGS='false')
        attempt.state['wrangler_invoked'] = True
        attempt.save()
        result = subprocess.run([executable, 'deploy', '--config', 'wrangler.json', '--no-autoconfig',
                                 '--containers-rollout', 'none'], cwd=work, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors='replace', timeout=150)
    output = result.stdout
    events = list(api_events(output, attempt.api + attempt.path))
    uploads = [event for event in events if event['stage'] == 'worker-upload']
    codes = sorted({error['code'] for event in uploads for error in event.get('errors', [])})
    if not codes:
        codes = sorted({int(code) for code in re.findall(r'\[code: (\d{1,8})\]', output)})
    attempt.state.update(wrangler_exit=result.returncode, api_error_codes=codes, upload_responses=uploads,
                         upload_calls=len(uploads))
    for event in events:
        if event['stage'] == 'worker-upload' or event['status'] >= 400:
            print(f"{event['stage']}: {event['method']} HTTP {event['status']}; "
                  f"CF Ray {event['cf_ray'] or 'not captured'}; {event['http_date'] or 'no response timestamp'}")
            for error in event.get('errors', []):
                if any(key in error for key in ('validation', 'binding', 'source')):
                    detail = ', '.join(error[k] for k in ('validation', 'binding', 'source') if k in error)
                    print(f"Worker validation {error['code']}: {detail}")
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
