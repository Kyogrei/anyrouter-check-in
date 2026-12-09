#!/usr/bin/env python3
"""Oracle timer: inspect public results and push a marker using a repository deploy key."""

import json
import os
import shlex

# Git is invoked with fixed operations and separate arguments, without a shell.
import subprocess  # nosec B404
import sys
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPOSITORY = 'Kyogrei/anyrouter-check-in'
BRANCH = 'oracle-checkin-trigger'
STATE_DIR = Path('/var/lib/checkin-trigger')
ACTIVE_STATUSES = {'queued', 'in_progress', 'waiting', 'requested', 'pending'}


class TriggerError(Exception):
	"""Only fixed, credential-free diagnostic messages may be logged."""


@dataclass(frozen=True)
class Decision:
	action: str
	reason: str


def timestamp(value: str) -> datetime:
	try:
		result = datetime.fromisoformat(value.replace('Z', '+00:00'))
		if result.tzinfo is None:
			raise ValueError('Timezone required')
		return result.astimezone(timezone.utc)
	except (AttributeError, ValueError, TypeError):
		raise TriggerError('Invalid timestamp in scheduler data') from None


def decide(runs: list[dict], state: dict, now: datetime) -> Decision:
	"""Six-hour coverage, one-hour failure retries, and no duplicate active runs."""
	relevant = [
		run
		for run in runs
		if run.get('event') in {'schedule', 'workflow_dispatch'} and run.get('head_branch') == 'main'
	]
	relevant.sort(key=lambda run: timestamp(run['created_at']), reverse=True)
	for run in relevant:
		age = now - timestamp(run['created_at'])
		if age < -timedelta(minutes=5):
			raise TriggerError('GitHub time is ahead of the server clock')
		if run.get('status') in ACTIVE_STATUSES:
			if age > timedelta(minutes=90):
				return Decision('failed', 'An existing check-in run has been stuck for over 90 minutes')
			return Decision('wait', 'A check-in run is already queued or running')
	if state.get('last_trigger_at'):
		triggered = timestamp(state['last_trigger_at'])
		if triggered > now + timedelta(minutes=5):
			raise TriggerError('Local trigger time is ahead of the server clock')
		acknowledged = any(timestamp(run['created_at']) >= triggered for run in relevant)
		if not acknowledged and now - triggered < timedelta(minutes=30):
			return Decision('wait', 'Waiting for GitHub to start the requested production run')
	if state.get('force_next') is True:
		return Decision('dispatch', 'One-time installation verification requested')
	if not relevant:
		return Decision('dispatch', 'No production check-in history was found')
	latest = relevant[0]
	if latest.get('status') != 'completed':
		raise TriggerError('Unrecognized production run status')
	age = now - timestamp(latest['created_at'])
	if latest.get('conclusion') == 'success':
		if age < timedelta(hours=6):
			return Decision('healthy', 'Production check-in succeeded within the last six hours')
		return Decision('dispatch', 'Six hours have elapsed since the last successful check-in')
	if age < timedelta(hours=1):
		return Decision('failed', 'The last check-in failed; retry after the one-hour cooldown')
	return Decision('dispatch', 'Retrying a failed check-in after the one-hour cooldown')


def get_runs() -> list[dict]:
	url = f'https://api.github.com/repos/{REPOSITORY}/actions/workflows/checkin.yml/runs?branch=main&per_page=30'
	request = urllib.request.Request(
		url,
		headers={
			'Accept': 'application/vnd.github+json',
			'User-Agent': 'oracle-checkin-watchdog',
			'Cache-Control': 'no-cache',
		},
	)
	try:
		# This URL always uses the fixed GitHub HTTPS origin.
		with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
			document = json.load(response)
	except urllib.error.HTTPError as error:
		raise TriggerError(f'Cannot inspect production results: GitHub API HTTP {error.code}') from None
	except (OSError, ValueError):
		raise TriggerError('Cannot inspect production results: network or JSON failure') from None
	runs = document.get('workflow_runs') if isinstance(document, dict) else None
	if not isinstance(runs, list) or any(not isinstance(run, dict) for run in runs):
		raise TriggerError('GitHub did not return a valid run list')
	return runs


def save_state(directory: Path, state: dict) -> None:
	temporary = directory / 'state.tmp'
	with temporary.open('w', encoding='utf-8') as output:
		json.dump(state, output, indent=2)
		output.write('\n')
		output.flush()
		os.fsync(output.fileno())
	temporary.chmod(0o600)
	temporary.replace(directory / 'state.json')


def push_trigger(directory: Path, now: datetime) -> str:
	repo = directory / 'repo'
	repo.mkdir(mode=0o700, exist_ok=True)
	env = os.environ.copy()
	env['GIT_TERMINAL_PROMPT'] = '0'
	env['GIT_SSH_COMMAND'] = shlex.join(
		[
			'ssh',
			'-i',
			str(directory / 'id_ed25519'),
			'-o',
			'IdentitiesOnly=yes',
			'-o',
			'BatchMode=yes',
			'-o',
			'StrictHostKeyChecking=yes',
			'-o',
			f'UserKnownHostsFile={directory / "known_hosts"}',
			'-o',
			'ConnectTimeout=20',
		]
	)

	def git(*arguments: str) -> str:
		try:
			result = subprocess.run(  # nosec B603
				['/usr/bin/git', *arguments], cwd=repo, env=env, capture_output=True, text=True, timeout=60, check=False
			)
		except (OSError, subprocess.TimeoutExpired):
			raise TriggerError('Git trigger operation timed out or could not start') from None
		if result.returncode:
			raise TriggerError(f'Git trigger operation failed ({arguments[0]}, exit {result.returncode})')
		return result.stdout.strip()

	if not (repo / '.git').exists():
		git('init', '--quiet')
		git('remote', 'add', 'origin', f'git@github.com:{REPOSITORY}.git')
	git('fetch', '--quiet', '--depth=1', 'origin', f'refs/heads/{BRANCH}')
	git('checkout', '--quiet', '--force', '-B', BRANCH, 'FETCH_HEAD')
	marker = repo / '.checkin-trigger' / 'heartbeat.json'
	marker.parent.mkdir(exist_ok=True)
	marker.write_text(json.dumps({'requested_at': now.isoformat(), 'nonce': uuid.uuid4().hex}) + '\n', encoding='utf-8')
	git('add', '.checkin-trigger/heartbeat.json')
	git(
		'-c',
		'user.name=Oracle Check-in Timer',
		'-c',
		'user.email=oracle-checkin@users.noreply.github.com',
		'commit',
		'--quiet',
		'-m',
		f'Request check-in at {now:%Y-%m-%d %H:%M} UTC',
	)
	git('push', '--quiet', 'origin', f'HEAD:refs/heads/{BRANCH}')
	return git('rev-parse', 'HEAD')


def check(directory: Path, now: datetime) -> int:
	path = directory / 'state.json'
	state = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
	if not isinstance(state, dict):
		raise TriggerError('Local scheduler state is invalid')
	try:
		runs = get_runs()
		decision = decide(runs, state, now)
		state.update(checked_at=now.isoformat(), status=decision.action, reason=decision.reason)
		relevant = sorted(
			(
				run
				for run in runs
				if run.get('event') in {'schedule', 'workflow_dispatch'} and run.get('head_branch') == 'main'
			),
			key=lambda run: timestamp(run['created_at']),
			reverse=True,
		)
		if relevant:
			state['last_observed_run'] = {
				key: relevant[0].get(key) for key in ('id', 'status', 'conclusion', 'html_url')
			}
		confirmed = next(
			(run for run in relevant if run.get('status') == 'completed' and run.get('conclusion') == 'success'), None
		)
		if confirmed:
			state['last_confirmed_run'] = {key: confirmed.get(key) for key in ('id', 'created_at', 'html_url')}
		if decision.action == 'dispatch':
			sha = push_trigger(directory, now)
			state.update(last_trigger_at=now.isoformat(), last_trigger_sha=sha, force_next=False, status='requested')
			print(f'[REQUESTED] {decision.reason}; trigger commit {sha}')
		else:
			print(f'[{decision.action.upper()}] {decision.reason}')
		save_state(directory, state)
		return 1 if decision.action == 'failed' else 0
	except (TriggerError, KeyError, TypeError, ValueError) as error:
		message = str(error) if isinstance(error, TriggerError) else 'Invalid scheduler data'
		state.update(checked_at=now.isoformat(), status='error', reason=message)
		save_state(directory, state)
		raise TriggerError(message) from None


def main() -> int:
	if sys.platform != 'linux':
		print('[FAILED] This scheduler runs on the Linux systemd host')
		return 1
	import fcntl  # Linux systemd host; imported here so policy tests also work on Windows.

	os.umask(0o077)
	STATE_DIR.mkdir(mode=0o700, exist_ok=True)
	with (STATE_DIR / 'scheduler.lock').open('a') as lock:
		try:
			fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError:
			print('[WAIT] Another scheduler check is running')
			return 0
		try:
			return check(STATE_DIR, datetime.now(timezone.utc))
		except (TriggerError, OSError, ValueError) as error:
			message = str(error) if isinstance(error, TriggerError) else 'Scheduler filesystem or state failure'
			print(f'[FAILED] {message}')
			return 1


if __name__ == '__main__':
	sys.exit(main())
