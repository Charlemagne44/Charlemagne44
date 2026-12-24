#!/usr/bin/env python3
"""Regenerate the profile README as a changelog of recent public commits."""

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
API_ROOT = "https://api.github.com"
USER_AGENT = "Charlemagne44-changelog-updater"
REPO_LIMIT = 15
COMMITS_PER_REPO = 30
CHANGELOG_LIMIT = 30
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


def is_public_owned_repo(repo: dict) -> bool:
    if repo.get("fork"):
        return False
    if repo.get("private"):
        return False
    if repo.get("visibility") not in (None, "public"):
        return False
    if repo.get("name") == PROFILE_REPO:
        return False
    owner = (repo.get("owner") or {}).get("login")
    return owner == USERNAME


def list_recent_public_repos() -> list[dict]:
    query = urllib.parse.urlencode(
        {"type": "owner", "sort": "pushed", "direction": "desc", "per_page": 100}
    )
    repos = github_get_paginated(f"{API_ROOT}/users/{USERNAME}/repos?{query}")
    public_repos = [repo for repo in repos if isinstance(repo, dict) and is_public_owned_repo(repo)]
    return public_repos[:REPO_LIMIT]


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


def fetch_repo_commits(repo: dict) -> list[dict]:
    name = repo["name"]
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
            {
                "repo": name,
                "repo_url": repo.get("html_url") or f"https://github.com/{USERNAME}/{name}",
                "sha": sha,
                "short_sha": sha[:7],
                "commit_url": html_url,
                "message": message,
                "timestamp": parse_github_datetime(timestamp),
            }
        )
    return commits


def collect_recent_commits() -> list[dict]:
    repos = list_recent_public_repos()
    if not repos:
        raise GitHubAPIError(f"No public non-fork repositories found for {USERNAME}")

    commits: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for repo in repos:
        for commit in fetch_repo_commits(repo):
            key = (commit["repo"], commit["sha"])
            if key in seen:
                continue
            seen.add(key)
            commits.append(commit)

    commits.sort(key=lambda item: (item["timestamp"], item["sha"]), reverse=True)
    return commits[:CHANGELOG_LIMIT]


def render_readme(commits: list[dict]) -> str:
    lines = ["# Recent Commits", ""]
    if not commits:
        lines.append("No recent public commits found.")
        lines.append("")
        return "\n".join(lines)

    current_date = None
    for commit in commits:
        date_label = commit["timestamp"].strftime("%Y-%m-%d")
        if date_label != current_date:
            if current_date is not None:
                lines.append("")
            lines.append(f"## {date_label}")
            lines.append("")
            current_date = date_label
        repo_link = f"[{commit['repo']}]({commit['repo_url']})"
        sha_link = f"[`{commit['short_sha']}`]({commit['commit_url']})"
        message = escape_markdown(commit["message"])
        lines.append(f"- {repo_link} {message} {sha_link}")

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    try:
        commits = collect_recent_commits()
        readme = render_readme(commits)
    except GitHubAPIError as exc:
        print(exc, file=sys.stderr)
        return 1

    README_PATH.write_text(readme, encoding="utf-8")
    print(f"Wrote {len(commits)} commits to {README_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
