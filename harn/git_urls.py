import re
from urllib.parse import urlsplit


def git_remote_url(url: str) -> str:
    """Route Bitbucket Cloud page URLs and legacy SSH remotes to its SSH host."""
    remote = urlsplit(url)
    if remote.scheme == "https" and remote.hostname == "bitbucket.org":
        path = remote.path.strip("/").removesuffix(".git")
        return f"git@ssh.bitbucket.org:{path}.git"
    if remote.scheme == "ssh" and remote.hostname == "bitbucket.org":
        user, at, host_port = remote.netloc.rpartition("@")
        return remote._replace(netloc=f"{user}{at}ssh.{host_port}").geturl()
    return re.sub(r"^([\w.-]+@)bitbucket\.org:", r"\1ssh.bitbucket.org:", url, flags=re.IGNORECASE)


def commit_url(url: str, sha: str) -> str:
    scp = re.fullmatch(r"[^@]+@([a-zA-Z0-9.-]+):(.+)", url) if "://" not in url else None
    remote = urlsplit(url)
    host, path = scp.groups() if scp else (remote.hostname or "", remote.path)
    host = host.lower()
    if host == "ssh.bitbucket.org":
        host = "bitbucket.org"
    path = path.strip("/").removesuffix(".git")
    if host not in {"github.com", "bitbucket.org"} or not re.fullmatch(r"[\w.-]+/[\w.-]+", path, re.ASCII):
        raise ValueError("Use a GitHub.com or Bitbucket Cloud meta-repository URL.")
    if any(part in {".", ".."} for part in path.split("/")):
        raise ValueError("Use a GitHub.com or Bitbucket Cloud meta-repository URL.")
    endpoint = "commit" if host == "github.com" else "commits"
    return f"https://{host}/{path}/{endpoint}/{sha}"
