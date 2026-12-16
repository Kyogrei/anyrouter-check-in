import pytest

from utils.newapi import login_error


@pytest.mark.parametrize('payload', [None, [], {'code': 'private token'}, {'message': 'private email and password'}])
def test_auth_diagnostics_do_not_echo_private_response_data(payload):
	assert login_error(409, payload) == 'HTTP 409'


def test_session_limit_is_distinguished_without_logging_private_fields():
	result = login_error(409, {'code': 'AUTH_SESSION_LIMIT', 'message': 'private email and password'})
	assert 'AUTH_SESSION_LIMIT' in result
	assert 'private' not in result
