import httpx
import pytest

from checkin import execute_check_in, execute_newapi_check_in
from utils.config import ProviderConfig


def status(checked=True, records=None):
	return {
		'success': True,
		'data': {
			'enabled': True,
			'stats': {
				'checked_in_today': checked,
				'records': records
				if records is not None
				else [{'checkin_date': '2026-12-08', 'quota_awarded': 500000}],
			},
		},
	}


def test_existing_record_does_not_claim_again():
	def handler(request):
		assert request.method == 'GET'
		return httpx.Response(200, json=status())

	with httpx.Client(transport=httpx.MockTransport(handler)) as client:
		assert execute_newapi_check_in(client, 'Account', 'https://site.test', {}) is True


@pytest.mark.parametrize('post_status', [200, 409])
def test_success_or_duplicate_claim_requires_followup_daily_record(post_status):
	def handler(request):
		if request.method == 'POST':
			return httpx.Response(post_status, json={'success': True})
		return httpx.Response(200, json=status(checked=False, records=[]))

	with httpx.Client(transport=httpx.MockTransport(handler)) as client:
		assert execute_newapi_check_in(client, 'Account', 'https://site.test', {}) is False


@pytest.mark.parametrize(
	'payload',
	[
		{'success': False},
		{'success': True, 'data': {'enabled': False}},
		status(records=[]),
		status(records=[{'checkin_date': 'not a date', 'quota_awarded': 500000}]),
		status(records=[{'checkin_date': '2026-12-08', 'quota_awarded': True}]),
		status(records=[{'checkin_date': '2026-12-08', 'quota_awarded': -1}]),
	],
)
def test_invalid_status_never_counts_as_success(payload):
	def handler(request):
		assert request.method == 'GET'
		return httpx.Response(200, json=payload)

	with httpx.Client(transport=httpx.MockTransport(handler)) as client:
		assert execute_newapi_check_in(client, 'Account', 'https://site.test', {}) is False


@pytest.mark.parametrize('status_code', [401, 403, 500])
def test_authentication_errors_do_not_fall_back_to_legacy(status_code):
	def handler(request):
		assert request.url.path == '/api/user/checkin'
		assert request.method == 'GET'
		return httpx.Response(status_code, json={'success': False})

	with httpx.Client(transport=httpx.MockTransport(handler)) as client:
		assert (
			execute_check_in(
				client,
				'Account',
				ProviderConfig(name='custom', domain='https://site.test'),
				{'Authorization': 'Bearer test-token'},
			)
			is False
		)


def test_missing_newapi_endpoint_can_use_legacy_checkin():
	def handler(request):
		if request.method == 'GET':
			assert request.url.path == '/api/user/checkin'
			return httpx.Response(404)
		assert request.url.path == '/api/user/sign_in'
		return httpx.Response(200, json={'success': True})

	with httpx.Client(transport=httpx.MockTransport(handler)) as client:
		assert (
			execute_check_in(
				client,
				'Account',
				ProviderConfig(name='custom', domain='https://site.test'),
				{'Authorization': 'Bearer test-token'},
			)
			is True
		)
