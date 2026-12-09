from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from scripts import oracle_trigger as trigger

NOW = datetime(2026, 12, 9, 13, tzinfo=timezone.utc)


def run(
	age=timedelta(), *, status='completed', conclusion='success', event='workflow_dispatch', branch='main', run_id=1
):
	return {
		'id': run_id,
		'created_at': (NOW - age).isoformat(),
		'status': status,
		'conclusion': conclusion,
		'event': event,
		'head_branch': branch,
		'html_url': f'https://github.com/example/repo/actions/runs/{run_id}',
	}


@pytest.mark.parametrize('event', ['schedule', 'workflow_dispatch'])
def test_recent_success_prevents_duplicate_checkin(event):
	assert trigger.decide([run(timedelta(hours=5), event=event)], {}, NOW).action == 'healthy'


def test_six_hours_without_success_requests_a_run():
	assert trigger.decide([run(timedelta(hours=6))], {}, NOW).action == 'dispatch'
	assert trigger.decide([], {}, NOW).action == 'dispatch'


@pytest.mark.parametrize('status', ['queued', 'in_progress', 'waiting'])
def test_active_run_prevents_duplicate_even_during_installation_test(status):
	decision = trigger.decide([run(timedelta(minutes=10), status=status, conclusion=None)], {'force_next': True}, NOW)
	assert decision.action == 'wait'


def test_stuck_run_reports_failure_instead_of_creating_a_queue():
	assert trigger.decide([run(timedelta(hours=2), status='waiting', conclusion=None)], {}, NOW).action == 'failed'


def test_recent_failure_overrides_an_earlier_success_and_retries_after_one_hour():
	previous = run(timedelta(hours=2), run_id=2)
	assert trigger.decide([previous, run(timedelta(minutes=30), conclusion='failure')], {}, NOW).action == 'failed'
	assert trigger.decide([previous, run(timedelta(hours=1), conclusion='failure')], {}, NOW).action == 'dispatch'


def test_unrelated_events_and_branches_do_not_hide_missing_checkins():
	assert trigger.decide([run(event='push'), run(branch=trigger.BRANCH)], {}, NOW).action == 'dispatch'


def test_request_acknowledgement_grace_prevents_repeated_pushes():
	state = {'last_trigger_at': (NOW - timedelta(minutes=15)).isoformat()}
	assert trigger.decide([run(timedelta(hours=7))], state, NOW).action == 'wait'
	state['last_trigger_at'] = (NOW - timedelta(minutes=31)).isoformat()
	assert trigger.decide([run(timedelta(hours=7))], state, NOW).action == 'dispatch'


def test_force_once_is_a_request_until_production_success_is_confirmed(monkeypatch, tmp_path):
	state = {'force_next': True}
	trigger.save_state(tmp_path, state)
	get_runs = Mock(return_value=[run(timedelta(hours=1))])
	push = Mock(return_value='abc123')
	monkeypatch.setattr(trigger, 'get_runs', get_runs)
	monkeypatch.setattr(trigger, 'push_trigger', push)
	assert trigger.check(tmp_path, NOW) == 0
	state = trigger.json.loads((tmp_path / 'state.json').read_text())
	assert state['status'] == 'requested'
	assert state['force_next'] is False
	assert trigger.check(tmp_path, NOW + timedelta(minutes=15)) == 0
	assert push.call_count == 1
	get_runs.return_value = [run(timedelta(minutes=-1), run_id=2)]
	assert trigger.check(tmp_path, NOW + timedelta(minutes=15)) == 0
	state = trigger.json.loads((tmp_path / 'state.json').read_text())
	assert state['status'] == 'healthy'
	assert state['last_confirmed_run']['id'] == 2
	assert push.call_count == 1


def test_failed_push_is_recorded_and_does_not_claim_a_request_succeeded(monkeypatch, tmp_path):
	monkeypatch.setattr(trigger, 'get_runs', lambda: [run(timedelta(hours=8))])
	monkeypatch.setattr(trigger, 'push_trigger', Mock(side_effect=trigger.TriggerError('Git operation failed')))
	with pytest.raises(trigger.TriggerError, match='Git operation failed'):
		trigger.check(tmp_path, NOW)
	state = trigger.json.loads((tmp_path / 'state.json').read_text())
	assert state['status'] == 'error'
	assert 'last_trigger_at' not in state


def test_api_failure_is_visible_and_does_not_push_blindly(monkeypatch, tmp_path):
	monkeypatch.setattr(trigger, 'get_runs', Mock(side_effect=trigger.TriggerError('GitHub API HTTP 403')))
	push = Mock()
	monkeypatch.setattr(trigger, 'push_trigger', push)
	with pytest.raises(trigger.TriggerError, match='HTTP 403'):
		trigger.check(tmp_path, NOW)
	push.assert_not_called()
	assert trigger.json.loads((tmp_path / 'state.json').read_text())['status'] == 'error'


def test_failed_production_run_returns_nonzero_during_cooldown(monkeypatch, tmp_path):
	monkeypatch.setattr(trigger, 'get_runs', lambda: [run(timedelta(minutes=10), conclusion='failure')])
	assert trigger.check(tmp_path, NOW) == 1
	assert trigger.json.loads((tmp_path / 'state.json').read_text())['status'] == 'failed'


@pytest.mark.parametrize('value', ['not-a-date', '2026-12-09T12:00:00', None])
def test_invalid_timestamps_are_not_accepted(value):
	with pytest.raises(trigger.TriggerError, match='Invalid timestamp'):
		trigger.timestamp(value)


def test_clock_errors_and_unrecognized_statuses_fail_visibly():
	with pytest.raises(trigger.TriggerError, match='clock'):
		trigger.decide([run(timedelta(minutes=-10))], {}, NOW)
	with pytest.raises(trigger.TriggerError, match='Unrecognized'):
		trigger.decide([run(status='unexpected')], {}, NOW)
