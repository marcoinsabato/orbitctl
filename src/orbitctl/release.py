"""orbit deploy --repo: one release to every site that runs the same repository, in order.

Runs on your computer. Each site gets its own deploy (its deploy.sh, its migrations), then an HTTP check of the
domain. The run stops at the first deploy or check that fails, so a broken release reaches one site and not all of
them, and the summary says which sites run the new release and which still run the previous one.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from collections.abc import Callable

from .config import SrvError, list_domains, load_site


def repo_matches(repo: str, wanted: str) -> bool:
    """wanted: the whole URL, owner/name, or just the name (typofly matches git@github.com:me/typofly.git)."""
    if repo == wanted:
        return True
    # owner/name.git: after the host, which ends at the first ':' (scp form) or at the third '/' (URL form)
    path = repo.split("/", 3)[-1] if "://" in repo else repo.split(":", 1)[-1]
    path = re.sub(r"\.git$", "", path)
    wanted = re.sub(r"\.git$", "", wanted)
    return path == wanted or path.rsplit("/", 1)[-1] == wanted


def sites(repo: str, branch: str, first: list[str]) -> list[str]:
    """The sites of that repository and branch, the ones in first at the head in that order, then by name."""
    found = [d for d in list_domains() if repo_matches(load_site(d).repo, repo) and load_site(d).branch == branch]
    if not found:
        raise SrvError(f"no site runs {repo} on branch {branch}", "REPO and BRANCH are in sites/<site>/site.env")
    unknown = [d for d in first if d not in found]
    if unknown:
        raise SrvError(f"--first {', '.join(unknown)}: not among the sites of {repo} ({branch})",
                       f"sites: {', '.join(found)}")
    return first + [d for d in found if d not in first]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_status(url: str) -> int | str:
    """The status of a GET without following redirects, or the reason it did not answer."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": "orbit-release-check"}), timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError) as e:
        return str(getattr(e, "reason", e))


def run(domains: list[str], path: str, deploy: Callable[[str], int],
        status: Callable[[str], int | str] = http_status) -> dict:
    """Deploys one site after the other; stops at the first failure. Names only, no output of its own."""
    done: dict = {"updated": [], "failed": None, "reason": None, "not_reached": []}
    for i, domain in enumerate(domains):
        code = deploy(domain)
        if code != 0:
            done.update(failed=domain, reason=f"deploy exited with {code}", not_reached=domains[i + 1:])
            return done
        answer = status(f"https://{domain}{path}")
        if not isinstance(answer, int) or answer >= 400:
            done.update(failed=domain, reason=f"{path} answered {answer}", not_reached=domains[i + 1:])
            return done
        done["updated"].append(domain)
    return done
