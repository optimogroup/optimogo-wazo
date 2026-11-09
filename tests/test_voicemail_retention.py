# Copyright 2026 Optimo Group
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for voicemail retention (no wazo_calld needed).

The storage fake returns the shape wazo-calld's ``get_voicemails_info()`` yields:
one dict per mailbox, messages grouped by folder, each message carrying its
``folder`` object (whose ``path`` is the on-disk folder name as bytes).
"""

import threading
from types import SimpleNamespace

import pytest
from marshmallow import ValidationError

from wazo_calld_optimogo.voicemail_retention import (
    SECONDS_PER_DAY,
    MessageDeleteError,
    PurgeWorker,
    RetentionPolicy,
    VoicemailPurger,
    select_expired,
)
from wazo_calld_optimogo.voicemail_retention_config import (
    DEFAULT_INTERVAL_SECONDS,
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_MAX_MESSAGES,
    load_config,
)

NOW = 1_800_000_000
CONTEXT = 'ctx-optimo-internal'
INBOX = SimpleNamespace(path=b'INBOX')
OLD = SimpleNamespace(path=b'Old')


def _message(message_id, age_days, folder=INBOX):
    return {
        'id': message_id,
        'timestamp': NOW - int(age_days * SECONDS_PER_DAY),
        'folder': folder,
    }


def _voicemail(number, messages):
    by_folder = {}
    for message in messages:
        by_folder.setdefault(message['folder'].path, []).append(message)
    return {
        'number': number,
        'context': CONTEXT,
        'folders': [{'messages': folder_messages} for folder_messages in by_folder.values()],
    }


def _ids(messages):
    return [message['id'] for message in messages]


# --- select_expired --------------------------------------------------------

def test_age_limit_expires_only_messages_older_than_the_cutoff():
    messages = [_message('fresh', 1), _message('edge', 30), _message('stale', 30.01)]
    policy = RetentionPolicy(max_age_days=30, max_messages=None)
    # A message exactly max_age_days old is still kept.
    assert _ids(select_expired(messages, policy, NOW)) == ['stale']


def test_count_limit_keeps_the_newest_across_folders():
    # The newest messages are a mix of read (Old) and unread (INBOX); the limit
    # is on the box as a whole, not per folder.
    messages = [
        _message('d', 4, INBOX),
        _message('a', 1, OLD),
        _message('c', 3, OLD),
        _message('b', 2, INBOX),
    ]
    policy = RetentionPolicy(max_age_days=None, max_messages=2)
    assert _ids(select_expired(messages, policy, NOW)) == ['d', 'c']


def test_either_limit_expires_a_message():
    messages = [_message('new', 1), _message('mid', 5), _message('ancient', 400)]
    policy = RetentionPolicy(max_age_days=90, max_messages=1)
    # 'mid' is young enough but over the count; 'ancient' fails both.
    assert _ids(select_expired(messages, policy, NOW)) == ['ancient', 'mid']


def test_nothing_expires_within_both_limits():
    messages = [_message('a', 1), _message('b', 2)]
    policy = RetentionPolicy(max_age_days=90, max_messages=2)
    assert select_expired(messages, policy, NOW) == []


def test_policy_without_limits_is_disabled_and_expires_nothing():
    policy = RetentionPolicy(max_age_days=None, max_messages=None)
    assert not policy.enabled
    assert select_expired([_message('ancient', 4000)], policy, NOW) == []


# --- VoicemailPurger -------------------------------------------------------

class _FakeStorage:
    def __init__(self, voicemails):
        self._voicemails = voicemails

    def get_voicemails_info(self):
        yield from self._voicemails


class _RecordingDeleter:
    def __init__(self, failing_ids=()):
        self.calls = []
        self._failing_ids = set(failing_ids)

    def __call__(self, mailbox, context, folder, message_id):
        self.calls.append((mailbox, context, folder, message_id))
        if message_id in self._failing_ids:
            raise MessageDeleteError('asterisk said no')


def _purger(voicemails, deleter, policy):
    return VoicemailPurger(_FakeStorage(voicemails), deleter, policy, clock=lambda: NOW)


def test_purge_deletes_expired_messages_from_the_folder_they_live_in():
    voicemails = [
        _voicemail('1099', [_message('keep', 1), _message('stale-new', 100, INBOX),
                            _message('stale-read', 200, OLD)]),
    ]
    deleter = _RecordingDeleter()
    deleted = _purger(voicemails, deleter, RetentionPolicy(90, None)).purge()

    assert deleted == 2
    assert deleter.calls == [
        ('1099', CONTEXT, 'Old', 'stale-read'),
        ('1099', CONTEXT, 'INBOX', 'stale-new'),
    ]


def test_count_limit_is_applied_per_mailbox_not_across_the_pbx():
    voicemails = [
        _voicemail('1099', [_message('r1', 1), _message('r2', 2), _message('r3', 3)]),
        _voicemail('1097', [_message('c1', 1), _message('c2', 2)]),
    ]
    deleter = _RecordingDeleter()
    deleted = _purger(voicemails, deleter, RetentionPolicy(None, 2)).purge()

    # 5 messages PBX-wide, but only 1099 is over its own limit of 2.
    assert deleted == 1
    assert deleter.calls == [('1099', CONTEXT, 'INBOX', 'r3')]


def test_a_failed_delete_does_not_stop_the_rest_and_is_not_counted():
    voicemails = [
        _voicemail('1099', [_message('bad', 300), _message('good', 200)]),
        _voicemail('1097', [_message('other', 150)]),
    ]
    deleter = _RecordingDeleter(failing_ids={'bad'})
    deleted = _purger(voicemails, deleter, RetentionPolicy(90, None)).purge()

    assert _ids_called(deleter) == ['bad', 'good', 'other']
    assert deleted == 2


def _ids_called(deleter):
    return [call[3] for call in deleter.calls]


# --- PurgeWorker -----------------------------------------------------------

class _CountingPurger:
    """Purger that fails with a storage error on its first run."""

    def __init__(self, runs_wanted):
        self.runs = 0
        self.done = threading.Event()
        self._runs_wanted = runs_wanted

    def purge(self):
        self.runs += 1
        if self.runs >= self._runs_wanted:
            self.done.set()
        if self.runs == 1:
            raise OSError('voicemail spool unreadable')
        return 0


def test_worker_keeps_running_after_a_storage_error_and_stops_cleanly():
    purger = _CountingPurger(runs_wanted=2)
    worker = PurgeWorker(purger, interval_seconds=0.01)
    worker.start()
    try:
        assert purger.done.wait(timeout=5), f'only {purger.runs} purge run(s) happened'
    finally:
        worker.stop()
    runs_at_stop = purger.runs
    assert not worker._thread.is_alive()
    assert purger.runs == runs_at_stop


def test_worker_stop_before_first_interval_never_purges():
    purger = _CountingPurger(runs_wanted=1)
    worker = PurgeWorker(purger, interval_seconds=3600)
    worker.start()
    worker.stop()
    assert purger.runs == 0


# --- config ----------------------------------------------------------------

def test_config_defaults_apply_when_section_is_absent():
    assert load_config({}) == {
        'max_age_days': DEFAULT_MAX_AGE_DAYS,
        'max_messages': DEFAULT_MAX_MESSAGES,
        'interval_seconds': DEFAULT_INTERVAL_SECONDS,
    }


def test_config_null_turns_a_limit_off():
    settings = load_config({'max_age_days': None, 'max_messages': 20})
    assert settings['max_age_days'] is None
    assert settings['max_messages'] == 20


@pytest.mark.parametrize(
    'raw',
    [
        {'max_age_days': 0},        # would delete every message at once
        {'max_messages': 0},        # would empty every mailbox
        {'interval_seconds': 1},    # hammering the spool
        {'max_messages': 'lots'},
    ],
)
def test_config_rejects_values_that_would_wipe_mailboxes_or_spin(raw):
    with pytest.raises(ValidationError):
        load_config(raw)
