import json

import httpx
import pytest

from orbitix_checkin import DOMAIN, CheckinError, check_in

TOKEN = 'test-access-token'
LOGIN = {'success': True, 'data': {'access_token': TOKEN}}
UNCHECKED = {'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': False}}}
CHECKED = {
	'success': True,
	'data': {
		'enabled': True,
		'stats': {
			'checked_in_today': True,
			'records': [
				{'checkin_date': '2026-12-01', 'quota_awarded': 5000000},
				{'checkin_date': '2026-12-02', 'quota_awarded': 9256738},
			],
		},
	},
}


def run_with_responses(responses):
	requests = []

	def handle(request):
		requests.append(request)
		if request.url.path == '/api/user/login':
			assert json.loads(request.content) == {'username': 'test-user', 'password': 'test-password'}
		else:
			assert request.headers['Authorization'] == f'Bearer {TOKEN}'
		if request.url.path == '/api/user/auth/logout':
			return httpx.Response(200, json={'success': True})
		return httpx.Response(200, json=responses.pop(0))

	with httpx.Client(base_url=DOMAIN, transport=httpx.MockTransport(handle)) as client:
		result = check_in(client, 'test-user', 'test-password')
	assert not responses
	return result, [(request.method, request.url.path) for request in requests]


def test_already_checked_uses_record_without_claiming_again():
	result, requests = run_with_responses([LOGIN, CHECKED])
	assert result.newly_checked is False
	assert result.checkin_date == '2026-12-02'
	assert result.quota_awarded == 9256738
	assert requests == [('POST', '/api/user/login'), ('GET', '/api/user/checkin'), ('POST', '/api/user/auth/logout')]


def test_new_checkin_requires_followup_confirmation():
	result, requests = run_with_responses([LOGIN, UNCHECKED, {'success': True}, CHECKED])
	assert result.newly_checked is True
	assert requests[-3:] == [
		('POST', '/api/user/checkin'),
		('GET', '/api/user/checkin'),
		('POST', '/api/user/auth/logout'),
	]


def test_concurrent_claim_counts_as_already_checked_only_after_confirmation():
	result, _ = run_with_responses([LOGIN, UNCHECKED, {'success': False}, CHECKED])
	assert result.newly_checked is False


@pytest.mark.parametrize('post_response', [{'success': True}, {'success': False}])
def test_http_200_and_success_message_cannot_replace_daily_confirmation(post_response):
	with pytest.raises(CheckinError, match='not confirmed'):
		run_with_responses([LOGIN, UNCHECKED, post_response, UNCHECKED])


@pytest.mark.parametrize(
	'login',
	[
		{'success': False, 'message': 'private response that must not appear in logs'},
		{'success': True, 'data': {'verification_required': True}},
		{'success': True, 'data': {'access_token': ''}},
	],
)
def test_rejected_or_incomplete_login_is_a_failure_without_leaking_response(login):
	with pytest.raises(CheckinError) as error:
		run_with_responses([login])
	assert 'private response' not in str(error.value)


@pytest.mark.parametrize(
	'status',
	[
		{'success': False},
		{'success': True, 'data': {'enabled': False}},
		{'success': True, 'data': {'enabled': True, 'stats': {}}},
		{'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': 'true'}}},
		{'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': True, 'records': []}}},
	],
)
def test_unverifiable_status_fails(status):
	with pytest.raises(CheckinError):
		run_with_responses([LOGIN, status])


@pytest.mark.parametrize('status_code', [302, 401, 403, 429, 500])
def test_http_failures_are_reported_without_response_body(status_code):
	with httpx.Client(
		base_url=DOMAIN,
		transport=httpx.MockTransport(lambda request: httpx.Response(status_code, text='private body')),
	) as client:
		with pytest.raises(CheckinError, match=f'HTTP {status_code}') as error:
			check_in(client, 'test-user', 'test-password')
	assert 'private body' not in str(error.value)
