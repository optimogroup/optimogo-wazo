# Copyright 2026 Optimo Group
# SPDX-License-Identifier: GPL-3.0-or-later

"""Validation of the ``optimogo_voicemail_retention`` wazo-calld config section."""

from __future__ import annotations

from marshmallow import EXCLUDE, Schema, fields, validate

CONFIG_KEY = 'optimogo_voicemail_retention'

DEFAULT_MAX_AGE_DAYS = 90
# Kept well under Asterisk's default per-folder limit (maxmsg = 100).
DEFAULT_MAX_MESSAGES = 50
DEFAULT_INTERVAL_SECONDS = 3600
MIN_INTERVAL_SECONDS = 60


class _RetentionSchema(Schema):
    class Meta:
        unknown = EXCLUDE

    max_age_days = fields.Integer(
        load_default=DEFAULT_MAX_AGE_DAYS, allow_none=True, validate=validate.Range(min=1)
    )
    max_messages = fields.Integer(
        load_default=DEFAULT_MAX_MESSAGES, allow_none=True, validate=validate.Range(min=1)
    )
    interval_seconds = fields.Integer(
        load_default=DEFAULT_INTERVAL_SECONDS,
        validate=validate.Range(min=MIN_INTERVAL_SECONDS),
    )


_SCHEMA = _RetentionSchema()


def load_config(raw: dict) -> dict:
    """Return the retention settings with defaults applied.

    Raises marshmallow.ValidationError on bad input.
    """
    return _SCHEMA.load(raw)
