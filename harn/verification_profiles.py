"""Trusted catalog recipes and the narrow candidate input boundary."""

import hashlib
import io
import json
import re
import tarfile
import tomllib

from docker.errors import NotFound

from .release_versioning import harn_metadata


PYTHON_INPUTS = ["pyproject.toml", "uv.lock", ".python-version"]
MAX_INPUT = 8 * 1024**2
NAME = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")


class DependencyError(Exception):
    """Candidate metadata needs repair."""


class ImageError(Exception):
    """Infrastructure failure safe to show in the task topic."""


def snapshot(alias, image, revision, read):
    name = image.removeprefix("build://")
    if not NAME.fullmatch(name) or not NAME.fullmatch(alias) or len(alias) > 100:
        raise ValueError("Invalid verification profile or alias")
    manifest = read(f"verification/{name}/profile.toml")
    config = tomllib.loads(manifest)
    base = config.get("base")
    options = config.get("sync_options", "")
    if (config.get("inputs") not in ([], PYTHON_INPUTS)
            or set(config) - {"inputs", "base", "sync_options"}
            or not isinstance(options, str) or not re.fullmatch(r"[a-zA-Z0-9_. =-]*", options)
            or (base is not None and (not isinstance(base, str) or not NAME.fullmatch(base)))):
        raise ValueError("Invalid verification profile")
    recipes = [read(f"verification/{part}/Dockerfile") for part in (base, name) if part]
    sources = re.findall(r"(?im)^\s*FROM\s+(\S+)", "\n".join(recipes))
    if not sources or any(not re.fullmatch(r".+@sha256:[0-9a-f]{64}", src) for src in sources):
        raise ValueError("Verification bases require pinned digests")
    return json.dumps(dict(revision=revision, image=image, manifest=manifest, recipes=recipes))


def load_profile(saved, image):
    try:
        profile = json.loads(saved)
        if profile["image"] != image or not profile["revision"] or not profile["recipes"]:
            raise ValueError
        config = tomllib.loads(profile["manifest"])
        if config["inputs"] not in ([], PYTHON_INPUTS):
            raise ValueError
        return profile, config
    except (KeyError, TypeError, ValueError):
        raise ImageError("Missing or invalid saved verification profile.") from None


def candidate_file(helper, name):
    """Read a single root-level file from the stopped offline checkout helper."""
    if name not in PYTHON_INPUTS:
        raise ImageError("Invalid verification input path.")
    try:
        chunks, stat = helper.get_archive("/checkout/" + name)
    except NotFound:
        # A disappeared Docker helper must not look like a missing candidate file.
        helper.reload()
        raise DependencyError(f"Missing dependency file {name}.") from None
    try:
        if not stat:
            raise ImageError("Missing Docker archive metadata.")
        if stat.get("linkTarget") or not 0 < stat["size"] <= MAX_INPUT:
            raise DependencyError(f"Expected a regular dependency file up to 8 MiB for {name}.")
        data = bytearray()
        for chunk in chunks:
            data.extend(chunk)
            if len(data) > MAX_INPUT + 65536:
                raise DependencyError(f"Oversized dependency archive for {name}.")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            member = archive.next()
            if (not member or member.name != name or not member.isfile()
                    or member.issparse() or member.size != stat["size"]):
                raise DependencyError(f"Invalid dependency file {name}.")
            return archive.extractfile(member).read()
    except (tarfile.TarError, KeyError, TypeError):
        raise ImageError("Cannot read the Docker checkout archive.") from None
    finally:
        chunks.close()


def image_key(alias, platform, profile, files):
    inputs = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    if files:
        try:
            project = tomllib.loads(files["pyproject.toml"].decode())
            lock = tomllib.loads(files["uv.lock"].decode())
            if not project["project"]["name"] or not isinstance(lock["package"], list) or not lock["version"]:
                raise ValueError
            roots = [package for package in lock["package"]
                     if package["source"].get("virtual") == "." or package["source"].get("editable") == "."]
            if len(roots) != 1 or roots[0]["version"] != project["project"]["version"]:
                raise ValueError
            if not re.fullmatch(rb"3\.\d+(?:\.\d+)?", files[".python-version"].strip()):
                raise ValueError
            if alias == "harn":
                _, _, _, entry = harn_metadata(project, lock)
                del project["project"]["version"], entry["version"]
                inputs.update({"pyproject.toml": project, "uv.lock": lock})
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise DependencyError("Invalid project metadata, Python version or inconsistent uv.lock.") from None
    # Catalog commit identity is provenance only. Unrelated changes must leave the key stable.
    payload = [1, alias, platform, profile["image"], profile["manifest"], profile["recipes"], inputs]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def build_context(profile, files):
    if set(files) != set(tomllib.loads(profile["manifest"])["inputs"]) or set(files) - set(PYTHON_INPUTS):
        raise ImageError("Unexpected verification build context.")
    archive = io.BytesIO()
    with tarfile.open(mode="w", fileobj=archive) as output:
        for name, data in {"Dockerfile": "\n".join(profile["recipes"]).encode(), **files}.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            output.addfile(member, io.BytesIO(data))
    archive.seek(0)
    return archive
