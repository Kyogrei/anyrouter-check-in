"""Safe diagnostics for New API dashboard authentication."""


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
