import json
from copy import deepcopy
from decimal import Decimal

import httpx
import pytest

from chatflows_checkin import DOMAIN, CheckinError, check_in, main

TOKEN = 'test-access-token'
LOGIN = {'code': 0, 'data': {'access_token': TOKEN}}
CHECKED = {
	'code': 0,
	'data': {
		'can_checkin': False,
		'checked_in': True,
		'checked_in_at': '2026-12-02T08:05:09+00:00',
		'period_key': '2026-12-02',
		'next_reset_at': '2026-12-03T12:00:00+08:00',
		'amount': 50.0,
		'balance': 282.72328504,
	},
}
UNCHECKED = {'code': 0, 'data': {'can_checkin': True, 'checked_in': False}}


def run_with_responses(responses):
	requests = []

	def handle(request):
		requests.append((request.method, request.url.path))
		if request.url.path == '/api/v1/auth/login':
			assert json.loads(request.content) == {'email': 'test@example.com', 'password': 'test-password'}
		else:
			assert request.headers['Authorization'] == f'Bearer {TOKEN}'
		status, document = responses.pop(0)
		return httpx.Response(status, json=document)

	with httpx.Client(base_url=DOMAIN, transport=httpx.MockTransport(handle)) as client:
		result = check_in(client, 'test@example.com', 'test-password')
	assert not responses
	return result, requests


def test_already_checked_reports_the_server_period_and_reward_without_claiming():
	result, requests = run_with_responses([(200, LOGIN), (200, CHECKED)])
	assert result.newly_checked is False
	assert result.period == '2026-12-02'
	assert result.amount == Decimal('50.0')
	assert requests == [('POST', '/api/v1/auth/login'), ('GET', '/api/checkin/status')]


def test_new_claim_requires_confirmation():
	result, requests = run_with_responses([(200, LOGIN), (200, UNCHECKED), (200, {'code': 0}), (200, CHECKED)])
	assert result.newly_checked is True
	assert requests[-2:] == [('POST', '/api/checkin'), ('GET', '/api/checkin/status')]


@pytest.mark.parametrize('http_status', [200, 409])
def test_concurrent_claim_is_successful_only_with_a_confirmed_record(http_status):
	result, _ = run_with_responses([(200, LOGIN), (200, UNCHECKED), (http_status, {'code': 409}), (200, CHECKED)])
	assert result.newly_checked is False


@pytest.mark.parametrize('claim_code', [0, 409])
def test_success_or_duplicate_message_cannot_replace_daily_confirmation(claim_code):
	with pytest.raises(CheckinError, match='not confirmed'):
		run_with_responses([(200, LOGIN), (200, UNCHECKED), (200, {'code': claim_code}), (200, UNCHECKED)])


@pytest.mark.parametrize(
	'changes',
	[
		{'checked_in': False},
		{'can_checkin': 'false'},
		{'checked_in_at': None},
		{'checked_in_at': '2026-12-01T08:05:09+00:00'},
		{'checked_in_at': '2026-12-02T08:05:09'},
		{'period_key': '2026-12-01'},
		{'amount': -50},
		{'balance': 'NaN'},
	],
)
def test_invalid_or_stale_daily_records_fail(changes):
	status = deepcopy(CHECKED)
	status['data'].update(changes)
	with pytest.raises(CheckinError):
		run_with_responses([(200, LOGIN), (200, status)])


@pytest.mark.parametrize(
	'login',
	[
		{'code': 401, 'message': 'private response'},
		{'code': False, 'data': {'access_token': TOKEN}},
		{'code': 0, 'data': {'requires_2fa': True}},
		{'code': 0, 'data': {'access_token': ''}},
	],
)
def test_invalid_or_incomplete_login_fails_without_logging_private_response(login):
	with pytest.raises(CheckinError) as error:
		run_with_responses([(200, login)])
	assert 'private response' not in str(error.value)


@pytest.mark.parametrize('status_code', [302, 401, 429, 500])
def test_http_failure_cannot_count_as_success(status_code):
	with pytest.raises(CheckinError, match=f'HTTP {status_code}'):
		run_with_responses([(status_code, {'code': 0})])


def test_missing_credentials_produce_a_nonzero_exit(monkeypatch, capsys):
	monkeypatch.delenv('CHATFLOWS_EMAIL', raising=False)
	monkeypatch.delenv('CHATFLOWS_PASSWORD', raising=False)
	assert main() == 1
	assert '[FAILED] Chatflows' in capsys.readouterr().out
