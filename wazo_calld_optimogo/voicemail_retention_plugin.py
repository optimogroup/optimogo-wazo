# Copyright 2026 Optimo Group
# SPDX-License-Identifier: GPL-3.0-or-later

"""wazo-calld plugin: automatically delete old voicemail messages.

Wires :mod:`wazo_calld_optimogo.voicemail_retention` to wazo-calld: mailboxes are
read with calld's own filesystem voicemail storage and messages are deleted
through Asterisk (ARI ``deleteVoicemailMessage``, the call calld's voicemail API
uses), so message-waiting lights and the bus events the apps listen to stay
correct. Every mailbox on the PBX is covered; greetings are never touched.

Configured by the ``optimogo_voicemail_retention`` section of the calld config
(see etc/wazo-calld/conf.d/50-wazo-calld-optimogo.yml).
"""

from __future__ import annotations

import logging

from ari.exceptions import ARIHTTPError
from requests import RequestException
from wazo_calld.exceptions import AsteriskARINotInitialized
from wazo_calld.plugins.voicemails.storage import new_filesystem_storage

from .voicemail_retention import (
    MessageDeleteError,
    PurgeWorker,
    RetentionPolicy,
    VoicemailPurger,
)
from .voicemail_retention_config import CONFIG_KEY, load_config

logger = logging.getLogger(__name__)

_STOPPING_TOPIC = 'stopping'


class _AriMessageDeleter:
    def __init__(self, ari_client) -> None:
        self._ari = ari_client

    def __call__(self, mailbox: str, context: str, folder: str, message_id: str) -> None:
        body = {
            'mailbox': mailbox,
            'context': context,
            'folder': folder,
            'message_id': message_id,
        }
        try:
            self._ari.wazo.deleteVoicemailMessage(body=body)
        except (ARIHTTPError, RequestException, AsteriskARINotInitialized) as e:
            raise MessageDeleteError(str(e)) from e


class Plugin:
    def load(self, dependencies: dict) -> None:
        settings = load_config(dependencies['config'].get(CONFIG_KEY) or {})
        policy = RetentionPolicy(
            max_age_days=settings['max_age_days'],
            max_messages=settings['max_messages'],
        )
        if not policy.enabled:
            logger.info('optimogo voicemail retention: no limit configured; not purging')
            return

        purger = VoicemailPurger(
            new_filesystem_storage(),
            _AriMessageDeleter(dependencies['ari'].client),
            policy,
        )
        worker = PurgeWorker(purger, settings['interval_seconds'])
        dependencies['pubsub'].subscribe(_STOPPING_TOPIC, lambda _: worker.stop())
        worker.start()
        logger.info(
            'optimogo voicemail retention enabled: max_age_days=%s max_messages=%s, '
            'checked every %ss',
            policy.max_age_days,
            policy.max_messages,
            settings['interval_seconds'],
        )
