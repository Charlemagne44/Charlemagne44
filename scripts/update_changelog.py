#!/usr/bin/env python3
"""Regenerate the profile README as a changelog of recent public activity."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

USERNAME = "Charlemagne44"
PROFILE_REPO = "Charlemagne44"
PROFILE_FULL_NAME = f"{USERNAME}/{PROFILE_REPO}"
API_ROOT = "https://api.github.com"
USER_AGENT = "Charlemagne44-changelog-updater"
REPO_LIMIT = 15
CHANGELOG_LIMIT = 50
COMMITS_PER_REPO = CHANGELOG_LIMIT
SEARCH_PAGE_LIMIT = 3
REQUEST_TIMEOUT = 30

REPO_ROOT = Path(__file__).resolve().parent.parent
README_PATH = REPO_ROOT / "README.md"


class GitHubAPIError(RuntimeError):
    """Raised when the GitHub API cannot be queried successfully."""


def github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def parse_link_header(link_header: str | None) -> dict[str, str]:
    links: dict[str, str] = {}
    if not link_header:
        return links
    for part in link_header.split(","):
        section = part.split(";")
        if len(section) < 2:
            continue
        url = section[0].strip().strip("<>")
        for item in section[1:]:
            item = item.strip()
            if item.startswith("rel="):
                rel = item[4:].strip().strip('"')
                links[rel] = url
    return links


def github_get(url: str) -> tuple[object, dict[str, str]]:
    request = urllib.request.Request(url, headers=github_headers())
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            payload = json.load(response)
            headers = {key.lower(): value for key, value in response.headers.items()}
            return payload, headers
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise GitHubAPIError(f"GET {url} failed with HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise GitHubAPIError(f"GET {url} failed: {exc.reason}") from exc


def github_get_optional(url: str) -> object | None:
    try:
        payload, _headers = github_get(url)
        return payload
    except GitHubAPIError as exc:
        if "HTTP 404" in str(exc) or "HTTP 409" in str(exc) or "HTTP 451" in str(exc):
            print(f"Skipping {url}: {exc}", file=sys.stderr)
            return None
        raise


def github_get_paginated(url: str) -> list[object]:
    items: list[object] = []
    next_url: str | None = url
    while next_url:
        payload, headers = github_get(next_url)
        if not isinstance(payload, list):
            raise GitHubAPIError(f"Expected a list from {next_url}")
        items.extend(payload)
        next_url = parse_link_header(headers.get("link")).get("next")
    return items


def github_search(query: str, endpoint: str, sort: str, order: str = "desc") -> list[dict]:
    items: list[dict] = []
    params = urllib.parse.urlencode(
        {"q": query, "sort": sort, "order": order, "per_page": 100}
    )
    next_url: str | None = f"{API_ROOT}/search/{endpoint}?{params}"
    pages = 0
    while next_url and pages < SEARCH_PAGE_LIMIT:
        payload, headers = github_get(next_url)
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise GitHubAPIError(f"Expected search results from {next_url}")
        for item in payload["items"]:
            if isinstance(item, dict):
                items.append(item)
        pages += 1
        next_url = parse_link_header(headers.get("link")).get("next")
    return items


def is_public_repo_payload(repo: dict) -> bool:
    if repo.get("private"):
        return False
    if repo.get("visibility") not in (None, "public"):
        return False
    return True


def is_public_owned_repo(repo: dict) -> bool:
    if repo.get("fork"):
        return False
    if not is_public_repo_payload(repo):
        return False
    if repo.get("name") == PROFILE_REPO:
        return False
    owner = (repo.get("owner") or {}).get("login")
    return owner == USERNAME


def list_owned_public_repos(*, sort: str = "pushed") -> list[dict]:
    query = urllib.parse.urlencode(
        {"type": "owner", "sort": sort, "direction": "desc", "per_page": 100}
    )
    repos = github_get_paginated(f"{API_ROOT}/users/{USERNAME}/repos?{query}")
    return [repo for repo in repos if isinstance(repo, dict) and is_public_owned_repo(repo)]


def first_line(message: str) -> str:
    line = (message or "").splitlines()[0] if message else ""
    return " ".join(line.split())


def escape_markdown(text: str) -> str:
    """Escape characters that would otherwise change Markdown rendering."""
    escaped = []
    for char in text:
        if char in "\\`*_[]<>":
            escaped.append("\\" + char)
        else:
            escaped.append(char)
    result = "".join(escaped)
    if result.startswith("#"):
        result = "\\" + result
    return result


def parse_github_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def repo_full_name_from_url(repository_url: str) -> str | None:
    prefix = f"{API_ROOT}/repos/"
    if not repository_url.startswith(prefix):
        return None
    full_name = repository_url[len(prefix) :].strip("/")
    return full_name or None


def owned_repo_label(full_name: str) -> str:
    owner, _, name = full_name.partition("/")
    if owner == USERNAME:
        return name
    return full_name


def repo_html_url(repo: dict, full_name: str) -> str:
    return repo.get("html_url") or f"https://github.com/{full_name}"


def make_commit_entry(
    *,
    full_name: str,
    repo_url: str,
    sha: str,
    commit_url: str,
    message: str,
    timestamp: datetime,
) -> dict:
    return {
        "kind": "commit",
        "full_name": full_name,
        "repo_label": owned_repo_label(full_name),
        "repo_url": repo_url,
        "sha": sha,
        "short_sha": sha[:7],
        "commit_url": commit_url,
        "message": message,
        "timestamp": timestamp,
        "sort_key": sha,
    }


def fetch_repo_commits(repo: dict) -> list[dict]:
    name = repo["name"]
    full_name = repo.get("full_name") or f"{USERNAME}/{name}"
    default_branch = repo.get("default_branch") or "main"
    query = urllib.parse.urlencode({"sha": default_branch, "per_page": COMMITS_PER_REPO})
    url = f"{API_ROOT}/repos/{USERNAME}/{urllib.parse.quote(name)}/commits?{query}"
    try:
        payload, _headers = github_get(url)
    except GitHubAPIError as exc:
        # Empty repositories return 409; skip them rather than failing the run.
        if "HTTP 409" in str(exc) or "HTTP 404" in str(exc):
            print(f"Skipping {name}: {exc}", file=sys.stderr)
            return []
        raise

    if not isinstance(payload, list):
        raise GitHubAPIError(f"Expected a commit list for {name}")

    commits: list[dict] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        sha = item.get("sha")
        html_url = item.get("html_url")
        commit = item.get("commit") or {}
        committer = commit.get("committer") or {}
        author = commit.get("author") or {}
        timestamp = committer.get("date") or author.get("date")
        message = first_line(commit.get("message") or "")
        if not sha or not html_url or not timestamp or not message:
            continue
        commits.append(
            make_commit_entry(
                full_name=full_name,
                repo_url=repo_html_url(repo, full_name),
                sha=sha,
                commit_url=html_url,
                message=message,
                timestamp=parse_github_datetime(timestamp),
            )
        )
    return commits


def fetch_owned_commits() -> list[dict]:
    repos = list_owned_public_repos(sort="pushed")[:REPO_LIMIT]
    if not repos:
        raise GitHubAPIError(f"No public non-fork repositories found for {USERNAME}")

    commits: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for repo in repos:
        for commit in fetch_repo_commits(repo):
            key = (commit["full_name"], commit["sha"])
            if key in seen:
                continue
            seen.add(key)
            commits.append(commit)
    return commits


def fetch_public_repo(full_name: str) -> dict | None:
    payload = github_get_optional(f"{API_ROOT}/repos/{full_name}")
    if not isinstance(payload, dict):
        return None
    if not is_public_repo_payload(payload):
        return None
    return payload


def fetch_new_repos() -> list[dict]:
    entries: list[dict] = []
    for repo in list_owned_public_repos(sort="created"):
        created_at = repo.get("created_at")
        full_name = repo.get("full_name") or f"{USERNAME}/{repo['name']}"
        if not created_at:
            continue
        entries.append(
            {
                "kind": "repo",
                "full_name": full_name,
                "repo_label": owned_repo_label(full_name),
                "repo_url": repo_html_url(repo, full_name),
                "message": "Created repository",
                "timestamp": parse_github_datetime(created_at),
                "sort_key": f"repo-{full_name}",
            }
        )
    return entries


def fetch_releases() -> list[dict]:
    entries: list[dict] = []
    for repo in list_owned_public_repos(sort="pushed"):
        name = repo["name"]
        full_name = repo.get("full_name") or f"{USERNAME}/{name}"
        url = f"{API_ROOT}/repos/{USERNAME}/{urllib.parse.quote(name)}/releases?per_page=100"
        try:
            payload = github_get_paginated(url)
        except GitHubAPIError as exc:
            if "HTTP 404" in str(exc):
                print(f"Skipping releases for {name}: {exc}", file=sys.stderr)
                continue
            raise
        for item in payload:
            if not isinstance(item, dict) or item.get("draft"):
                continue
            published_at = item.get("published_at") or item.get("created_at")
            html_url = item.get("html_url")
            tag_name = item.get("tag_name") or ""
            title = first_line(item.get("name") or "") or tag_name
            if not published_at or not html_url or not title:
                continue
            entries.append(
                {
                    "kind": "release",
                    "full_name": full_name,
                    "repo_label": owned_repo_label(full_name),
                    "repo_url": repo_html_url(repo, full_name),
                    "message": title,
                    "tag_name": tag_name,
                    "release_url": html_url,
                    "timestamp": parse_github_datetime(published_at),
                    "sort_key": f"release-{full_name}-{tag_name}",
                }
            )
    return entries


def fetch_public_prs() -> tuple[list[dict], set[str], set[str]]:
    query = f"type:pr author:{USERNAME} is:public"
    items = github_search(query, "issues", sort="updated")
    entries: list[dict] = []
    covered_shas: set[str] = set()
    covered_repos: set[str] = set()
    seen: set[tuple[str, int]] = set()

    for item in items:
        full_name = repo_full_name_from_url(item.get("repository_url") or "")
        number = item.get("number")
        title = first_line(item.get("title") or "")
        pr_url = item.get("html_url")
        pull_meta = item.get("pull_request") or {}
        merged_at = pull_meta.get("merged_at")
        created_at = item.get("created_at")
        state = item.get("state")
        if not full_name or not number or not title or not pr_url:
            continue
        if full_name == PROFILE_FULL_NAME:
            continue

        key = (full_name, int(number))
        if key in seen:
            continue

        repo = fetch_public_repo(full_name)
        if repo is None:
            continue

        if merged_at:
            status = "merged"
            timestamp = merged_at
        elif state == "open":
            status = "open"
            timestamp = created_at
        else:
            # Closed without merging is neither an open nor a merged PR.
            continue
        if not timestamp:
            continue

        pull_api_url = pull_meta.get("url")
        if pull_api_url:
            pull = github_get_optional(pull_api_url)
            if isinstance(pull, dict):
                merge_sha = pull.get("merge_commit_sha")
                if merge_sha:
                    covered_shas.add(merge_sha)
                commits_url = pull.get("commits_url")
                if commits_url:
                    pr_commits = github_get_optional(f"{commits_url}?per_page=100")
                    if isinstance(pr_commits, list):
                        for pr_commit in pr_commits:
                            sha = (pr_commit or {}).get("sha")
                            if sha:
                                covered_shas.add(sha)

        seen.add(key)
        covered_repos.add(full_name)
        entries.append(
            {
                "kind": "pr",
                "status": status,
                "full_name": full_name,
                "repo_label": owned_repo_label(full_name),
                "repo_url": repo_html_url(repo, full_name),
                "message": title,
                "pr_number": int(number),
                "pr_url": pr_url,
                "timestamp": parse_github_datetime(timestamp),
                "sort_key": f"pr-{full_name}-{number}",
            }
        )
    return entries, covered_shas, covered_repos


def fetch_external_commits(covered_shas: set[str], covered_pr_repos: set[str]) -> list[dict]:
    query = f"author:{USERNAME} is:public"
    items = github_search(query, "commits", sort="author-date")
    candidates: list[dict] = []

    for item in items:
        repo = item.get("repository") or {}
        full_name = repo.get("full_name") or ""
        owner = (repo.get("owner") or {}).get("login") or full_name.partition("/")[0]
        sha = item.get("sha")
        html_url = item.get("html_url")
        commit = item.get("commit") or {}
        author = commit.get("author") or {}
        committer = commit.get("committer") or {}
        timestamp = author.get("date") or committer.get("date")
        message = first_line(commit.get("message") or "")

        if repo.get("private") is not False:
            continue
        if not is_public_repo_payload(repo):
            continue
        if repo.get("fork"):
            continue
        if not full_name or full_name == PROFILE_FULL_NAME:
            continue
        if owner == USERNAME:
            continue
        if not sha or not html_url or not timestamp or not message:
            continue
        if sha in covered_shas:
            continue
        if full_name in covered_pr_repos and message.endswith(
            f"(#{_pr_number_from_message(message)})"
        ):
            continue

        candidates.append(
            make_commit_entry(
                full_name=full_name,
                repo_url=repo_html_url(repo, full_name),
                sha=sha,
                commit_url=html_url,
                message=message,
                timestamp=parse_github_datetime(timestamp),
            )
        )

    # The same commit SHA can appear in copied public repositories. Keep one
    # canonical entry, preferring a repo that already has a PR from us.
    by_sha: dict[str, dict] = {}
    for entry in candidates:
        existing = by_sha.get(entry["sha"])
        if existing is None:
            by_sha[entry["sha"]] = entry
            continue
        if existing["full_name"] not in covered_pr_repos and entry["full_name"] in covered_pr_repos:
            by_sha[entry["sha"]] = entry
            continue
        if existing["full_name"] not in covered_pr_repos and entry["full_name"] < existing["full_name"]:
            by_sha[entry["sha"]] = entry
    return list(by_sha.values())


def _pr_number_from_message(message: str) -> str:
    if message.endswith(")") and "(#" in message:
        return message.rsplit("(#", 1)[-1][:-1]
    return ""


def merge_pr_number(message: str) -> int | None:
    lowered = message.lower()
    if lowered.startswith("merge pull request #"):
        digits = []
        for char in message.split("#", 1)[1]:
            if char.isdigit():
                digits.append(char)
            else:
                break
        if digits:
            return int("".join(digits))
    number = _pr_number_from_message(message)
    if number.isdigit():
        return int(number)
    return None


def is_merge_commit_for_known_pr(entry: dict, pr_keys: set[tuple[str, int]]) -> bool:
    if entry.get("kind") != "commit":
        return False
    number = merge_pr_number(entry.get("message") or "")
    if number is None:
        return False
    message = (entry.get("message") or "").lower()
    if not (message.startswith("merge pull request") or message.endswith(f"(#{number})")):
        return False
    return (entry["full_name"], number) in pr_keys


def collect_recent_entries() -> list[dict]:
    owned_commits = fetch_owned_commits()
    public_prs, covered_shas, covered_pr_repos = fetch_public_prs()
    external_commits = fetch_external_commits(covered_shas, covered_pr_repos)
    releases = fetch_releases()
    new_repos = fetch_new_repos()
    pr_keys = {(entry["full_name"], int(entry["pr_number"])) for entry in public_prs}

    entries: list[dict] = []
    seen_commits: set[tuple[str, str]] = set()
    seen_prs: set[tuple[str, int]] = set()
    seen_releases: set[tuple[str, str]] = set()
    seen_repos: set[str] = set()

    for entry in owned_commits + external_commits:
        if is_merge_commit_for_known_pr(entry, pr_keys):
            continue
        key = (entry["full_name"], entry["sha"])
        if key in seen_commits:
            continue
        seen_commits.add(key)
        entries.append(entry)

    for entry in public_prs:
        key = (entry["full_name"], int(entry["pr_number"]))
        if key in seen_prs:
            continue
        seen_prs.add(key)
        entries.append(entry)

    for entry in releases:
        key = (entry["full_name"], entry.get("tag_name") or entry["release_url"])
        if key in seen_releases:
            continue
        seen_releases.add(key)
        entries.append(entry)

    for entry in new_repos:
        if entry["full_name"] in seen_repos:
            continue
        seen_repos.add(entry["full_name"])
        entries.append(entry)

    entries.sort(
        key=lambda item: (item["timestamp"], item.get("sort_key") or ""),
        reverse=True,
    )
    return entries[:CHANGELOG_LIMIT]


def render_entry(entry: dict) -> str:
    repo_link = f"[{entry['repo_label']}]({entry['repo_url']})"
    message = escape_markdown(entry["message"])
    kind = entry["kind"]
    if kind == "pr":
        verb = "Merged" if entry.get("status") == "merged" else "Opened"
        pr_link = f"[#{entry['pr_number']}]({entry['pr_url']})"
        return f"- {repo_link} {verb} {message} {pr_link}"
    if kind == "release":
        tag = entry.get("tag_name") or "release"
        tag_link = f"[`{escape_markdown(tag)}`]({entry['release_url']})"
        return f"- {repo_link} Released {message} {tag_link}"
    if kind == "repo":
        return f"- Created {repo_link}"
    sha_link = f"[`{entry['short_sha']}`]({entry['commit_url']})"
    return f"- {repo_link} {message} {sha_link}"


def render_readme(entries: list[dict]) -> str:
    lines = ["# Recent Activity", ""]
    if not entries:
        lines.append("No recent public activity found.")
        lines.append("")
        return "\n".join(lines)

    current_date = None
    for entry in entries:
        date_label = entry["timestamp"].strftime("%Y-%m-%d")
        if date_label != current_date:
            if current_date is not None:
                lines.append("")
            lines.append(f"## {date_label}")
            lines.append("")
            current_date = date_label
        lines.append(render_entry(entry))

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    try:
        entries = collect_recent_entries()
        readme = render_readme(entries)
    except GitHubAPIError as exc:
        print(exc, file=sys.stderr)
        return 1

    README_PATH.write_text(readme, encoding="utf-8")
    print(f"Wrote {len(entries)} entries to {README_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
