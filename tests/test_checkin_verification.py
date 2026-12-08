import json
from types import SimpleNamespace

import pytest

from checkin import execute_check_in, write_checkin_summary
from utils.browser import _extract_user_profile, _parse_user_self_response


class FakeResponse:
	def __init__(self, payload=None, *, status_code=200, text=''):
		self._payload = payload
		self.status_code = status_code
		self.text = text

	def json(self):
		if isinstance(self._payload, Exception):
			raise self._payload
		return self._payload


class FakeClient:
	def __init__(self, response):
		self.response = response

	def post(self, *args, **kwargs):
		return self.response


@pytest.mark.parametrize(
	'payload,expected',
	[
		({'success': True}, True),
		({'ret': 1}, True),
		({'code': 0}, True),
		({'success': False, 'code': 0}, False),
		({'success': 'true'}, False),
		({'ret': True}, False),
		({'code': False}, False),
		({'message': 'already checked in today'}, True),
		({'message': 'Please log in'}, False),
		('not-json', False),
		(None, False),
	],
)
def test_execute_check_in_requires_a_confirmed_response(payload, expected):
	provider = SimpleNamespace(domain='https://example.test', sign_in_path='/api/user/sign_in')

	assert execute_check_in(FakeClient(FakeResponse(payload)), 'Account', provider, {}) is expected


def test_execute_check_in_does_not_accept_html_containing_success():
	provider = SimpleNamespace(domain='https://example.test', sign_in_path='/api/user/sign_in')
	response = FakeResponse(json.JSONDecodeError('invalid', '<html>success</html>', 0), text='<html>success</html>')

	assert execute_check_in(FakeClient(response), 'Account', provider, {}) is False


def test_write_checkin_summary_lists_every_account_and_escapes_markdown(monkeypatch, tmp_path):
	path = tmp_path / 'summary.md'
	monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(path))

	write_checkin_summary([{'name': 'main|account', 'success': True}, {'name': 'backup', 'success': False}])

	content = path.read_text(encoding='utf-8')
	assert '| main\\|account | Success |' in content
	assert '| backup | Failed |' in content
	assert 'Confirmed: 1/2.' in content


def test_extract_user_profile_requires_a_positive_user_id():
	assert _extract_user_profile({'success': True, 'data': {'id': 3}}) == {'id': 3}
	assert _extract_user_profile({'success': False, 'data': {'id': 3}}) is None
	assert _extract_user_profile({'success': True, 'data': {'id': 0}}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
	'url,status,payload,expected',
	[
		('https://site.test/api/user/self', 200, {'success': True, 'data': {'id': 7}}, {'id': 7}),
		('https://evil.test/api/user/self', 200, {'success': True, 'data': {'id': 7}}, None),
		('https://site.test/api/user/self?redirect=1', 200, {'success': True, 'data': {'id': 7}}, {'id': 7}),
		('https://site.test/login', 200, {'success': True, 'data': {'id': 7}}, None),
		('https://site.test/api/user/self', 403, {'success': True, 'data': {'id': 7}}, None),
	],
)
async def test_parse_user_self_response_checks_origin_path_and_status(url, status, payload, expected):
	class Response:
		def __init__(self):
			self.url = url
			self.status = status

		async def json(self):
			return payload

	assert await _parse_user_self_response(Response(), 'https://site.test/api/user/self') == expected
