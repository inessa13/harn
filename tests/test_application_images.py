"""Exercise the same selection and status checks that run on GitHub."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = yaml.load(Path(".github/workflows/application-images.yml").read_text(), Loader=yaml.BaseLoader)
JOBS = WORKFLOW["jobs"]


def run_step(job, cwd, **env):
    script = JOBS[job]["steps"][-1]["run"]
    return subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script], cwd=cwd, env={**os.environ, **env},
        capture_output=True, text=True, check=False,
    )


def test_required_status_runs_for_every_master_pr():
    assert WORKFLOW["on"] == {"pull_request": {"branches": ["master"]}}
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert WORKFLOW["concurrency"]["cancel-in-progress"] == "true"
    assert "github.event.pull_request.number" in WORKFLOW["concurrency"]["group"]
    check = JOBS["check"]
    assert check["name"] == "Check application images"
    assert check["if"] == "always()"
    assert set(check["needs"]) == {"changes", "application", "worker"}
    for image in ("application", "worker"):
        job = JOBS[image]
        assert job["needs"] == "changes"
        assert job["if"] == f"needs.changes.outputs.{image} == 'true'"
        build, = [step["with"] for step in job["steps"] if step.get("uses", "").startswith("docker/build-push-action@")]
        assert "cache-to" not in build
        assert build.get("load", "false") == ("true" if image == "application" else "false")


@pytest.mark.parametrize("before,after,application,worker", [
    ([], ["harn/service.py"], True, False),
    (["requirements.txt"], [], True, False),
    ([], ["Dockerfile"], True, False),
    ([], [".dockerignore"], True, False),
    ([], ["worker/Dockerfile"], False, True),
    (["worker/script"], ["docs/script"], False, True),
    (["harn/old.py"], ["worker/new.py"], True, True),
    ([], ["compose.yaml"], True, True),
    ([], [".github/workflows/application-images.yml"], True, True),
    ([], ["docs/guide.md", "openspec/spec.md", "tests/test_example.py"], False, False),
    ([], ["pyproject.toml", "uv.lock"], False, False),
])
def test_select_images(tmp_path, before, after, application, worker):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    def commit(paths):
        for name in paths:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("same contents for rename detection")
        git("add", "-A")
        git("commit", "--allow-empty", "-m", "Fixture")
        return git("rev-parse", "HEAD")

    git("init", "-b", "master")
    git("config", "user.name", "CI test")
    git("config", "user.email", "ci@example.org")
    base = commit(before)
    for name in before:
        (tmp_path / name).unlink()
    merge = commit(after)
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    result = run_step("changes", tmp_path, BASE=base, MERGE=merge,
                      GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary))
    assert result.returncode == 0, result.stderr
    assert output.read_text().splitlines() == [f"application={application}".lower(), f"worker={worker}".lower()]
    for image, selected in (("application", application), ("worker", worker)):
        assert f"{'Build' if selected else 'Skip'} {image}" in summary.read_text()


def test_missing_base_fails_selection(tmp_path):
    subprocess.run(["git", "init", "-b", "master"], cwd=tmp_path, check=True)
    result = run_step("changes", tmp_path, BASE="a" * 40, MERGE="b" * 40,
                      GITHUB_OUTPUT=os.devnull, GITHUB_STEP_SUMMARY=os.devnull)
    assert result.returncode != 0


@pytest.mark.parametrize("selection,application,worker,passed", [
    ("success", ("true", "success"), ("true", "success"), True),
    ("success", ("true", "success"), ("false", "skipped"), True),
    ("success", ("false", "skipped"), ("true", "success"), True),
    ("success", ("false", "skipped"), ("false", "skipped"), True),
    ("success", ("true", "failure"), ("false", "skipped"), False),
    ("success", ("false", "skipped"), ("true", "failure"), False),
    ("success", ("true", "skipped"), ("true", "success"), False),
    ("success", ("true", "success"), ("true", "cancelled"), False),
    ("success", ("", "skipped"), ("false", "skipped"), False),
    ("failure", ("false", "skipped"), ("false", "skipped"), False),
    ("cancelled", ("false", "skipped"), ("false", "skipped"), False),
])
def test_required_status(tmp_path, selection, application, worker, passed):
    result = run_step("check", tmp_path, CHANGES=selection, BUILD_APPLICATION=application[0],
                      APPLICATION=application[1], BUILD_WORKER=worker[0], WORKER=worker[1])
    assert (result.returncode == 0) == passed, result.stdout
