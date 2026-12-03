import json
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
RESPONSE: {{"errors":[{{"code":10196,"message":"private provider data"}}]}}
-- END CF API RESPONSE
'''
        self.assertEqual(list(api_events(log, URL)), [
            {'stage': 'wrangler-other-api', 'method': 'GET', 'status': 404,
             'cf_ray': 'deadbeef-IAD', 'http_date': None},
            {'stage': 'worker-upload', 'method': 'POST', 'status': 403,
             'cf_ray': 'cafebabe-IAD', 'http_date': 'Thu, 03 Dec 2026 08:25:07 GMT',
             'errors': [{'code': 10196}]},
        ])

    def test_validation_retains_safe_cause_not_raw_provider_text(self):
        log = f'''-- START CF API REQUEST: PUT {URL}
-- START CF API RESPONSE: Bad Request 400
HEADERS: {{
  "cf-ray": "deadbeef-IAD"
}}
RESPONSE: {{"errors":[{{"code":10021,"message":"Uncaught ReferenceError: secret-identifier is not defined"}},
{{"code":10021,"message":"unexpected private details"}}]}}
-- END CF API RESPONSE
'''
        self.assertEqual(list(api_events(log, URL)), [
            {'stage': 'worker-upload', 'method': 'PUT', 'status': 400,
             'cf_ray': 'deadbeef-IAD', 'http_date': None,
             'errors': [{'code': 10021, 'validation': 'undefined reference'}, {'code': 10021}]},
        ])

    def test_nested_validation_reports_known_binding_and_source_only(self):
        body = json.dumps({'errors': [{'code': 10021, 'message': 'Worker validation failed', 'error_chain': [
            {'code': 10021, 'message': 'Binding GATEWAY_IDENTITY has invalid identity value user@example.invalid'},
            {'code': 10021, 'message': 'Uncaught TypeError: private-value at private/path/probe.mjs:12:8'},
            {'code': 10021, 'message': 'Uncaught TypeError: private-value at private/path/credentials.mjs:12:8'},
        ]}]})
        log = f'''-- START CF API REQUEST: PUT {URL}
-- START CF API RESPONSE: Bad Request 400
HEADERS: {{"cf-ray":"deadbeef-IAD"}}
RESPONSE: {body}
-- END CF API RESPONSE
'''
        errors, = [event['errors'] for event in api_events(log, URL)]
        self.assertEqual(errors, [
            {'code': 10021},
            {'code': 10021, 'validation': 'binding configuration', 'binding': 'GATEWAY_IDENTITY'},
            {'code': 10021, 'validation': 'type error', 'source': 'probe.mjs:12:8'},
            {'code': 10021, 'validation': 'type error'},
        ])

    def test_does_not_infer_upload_response_when_none_was_logged(self):
        log = f'-- START CF API REQUEST: PUT {URL}\nRequest timed out\n'
        self.assertEqual(list(api_events(log, URL)), [])
