import pytest

from harn.git_providers import provider_for
from harn.git_urls import Host, Repository


@pytest.mark.parametrize("host,endpoint", [(Host.GITHUB, "commit"), (Host.BITBUCKET, "commits")])
@pytest.mark.parametrize("suffix", ["", ".git", ".git/"])
def test_repository_contract(host, endpoint, suffix):
    canonical = Repository.parse(f"https://{host}/example/api")
    addresses = [f"https://{host}/Example/api", f"git@{host}:example/api", f"ssh://git@{host}/example/api"]
    if host == Host.BITBUCKET:
        addresses += ["ssh://git@ssh.bitbucket.org/example/api", "git@ssh.bitbucket.org:example/api"]
    for address in addresses:
        repo = Repository.parse(address + suffix)
        assert repo == canonical and repo.url == address + suffix
        provider = provider_for(repo)
        assert provider.commit_url("a" * 40) == f"https://{host}/example/api/{endpoint}/" + "a" * 40
        with pytest.raises(ValueError):
            provider.commit_url("main")


@pytest.mark.parametrize("url", [
    "https://secret@github.com/team/api", "https://user:secret@bitbucket.org/team/ui",
    "https://github.com/team/repo?secret", "https://github.com/team/repo#secret",
    "ssh://git:secret@github.com/team/repo", "git@github.com:owner/../api",
    "https://github.com/../api", "https://bitbucket.org/team/.git", "https://github.com/team",
    "https://github.com:443/team/api", "https://github.com.invalid/team/api",
    "https://ssh.bitbucket.org/team/ui", "git@unsupported.org:team/ui",
    "http://github.com/team/repo", "https://github.com/team/encoded%2Fpath",
])
def test_reject_unsupported_or_credentialed_address(url):
    with pytest.raises(ValueError, match="credential-free") as caught:
        Repository.parse(url)
    assert "secret" not in str(caught.value)


def test_documented_links():
    from pathlib import Path

    guide = (Path(__file__).resolve().parents[1] / "docs/workspace.md").read_text()
    for url in ("https://github.com/example/api", "git@ssh.bitbucket.org:example/ui.git"):
        provider = provider_for(Repository.parse(url))
        row, = [line for line in guide.splitlines() if line.startswith(f"| `{url}`")]
        assert provider.repository.path in row
        assert provider.commit_url("a" * 40) in row.replace("<sha>", "a" * 40)
