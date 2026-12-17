from urllib.parse import urlsplit


def git_remote_url(url: str) -> str:
    """Use SSH for Bitbucket Cloud HTTPS repository URLs."""
    remote = urlsplit(url)
    if remote.scheme == "https" and remote.hostname == "bitbucket.org":
        path = remote.path.strip("/").removesuffix(".git")
        return f"git@bitbucket.org:{path}.git"
    return url
