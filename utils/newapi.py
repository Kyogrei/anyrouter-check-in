"""Safe diagnostics for New API dashboard authentication."""

from contextlib import contextmanager

import httpx

LOGOUT_PATH = '/api/user/auth/logout'


class SessionCleanupError(Exception):
	"""A temporary dashboard session could not be closed."""


def logout_dashboard_session(client, domain: str, access_token: str, headers: dict | None = None) -> bool:
	"""Revoke exactly the session represented by this run's newly issued token."""
	auth_headers = {**(headers or {}), 'Authorization': f'Bearer {access_token}'}
	for _ in range(2):
		try:
			response = client.post(f'{domain}{LOGOUT_PATH}', headers=auth_headers, json={}, timeout=20)
			if response.status_code != 200:
				continue
			payload = response.json()
			if isinstance(payload, dict) and payload.get('success') is True:
				return True
		except (httpx.HTTPError, ValueError):
			continue
	return False


@contextmanager
def dashboard_session(client, domain: str, access_token: str | None, headers: dict | None = None):
	"""Close the automation's session after success, failure, or early return."""
	completed = False
	try:
		yield
		completed = True
	finally:
		if access_token:
			if logout_dashboard_session(client, domain, access_token, headers):
				print('[INFO] Temporary dashboard login session closed')
			elif completed:
				raise SessionCleanupError(
					'Could not close the temporary dashboard session; check-in may already be recorded'
				)
			else:
				print('[WARN] Could not close the temporary dashboard login session')


def login_error(status: int, payload: object) -> str:
	code = payload.get('code') if isinstance(payload, dict) else None
	known = {
		'AUTH_SESSION_LIMIT': 'active login session limit reached',
		'AUTH_SESSION_ISSUANCE_LIMIT': 'login session creation rate limit reached',
		'AUTH_SESSION_MISMATCH': 'login session mismatch',
		'AUTH_REFRESH_RACE': 'another request is refreshing this session',
	}
	if isinstance(code, str) and code in known:
		return f'HTTP {status}; {code}: {known[code]}'
	return f'HTTP {status}'
