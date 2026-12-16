#!/usr/bin/env python3
"""Orbitix 每日签到：密码登录获取临时 Bearer Token，并核对服务端签到记录。"""

import os
import sys
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx

from utils.newapi import SessionCleanupError, dashboard_session, login_error

DOMAIN = 'https://new.orbitix.site'


class CheckinError(Exception):
	"""可安全写入日志的错误，不包含请求正文或认证信息。"""


@dataclass(frozen=True)
class CheckinResult:
	newly_checked: bool
	checkin_date: str
	quota_awarded: int


def request_json(client: httpx.Client, method: str, path: str, operation: str, **kwargs) -> dict:
	try:
		response = client.request(method, path, **kwargs)
	except httpx.HTTPError:
		raise CheckinError(f'{operation}: network request failed') from None
	if response.status_code != 200:
		if operation == 'Login':
			try:
				failure = response.json()
			except ValueError:
				failure = None
			raise CheckinError(f'{operation}: {login_error(response.status_code, failure)}')
		raise CheckinError(f'{operation}: HTTP {response.status_code}')
	try:
		document = response.json()
	except ValueError:
		raise CheckinError(f'{operation}: response is not JSON') from None
	if not isinstance(document, dict):
		raise CheckinError(f'{operation}: invalid response format')
	return document


def get_status(client: httpx.Client) -> dict:
	document = request_json(client, 'GET', '/api/user/checkin', 'Check-in status')
	data = document.get('data')
	if document.get('success') is not True or not isinstance(data, dict):
		raise CheckinError('Check-in status: request was rejected')
	if data.get('enabled') is not True:
		raise CheckinError('Check-in is disabled by the provider')
	stats = data.get('stats')
	if not isinstance(stats, dict) or not isinstance(stats.get('checked_in_today'), bool):
		raise CheckinError('Check-in status: missing daily confirmation')
	return stats


def confirmed_result(stats: dict, newly_checked: bool) -> CheckinResult:
	if stats.get('checked_in_today') is not True:
		raise CheckinError('Check-in was not confirmed by the provider')
	records = stats.get('records')
	if not isinstance(records, list) or not records:
		raise CheckinError('Check-in status: missing check-in record')
	valid_records = []
	for record in records:
		if not isinstance(record, dict):
			raise CheckinError('Check-in status: invalid check-in record')
		try:
			checkin_date = date.fromisoformat(record['checkin_date']).isoformat()
		except (KeyError, TypeError, ValueError):
			raise CheckinError('Check-in status: invalid check-in date') from None
		quota = record.get('quota_awarded')
		if type(quota) is not int or quota < 0:
			raise CheckinError('Check-in status: invalid reward amount')
		valid_records.append((checkin_date, quota))
	checkin_date, quota = max(valid_records)
	return CheckinResult(newly_checked, checkin_date, quota)


def check_in(client: httpx.Client, username: str, password: str) -> CheckinResult:
	if not username or not password:
		raise CheckinError('Set ORBITIX_USERNAME and ORBITIX_PASSWORD in production secrets')
	login = request_json(
		client,
		'POST',
		'/api/user/login',
		'Login',
		json={'username': username, 'password': password},
	)
	data = login.get('data')
	if login.get('success') is not True or not isinstance(data, dict):
		raise CheckinError('Login rejected; check credentials or additional verification requirements')
	token = data.get('access_token')
	if not isinstance(token, str) or not token.strip():
		raise CheckinError('Login did not return an access token')
	client.headers['Authorization'] = f'Bearer {token}'

	with dashboard_session(client, DOMAIN, token):
		stats = get_status(client)
		if stats['checked_in_today']:
			return confirmed_result(stats, newly_checked=False)

		response = request_json(client, 'POST', '/api/user/checkin', 'Check-in', json={})
		# Another scheduled/manual request may have claimed the reward concurrently.
		# Confirm the recorded daily state even if POST reports an already-claimed reward.
		stats = get_status(client)
		return confirmed_result(stats, newly_checked=response.get('success') is True)


def main() -> int:
	try:
		with httpx.Client(
			base_url=DOMAIN,
			headers={'Accept': 'application/json', 'Origin': DOMAIN, 'Referer': f'{DOMAIN}/login'},
			timeout=30,
			trust_env=False,
			follow_redirects=False,
		) as client:
			result = check_in(client, os.getenv('ORBITIX_USERNAME', ''), os.getenv('ORBITIX_PASSWORD', ''))
	except (CheckinError, SessionCleanupError) as error:
		print(f'[FAILED] Orbitix: {error}')
		return 1

	status = 'Check-in successful' if result.newly_checked else 'Already checked in today'
	reward = Decimal(result.quota_awarded) / Decimal(500000)
	message = f'{status}; date {result.checkin_date}; daily reward ${reward:.2f}'
	print(f'[SUCCESS] Orbitix: {message}')
	summary_path = os.getenv('GITHUB_STEP_SUMMARY')
	if summary_path:
		with Path(summary_path).open('a', encoding='utf-8') as summary:
			summary.write(f'### Orbitix\n\n{message}\n')
	return 0


if __name__ == '__main__':
	sys.exit(main())
