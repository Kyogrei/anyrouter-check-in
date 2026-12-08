import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from utils import browser


def make_page(**kwargs):
	return SimpleNamespace(
		url='https://site.test/login',
		on=Mock(),
		remove_listener=Mock(),
		goto=AsyncMock(),
		wait_for_load_state=AsyncMock(),
		**kwargs,
	)


@pytest.mark.asyncio
async def test_verify_login_fetches_profile_when_navigation_has_no_response():
	page = make_page(evaluate=AsyncMock(return_value={'status': 200, 'payload': {'success': True, 'data': {'id': 7}}}))

	profile = await browser.verify_browser_login(
		page, 'https://site.test/console', 60_000, api_user='7', api_user_key='custom-user'
	)

	assert profile == {'id': 7}
	assert page.evaluate.await_args.args[1] == {
		'url': 'https://site.test/api/user/self',
		'apiUser': '7',
		'apiUserKey': 'custom-user',
		'accessToken': None,
		'timeout': 15_000,
	}
	page.remove_listener.assert_called_once_with('response', page.on.call_args.args[1])


@pytest.mark.asyncio
@pytest.mark.parametrize(
	'result',
	[
		{'status': 200, 'payload': {'success': True, 'data': {'id': 8}}},
		{'status': 200, 'payload': {'success': False, 'data': {'id': 7}}},
		{'status': 401, 'payload': {'success': True, 'data': {'id': 7}}},
		{'status': 200, 'payload': None},
	],
)
async def test_verify_login_rejects_mismatched_id_rejection_and_waf_html(result):
	page = make_page(evaluate=AsyncMock(return_value=result))

	assert await browser.verify_browser_login(page, 'https://site.test/console', 10, api_user='7') is None
	page.remove_listener.assert_called_once()


@pytest.mark.asyncio
async def test_verify_login_keeps_profile_received_while_active_fetch_finishes():
	page = make_page()
	response = SimpleNamespace(
		url='https://site.test/api/user/self',
		status=200,
		json=AsyncMock(return_value={'success': True, 'data': {'id': 7}}),
	)

	async def evaluate(*args):
		await page.on.call_args.args[1](response)
		return {'status': 0}

	page.evaluate = AsyncMock(side_effect=evaluate)

	assert await browser.verify_browser_login(page, 'https://site.test/console', 10, api_user='7') == {'id': 7}


@pytest.mark.asyncio
async def test_verify_login_removes_listener_on_navigation_error():
	page = make_page()
	page.goto.side_effect = RuntimeError('navigation failed')

	with pytest.raises(RuntimeError, match='navigation failed'):
		await browser.verify_browser_login(page, 'https://site.test/console', 10)

	page.remove_listener.assert_called_once()


def prepare_login(monkeypatch, response):
	future = asyncio.get_running_loop().create_future()
	future.set_result(response)

	# Special methods are resolved on the class by async with.
	class Expectation:
		async def __aenter__(self):
			return SimpleNamespace(value=future)

		async def __aexit__(self, *args):
			return False

	expectation = Expectation()
	page = make_page(expect_response=Mock(return_value=expectation))
	button = SimpleNamespace(click=AsyncMock())
	monkeypatch.setattr(browser, '_first_visible_locator', AsyncMock(return_value=button))
	return page


@pytest.mark.asyncio
async def test_submit_login_passes_user_id_and_matches_only_same_origin_login_post(monkeypatch):
	response = SimpleNamespace(status=200, json=AsyncMock(return_value={'success': True, 'data': {'id': 7}}))
	page = prepare_login(monkeypatch, response)

	assert await browser.submit_login_form(page, 60_000) == browser.BrowserLoginAuth(api_user='7')
	predicate = page.expect_response.call_args.args[0]
	assert predicate(
		SimpleNamespace(url='https://site.test/api/user/login?x=1', request=SimpleNamespace(method='POST'))
	)
	assert not predicate(
		SimpleNamespace(url='https://other.test/api/user/login', request=SimpleNamespace(method='POST'))
	)
	assert not predicate(SimpleNamespace(url='https://site.test/api/user/login', request=SimpleNamespace(method='GET')))


@pytest.mark.asyncio
@pytest.mark.parametrize(
	'payload,category',
	[
		({'success': False, 'message': 'Invalid password for private@example.test'}, 'credentials rejected'),
		({'success': False, 'message': 'captcha required: private@example.test'}, 'additional verification required'),
		({'success': False, 'message': 'Too frequent: private@example.test'}, 'login rate limit reached'),
	],
)
async def test_submit_login_rejection_reports_category_without_private_response(monkeypatch, payload, category, capsys):
	page = prepare_login(monkeypatch, SimpleNamespace(status=200, json=AsyncMock(return_value=payload)))

	with pytest.raises(RuntimeError, match=category) as error:
		await browser.submit_login_form(page, 60_000)

	assert 'private@example.test' not in str(error.value) + capsys.readouterr().out


@pytest.mark.asyncio
async def test_submit_login_missing_request_reports_form_verification_requirement(monkeypatch):
	page = prepare_login(monkeypatch, None)
	page.expect_response.side_effect = PlaywrightTimeoutError('private internal URL')

	with pytest.raises(TimeoutError, match='check form requirements or site verification') as error:
		await browser.submit_login_form(page, 60_000)

	assert 'private internal' not in str(error.value)


@pytest.mark.asyncio
async def test_submit_login_does_not_accept_waf_html(monkeypatch):
	response = SimpleNamespace(status=200, json=AsyncMock(side_effect=ValueError('private HTML')))
	page = prepare_login(monkeypatch, response)

	with pytest.raises(RuntimeError, match='non-JSON content') as error:
		await browser.submit_login_form(page, 60_000)

	assert 'private HTML' not in str(error.value)


def test_profile_rejection_reason_never_logs_private_server_message():
	assert (
		browser._profile_failure_reason({'message': 'New-Api-User missing: private@example.test'})
		== 'user ID header missing or invalid'
	)
	assert (
		browser._profile_failure_reason({'message': 'access token required: private@example.test'})
		== 'server did not recognize a session or access token'
	)
	assert (
		browser._profile_failure_reason({'message': 'private@example.test'})
		== 'provider rejected the user profile request'
	)


@pytest.mark.asyncio
async def test_modern_login_carries_nested_user_and_dashboard_token_to_verification(monkeypatch, capsys):
	payload = {
		'success': True,
		'data': {'user': {'id': 7}, 'access_token': 'private-dashboard-token', 'token_type': 'Bearer'},
	}
	page = prepare_login(monkeypatch, SimpleNamespace(status=200, json=AsyncMock(return_value=payload)))
	auth = await browser.submit_login_form(page, 60_000)
	assert auth.api_user == '7'
	assert auth.access_token == 'private-dashboard-token'
	page.evaluate = AsyncMock(return_value={'status': 200, 'payload': {'success': True, 'data': {'id': 7}}})
	assert await browser.verify_browser_login(
		page, 'https://site.test/console', 100, api_user=auth.api_user, access_token=auth.access_token
	) == {'id': 7}
	assert page.evaluate.await_args.args[1]['accessToken'] == 'private-dashboard-token'
	assert 'private-dashboard-token' not in repr(auth) + capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize('token', [None, '', 123])
async def test_modern_login_rejects_missing_or_invalid_dashboard_token(monkeypatch, token):
	payload = {'success': True, 'data': {'user': {'id': 7}, 'access_token': token}}
	page = prepare_login(monkeypatch, SimpleNamespace(status=200, json=AsyncMock(return_value=payload)))
	with pytest.raises(RuntimeError, match='valid Bearer access token'):
		await browser.submit_login_form(page, 100)


@pytest.mark.asyncio
async def test_login_verification_challenge_is_not_an_authenticated_session(monkeypatch):
	payload = {'success': True, 'data': {'requires_2fa': True}}
	page = prepare_login(monkeypatch, SimpleNamespace(status=200, json=AsyncMock(return_value=payload)))
	with pytest.raises(RuntimeError, match='additional verification may be required'):
		await browser.submit_login_form(page, 100)
