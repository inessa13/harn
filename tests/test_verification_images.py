import asyncio
import io
import json
import sqlite3
import tarfile
from dataclasses import replace
from pathlib import Path
from time import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from docker.errors import ImageNotFound

from harn import verification_images as images
from harn.catalog import _read_projects
from harn.commands import repository_page
from harn.verification import VerificationRuntime, reconcile
from harn.verification_build import build
from harn.verification_profiles import (
    DependencyError, ImageError, PYTHON_INPUTS, build_context, candidate_file, image_key, load_profile, snapshot,
)
from harn.verification_runs import Result, VerificationQueue
from tests.test_preparation import commit, git
from tests.test_verification import handoff


BASE = "FROM python@sha256:" + "1" * 64 + "\n"
RECIPE = "COPY pyproject.toml uv.lock .python-version ./\n"
MANIFEST = 'base="python"\ninputs=["pyproject.toml","uv.lock",".python-version"]\nsync_options="--group dev"'
PROFILE = dict(revision="a"*40, image="build://demo", recipes=[BASE, RECIPE], manifest=MANIFEST)


def metadata():
    return {name: (Path(__file__).parents[1] / name).read_bytes() for name in PYTHON_INPUTS}


def test_key_scope_and_version_consistency():
    import tomllib
    files = metadata()
    version = tomllib.loads(files["pyproject.toml"].decode())["project"]["version"].encode()
    key = image_key("harn", "arm64", PROFILE, files)
    # A dependency can have the same version as the project.
    declaration = b'name = "harn"\nversion = "'
    changed = {name: data.replace(declaration + version + b'"', declaration + b'99.0.1"', 1)
               for name, data in files.items()}
    assert changed["uv.lock"] != files["uv.lock"]
    assert image_key("harn", "arm64", dict(PROFILE, revision="b"*40), changed) == key
    with pytest.raises(DependencyError):
        image_key("harn", "arm64", PROFILE, dict(files, **{"uv.lock": changed["uv.lock"]}))
    for name, data in (("pyproject.toml", b"\n[tool.other]\nx = 1"), ("uv.lock", b"\nextra = true")):
        assert image_key("harn", "arm64", PROFILE, {**files, name: files[name]+data}) != key
    assert image_key("harn", "amd64", PROFILE, files) != key
    assert image_key("other", "arm64", PROFILE, files) != key
    for update in (dict(recipes=[BASE + "# update"]), dict(manifest=MANIFEST.replace("dev", "other"))):
        assert image_key("harn", "arm64", {**PROFILE, **update}, files) != key


def test_catalog_snapshot(tmp_path):
    git(tmp_path, "init", "-q")
    for path, data in (("projects.toml", '[projects.api]\nurl="https://github.com/test/api"\nverification_image="build://demo"'),
                       ("verification/python/Dockerfile", BASE),
                       ("verification/demo/Dockerfile", RECIPE),
                       ("verification/demo/profile.toml", MANIFEST)):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data)
    git(tmp_path, "add", ".")
    rev = commit(tmp_path, "initial")
    catalog = _read_projects(tmp_path / ".git", rev)
    assert "Dockerfile" not in repository_page(catalog, "1")
    saved = catalog["api"]["_verification_profile"]
    assert json.loads(saved) == {**PROFILE, "revision": rev}
    (tmp_path / "verification/demo/Dockerfile").write_text("RUN false")
    git(tmp_path, "add", ".")
    new = commit(tmp_path, "edited")
    assert _read_projects(tmp_path / ".git", new)["api"]["_verification_profile"] != saved
    assert load_profile(saved, "build://demo")[0]["recipes"] == [BASE, RECIPE]
    for name in ("../secret", "/etc", "a/b"):
        with pytest.raises(ValueError):
            snapshot("api", "build://" + name, rev, lambda _: "secret")


def archive(path, files, link=False):
    name = path.split("/")[-1]
    data = files[name]
    buf = io.BytesIO()
    with tarfile.open(mode="w", fileobj=buf) as tar:
        member = tarfile.TarInfo(name)
        if link:
            member.type = tarfile.SYMTYPE
            member.linkname = ".env"
        member.size = len(data)
        tar.addfile(member, io.BytesIO(data))
    return (chunk for chunk in [buf.getvalue()]), {"size": len(data)}


def test_context_boundary():
    files = {**metadata(), "Dockerfile": b"RUN false", ".env": b"secret", ".git/config": b"secret"}
    helper = Mock()
    helper.get_archive.side_effect = lambda path: archive(path, files)
    with pytest.raises(ImageError):
        build_context(PROFILE, files)
    safe = {name: candidate_file(helper, name) for name in PYTHON_INPUTS}
    with tarfile.open(fileobj=build_context(PROFILE, safe)) as tar:
        assert tar.getnames() == ["Dockerfile", *PYTHON_INPUTS]
        assert tar.extractfile("Dockerfile").read() == (BASE + "\n" + RECIPE).encode()
        assert all(m.isfile() for m in tar)
    helper.get_archive.side_effect = lambda path: archive(path, files, link=True)
    with pytest.raises(DependencyError):
        candidate_file(helper, "uv.lock")


@pytest.mark.parametrize("text,code", [
    ("The lockfile at `uv.lock` needs to be updated", 42),
    ("Failed to fetch from pypi.org", 1), ("no space left on device", 1),
])
def test_build_errors(text, code):
    client = Mock()
    client.api.build.return_value = [{"stream": text}, {"error": "exit 1"}]
    assert build(client, io.BytesIO(), "tag", {}, "--group dev", 768, 120) == code
    args = client.api.build.call_args.kwargs
    assert args["custom_context"] and not args["use_config_proxy"] and args["forcerm"]
    assert args["buildargs"] == {"SYNC_OPTIONS": "--group dev"}


def owned(i):
    key = f"{i:064x}"
    return SimpleNamespace(id=str(i), labels={images.KEY: key, images.PROJECT: "api", images.OWNER: "1"},
                           tags=["harn-verify-api:" + key])


def test_evict_protects_active_recent_and_unowned(tmp_path, monkeypatch):
    client = Mock()
    inventory = [owned(i) for i in range(6)]
    inventory[0].labels.clear()
    inventory[1].tags.append("other")
    client.images.list.return_value = inventory[::-1]
    history = [SimpleNamespace(image_key=f"{i:064x}", last_used=i, success=i, alias="api", protected=i==2)
               for i in range(5, -1, -1)]
    images.evict(client, tmp_path, history, False)
    assert [call.args[0] for call in client.images.remove.call_args_list] == ["3"]
    client.images.remove.reset_mock()
    monkeypatch.setattr(images.shutil, "disk_usage", lambda _: SimpleNamespace(free=1))
    with pytest.raises(ImageError, match="3 GiB"):
        images.evict(client, tmp_path, history, True)
    assert [call.args[0] for call in client.images.remove.call_args_list] == ["3", "4", "5"]


async def profiled(settings, store, tmp_path):
    await handoff(settings, store, tmp_path)
    with sqlite3.connect(settings.database_path) as db:
        for table in ("project_bases", "verification_projects"):
            db.execute(f"UPDATE {table} SET verification_image='build://demo' WHERE alias='api'")
        db.execute("INSERT INTO verification_profiles VALUES (3,'api',?)", (json.dumps(PROFILE),))
    queue = VerificationQueue(store.engine)
    return queue, await queue.next_run(int(time()), 1800)


@pytest.mark.asyncio
async def test_recover_build_and_reuse(settings, store, tmp_path, open_store, monkeypatch):
    queue, check = await profiled(settings, store, tmp_path)
    helper = Mock()
    helper.get_archive.side_effect = lambda path: archive(path, metadata())
    client = Mock()
    client.version.return_value = {"Os": "linux", "Arch": "arm64"}
    client.images.list.return_value = []
    client.images.get.side_effect = ImageNotFound("not built")
    runtime = VerificationRuntime(client, settings)
    runtime.prepare = Mock(return_value=helper)
    runtime.create = Mock()
    monkeypatch.setattr(images.shutil, "disk_usage", lambda _: SimpleNamespace(free=images.MIN_FREE))
    builds = []

    async def interrupted(context, tag, labels, options, memory, deadline, lock_fd):
        builds.append(tag)
        assert options == "--group dev" and deadline == check.deadline
        client.images.get.side_effect = None
        image = client.images.get.return_value
        image.labels, image.id, image.attrs = labels, "sha256:resolved", {"Size": 1024**2}
        raise asyncio.CancelledError

    monkeypatch.setattr(images, "build", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await images.resolve_image(queue, runtime, check, helper)
    store = await open_store()
    queue = VerificationQueue(store.engine)
    assert await queue.next_run(int(time()), 1800) == check
    await reconcile(queue, runtime, check)
    runtime.create.assert_called_once_with(check, image_id="sha256:resolved")
    running = await queue.next_run(int(time()), 1800)
    assert running.state == "launched"
    runtime.observe = Mock(return_value=Result(0, "test", seconds=3))
    await reconcile(queue, runtime, running)
    runtime.create.assert_called_once()
    text = (await store.task(-42, 55)).verification
    assert all(s in text for s in ("Cache: MISS", "1.0 MiB", "Tests: 3.0s", "Result: PASSED"))
    other = replace(check, run_id="new", sha="b"*40)
    assert await images.resolve_image(queue, runtime, other, helper) == "sha256:resolved"
    assert len(builds) == 1
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT cache FROM verification_environments ORDER BY rowid").fetchall() == [
            ("MISS",), ("HIT",)]


@pytest.mark.asyncio
async def test_dependency_defect(settings, store, tmp_path):
    queue, check = await profiled(settings, store, tmp_path)
    runtime = Mock()
    runtime.prepare.return_value.get_archive.side_effect = lambda path: archive(path, metadata(), link=True)
    await reconcile(queue, runtime, check)
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT state,failure_kind FROM verification_runs").fetchone() == ("failed", "defect")
    runtime.create.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["b", "s"])
async def test_rebase_and_release_use_snapshot(settings, store, tmp_path, monkeypatch, mode):
    from harn import rebases, release_progress
    from tests.test_rebases import begin, setup, status
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE verification_projects SET verification_image='build://demo' WHERE alias='api'")
        db.execute("INSERT INTO verification_profiles VALUES (11,'api',?)", (json.dumps(PROFILE),))
    token = await begin(store, settings, host, mode)
    await rebases.poll(settings, store)
    queue = VerificationQueue(store.engine)
    check = await queue.next_run(int(time()), 1800)
    assert check.rebase == token and check.image == "build://demo" and json.loads(check.profile) == PROFILE
    runtime = Mock()
    runtime.prepare.return_value.get_archive.side_effect = lambda path: archive(path, metadata())
    runtime.client.version.return_value = {"Os": "linux", "Arch": "amd64"}
    key = image_key("api", ("linux", "amd64"), PROFILE, metadata())
    runtime.client.images.get.return_value = SimpleNamespace(
        labels={images.OWNER: "1", images.KEY: key, images.PROJECT: "api"},
        id="sha256:cached", attrs={"Size": 1024})
    await reconcile(queue, runtime, check)
    runtime.create.assert_called_once_with(check, image_id="sha256:cached")
    await queue.finish(await queue.next_run(int(time()), 1800), Result(0, "passed", seconds=4))
    assert (await status(store, token)).phase == "VERIFIED"
    details = (await store.task(-42, 55)).verification
    assert "Rebase / release · api" in details and "Cache: HIT" in details
    async with store.engine.connect() as conn:
        progress = await release_progress.load(conn, 11)
    if mode == "s":
        text = progress.render(details=True)
        assert "✅ Verification image · Cached" in text and "Run tests · 00:04" in text
    else:
        assert progress.headline == "pending" and not progress.admitted
        async with store.engine.connect() as conn:
            assert not (await conn.exec_driver_sql("SELECT 1 FROM release_tracks WHERE token=?", (token,))).first()


@pytest.mark.asyncio
async def test_space_failure_retains_unfinished_task(settings, store, tmp_path, monkeypatch):
    queue, check = await profiled(settings, store, tmp_path)
    client = Mock()
    runtime = VerificationRuntime(client, settings)
    runtime.prepare = Mock()
    runtime.prepare.return_value.get_archive.side_effect = lambda path: archive(path, metadata())
    client.version.return_value = {"Os": "linux", "Arch": "arm64"}
    client.images.get.side_effect = ImageNotFound("missing")
    client.images.list.return_value = [owned(1)]
    with sqlite3.connect(settings.database_path) as db:
        db.execute("""INSERT INTO verification_environments(run_id,task_id,alias,image_key,phase,started)
                    VALUES ('prior',3,'api',?,'passed',0)""", (f"{1:064x}",))
    monkeypatch.setattr(images.shutil, "disk_usage", lambda _: SimpleNamespace(free=1))
    await reconcile(queue, runtime, check)
    client.images.remove.assert_not_called()
    with sqlite3.connect(settings.database_path) as db:
        kind, reason = db.execute("SELECT failure_kind,reason FROM verification_runs").fetchone()
    assert kind == "infrastructure" and "3 GiB" in reason
