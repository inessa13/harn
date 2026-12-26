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


def davo_metadata(path, version="1.7.1"):
    (path / "davo").mkdir(exist_ok=True)
    (path / "pyproject.toml").write_text(f'[project]\nname = "davo-tools"\nversion = "{version}"\n')
    (path / "davo/version.py").write_text(f'__version__ = "{version}"\n\n__all__ = ("__version__",)\n')
    (path / "uv.lock").write_text(
        'version = 1\n[[package]]\nname = "dependency"\nversion = "1.7.1"\n'
        f'[[package]]\nname = "davo-tools"\nversion = "{version}"\nsource = {{ editable = "." }}\n'
    )


@pytest.fixture
def davo(tmp_path, monkeypatch):
    git(tmp_path, "init", "-b", "master")
    davo_metadata(tmp_path)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Base")
    monkeypatch.setattr(Repository, "remote", property(lambda self: str(tmp_path)))
    return tmp_path, git(tmp_path, "rev-parse", "HEAD")


@pytest.mark.parametrize("evidence,expected", [
    ("fix: Handle a missing value", "1.7.2"), ("chore: Clean up", "1.7.2"),
    ("feat: Add export", "1.8.0"), ("fix!: Remove API", "1.8.0"),
    ("fix: Correct a check\nfeat: New format", "1.8.0"), ("", "1.8.0"),
])
def test_davo_release(davo, evidence, expected):
    path, base = davo
    repo = versioning.DAVO_TOOLS
    config = {"release_versioning": "davo-tools-v1"}
    assert versioning.resolve(repo, {}) is None
    with pytest.raises(Blocked):
        versioning.resolve(Repository.parse("https://github.com/other/davo-tools"), config)
    policy = versioning.resolve(repo, config)
    plan = versioning.read_plan(repo, policy, base, evidence)
    assert plan == dict(policy=policy, previous="1.7.1", version=expected, tag=f"v{expected}", completion="tag")
    versioning.validate_completion(repo, plan)
    with pytest.raises(Blocked):
        versioning.validate_completion(versioning.HARN, plan)
    with pytest.raises(Blocked):
        versioning.validate_completion(repo, dict(plan, tag=None))
    commit = versioning.prepare(path, repo, plan, base)
    assert git(path, "rev-parse", "HEAD^") == base
    assert git(path, "diff", "--name-only", base, commit).splitlines() == sorted(versioning.DavoToolsPolicy.files)
    assert 'name = "dependency"\nversion = "1.7.1"' in (path / "uv.lock").read_text()
    assert versioning.prepare(path, repo, plan, commit) == commit
    assert versioning.read_plan(repo, policy, commit, "", parent=base, merge=commit) == plan
    with pytest.raises(Blocked, match="Master changed"):
        versioning.read_plan(repo, policy, base, evidence)


@pytest.mark.parametrize("case", ["duplicate", "runtime", "conflict", "dependency", "extra", "nonliteral", "missing"])
def test_davo_refuses_unsafe_preparation(davo, monkeypatch, case):
    path, base = davo
    repo = versioning.DAVO_TOOLS
    plan = versioning.read_plan(repo, "davo-tools-v1", base, "fix: Fix it")
    runtime = path / "davo/version.py"
    lock = path / "uv.lock"
    if case == "duplicate":
        lock.write_text(lock.read_text() + '[[package]]\nname="davo-tools"\nversion="1.7.1"\nsource={editable="."}\n')
    elif case == "runtime":
        runtime.write_text('__version__ = "1.7.2"\n')
    elif case == "nonliteral":
        runtime.write_text('__version__ = open("executed", "w")\n')
    elif case == "missing":
        runtime.unlink()
    elif case == "conflict":
        davo_metadata(path, "1.8.0")
    else:
        backend = versioning.handler(repo, plan["policy"])
        apply = backend.apply

        def unsafe(path, version):
            apply(path, version)
            if case == "dependency":
                lock.write_text(lock.read_text().replace("1.7.1", "9.0.0"))
            else:
                (path / "extra").write_text("unexpected")

        monkeypatch.setattr(backend, "apply", unsafe)
    git(path, "commit", "--allow-empty", "-am", "Candidate")
    candidate = git(path, "rev-parse", "HEAD")
    with pytest.raises(Blocked):
        versioning.prepare(path, repo, plan, candidate)
    assert not (path / "executed").exists()
    assert git(path, "rev-parse", "HEAD") == candidate


def site_metadata(path, version="1.2.0"):
    (path / "web").mkdir(exist_ok=True)
    (path / "web/__init__.py").write_bytes(f"raise Exception\r\n__version__ = '{version}'  # site\r\n".encode())
    (path / "pyproject.toml").write_text(f'[project]\nname = "personal-site"\nversion = "{version}"\n')
    (path / "uv.lock").write_text(
        'version = 1\n[[package]]\nname = "other"\nversion = "1.2.0"\nsource = { registry = "index" }\n'
        f'[[package]]\nname = "personal-site"\nversion = "{version}"\nsource = {{ virtual = "." }}\n'
    )


def test_site_metadata_and_manual_release(tmp_path, monkeypatch):
    git(tmp_path, "init", "-b", "master")
    site_metadata(tmp_path)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Site")
    monkeypatch.setattr(Repository, "remote", property(lambda self: str(tmp_path)))
    base = git(tmp_path, "rev-parse", "HEAD")
    repo = versioning.PERSONAL_SITE
    config = {"release_versioning": "personal-site-v1"}
    assert versioning.resolve(repo, {}) is None
    with pytest.raises(Blocked):
        versioning.resolve(Repository.parse("https://bitbucket.org/davo/ws2"), config)
    policy = versioning.resolve(repo, config)
    plan = versioning.read_plan(repo, policy, base, "fix: Reports")
    assert plan == dict(policy=policy, previous="1.2.0", version="1.2.1", tag="v1.2.1")
    assert versioning.requires_ci(repo, plan) and not versioning.tag_completion(plan)
    assert versioning.tag_url(repo.url, plan["tag"]) == repo.url + "/src/v1.2.1"
    candidate = versioning.prepare(tmp_path, repo, plan, base)
    assert versioning.prepare(tmp_path, repo, plan, candidate) == candidate
    assert (tmp_path / "web/__init__.py").read_bytes() == b"raise Exception\r\n__version__ = '1.2.1'  # site\r\n"
    assert 'name = "other"\nversion = "1.2.0"' in (tmp_path / "uv.lock").read_text()
    assert versioning.read_plan(repo, policy, candidate, "fix: Reports", merge=candidate, parent=base) == plan
    with pytest.raises(Blocked, match="1.3.0"):
        versioning.read_plan(repo, policy, candidate, "feat: Reports", merge=candidate, parent=base)
    site_metadata(tmp_path, "1.3.0")
    git(tmp_path, "commit", "-am", "Unexpected advance")
    with pytest.raises(Blocked, match="1.3.0.*1.2.1"):
        versioning.prepare(tmp_path, repo, plan, git(tmp_path, "rev-parse", "HEAD"))
