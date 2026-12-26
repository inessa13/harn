import json
import os
import subprocess
import sys
from unittest.mock import Mock

from harn.sentry import init_sentry


def test_sentry_disabled_without_staging_dsn(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    monkeypatch.setenv("HARN_STAGING_SENTRY_DSN", " ")
    initialize = Mock()
    monkeypatch.setattr("sentry_sdk.init", initialize)
    init_sentry("harn")
    initialize.assert_not_called()


def test_bad_dsn_does_not_prevent_startup_or_leak(monkeypatch, caplog):
    monkeypatch.setenv("HARN_STAGING_SENTRY_DSN", "invalid-private-value")
    init_sentry("harn")
    assert "Sentry reporting disabled" in caplog.text
    assert "invalid-private-value" not in caplog.text


def test_staging_error_envelopes():
    # Exercise the real process exception hook and logging integration without network access.
    script = """
import json, logging, sys
from unittest.mock import patch
import sentry_sdk
from sentry_sdk.transport import Transport
from harn.sentry import init_sentry

class Sink(Transport):
    def capture_envelope(self, envelope):
        for item in envelope.items:
            assert item.type == "event"
            print(json.dumps(item.payload.json))

with patch("sentry_sdk.client.make_transport", return_value=Sink()):
    init_sentry(sys.argv[1])

def fail():
    body = "sensitive message"
    sentry_sdk.set_user({"id": body})
    sentry_sdk.set_context("request", {"body": body})
    logging.error(body)
    try:
        raise ValueError(body)
    except ValueError as exc:
        if sys.argv[1] == "harn":
            raise ExceptionGroup(body, [exc]) from None
        logging.exception(body, extra={"prompt": body})

fail()
"""
    env = {**os.environ, "HARN_STAGING_SENTRY_DSN": "https://public@example.invalid/1",
           "HARN_SENTRY_RELEASE": "a" * 40}
    for service in ("harn", "model-proxy"):
        result = subprocess.run([sys.executable, "-c", script, service], env=env, capture_output=True, text=True)
        assert result.returncode == (1 if service == "harn" else 0), result.stderr
        assert "sensitive" not in result.stdout
        event = json.loads(result.stdout)
        assert event["environment"] == "staging"
        assert event["tags"] == {"service": service}
        assert event["release"] == env["HARN_SENTRY_RELEASE"]
        errors = event["exception"]["values"]
        assert errors[0]["type"] == "ValueError"
        assert errors[-1]["mechanism"]["handled"] == (service == "model-proxy")
        assert errors[0]["stacktrace"]["frames"][-1]["function"] == "fail"
