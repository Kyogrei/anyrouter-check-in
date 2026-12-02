#!/usr/bin/env python3
"""ChatflowsAI 每日签到，按服务端北京时间中午重置的周期核对领取记录。"""

import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

DOMAIN = 'https://ai.chatflowsai.com'


class CheckinError(Exception):
	"""可安全记录的错误，不包含密码、令牌或原始响应。"""


@dataclass(frozen=True)
class CheckinResult:
	newly_checked: bool
	period: str
	amount: Decimal
	balance: Decimal
	next_reset_at: str


def request_json(client: httpx.Client, method: str, path: str, operation: str, *, allow_duplicate=False, **kwargs):
	try:
		response = client.request(method, path, **kwargs)
	except httpx.HTTPError:
		raise CheckinError(f'{operation}: network request failed') from None
	if response.status_code != 200 and not (allow_duplicate and response.status_code == 409):
		raise CheckinError(f'{operation}: HTTP {response.status_code}')
	try:
		document = response.json()
	except ValueError:
		raise CheckinError(f'{operation}: response is not JSON') from None
	if not isinstance(document, dict) or type(document.get('code')) is not int:
		raise CheckinError(f'{operation}: invalid response format')
	allowed_codes = (0, 409) if allow_duplicate else (0,)
	if document['code'] not in allowed_codes or (response.status_code == 409 and document['code'] != 409):
		raise CheckinError(f'{operation}: API request rejected')
	return document


def get_status(client: httpx.Client) -> dict:
	document = request_json(client, 'GET', '/api/checkin/status', 'Check-in status')
	data = document.get('data')
	if not isinstance(data, dict):
		raise CheckinError('Check-in status: missing daily state')
	can_checkin, checked_in = data.get('can_checkin'), data.get('checked_in')
	if not isinstance(can_checkin, bool) or not isinstance(checked_in, bool) or can_checkin == checked_in:
		raise CheckinError('Check-in status: invalid daily state')
	return data


def decimal_value(value, field: str) -> Decimal:
	if isinstance(value, bool) or not isinstance(value, (int, float, str)):
		raise CheckinError(f'Check-in status: invalid {field}')
	try:
		result = Decimal(str(value))
	except InvalidOperation:
		raise CheckinError(f'Check-in status: invalid {field}') from None
	if not result.is_finite():
		raise CheckinError(f'Check-in status: invalid {field}')
	return result


def confirmed_result(status: dict, newly_checked: bool) -> CheckinResult:
	if status['can_checkin'] is not False or status['checked_in'] is not True:
		raise CheckinError('Check-in was not confirmed by the provider')
	try:
		period = date.fromisoformat(status['period_key']).isoformat()
		checked_at = datetime.fromisoformat(status['checked_in_at'])
		next_reset = datetime.fromisoformat(status['next_reset_at'])
		if checked_at.tzinfo is None or next_reset.tzinfo is None:
			raise ValueError('Missing timezone')
		period_start = next_reset - timedelta(days=1)
		if not period_start <= checked_at < next_reset or period_start.date().isoformat() != period:
			raise ValueError('Record is outside the current period')
	except (KeyError, TypeError, ValueError):
		raise CheckinError('Check-in status: invalid or stale period record') from None
	amount = decimal_value(status.get('amount'), 'reward amount')
	balance = decimal_value(status.get('balance'), 'balance')
	if amount < 0:
		raise CheckinError('Check-in status: invalid reward amount')
	return CheckinResult(newly_checked, period, amount, balance, next_reset.isoformat())


def check_in(client: httpx.Client, email: str, password: str) -> CheckinResult:
	if not email or not password:
		raise CheckinError('Set CHATFLOWS_EMAIL and CHATFLOWS_PASSWORD in production secrets')
	login = request_json(client, 'POST', '/api/v1/auth/login', 'Login', json={'email': email, 'password': password})
	data = login.get('data')
	token = data.get('access_token') if isinstance(data, dict) else None
	if not isinstance(token, str) or not token.strip():
		raise CheckinError('Login did not return an access token; additional verification may be required')
	client.headers['Authorization'] = f'Bearer {token}'
	status = get_status(client)
	if not status['can_checkin']:
		return confirmed_result(status, newly_checked=False)
	claim = request_json(client, 'POST', '/api/checkin', 'Check-in', allow_duplicate=True)
	# HTTP/API 409 means a concurrent run may have already claimed this period.
	# A successful POST is also insufficient until the status confirms a record.
	return confirmed_result(get_status(client), newly_checked=claim['code'] == 0)


def main() -> int:
	try:
		with httpx.Client(
			base_url=DOMAIN,
			headers={'Accept': 'application/json', 'Origin': DOMAIN, 'Referer': f'{DOMAIN}/checkin/'},
			timeout=30,
			trust_env=False,
			follow_redirects=False,
		) as client:
			result = check_in(client, os.getenv('CHATFLOWS_EMAIL', ''), os.getenv('CHATFLOWS_PASSWORD', ''))
	except CheckinError as error:
		print(f'[FAILED] Chatflows: {error}')
		return 1
	status = 'Check-in successful' if result.newly_checked else 'Already checked in for this period'
	message = (
		f'{status}; period {result.period}; reward {result.amount:.2f} credits; '
		f'balance ${result.balance:.2f}; next reset {result.next_reset_at}'
	)
	print(f'[SUCCESS] Chatflows: {message}')
	summary_path = os.getenv('GITHUB_STEP_SUMMARY')
	if summary_path:
		with Path(summary_path).open('a', encoding='utf-8') as summary:
			summary.write(f'### ChatflowsAI\n\n{message}\n')
	return 0


if __name__ == '__main__':
	sys.exit(main())
