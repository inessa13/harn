"""Check a PR merge result or publish tags for an exact master update."""

import argparse
import subprocess
import tomllib

from harn.versions import next_versions, stable_version


def git(*args):
    return subprocess.check_output(("git", *args), text=True).strip()


def version_at(commit):
    project = tomllib.loads(git("show", f"{commit}:pyproject.toml"))["project"]
    version = project["version"]
    packages = tomllib.loads(git("show", f"{commit}:uv.lock"))["package"]
    locked = [package.get("version") for package in packages
              if package["name"] == "harn" and package.get("source", {}).get("virtual") == "."]
    if project["name"] != "harn" or stable_version(version) is None or locked != [version]:
        raise ValueError(f"{commit[:7]}: use the same stable harn version in pyproject.toml and uv.lock.")
    return version


def bump(base, commit):
    previous, version = version_at(base), version_at(commit)
    if stable_version(version) < stable_version(previous):
        raise ValueError(f"{commit[:7]}: version {version} decreases from {previous}.")
    return f"v{version}" if version != previous else None


def remote_tag(tag):
    ref = f"refs/tags/{tag}"
    refs = dict(line.split()[::-1] for line in git("ls-remote", "origin", ref, f"{ref}^{{}}").splitlines())
    return refs.get(f"{ref}^{{}}", refs.get(ref))


def check(base, commit):
    parents = git("show", "-s", "--format=%P", commit).split()
    if len(parents) != 2 or parents[0] != base:
        raise ValueError("Expected the PR's test merge commit with the recorded base as first parent.")
    if git("merge-base", base, parents[1]) != base:
        raise ValueError("The PR head must be up to date with master.")
    previous, version = version_at(base), version_at(commit)
    patch, minor = next_versions(previous)
    if version not in (patch, minor):
        raise ValueError(f"Version {version} must advance from {previous} to {patch} (patch) or {minor} (minor).")
    tag = f"v{version}"
    if remote_tag(tag) is not None:
        raise ValueError(f"{tag} already exists; choose an unused version.")


def create_tag(tag, commit):
    subprocess.run(("gh", "api", "--silent", "--method", "POST", "repos/{owner}/{repo}/git/refs",
                    "-f", f"ref=refs/tags/{tag}", "-f", f"sha={commit}"), check=False)


def publish(tag, commit):
    target = remote_tag(tag)
    if target is None:
        create_tag(tag, commit)
        target = remote_tag(tag)
    if target != commit:
        raise ValueError(f"Could not verify {tag} on {commit}: "
                         + (f"tag already points to {target}." if target else "tag not found; inspect and rerun this job."))
    print(f"{tag} points to {commit}.")


def tag_merges(before, after):
    revisions = git("rev-list", "--first-parent", after, f"^{before}").splitlines()
    boundary = git("rev-parse", f"{revisions[-1]}^1") if revisions else after
    if boundary != before:
        raise ValueError("The previous master tip is not on the new tip's first-parent history.")
    for commit in reversed(revisions):
        parents = git("show", "-s", "--format=%P", commit).split()
        if len(parents) == 2:
            tag = bump(parents[0], commit)
            if tag:
                publish(tag, commit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "tag"))
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args()
    try:
        (check if args.action == "check" else tag_merges)(args.before, args.after)
    except (ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Release version: {exc}\n")


if __name__ == "__main__":
    main()
