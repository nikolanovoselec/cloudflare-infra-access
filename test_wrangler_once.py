import unittest

from wrangler_once import api_events


URL = 'https://api.cloudflare.com/client/v4/accounts/' + '0' * 32 + '/workers/scripts/fixture'


class WranglerEvidenceTests(unittest.TestCase):
    def test_extracts_only_safe_fields_and_identifies_versions_upload(self):
        log = f'''-- START CF API REQUEST: GET {URL}/settings
-- START CF API RESPONSE: Not Found 404
HEADERS: {{"cf-ray":"deadbeef-IAD"}}
RESPONSE: {{"result":null}}
-- START CF API REQUEST: POST {URL}/versions
QUERY STRING: ?bindings_inherit=strict
-- START CF API RESPONSE: Forbidden 403
HEADERS: {{"cf-ray":"cafebabe-IAD","date":"Thu, 03 Dec 2026 08:25:07 GMT"}}
RESPONSE: {{"errors":[{{"message":"private provider data"}}]}}
'''
        self.assertEqual(list(api_events(log, URL)), [
            {'stage': 'wrangler-other-api', 'method': 'GET', 'status': 404,
             'cf_ray': 'deadbeef-IAD', 'http_date': None},
            {'stage': 'worker-upload', 'method': 'POST', 'status': 403,
             'cf_ray': 'cafebabe-IAD', 'http_date': 'Thu, 03 Dec 2026 08:25:07 GMT'},
        ])

    def test_does_not_infer_upload_response_when_none_was_logged(self):
        log = f'-- START CF API REQUEST: PUT {URL}\nRequest timed out\n'
        self.assertEqual(list(api_events(log, URL)), [])
