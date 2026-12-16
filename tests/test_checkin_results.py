from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest

import checkin
from utils.browser import BrowserLoginResult
from utils.config import AccountConfig, AppConfig, ProviderConfig


@pytest.mark.asyncio
@pytest.mark.parametrize(
	'outcomes,exit_code,confirmed',
	[
		([(True, None, None), (True, None, None)], 0, '2/2'),
		([(True, None, None), (False, None, None)], 1, '1/2'),
		([(False, None, None), (False, None, None)], 1, '0/2'),
		([(True, None, None), RuntimeError('provider failed')], 1, '1/2'),
	],
)
async def test_main_requires_every_account_to_succeed_and_always_writes_results(
	monkeypatch, tmp_path, outcomes, exit_code, confirmed
):
	accounts = [AccountConfig(cookies=None, name='First'), AccountConfig(cookies=None, name='Second')]
	monkeypatch.setattr(checkin, 'load_accounts_config', lambda: accounts)
	monkeypatch.setattr(checkin.AppConfig, 'load_from_env', lambda: AppConfig(providers={}))
	monkeypatch.setattr(checkin, 'is_debug_enabled', lambda: False)
	monkeypatch.setattr(checkin, 'load_balance_hash', lambda: None)
	monkeypatch.setattr(checkin, 'check_in_account', AsyncMock(side_effect=outcomes))
	monkeypatch.setattr(checkin.notify, 'push_message', Mock())
	monkeypatch.setenv('GITHUB_ACTIONS', 'true')
	summary = tmp_path / 'summary.md'
	monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))

	with pytest.raises(SystemExit) as error:
		await checkin.main()

	assert error.value.code == exit_code
	content = summary.read_text(encoding='utf-8')
	assert f'Confirmed: {confirmed}.' in content
	assert '| First |' in content and '| Second |' in content


@pytest.mark.parametrize(
	'profiles',
	[
		[{'success': False}],
		[{'success': True, 'display': 'balance'}, {'success': False}],
	],
)
def test_manual_checkin_needs_a_verified_profile_before_and_after(monkeypatch, profiles):
	cookies = {'session': 'example'}
	account = AccountConfig(cookies=cookies)
	provider = ProviderConfig(name='custom', domain='https://site.test')
	client = MagicMock()
	client.__enter__.return_value = client
	monkeypatch.setattr(checkin.httpx, 'Client', Mock(return_value=client))
	monkeypatch.setattr(checkin, 'get_user_info', Mock(side_effect=profiles))
	post = Mock(return_value=True)
	monkeypatch.setattr(checkin, 'execute_check_in', post)

	success, _, _ = checkin.run_check_in_requests(cookies, account, 'Account', provider)

	assert success is False
	assert post.call_count == (1 if len(profiles) == 2 else 0)


def test_bearer_auth_is_used_for_profiles_and_confirmed_newapi_checkin(monkeypatch, capsys):
	requests = []
	claimed = False

	def handler(request):
		nonlocal claimed
		requests.append(request)
		assert request.headers['Authorization'] == 'Bearer private-dashboard-token'
		assert request.headers['new-api-user'] == '7'
		if request.url.path == '/api/user/auth/logout':
			return httpx.Response(200, json={'success': True})
		if request.url.path == '/api/user/self':
			return httpx.Response(200, json={'success': True, 'data': {'id': 7, 'quota': 1000000, 'used_quota': 0}})
		assert request.url.path == '/api/user/checkin'
		if request.method == 'POST':
			claimed = True
			return httpx.Response(200, json={'success': True})
		return httpx.Response(
			200,
			json={
				'success': True,
				'data': {
					'enabled': True,
					'stats': {
						'checked_in_today': claimed,
						'records': [{'checkin_date': '2026-12-08', 'quota_awarded': 500000}] if claimed else [],
					},
				},
			},
		)

	client_class = httpx.Client
	monkeypatch.setattr(
		checkin.httpx,
		'Client',
		lambda **kwargs: client_class(transport=httpx.MockTransport(handler), trust_env=False, **kwargs),
	)
	account = AccountConfig(cookies=None)
	provider = ProviderConfig(name='anyrouter', domain='https://site.test')
	success, before, after = checkin.run_check_in_requests(
		{}, account, 'Account', provider, api_user_override='7', access_token='private-dashboard-token'
	)
	assert success is True
	assert before is not None and after is not None
	assert before['success'] is True and after['success'] is True
	assert [(r.method, r.url.path) for r in requests] == [
		('GET', '/api/user/self'),
		('GET', '/api/user/checkin'),
		('POST', '/api/user/checkin'),
		('GET', '/api/user/checkin'),
		('GET', '/api/user/self'),
		('POST', '/api/user/auth/logout'),
	]
	assert 'Daily record confirmed; date 2026-12-08; reward $1.00' in capsys.readouterr().out


@pytest.mark.asyncio
async def test_checkin_account_passes_bearer_auth_even_without_session_cookies(monkeypatch):
	account = AccountConfig(cookies=None, email='user@example.test', password='test-password')
	provider = ProviderConfig(name='anyrouter', domain='https://site.test')
	login = BrowserLoginResult(cookies={}, api_user='7', access_token='private-dashboard-token')
	monkeypatch.setattr(checkin, 'login_with_credentials', AsyncMock(return_value=login))
	run = Mock(return_value=(True, None, None))
	monkeypatch.setattr(checkin, 'run_check_in_requests', run)
	assert await checkin.check_in_account(account, 0, AppConfig(providers={'anyrouter': provider})) == (
		True,
		None,
		None,
	)
	assert run.call_args.kwargs['access_token'] == 'private-dashboard-token'
	assert 'private-dashboard-token' not in repr(login)


@pytest.mark.asyncio
@pytest.mark.parametrize('verified', [True, False])
async def test_browser_session_is_closed_if_it_cannot_be_handed_to_checkin(monkeypatch, verified):
	from utils import browser

	page = SimpleNamespace(url='https://site.test/console')
	context = SimpleNamespace(
		new_page=AsyncMock(return_value=page), cookies=AsyncMock(return_value=[]), close=AsyncMock()
	)
	settings = SimpleNamespace(
		profile_dir='test', persist_profile=False, headless=True, humanize=False, wait_timeout_ms=100
	)
	monkeypatch.setattr(checkin, 'load_browser_login_settings', lambda *args, **kwargs: settings)
	monkeypatch.setattr(checkin, 'launch_login_context', AsyncMock(return_value=context))
	for name in ('prepare_browser_page', 'navigate_login_page', 'save_login_screenshot'):
		monkeypatch.setattr(checkin, name, AsyncMock())
	monkeypatch.setattr(checkin, 'is_logged_in', AsyncMock(return_value=False))
	monkeypatch.setattr(checkin, 'has_session_cookie', AsyncMock(return_value=False))
	monkeypatch.setattr(
		checkin, 'login_with_email_form', AsyncMock(return_value=browser.BrowserLoginAuth('7', 'private-token'))
	)
	monkeypatch.setattr(checkin, 'verify_browser_login', AsyncMock(return_value={'id': 7} if verified else None))
	logout = AsyncMock(return_value=True)
	monkeypatch.setattr(browser, 'close_browser_login_session', logout)
	result = await checkin.login_with_credentials(
		'Account',
		ProviderConfig(name='custom', domain='https://site.test'),
		'custom',
		'user@test.invalid',
		'test-password',
	)
	if verified:
		assert result is not None and result.access_token == 'private-token'
		logout.assert_not_awaited()
	else:
		assert result is None
		logout.assert_awaited_once_with(page, 'https://site.test', 'private-token')
	context.close.assert_awaited_once()
