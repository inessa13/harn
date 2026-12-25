import shutil

import pytest

from harn import release_versioning as versioning
from harn.git_transport import WorkspaceError
from harn.git_urls import Repository
from harn.interfaces import Blocked
from tests.test_rebase_git import git


def metadata(path, version="0.3.7"):
    (path / "pyproject.toml").write_text(f'[project]\nname = "harn"\nversion = "{version}"\nrequires-python = ">=3.12"\n')
    (path / "uv.lock").write_text('version = 1\nrevision = 5\nrequires-python = ">=3.12"\n\n'
                                  f'[[package]]\nname = "harn"\nversion = "{version}"\nsource = {{ virtual = "." }}\n')


@pytest.fixture
def source(tmp_path):
    git(tmp_path, "init", "-b", "master")
    metadata(tmp_path)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Base")
    return tmp_path, git(tmp_path, "rev-parse", "HEAD")


@pytest.mark.parametrize("evidence,expected", [
    ("fix: Handle missing state\nchore: Tidy imports", "0.3.8"),
    ("docs(releases): Clarify recovery", "0.3.8"),
    ("fix!: Remove old API", "0.4.0"),
    ("fix: Repair error\nfeat: Add export", "0.4.0"),
    ("chore: Maintenance and a new feature", "0.4.0"),
    ("", "0.4.0"),
])
def test_harn_plans_from_recorded_evidence(source, evidence, expected):
    path, base = source
    assert versioning.HarnPolicy().plan(path, base, evidence) == versioning.Version(expected, f"v{expected}")


@pytest.mark.skipif(shutil.which("uv") is None, reason="requires uv for backend lock generation")
def test_harn_updates_lock_and_reuses_exact_head(source):
    path, base = source
    plan = {"policy": "harn-v1", "version": "0.4.0", "tag": "v0.4.0"}
    candidate = versioning.prepare(path, versioning.HARN, plan, base)
    assert candidate != base
    assert git(path, "diff", "--name-only", base, candidate).splitlines() == ["pyproject.toml", "uv.lock"]
    assert versioning.HarnPolicy().metadata(path, candidate)[0] == "0.4.0"
    assert versioning.prepare(path, versioning.HARN, plan, candidate) == candidate
    assert versioning.HarnPolicy().merged(path, base, candidate) == versioning.Version("0.4.0", "v0.4.0")
    assert versioning.HarnPolicy().merged(path, base, base) is None


def test_policy_selection_and_isolation_across_projects(source, monkeypatch):
    class CalendarPolicy:
        files = ("release.txt",)

        def __init__(self, tag=None, invalid=False):
            self.tag, self.invalid = tag, invalid

        def plan(self, path, base, evidence):
            return versioning.Version("2026.12", self.tag)

        def apply(self, path, version):
            (path / self.files[0]).write_text(version.version)
            if self.invalid:
                (path / "uv.lock").unlink()

        def validate(self, path, previous, version):
            assert (path / self.files[0]).read_text() == version.version

    path, _ = source
    (path / "release.txt").write_text("2026.11")
    git(path, "add", "release.txt")
    git(path, "commit", "-m", "Add release metadata")
    base = git(path, "rev-parse", "HEAD")
    repositories = [Repository.parse(f"https://github.com/fixture/{name}")
                    for name in ("calendar", "tagless", "invalid", "unconfigured")]
    monkeypatch.setattr(Repository, "remote", property(lambda self: str(path)))
    for repo, backend in zip(repositories, (CalendarPolicy("calendar/2026.12"), CalendarPolicy(),
                                             CalendarPolicy(invalid=True))):
        monkeypatch.setitem(versioning.POLICIES, repo, {"calendar-v1": backend})
        with pytest.raises(Blocked, match="Invalid release versioning policy"):
            versioning.resolve(repo, {"release_versioning": "harn-v1"})
        policy = versioning.resolve(repo, {"release_versioning": "calendar-v1"})
        plan = versioning.read_plan(repo, policy, base, "")
        assert plan == {"policy": policy, "version": "2026.12", "tag": backend.tag}
        candidate = path.parent / repo.path.split("/")[-1]
        git(path.parent, "clone", str(path), str(candidate))
        if backend.invalid:
            with pytest.raises(Blocked, match="scoped version changes"):
                versioning.prepare(candidate, repo, plan, base)
            assert git(candidate, "rev-parse", "HEAD") == base
        else:
            commit = versioning.prepare(candidate, repo, plan, base)
            assert git(candidate, "diff", "--name-only", base, commit) == "release.txt"
    assert versioning.resolve(repositories[-1], {}) is None
    assert versioning.resolve(versioning.HARN, {}) == "harn-v1"
    assert git(path, "rev-parse", "HEAD") == base


def test_exact_remote_tag_peels_annotated_tags(source, monkeypatch):
    path, base = source
    monkeypatch.setattr(Repository, "remote", property(lambda self: str(path)))
    git(path, "tag", "release/v1-extra", base)
    assert versioning.tag_target(versioning.HARN, "release/v1") is None
    git(path, "tag", "-am", "Release", "release/v1", base)
    assert git(path, "rev-parse", "release/v1") != base
    assert versioning.tag_target(versioning.HARN, "release/v1") == base
    monkeypatch.setattr(Repository, "remote", property(lambda self: str(path / "missing")))
    with pytest.raises(WorkspaceError):
        versioning.tag_target(versioning.HARN, "release/v1")
