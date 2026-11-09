# Copyright 2026 Optimo Group
# SPDX-License-Identifier: GPL-3.0-or-later

"""Purge old voicemail messages so a mailbox never fills up.

Asterisk has no message expiry: a box that reaches its ``maxmsg`` limit stops
taking messages and callers hear "mailbox full". This module decides which
messages have outlived a retention policy (too old, or beyond the newest N in
their box) and deletes them on a timer.

It has no wazo_calld import so it is unit-testable off-box; the storage and the
delete call are injected by ``voicemail_retention_plugin``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Iterable, NamedTuple

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 86400
WORKER_THREAD_NAME = 'optimogo_voicemail_retention'


class MessageDeleteError(Exception):
    """Asterisk refused or could not be reached to delete one message."""


class RetentionPolicy(NamedTuple):
    """A limit left as None is not enforced."""

    max_age_days: int | None
    max_messages: int | None

    @property
    def enabled(self) -> bool:
        return self.max_age_days is not None or self.max_messages is not None


def select_expired(messages: Iterable[dict], policy: RetentionPolicy, now: float) -> list[dict]:
    """Return the messages of ONE mailbox that the policy says to delete, oldest first.

    The count limit spans every folder of the box and keeps the newest messages,
    read or not.
    """
    newest_first = sorted(messages, key=lambda message: message['timestamp'], reverse=True)
    expired = []
    for position, message in enumerate(newest_first):
        over_count = policy.max_messages is not None and position >= policy.max_messages
        too_old = (
            policy.max_age_days is not None
            and message['timestamp'] < now - policy.max_age_days * SECONDS_PER_DAY
        )
        if over_count or too_old:
            expired.append(message)
    expired.reverse()
    return expired


class VoicemailPurger:
    """Apply a RetentionPolicy to every mailbox in the voicemail storage.

    ``storage`` is wazo-calld's filesystem voicemail storage; ``delete_message``
    is called as ``(mailbox, context, folder, message_id)`` and raises
    MessageDeleteError on failure.
    """

    def __init__(
        self,
        storage,
        delete_message: Callable[[str, str, str, str], None],
        policy: RetentionPolicy,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._storage = storage
        self._delete_message = delete_message
        self._policy = policy
        self._clock = clock

    def purge(self) -> int:
        """Delete every expired message; return how many were deleted."""
        deleted = 0
        for voicemail in self._storage.get_voicemails_info():
            deleted += self._purge_voicemail(voicemail)
        return deleted

    def _purge_voicemail(self, voicemail: dict) -> int:
        mailbox = voicemail['number']
        context = voicemail['context']
        messages = [
            message for folder in voicemail['folders'] for message in folder['messages']
        ]
        deleted = 0
        for message in select_expired(messages, self._policy, self._clock()):
            folder = message['folder'].path.decode('utf-8')
            try:
                self._delete_message(mailbox, context, folder, message['id'])
            except MessageDeleteError as e:
                logger.error(
                    'voicemail retention: could not delete message %s (%s) of %s@%s: %s',
                    message['id'], folder, mailbox, context, e,
                )
                continue
            deleted += 1
            logger.info(
                'voicemail retention: deleted message %s (%s, received %s) of %s@%s',
                message['id'], folder, message['timestamp'], mailbox, context,
            )
        return deleted


class PurgeWorker:
    """Run a VoicemailPurger every ``interval_seconds`` on a background thread."""

    def __init__(self, purger: VoicemailPurger, interval_seconds: int) -> None:
        self._purger = purger
        self._interval_seconds = interval_seconds
        self._stopped = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=WORKER_THREAD_NAME, daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        if self._thread.is_alive():
            self._thread.join()

    def _run(self) -> None:
        # Waiting first also gives Asterisk time to come up after a restart.
        while not self._stopped.wait(self._interval_seconds):
            try:
                self._purger.purge()
            except OSError as e:
                logger.error('voicemail retention: could not read voicemail storage: %s', e)
