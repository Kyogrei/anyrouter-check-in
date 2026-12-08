from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

import checkin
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
