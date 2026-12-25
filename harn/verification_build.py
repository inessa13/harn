"""Short-lived Docker API client for the scheduler's trusted build context."""

import io
import json
import sys

import docker
from requests.exceptions import RequestException


def build(client, context, tag, labels, options, memory, timeout):
    stream = client.api.build(
        fileobj=context, custom_context=True, tag=tag, labels=labels,
        buildargs={"SYNC_OPTIONS": options} if options else {},
        rm=True, forcerm=True, pull=False, use_config_proxy=False, decode=True, timeout=timeout,
        container_limits={"memory": memory * 1024**2, "cpushares": 1024},
    )
    tail = ""
    for event in stream:
        tail = (tail + event.get("stream", ""))[-16384:]
        if "error" in event:
            message = (tail + event["error"]).lower()
            if "no space left on device" in message or "enough free space" in message:
                print("space", end="")
                return 1
            if any(reason in message for reason in (
                "failed to fetch", "failed to download", "failed to connect", "timed out",
                "network is unreachable", "name resolution", "connection reset",
            )):
                return 1
            if any(reason in message for reason in (
                "lockfile at `uv.lock` needs to be updated", "failed to parse `uv.lock`",
                "failed to parse: `pyproject.toml`", "failed to read `uv.lock`",
                "no solution found when resolving dependencies", "requires-python",
                "hash mismatch", "not defined in the project's", "no interpreter found",
                "failed to parse `pyproject.toml`", "failed to parse: `uv.lock`",
            )):
                return 42
            return 1
    return 0


if __name__ == "__main__":
    _, tag, labels, options, memory, timeout = sys.argv
    try:
        client = docker.from_env()
        try:
            sys.exit(build(client, io.BytesIO(sys.stdin.buffer.read()), tag, json.loads(labels),
                           options, int(memory), float(timeout)))
        finally:
            client.close()
    except (docker.errors.DockerException, RequestException, OSError):
        sys.exit(1)
