"""Credential-free repository addresses and Git transport selection."""

import re
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import urlsplit


class Host(StrEnum):
    GITHUB = "github.com"
    BITBUCKET = "bitbucket.org"


@dataclass(frozen=True)
class Repository:
    host: Host
    path: str
    url: str = field(compare=False)

    @classmethod
    def parse(cls, url: str) -> "Repository":
        match = re.fullmatch(
            r"(https://|ssh://git@|git@)(github\.com|bitbucket\.org|ssh\.bitbucket\.org)([/:])"
            r"([\w.-]+/[\w.-]+)/?", url, flags=re.ASCII | re.IGNORECASE,
        )
        if match:
            prefix, host, separator, path = match.groups()
            host = host.lower()
            if host == "ssh.bitbucket.org" and prefix.lower() != "https://":
                host = "bitbucket.org"
            path = path.removesuffix(".git")
            if (host in Host and separator == (":" if prefix.lower() == "git@" else "/")
                    and all(part not in {"", ".", ".."} for part in path.split("/"))):
                return cls(Host(host), path.lower(), url)
        raise ValueError("Use a credential-free GitHub.com or Bitbucket Cloud repository URL.")

    def matches_origin(self, origin: str) -> bool:
        """Existing Bitbucket checkouts may predate the choice of Git transport."""
        if self.host == Host.BITBUCKET:
            return Repository.parse(origin) == self
        return origin == self.remote

    @property
    def remote(self) -> str:
        return git_remote_url(self.url)


def credential_free_url(url: str) -> str:
    """Check raw configuration before URL normalization or persistence."""
    if "://" in url:
        parts = urlsplit(url)
        if (parts.password is not None or parts.query or parts.fragment or "\\" in url
                or (parts.username is not None and (parts.scheme != "ssh" or parts.username != "git"))
                or {".", ".."} & set(parts.path.split("/"))):
            raise ValueError("Use a credential-free Git repository URL.")
    return url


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
