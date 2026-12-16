import httpx
import pytest

from utils.newapi import SessionCleanupError, dashboard_session, login_error


@pytest.mark.parametrize('payload', [None, [], {'code': 'private token'}, {'message': 'private email and password'}])
def test_auth_diagnostics_do_not_echo_private_response_data(payload):
	assert login_error(409, payload) == 'HTTP 409'


def test_session_limit_is_distinguished_without_logging_private_fields():
	result = login_error(409, {'code': 'AUTH_SESSION_LIMIT', 'message': 'private email and password'})
	assert 'AUTH_SESSION_LIMIT' in result
	assert 'private' not in result


@pytest.mark.parametrize('operation_fails', [False, True])
def test_temporary_session_is_closed_after_success_and_failure(operation_fails, capsys):
	requests = []

	def handler(request):
		requests.append(request)
		assert request.method == 'POST'
		assert request.url.path == '/api/user/auth/logout'
		assert request.headers['Authorization'] == 'Bearer private-token'
		return httpx.Response(200, json={'success': True, 'data': {'revoked_sid': 'only-this-run'}})

	with httpx.Client(transport=httpx.MockTransport(handler)) as client:
		if operation_fails:
			with pytest.raises(ValueError, match='check-in failed'):
				with dashboard_session(client, 'https://site.test', 'private-token'):
					raise ValueError('check-in failed')
		else:
			with dashboard_session(client, 'https://site.test', 'private-token'):
				pass
	assert len(requests) == 1
	assert 'private-token' not in capsys.readouterr().out


def test_legacy_cookie_session_is_not_logged_out():
	def handler(request):
		raise AssertionError('A user-provided legacy session must be preserved')

	with httpx.Client(transport=httpx.MockTransport(handler)) as client:
		with dashboard_session(client, 'https://site.test', None):
			pass


def test_cleanup_retries_a_transient_network_failure():
	attempts = 0

	def handler(request):
		nonlocal attempts
		attempts += 1
		if attempts == 1:
			raise httpx.ConnectError('private diagnostic', request=request)
		return httpx.Response(200, json={'success': True})

	with httpx.Client(transport=httpx.MockTransport(handler)) as client:
		with dashboard_session(client, 'https://site.test', 'private-token'):
			pass
	assert attempts == 2


@pytest.mark.parametrize('operation_fails', [False, True])
def test_cleanup_failure_is_visible_without_masking_the_original_error(operation_fails):
	with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
		expected = ValueError if operation_fails else SessionCleanupError
		with pytest.raises(expected):
			with dashboard_session(client, 'https://site.test', 'private-token'):
				if operation_fails:
					raise ValueError('original check-in failure')
