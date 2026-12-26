#!/usr/bin/env bash
# Run from the workflow checkout via SSH, including when the target predates this script.
set -euo pipefail

fail() { echo "$*" >&2; exit 1; }

cd -- "${2:?Missing deployment path}"
[[ $(git rev-parse --show-toplevel) == "$PWD" ]] || fail "Expected the repository root."
changes=$(git status --porcelain --untracked-files=all)
[[ -z $changes ]] || fail "The deployment checkout has local changes."

version=${3:?Missing version}
case "$1" in
resolve)
    git fetch --prune --force origin '+refs/heads/*:refs/remotes/origin/*' '+refs/tags/*:refs/tags/*'
    candidates=()
    for ref in "refs/remotes/origin/$version" "refs/tags/$version"; do
        if git check-ref-format "$ref" && ! git symbolic-ref -q "$ref" >/dev/null &&
            git show-ref --verify --quiet "$ref"; then
            sha=$(git rev-parse --verify "$ref^{commit}")
            candidates+=("$sha")
        fi
    done
    if [[ $version =~ ^[0-9a-fA-F]{4,40}$ ]]; then
        matches=$(git rev-parse --disambiguate="${version,,}")
        [[ $matches != *$'\n'* ]] || fail "Ambiguous object prefix."
        if [[ -n $matches && $(git cat-file -t "$matches") == commit ]]; then
            candidates+=("$matches")
        fi
    fi
    [[ ${#candidates[@]} == 1 ]] || fail "Unknown or ambiguous version."
    echo "${candidates[0]}"
    ;;
apply)
    [[ $version =~ ^[0-9a-f]{40}$ ]] || fail "Expected a resolved commit."
    [[ -f .env ]] || fail "Missing server .env."
    tracked=$(git ls-tree "$version" -- .env)
    [[ -z $tracked ]] || fail "The target tracks .env."
    git checkout --detach "$version"
    [[ $(git rev-parse HEAD) == "$version" ]] || fail "Unexpected checkout."

    export COMPOSE_PROJECT_NAME=harn COMPOSE_FILE="$PWD/compose.yaml" COMPOSE_ENV_FILES="$PWD/.env"
    export HARN_SENTRY_RELEASE="$version"
    docker compose config --quiet
    # Use the volume directly so a stopped or unhealthy bot can also be recovered.
    volume=$(docker volume ls --filter 'name=^harn_harn-data$' --format '{{.Name}}')
    if [[ -n $volume ]]; then
        docker run --rm -i --network none -v harn_harn-data:/data python:3.12-slim python - <<'PY'
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

os.umask(0o077)
source = Path("/data/orchestrator.db")
if source.exists():
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    backup = source.with_name(f"pre-deploy-{stamp}.db")
    with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as db, closing(sqlite3.connect(backup)) as copy:
        db.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError("Backup integrity check failed.")
    print("SQLite backup:", backup.name)
PY
    fi
    docker compose build worker
    docker compose up -d --build --wait --wait-timeout 120 harn model-proxy
    docker compose ps
    docker image prune -f
    ;;
*) fail "Expected resolve or apply." ;;
esac
