import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from scripts import release_version


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git = release_version.git
    git("init", "-b", "master")
    git("config", "user.name", "harn test")
    git("config", "user.email", "harn@example.org")

    def commit(version, locked=None):
        Path("pyproject.toml").write_text(f'[project]\nname = "harn"\nversion = "{version}"\n')
        Path("uv.lock").write_text(f'[[package]]\nname = "harn"\nversion = "{locked or version}"\n'
                                  'source = { virtual = "." }\n')
        git("add", "pyproject.toml", "uv.lock")
        git("commit", "--allow-empty", "-m", f"Version {version}")
        return git("rev-parse", "HEAD")

    def merge(version, locked=None):
        git("switch", "-c", "proposed")
        source = commit(version, locked)
        git("switch", "master")
        git("merge", "--no-ff", "--no-edit", "proposed")
        git("branch", "-D", "proposed")
        return git("rev-parse", "HEAD"), source

    return commit("0.1.0"), merge


@pytest.mark.parametrize("version,locked,existing,error", [
    ("0.1.1", None, None, None),
    ("0.2.0", None, None, None),
    ("0.1.0", None, None, "must advance"),
    ("0.1.1", "0.1.0", None, "same stable"),
    ("0.0.9", None, None, "must advance"),
    ("0.1.2", None, None, "must advance"),
    ("0.2.1", None, None, "must advance"),
    ("0.3.0", None, None, "must advance"),
    ("1.0.0", None, None, "must advance"),
    ("0.2.0rc1", None, None, "same stable"),
    ("0.1.1", None, "different target", "already exists"),
])
def test_release_pr_checks(history, monkeypatch, version, locked, existing, error):
    before, merge = history
    merged, source = merge(version, locked)
    remote_tag = Mock(return_value=existing)
    monkeypatch.setattr(release_version, "remote_tag", remote_tag)
    if error:
        with pytest.raises(ValueError, match=error):
            release_version.check(before, merged)
    else:
        release_version.check(before, merged)
    if version == "0.1.0":
        remote_tag.assert_not_called()
    with pytest.raises(ValueError, match="test merge commit"):
        release_version.check(before, source)


def test_stale_pr_cannot_pass_using_a_test_merge_on_new_master(history):
    before, merge = history
    current, _ = merge("0.1.0")
    git = release_version.git
    git("checkout", "-b", "stale", before)
    Path("feature").touch()
    git("add", "feature")
    git("commit", "-m", "Feature")
    git("checkout", "master")
    git("merge", "--no-ff", "--no-edit", "stale")
    with pytest.raises(ValueError, match="up to date"):
        release_version.check(current, git("rev-parse", "HEAD"))


def test_post_merge_targets_original_commit_and_ordinary_merge_is_untagged(history, monkeypatch):
    before, merge = history
    released, source = merge("0.1.1")
    later, _ = merge("0.1.1")
    publish = Mock()
    monkeypatch.setattr(release_version, "publish", publish)
    release_version.tag_merges(before, later)
    publish.assert_called_once_with("v0.1.1", released)
    assert released not in (source, later)
    publish.reset_mock()
    release_version.tag_merges(released, later)
    publish.assert_not_called()
    with pytest.raises(ValueError, match="first-parent history"):
        release_version.tag_merges(source, later)


@pytest.mark.parametrize("targets,attempt,error", [
    (["merge"], False, None),
    ([None, "merge"], True, None),
    (["other"], False, "tag already points"),
    ([None, "other"], True, "tag already points"),
    ([None, None], True, "tag not found"),
])
def test_publish_reconciles_without_overwriting(monkeypatch, targets, attempt, error):
    monkeypatch.setattr(release_version, "remote_tag", Mock(side_effect=targets))
    create_tag = Mock()
    monkeypatch.setattr(release_version, "create_tag", create_tag)
    if error:
        with pytest.raises(ValueError, match=error):
            release_version.publish("v1.2.3", "merge")
    else:
        release_version.publish("v1.2.3", "merge")
    if attempt:
        create_tag.assert_called_once_with("v1.2.3", "merge")
    else:
        create_tag.assert_not_called()


def test_tag_workflow_has_no_automatic_deployment_trigger():
    workflows = Path(".github/workflows")
    release = yaml.load((workflows / "release-version.yml").read_text(), Loader=yaml.BaseLoader)
    deploy = yaml.load((workflows / "deploy.yml").read_text(), Loader=yaml.BaseLoader)
    assert release["on"]["push"] == {"branches": ["master"]}
    assert release["jobs"]["check"]["permissions"] == {"contents": "read"}
    assert release["jobs"]["tag"]["permissions"] == {"contents": "write"}
    assert set(deploy["on"]) == {"workflow_dispatch"}


def test_first_workflow_run_requires_unchanged_version_files(history, tmp_path):
    path = Path(__file__).resolve().parents[1] / ".github/workflows/release-version.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    command = workflow["jobs"]["check"]["steps"][-1]["run"]
    base, merge = history
    for version, success in (("0.1.0", True), ("0.1.1", False)):
        merged, _ = merge(version)
        env = dict(os.environ, BASE=base, MERGE=merged, RUNNER_TEMP=str(tmp_path))
        result = subprocess.run(["bash", "-e", "-c", command], env=env)
        assert (result.returncode == 0) == success
        base = merged
