"""The three readers of a repository's origin agree: core's split_repo (REPO_FORMS, the grammar's owner), the full
installer's origin_slug and the console's GitHub identity.

The full installer is stdlib-only and runs before atm_bd_core is installed, so it cannot import core; this test holds
the two parsers equal on one set of GitHub and Azure DevOps origins, accepted and refused. Each known difference is
listed in DOCUMENTED with its reason and asserted exactly, so a change on either side fails here until the list is
updated.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from atm_bd_console.config import _github_repo
from atm_bd_core.collect.provider import remote_provider, split_repo

_INSTALLER = Path(__file__).resolve().parents[3] / "installer_common.py"
_spec = importlib.util.spec_from_file_location("installer_common", _INSTALLER)
assert _spec is not None and _spec.loader is not None
installer_common = sys.modules.get("installer_common") or importlib.util.module_from_spec(_spec)
if "installer_common" not in sys.modules:
    sys.modules["installer_common"] = installer_common
    _spec.loader.exec_module(installer_common)

# (origin, provider, the repository every reader names)
AGREE = [
    ("https://github.com/owner/my-repo.git", "gh", "owner/my-repo"),
    ("https://github.com/owner/my-repo", "gh", "owner/my-repo"),
    ("git@github.com:owner/my-repo.git", "gh", "owner/my-repo"),
    ("ssh://git@github.com/owner/my-repo.git", "gh", "owner/my-repo"),
    ("https://dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore", "az", "RadiantDev/RadiantSource/HitlCore"),
    ("https://RadiantDev@dev.azure.com/RadiantDev/RadiantSource/_git/HitlCore.git", "az",
     "RadiantDev/RadiantSource/HitlCore"),
    ("https://radiantdev.visualstudio.com/RadiantSource/_git/HitlCore", "az", "radiantdev/RadiantSource/HitlCore"),
    ("https://radiantdev.visualstudio.com/DefaultCollection/RadiantSource/_git/HitlCore", "az",
     "radiantdev/RadiantSource/HitlCore"),
    ("https://dev.azure.com/RadiantDev/_git/HitlCore", "az", "RadiantDev/HitlCore/HitlCore"),
    ("git@ssh.dev.azure.com:v3/RadiantDev/RadiantSource/HitlCore", "az", "RadiantDev/RadiantSource/HitlCore"),
    ("ssh://git@ssh.dev.azure.com/v3/RadiantDev/RadiantSource/HitlCore", "az", "RadiantDev/RadiantSource/HitlCore"),
    ("RadiantDev@vs-ssh.visualstudio.com:v3/RadiantDev/RadiantSource/HitlCore", "az",
     "RadiantDev/RadiantSource/HitlCore"),
    ("https://dev.azure.com/RadiantDev/My%20Project/_git/HitlCore", "az", "RadiantDev/My Project/HitlCore"),
    ("https://dev.azure.com/RadiantDev/My%20%20Project/_git/Hitl%20Core", "az", "RadiantDev/My  Project/Hitl Core"),
    ("git@ssh.dev.azure.com:v3/RadiantDev/My%20Project/HitlCore", "az", "RadiantDev/My Project/HitlCore"),
]

# Origins every reader refuses (origin_slug raises; the console names no GitHub identity; split_repo is never asked).
REFUSED = [
    "https://dev.azure.com/RadiantDev/RadiantSource",
    "https://dev.azure.com/RadiantDev//_git/HitlCore",
    "https://dev.azure.com/RadiantDev/A/B/_git/HitlCore",
    "https://dev.azure.com/my.org/RadiantSource/_git/HitlCore",
    "https://dev.azure.com/RadiantDev/My Project/_git/HitlCore",
    "https://dev.azure.com/RadiantDev/My%2FProject/_git/HitlCore",
    "https://dev.azure.com/RadiantDev/%20Project/_git/HitlCore",
    "https://dev.azure.com/RadiantDev/Caf%C3%A9/_git/HitlCore",
    "git@ssh.dev.azure.com:RadiantDev/RadiantSource/HitlCore",
    "https://tfs.example/Collection/Project/_git/Repo",
    "not-a-remote",
]

# Known differences, each asserted as it is: (origin, origin_slug's reading, provider, split_repo accepts it?,
# the console's identity, why).
DOCUMENTED = [
    ("git@ssh.dev.azure.com:v3/my.org/RadiantSource/HitlCore", "my.org/RadiantSource/HitlCore", "az", False, None,
     "split_repo is stricter: an Azure organization holds no '.', which origin_slug enforces on the https paths "
     "but not on the v3 SSH path; core refuses it, failing safe"),
    ("https://github.com/owner", "github.com/owner", "gh", True, None,
     "upstream GitHub regex in origin_slug (unchanged by PR A): a path that is not owner/name reads as a junk slug; "
     "the console refuses it; an observation for Rand"),
    ("https://github.com/owner/repo/extra", "repo/extra", "gh", True, None,
     "the same upstream GitHub regex: the last two path parts are read; the console refuses it"),
    ("https://tfs.example/tfs/Collection/Project/_git/Repo", "Collection/Project/Repo", None, True, None,
     "an Azure DevOps Server host is not in providers.toml's [az] hosts, so core names no provider from the origin: "
     "the phase file sets provider = \"az\", and split_repo then accepts the slug"),
]


@pytest.mark.parametrize(("origin", "provider", "repo"), AGREE)
def test_every_reader_names_the_same_repository(origin, provider, repo):
    assert installer_common.origin_slug(origin) == repo
    assert remote_provider(origin) == provider
    assert "/".join(split_repo(provider, repo).values()) == repo
    assert _github_repo(origin) == (repo if provider == "gh" else None)


@pytest.mark.parametrize("origin", REFUSED)
def test_every_reader_refuses_the_same_origin(origin):
    with pytest.raises(installer_common.InstallError):
        installer_common.origin_slug(origin)
    assert _github_repo(origin) is None


@pytest.mark.parametrize(("origin", "slug", "provider", "core_accepts", "console", "why"), DOCUMENTED)
def test_each_documented_difference_is_exactly_as_recorded(origin, slug, provider, core_accepts, console, why):
    assert why
    assert installer_common.origin_slug(origin) == slug
    assert remote_provider(origin) == provider
    try:
        split_repo(provider or "az", slug)
        accepted = True
    except ValueError:
        accepted = False
    assert accepted is core_accepts
    assert _github_repo(origin) == console
