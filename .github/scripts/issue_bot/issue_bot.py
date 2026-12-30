#!/usr/bin/env python3
"""Applies templated CHANGELOG.md fix notices and sweeps stale fixed issues.

Uses only the Python standard library and never posts arbitrary caller-supplied
text: every comment is built from a fixed template quoting the exact bullet in
the checked-out ``CHANGELOG.md``.

  * ``apply``: parses a release section from ``CHANGELOG.md``, verifies its
    SHA-256 digest and a JSON list of ``(issue_number, bullet_index)`` pairs,
    re-checks live issue state, posts a fixed-template comment, and adds
    ``stat:fixed-in:v<version>`` (plus ``stat:awaiting response`` in
    ``soft-close`` mode, or closes the issue as ``completed`` in ``close``
    mode).
  * ``sweep``: closes open issues previously soft-closed by this bot after
    ``--stale-days`` with no subsequent non-bot reply.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import dataclasses
import datetime
import hashlib
import json
import os
import random
import re
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

GITHUB_API_BASE = "https://api.github.com"
USER_AGENT = "antigravity-cli-issue-bot"

DEFAULT_IGNORE_LABEL = "bot:ignore"
AWAITING_RESPONSE_LABEL = "stat:awaiting response"
AWAITING_RESPONSE_COLOR = "efa2a2"
AWAITING_RESPONSE_DESC = "Status - Awaiting response from author"
FIXED_IN_LABEL_PREFIX = "stat:fixed-in:v"
FIXED_IN_LABEL_COLOR = "d478ad"
SKIP_STATUS_LABELS = frozenset({"resolved", "duplicate", "wontfix", "invalid"})
ALLOWED_MATCH_KEYS = frozenset({"issue_number", "bullet_index"})

MARKER_PREFIX = "antigravity-cli-bot"
FIXED_MARKER_RE = re.compile(
    r"<!--\s*antigravity-cli-bot:fixed-in:(\d+\.\d+\.\d+)\s*-->"
)
AUTO_CLOSED_MARKER_RE = re.compile(
    r"<!--\s*antigravity-cli-bot:auto-closed:(\d+\.\d+\.\d+)\s*-->"
)

SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
HEADING_RE = re.compile(r"^##\s+(\d+\.\d+\.\d+)\s*$")
ANY_H2_RE = re.compile(r"^##\s+")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
CLI_VERSION_SECTION_RE = re.compile(
    r"(?im)^###[ \t]+Antigravity CLI Version[ \t]*\r?\n\s*([^\s][^\r\n]*)"
)
CLI_VERSION_LINE_RE = re.compile(
    r"(?i)^`?(?:(?:agy|antigravity)(?:-cli)?\s+)?(?:version\s+)?v?(\d+\.\d+\.\d+)`?$"
)
CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

MAX_RATE_LIMIT_SLEEP_SECONDS = 120

SemVer = tuple[int, int, int]


@dataclasses.dataclass(frozen=True)
class ChangelogSection:
  version: str
  bullets: tuple[str, ...]
  sha256: str


@dataclasses.dataclass(frozen=True)
class MatchRecord:
  issue_number: int
  bullet_index: int


class BotError(RuntimeError):
  """Fatal configuration, validation, or API error."""


class GitHubApiError(BotError):
  """HTTP error returned by the GitHub REST API."""

  def __init__(self, status: int, message: str) -> None:
    super().__init__(f"GitHub API HTTP {status}: {message}")
    self.status = status


def parse_semver(raw: str | None) -> SemVer | None:
  """Parses a strict ``X.Y.Z`` (or ``vX.Y.Z``) version string."""
  if not raw or not isinstance(raw, str):
    return None
  match = SEMVER_RE.match(raw.strip())
  if not match:
    return None
  return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def normalize_version(raw: str) -> str:
  """Validates and normalizes a version string to ``X.Y.Z``."""
  parsed = parse_semver(raw)
  if parsed is None:
    raise BotError(f"Invalid version {raw!r}; expected X.Y.Z (e.g. 1.6.6).")
  return f"{parsed[0]}.{parsed[1]}.{parsed[2]}"


def validate_repo(repo: str) -> str:
  """Validates an ``owner/name`` GitHub repository slug."""
  if not REPO_RE.match(repo):
    raise BotError(f"Invalid repository {repo!r}; expected owner/name.")
  return repo


def fixed_in_label(version: str) -> str:
  return f"{FIXED_IN_LABEL_PREFIX}{version}"


def fixed_marker(version: str) -> str:
  return f"<!-- {MARKER_PREFIX}:fixed-in:{version} -->"


def auto_closed_marker(version: str) -> str:
  return f"<!-- {MARKER_PREFIX}:auto-closed:{version} -->"


def compute_bullets_sha256(version: str, bullets: Sequence[str]) -> str:
  """Computes the canonical SHA-256 digest of a parsed release section."""
  payload = json.dumps(
      {"version": version, "bullets": list(bullets)},
      ensure_ascii=False,
      separators=(",", ":"),
  ).encode("utf-8")
  return hashlib.sha256(payload).hexdigest()


def parse_changelog_section(
    changelog_text: str, version: str | None = None
) -> ChangelogSection:
  """Extracts a ``## X.Y.Z`` section and its bullets from CHANGELOG.md.

  If ``version`` is omitted or empty, the first (newest) version section is
  returned.
  """
  target = normalize_version(version) if version and version.strip() else None
  lines = changelog_text.splitlines()
  found_version: str | None = None
  start_idx: int | None = None

  for idx, line in enumerate(lines):
    match = HEADING_RE.match(line.strip())
    if not match:
      continue
    candidate = match.group(1)
    if target is None or candidate == target:
      found_version = candidate
      start_idx = idx + 1
      break

  if found_version is None or start_idx is None:
    if target:
      raise BotError(f"Section '## {target}' not found in CHANGELOG.md.")
    raise BotError("No '## X.Y.Z' release section found in CHANGELOG.md.")

  bullets: list[str] = []
  for line in lines[start_idx:]:
    stripped = line.strip()
    if ANY_H2_RE.match(stripped):
      break
    if not stripped or (
        stripped.startswith("<!--") and stripped.endswith("-->")
    ):
      continue
    if line.startswith("- "):
      bullets.append(line[2:].strip())
    elif bullets and (line.startswith("  ") or line.startswith("\t")):
      bullets[-1] = f"{bullets[-1]} {stripped}"

  if not bullets:
    raise BotError(f"Section '## {found_version}' has no bullet entries.")

  return ChangelogSection(
      version=found_version,
      bullets=tuple(bullets),
      sha256=compute_bullets_sha256(found_version, bullets),
  )


def label_names(issue: dict[str, Any]) -> list[str]:
  names: list[str] = []
  for item in issue.get("labels") or []:
    if isinstance(item, dict) and isinstance(item.get("name"), str):
      names.append(item["name"])
    elif isinstance(item, str):
      names.append(item)
  return names


def extract_template_cli_version(body: str | None) -> SemVer | None:
  """Extracts a clean single version from the bug-report template field."""
  if not body:
    return None
  section = CLI_VERSION_SECTION_RE.search(body)
  if not section:
    return None
  line = section.group(1).strip()
  match = CLI_VERSION_LINE_RE.match(line)
  if not match:
    return None
  return parse_semver(match.group(1))


def issue_skip_reason(
    issue: dict[str, Any],
    release_version: str,
    ignore_label: str = DEFAULT_IGNORE_LABEL,
) -> str | None:
  """Returns a reason to skip an issue for ``release_version``, or None."""
  if "pull_request" in issue:
    return "pull_request"
  if issue.get("state") != "open":
    return f"state:{issue.get('state')}"
  if issue.get("locked"):
    return "locked"

  rel = parse_semver(release_version)
  if rel is None:
    raise BotError(f"Invalid release version: {release_version!r}")

  ignore_lower = ignore_label.lower()
  for name in label_names(issue):
    lower = name.lower()
    if lower == ignore_lower or lower in SKIP_STATUS_LABELS:
      return f"label:{name}"
    if name.startswith(FIXED_IN_LABEL_PREFIX):
      fixed_ver = parse_semver(name[len(FIXED_IN_LABEL_PREFIX) :])
      if fixed_ver is not None and fixed_ver >= rel:
        return f"already_labeled:{name}"
    ver_label = parse_semver(name)
    if ver_label is not None and ver_label >= rel:
      return f"version_label:{name}"

  body_ver = extract_template_cli_version(issue.get("body"))
  if body_ver is not None and body_ver >= rel:
    return f"reported_version:{body_ver[0]}.{body_ver[1]}.{body_ver[2]}"

  return None


def is_bot_comment(comment: dict[str, Any]) -> bool:
  user = comment.get("user")
  return isinstance(user, dict) and user.get("type") == "Bot"


def has_bot_fixed_marker(
    comments: Sequence[dict[str, Any]], version: str
) -> bool:
  for comment in comments:
    if not is_bot_comment(comment):
      continue
    body = comment.get("body") or ""
    for match in FIXED_MARKER_RE.finditer(body):
      if match.group(1) == version:
        return True
  return False


def parse_iso_utc(raw: str) -> datetime.datetime:
  """Parses a GitHub ISO-8601 UTC timestamp (e.g. ``2026-12-22T19:00:00Z``)."""
  dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
  if dt.tzinfo is None:
    dt = dt.replace(tzinfo=datetime.timezone.utc)
  return dt.astimezone(datetime.timezone.utc)


def sanitize_md_text(text: str, max_len: int = 60) -> str:
  """Escapes untrusted text for safe display in a Markdown step summary."""
  cleaned = CONTROL_CHARS_RE.sub("", text or "")
  cleaned = " ".join(cleaned.splitlines()).strip()
  if len(cleaned) > max_len:
    cleaned = cleaned[: max_len - 1] + "…"
  for ch in ("\\", "|", "<", ">", "`", "[", "]", "!"):
    cleaned = cleaned.replace(ch, f"\\{ch}")
  return cleaned


def append_step_summary(markdown: str) -> None:
  path = os.environ.get("GITHUB_STEP_SUMMARY")
  if not path:
    return
  with open(path, "a", encoding="utf-8") as fh:
    fh.write(markdown)
    if not markdown.endswith("\n"):
      fh.write("\n")


class GitHubClient:
  """Minimal GitHub REST API client built on ``urllib``."""

  def __init__(self, repo: str, token: str | None) -> None:
    self.repo = validate_repo(repo)
    self._token = token.strip() if token else ""

  def request(
      self,
      method: str,
      path: str,
      payload: dict[str, Any] | None = None,
      attempts: int = 4,
  ) -> Any:
    url = f"{GITHUB_API_BASE}/repos/{self.repo}/{path.lstrip('/')}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if self._token:
      headers["Authorization"] = f"Bearer {self._token}"
    data: bytes | None = None
    if payload is not None:
      data = json.dumps(payload).encode("utf-8")
      headers["Content-Type"] = "application/json"

    for attempt in range(attempts):
      req = urllib.request.Request(
          url, data=data, headers=headers, method=method
      )
      try:
        with urllib.request.urlopen(req, timeout=60) as resp:
          raw = resp.read()
          if not raw:
            return None
          return json.loads(raw.decode("utf-8"))
      except urllib.error.HTTPError as exc:
        body = ""
        try:
          body = exc.read().decode("utf-8", "replace")[:300]
        except OSError:
          pass
        retry_delay = self._retry_delay(exc, body, attempt)
        if retry_delay is not None and attempt + 1 < attempts:
          time.sleep(retry_delay)
          continue
        raise GitHubApiError(exc.code, f"{method} {path}: {body}") from exc
      except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if attempt + 1 < attempts:
          time.sleep(1.5 * (2**attempt) + random.uniform(0.0, 0.5))
          continue
        raise BotError(
            f"GitHub request failed ({method} {path}): {type(exc).__name__}"
        ) from exc
    raise BotError(f"GitHub request exhausted retries: {method} {path}")

  @staticmethod
  def _retry_delay(
      exc: urllib.error.HTTPError, body: str, attempt: int
  ) -> float | None:
    if exc.code in (500, 502, 503, 504):
      return 1.5 * (2**attempt) + random.uniform(0.0, 0.5)
    if exc.code in (403, 429):
      retry_after = exc.headers.get("Retry-After") if exc.headers else None
      if retry_after and retry_after.isdigit():
        return min(float(retry_after) + 1.0, MAX_RATE_LIMIT_SLEEP_SECONDS)
      remaining = (
          exc.headers.get("X-RateLimit-Remaining") if exc.headers else None
      )
      reset = exc.headers.get("X-RateLimit-Reset") if exc.headers else None
      if remaining == "0" and reset and reset.isdigit():
        wait = max(1.0, float(reset) - time.time() + 1.0)
        if wait <= MAX_RATE_LIMIT_SLEEP_SECONDS:
          return wait
      if exc.code == 429 or "rate limit" in body.lower():
        return min(5.0 * (2**attempt), MAX_RATE_LIMIT_SLEEP_SECONDS)
    return None

  def list_open_issues(self, labels: str | None = None) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    page = 1
    while True:
      params: dict[str, Any] = {
          "state": "open",
          "per_page": 100,
          "page": page,
          "sort": "updated",
          "direction": "desc",
      }
      if labels:
        params["labels"] = labels
      query = urllib.parse.urlencode(params)
      batch = self.request("GET", f"issues?{query}")
      if not isinstance(batch, list) or not batch:
        break
      issues.extend(item for item in batch if isinstance(item, dict))
      if len(batch) < 100:
        break
      page += 1
    return issues

  def get_issue(self, issue_number: int) -> dict[str, Any]:
    data = self.request("GET", f"issues/{issue_number}")
    if not isinstance(data, dict):
      raise BotError(f"Unexpected response for issue #{issue_number}.")
    return data

  def list_comments(
      self, issue_number: int, total_hint: int | None = None
  ) -> list[dict[str, Any]]:
    if total_hint == 0:
      return []
    comments: list[dict[str, Any]] = []
    page = 1
    while True:
      batch = self.request(
          "GET", f"issues/{issue_number}/comments?per_page=100&page={page}"
      )
      if not isinstance(batch, list) or not batch:
        break
      comments.extend(c for c in batch if isinstance(c, dict))
      if len(batch) < 100:
        break
      page += 1
    return comments

  def ensure_label(self, name: str, color: str, description: str) -> None:
    encoded = urllib.parse.quote(name, safe="")
    try:
      self.request("GET", f"labels/{encoded}")
      return
    except GitHubApiError as exc:
      if exc.status != 404:
        raise
    try:
      self.request(
          "POST",
          "labels",
          {"name": name, "color": color, "description": description},
      )
    except GitHubApiError as exc:
      if exc.status != 422:
        raise

  def create_comment(self, issue_number: int, body: str) -> None:
    self.request("POST", f"issues/{issue_number}/comments", {"body": body})

  def add_labels(self, issue_number: int, labels: Sequence[str]) -> None:
    self.request(
        "POST", f"issues/{issue_number}/labels", {"labels": list(labels)}
    )

  def close_issue(self, issue_number: int, reason: str = "completed") -> None:
    self.request(
        "PATCH",
        f"issues/{issue_number}",
        {"state": "closed", "state_reason": reason},
    )


def validate_matches(
    *,
    version: str,
    changelog_sha256: str,
    raw_matches: Any,
    changelog_text: str,
) -> tuple[ChangelogSection, list[MatchRecord]]:
  """Strictly validates match entries against the checked-out CHANGELOG.md."""
  normalized = normalize_version(version)
  section = parse_changelog_section(changelog_text, normalized)

  digest = changelog_sha256.strip().lower()
  if digest != section.sha256:
    raise BotError(
        f"CHANGELOG.md digest mismatch for {normalized}: expected"
        f" {section.sha256}, got {digest!r}."
    )

  if not isinstance(raw_matches, list):
    raise BotError("matches must be a JSON array.")

  seen_issues: set[int] = set()
  records: list[MatchRecord] = []
  for entry in raw_matches:
    if not isinstance(entry, dict):
      raise BotError("Each match entry must be a JSON object.")
    if set(entry.keys()) != ALLOWED_MATCH_KEYS:
      raise BotError(
          "Each match entry must contain only 'issue_number' and"
          f" 'bullet_index'; got {sorted(entry.keys())!r}."
      )
    issue_num = entry["issue_number"]
    bullet_idx = entry["bullet_index"]
    if type(issue_num) is not int or issue_num <= 0:  # noqa: E721
      raise BotError(f"Invalid issue_number: {issue_num!r}")
    if type(bullet_idx) is not int or not (
        0 <= bullet_idx < len(section.bullets)
    ):  # noqa: E721
      raise BotError(f"Invalid bullet_index: {bullet_idx!r}")
    if issue_num in seen_issues:
      continue
    seen_issues.add(issue_num)
    records.append(MatchRecord(issue_number=issue_num, bullet_index=bullet_idx))
  return section, records


def format_fixed_comment(
    repo: str,
    version: str,
    bullet: str,
    mode: str,
    stale_days: int,
) -> str:
  release_url = f"https://github.com/{repo}/releases/tag/{version}"
  quoted = "\n".join(f"> {line}" for line in bullet.splitlines())
  if mode == "close":
    closing = (
        f"Closing this as resolved. Please update to `{version}` or later, and"
        " if you still run into this, feel free to comment with details or"
        " reopen the issue."
    )
  elif mode in ("soft-close", "dry-run"):
    closing = (
        f"Please update to `{version}` or later and let us know if you still"
        f" run into this. If we don't hear back within {stale_days} days, this"
        " issue will be closed automatically."
    )
  else:
    raise BotError(f"Unknown apply mode: {mode!r}")

  return (
      f"This issue looks like it was addressed in **Antigravity CLI"
      f" [{version}]({release_url})**:\n\n"
      f"{quoted}\n\n"
      f"{closing}\n\n"
      f"{fixed_marker(version)}"
  )


def format_auto_close_comment(repo: str, version: str, stale_days: int) -> str:
  release_url = f"https://github.com/{repo}/releases/tag/{version}"
  return (
      "Closing this issue automatically since there has been no follow-up for"
      f" {stale_days} days after it was marked as addressed in **Antigravity"
      f" CLI [{version}]({release_url})**. If you still reproduce this on"
      f" `{version}` or later, please comment with details or open a new"
      f" issue.\n\n{auto_closed_marker(version)}"
  )


def apply_matches(
    gh: GitHubClient,
    section: ChangelogSection,
    records: Sequence[MatchRecord],
    *,
    mode: str,
    max_actions: int,
    stale_days: int,
    ignore_label: str,
    sleep_seconds: float,
) -> tuple[list[int], list[tuple[int, str]]]:
  """Applies validated matches to GitHub, returning (applied, skipped)."""
  if mode not in ("dry-run", "soft-close", "close"):
    raise BotError(f"Invalid mode {mode!r}.")
  if max_actions < 1:
    raise BotError(f"max_actions must be >= 1, got {max_actions}.")
  if stale_days < 1:
    raise BotError(f"stale_days must be >= 1, got {stale_days}.")

  fixed_lbl = fixed_in_label(section.version)
  labels_to_add = (
      [fixed_lbl, AWAITING_RESPONSE_LABEL]
      if mode == "soft-close"
      else [fixed_lbl]
  )
  labels_ensured = False

  applied: list[int] = []
  skipped: list[tuple[int, str]] = []

  for record in records:
    if len(applied) >= max_actions:
      skipped.append((record.issue_number, f"max_actions:{max_actions}"))
      continue

    issue = gh.get_issue(record.issue_number)
    reason = issue_skip_reason(issue, section.version, ignore_label)
    if reason is not None:
      skipped.append((record.issue_number, reason))
      continue

    hint = issue.get("comments")
    comments = gh.list_comments(
        record.issue_number,
        total_hint=hint if isinstance(hint, int) else None,
    )
    if has_bot_fixed_marker(comments, section.version):
      skipped.append((record.issue_number, "already_commented"))
      continue

    if mode == "dry-run":
      applied.append(record.issue_number)
      continue

    if not labels_ensured:
      gh.ensure_label(
          fixed_lbl,
          FIXED_IN_LABEL_COLOR,
          f"Issues fixed in {section.version} version",
      )
      if mode == "soft-close":
        gh.ensure_label(
            AWAITING_RESPONSE_LABEL,
            AWAITING_RESPONSE_COLOR,
            AWAITING_RESPONSE_DESC,
        )
      labels_ensured = True

    comment = format_fixed_comment(
        gh.repo,
        section.version,
        section.bullets[record.bullet_index],
        mode=mode,
        stale_days=stale_days,
    )
    # Post the comment (with idempotency marker) before labeling/closing so a
    # partial failure never causes a duplicate comment on retry.
    gh.create_comment(record.issue_number, comment)
    gh.add_labels(record.issue_number, labels_to_add)
    if mode == "close":
      gh.close_issue(record.issue_number, reason="completed")
    applied.append(record.issue_number)
    if sleep_seconds > 0:
      time.sleep(sleep_seconds)

  return applied, skipped


def evaluate_sweep_candidate(
    issue: dict[str, Any],
    comments: Sequence[dict[str, Any]],
    *,
    now: datetime.datetime,
    stale_days: int,
    ignore_label: str = DEFAULT_IGNORE_LABEL,
) -> tuple[str | None, str]:
  """Decides whether a bot-soft-closed issue is ready to auto-close."""
  if "pull_request" in issue:
    return None, "pull_request"
  if issue.get("state") != "open":
    return None, f"state:{issue.get('state')}"
  if issue.get("locked"):
    return None, "locked"

  labels = label_names(issue)
  if ignore_label.lower() in {label.lower() for label in labels}:
    return None, f"label:{ignore_label}"
  if AWAITING_RESPONSE_LABEL not in labels:
    return None, "missing_awaiting_response"

  latest_marker: tuple[datetime.datetime, str] | None = None
  auto_closed_versions: set[str] = set()
  for comment in comments:
    if not is_bot_comment(comment):
      continue
    body = comment.get("body") or ""
    for match in AUTO_CLOSED_MARKER_RE.finditer(body):
      auto_closed_versions.add(match.group(1))
    created_raw = comment.get("created_at")
    if not isinstance(created_raw, str):
      continue
    created_at = parse_iso_utc(created_raw)
    for match in FIXED_MARKER_RE.finditer(body):
      ver = match.group(1)
      if latest_marker is None or created_at >= latest_marker[0]:
        latest_marker = (created_at, ver)

  if latest_marker is None:
    return None, "no_bot_marker"

  marker_time, version = latest_marker
  if version in auto_closed_versions:
    return None, f"previously_auto_closed:{version}"
  if fixed_in_label(version) not in labels:
    return None, f"label_removed:{fixed_in_label(version)}"

  for comment in comments:
    if is_bot_comment(comment):
      continue
    created_raw = comment.get("created_at")
    if not isinstance(created_raw, str):
      continue
    if parse_iso_utc(created_raw) > marker_time:
      return None, "human_reply_after_marker"

  age = now - marker_time
  if age < datetime.timedelta(days=stale_days):
    return None, f"not_stale:{age.days}d<{stale_days}d"

  return version, "ready"


def sweep_stale_issues(
    gh: GitHubClient,
    *,
    mode: str,
    stale_days: int,
    max_actions: int,
    ignore_label: str,
    sleep_seconds: float,
    now: datetime.datetime | None = None,
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
  """Closes (or reports) stale bot-labeled fixed issues."""
  if mode not in ("dry-run", "close"):
    raise BotError(f"Invalid sweep mode {mode!r}; use 'dry-run' or 'close'.")
  if max_actions < 1:
    raise BotError(f"max_actions must be >= 1, got {max_actions}.")
  if stale_days < 1:
    raise BotError(f"stale_days must be >= 1, got {stale_days}.")
  current_time = now or datetime.datetime.now(datetime.timezone.utc)

  issues = gh.list_open_issues(labels=AWAITING_RESPONSE_LABEL)
  closed: list[tuple[int, str]] = []
  skipped: list[tuple[int, str]] = []

  for issue in issues:
    num = int(issue["number"])
    if not any(
        label.startswith(FIXED_IN_LABEL_PREFIX) for label in label_names(issue)
    ):
      continue
    if len(closed) >= max_actions:
      skipped.append((num, f"max_actions:{max_actions}"))
      continue

    hint = issue.get("comments")
    comments = gh.list_comments(
        num, total_hint=hint if isinstance(hint, int) else None
    )
    version, reason = evaluate_sweep_candidate(
        issue,
        comments,
        now=current_time,
        stale_days=stale_days,
        ignore_label=ignore_label,
    )
    if version is None:
      skipped.append((num, reason))
      continue

    if mode == "close":
      gh.create_comment(
          num, format_auto_close_comment(gh.repo, version, stale_days)
      )
      gh.close_issue(num, reason="completed")
      if sleep_seconds > 0:
        time.sleep(sleep_seconds)
    closed.append((num, version))

  return closed, skipped


def cmd_apply(args: argparse.Namespace) -> int:
  repo = validate_repo(args.repo)
  with open(args.changelog, "r", encoding="utf-8") as fh:
    changelog_text = fh.read()

  raw_json = os.environ.get(args.matches_env)
  if raw_json is None:
    raise BotError(f"Environment variable {args.matches_env!r} is not set.")
  try:
    raw_matches = json.loads(raw_json)
  except json.JSONDecodeError as exc:
    raise BotError(f"Invalid JSON in {args.matches_env}: {exc.msg}") from exc

  section, records = validate_matches(
      version=args.version,
      changelog_sha256=args.changelog_sha256,
      raw_matches=raw_matches,
      changelog_text=changelog_text,
  )
  token = os.environ.get("GITHUB_TOKEN", "").strip()
  if args.mode != "dry-run" and not token:
    raise BotError("GITHUB_TOKEN is required when mode is not dry-run.")

  gh = GitHubClient(repo, token)
  applied, skipped = apply_matches(
      gh,
      section,
      records,
      mode=args.mode,
      max_actions=args.max_actions,
      stale_days=args.stale_days,
      ignore_label=args.ignore_label,
      sleep_seconds=args.sleep_seconds,
  )

  verb = "Would apply" if args.mode == "dry-run" else "Applied"
  applied_suffix = (
      " (" + ", ".join(f"#{n}" for n in applied) + ")" if applied else ""
  )
  lines = [
      f"## Apply Fixed Issues — `{section.version}` (`{args.mode}`)",
      "",
      f"- **{verb}:** {len(applied)}{applied_suffix}",
      f"- **Skipped:** {len(skipped)}",
  ]
  for num, reason in skipped:
    lines.append(f"  - #{num}: `{sanitize_md_text(reason)}`")
  lines.append("")
  summary = "\n".join(lines)
  append_step_summary(summary)
  print(summary)
  return 0


def cmd_sweep(args: argparse.Namespace) -> int:
  repo = validate_repo(args.repo)
  token = os.environ.get("GITHUB_TOKEN", "").strip()
  if args.mode == "close" and not token:
    raise BotError("GITHUB_TOKEN is required when sweep mode is 'close'.")

  gh = GitHubClient(repo, token)
  closed, skipped = sweep_stale_issues(
      gh,
      mode=args.mode,
      stale_days=args.stale_days,
      max_actions=args.max_actions,
      ignore_label=args.ignore_label,
      sleep_seconds=args.sleep_seconds,
  )

  verb = "Would close" if args.mode == "dry-run" else "Closed"
  lines = [
      f"## Stale Fixed-Issue Sweep (`{args.mode}`, {args.stale_days}d)",
      "",
      f"- **{verb}:** {len(closed)}",
  ]
  for num, ver in closed:
    lines.append(f"  - #{num} (fixed in `{ver}`)")
  lines.append(f"- **Skipped:** {len(skipped)}")
  for num, reason in skipped:
    lines.append(f"  - #{num}: `{sanitize_md_text(reason)}`")
  lines.append("")
  summary = "\n".join(lines)
  append_step_summary(summary)
  print(summary)
  return 0


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(description=__doc__)
  sub = parser.add_subparsers(dest="command", required=True)

  p_apply = sub.add_parser("apply", help="Apply validated fix notices.")
  p_apply.add_argument("--repo", required=True)
  p_apply.add_argument("--changelog", default="CHANGELOG.md")
  p_apply.add_argument("--version", required=True)
  p_apply.add_argument("--changelog-sha256", required=True)
  p_apply.add_argument("--matches-env", default="MATCHES_JSON")
  p_apply.add_argument(
      "--mode", choices=("dry-run", "soft-close", "close"), default="dry-run"
  )
  p_apply.add_argument("--max-actions", type=int, default=25)
  p_apply.add_argument("--stale-days", type=int, default=7)
  p_apply.add_argument("--ignore-label", default=DEFAULT_IGNORE_LABEL)
  p_apply.add_argument("--sleep-seconds", type=float, default=1.0)
  p_apply.set_defaults(func=cmd_apply)

  p_sweep = sub.add_parser("sweep", help="Close stale bot-labeled issues.")
  p_sweep.add_argument("--repo", required=True)
  p_sweep.add_argument(
      "--mode", choices=("dry-run", "close"), default="dry-run"
  )
  p_sweep.add_argument("--stale-days", type=int, default=7)
  p_sweep.add_argument("--max-actions", type=int, default=25)
  p_sweep.add_argument("--ignore-label", default=DEFAULT_IGNORE_LABEL)
  p_sweep.add_argument("--sleep-seconds", type=float, default=1.0)
  p_sweep.set_defaults(func=cmd_sweep)
  return parser


def main(argv: Sequence[str] | None = None) -> int:
  args = build_parser().parse_args(argv)
  try:
    return int(args.func(args))
  except BotError as exc:
    print(f"error: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
  sys.exit(main())
