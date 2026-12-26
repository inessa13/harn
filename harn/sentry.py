"""Opt-in staging error reporting for the two long-running services."""

import logging
import os

import sentry_sdk
from sentry_sdk.integrations.atexit import AtexitIntegration
from sentry_sdk.integrations.dedupe import DedupeIntegration
from sentry_sdk.integrations.excepthook import ExcepthookIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.threading import ThreadingIntegration


def init_sentry(service: str) -> None:
    dsn = os.getenv("HARN_STAGING_SENTRY_DSN", "").strip()
    if not dsn:
        return

    def before_send(event, hint):
        # Exception text, log arguments and request context can all contain credentials.
        errors = event.get("exception", {}).get("values")
        if not errors:
            return None
        for error in errors:
            error.pop("value", None)
        fields = ("event_id", "timestamp", "platform", "level", "environment", "release", "exception", "sdk")
        return {**{key: event[key] for key in fields if key in event}, "tags": {"service": service}}

    try:
        sentry_sdk.init(
            dsn=dsn,
            environment="staging",
            release=os.getenv("HARN_SENTRY_RELEASE") or None,
            default_integrations=False,
            integrations=[
                AtexitIntegration(), DedupeIntegration(), ExcepthookIntegration(), ThreadingIntegration(),
                LoggingIntegration(level=None, event_level=logging.ERROR, breadcrumb_level=None),
            ],
            data_collection={
                "user_info": False, "http_bodies": [], "stack_frame_variables": False, "frame_context_lines": 0,
            },
            auto_session_tracking=False,
            before_send=before_send,
        )
    except ValueError:
        logging.getLogger(__name__).warning("Invalid HARN_STAGING_SENTRY_DSN. Sentry reporting disabled.")
