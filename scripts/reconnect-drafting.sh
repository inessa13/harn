#!/bin/sh
# Run from the deployment's Compose directory after setting HARN_DOCKER_SOCKET in .env.
set -eu

engine_id=$(docker info --format '{{.ID}}')
# Check the new configuration before the scheduler can claim or fail a run.
docker compose run --rm --no-deps -T --entrypoint python harn - "$engine_id" <<'PY'
import os
import sys
from contextlib import closing

import docker
from requests.exceptions import RequestException

try:
    with closing(docker.from_env()) as client:
        if client.info()["ID"] != sys.argv[1]:
            sys.exit("HARN_DOCKER_SOCKET points to a different Docker daemon from Compose.")
        image = os.environ["HARN_WORKER_IMAGE"]
        try:
            client.images.get(image)
        except docker.errors.ImageNotFound:
            sys.exit(f"Worker image {image} is missing. Run 'docker compose build worker' and try again.")
        for key in ("HARN_WORKER_NETWORK", "HARN_IMPLEMENTATION_NETWORK"):
            network = os.environ[key]
            try:
                client.networks.get(network)
            except docker.errors.NotFound:
                sys.exit(f"Worker network {network} is missing. Check the Compose project and run 'docker compose up -d model-proxy'.")
            print(f"Docker connection verified. Found worker image {image} and network {network}.")
except (docker.errors.DockerException, RequestException) as exc:
    sys.exit(f"Docker check failed: {exc}")
PY

docker compose up -d --no-deps harn
