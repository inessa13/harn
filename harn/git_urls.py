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
