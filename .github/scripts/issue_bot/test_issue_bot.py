"""Unit tests for issue_bot.py (stdlib only, no network)."""

from __future__ import annotations

import datetime
import pathlib
import unittest

import issue_bot as bot

SAMPLE_CHANGELOG = """\
# Antigravity CLI Changelog

<!-- some comment -->

## 1.6.2

- Added image-only prompt submission in interactive sessions.
- Improved startup speed when syncing plugins
  across symlinked directories.
- Fixed concurrent OAuth token refreshes on macOS signing out other sessions.

## 1.6.1

- Fixed crash when opening `/help` in a narrow terminal.
"""


class FakeGitHubClient:
  """In-memory stub for GitHubClient."""

  def __init__(
      self, issues, comments=None, repo="google-antigravity/antigravity-cli"
  ):
    self.repo = repo
    self.issues = {i["number"]: i for i in issues}
    self.comments = {k: list(v) for k, v in (comments or {}).items()}
    self.ensured_labels = []
    self.created_comments = []
    self.added_labels = []
    self.closed_issues = []

  def list_open_issues(self, labels=None):
    out = [i for i in self.issues.values() if i.get("state") == "open"]
    if labels:
      out = [i for i in out if labels in bot.label_names(i)]
    return out

  def get_issue(self, issue_number):
    return self.issues[issue_number]

  def list_comments(self, issue_number, total_hint=None):
    del total_hint
    return list(self.comments.get(issue_number, []))

  def ensure_label(self, name, color, description):
    self.ensured_labels.append((name, color, description))

  def create_comment(self, issue_number, body):
    self.created_comments.append((issue_number, body))

  def add_labels(self, issue_number, labels):
    self.added_labels.append((issue_number, list(labels)))

  def close_issue(self, issue_number, reason="completed"):
    self.closed_issues.append((issue_number, reason))


def _issue(
    number, *, state="open", labels=(), body="", locked=False, is_pr=False
):
  data = {
      "number": number,
      "title": f"Issue {number}",
      "state": state,
      "locked": locked,
      "labels": [{"name": name} for name in labels],
      "body": body,
      "comments": 0,
  }
  if is_pr:
    data["pull_request"] = {"url": "https://example.com"}
  return data


def _comment(body, *, user_type="User", created_at="2026-12-10T00:00:00Z"):
  return {
      "user": {"login": "someone", "type": user_type},
      "body": body,
      "created_at": created_at,
  }


class ChangelogParsingTest(unittest.TestCase):

  def test_parses_latest_and_joins_continuation(self):
    sec = bot.parse_changelog_section(SAMPLE_CHANGELOG)
    self.assertEqual(sec.version, "1.6.2")
    self.assertEqual(len(sec.bullets), 3)
    self.assertEqual(
        sec.bullets[1],
        "Improved startup speed when syncing plugins across symlinked"
        " directories.",
    )

  def test_parses_explicit_version_with_v_prefix(self):
    sec = bot.parse_changelog_section(SAMPLE_CHANGELOG, "v1.6.1")
    self.assertEqual(sec.version, "1.6.1")
    self.assertEqual(len(sec.bullets), 1)

  def test_stops_at_indented_next_h2_heading(self):
    changelog = (
        "## 1.1.5\n\n- Fixed a data race.\n\n"
        " ## 1.1.4\n\n- Added stacked slash commands.\n"
    )
    sec = bot.parse_changelog_section(changelog, "1.1.5")
    self.assertEqual(sec.bullets, ("Fixed a data race.",))

  def test_parses_repo_changelog(self):
    repo_changelog = pathlib.Path(__file__).resolve().parents[3] / "CHANGELOG.md"
    sec = bot.parse_changelog_section(
        repo_changelog.read_text(encoding="utf-8")
    )
    self.assertIsNotNone(bot.parse_semver(sec.version))
    self.assertGreater(len(sec.bullets), 0)

  def test_rejects_missing_or_invalid_version(self):
    with self.assertRaises(bot.BotError):
      bot.parse_changelog_section(SAMPLE_CHANGELOG, "9.9.9")
    with self.assertRaises(bot.BotError):
      bot.parse_changelog_section(SAMPLE_CHANGELOG, "1.6.2; rm -rf /")


class IssueFilteringTest(unittest.TestCase):

  def test_skip_reasons(self):
    self.assertEqual(
        bot.issue_skip_reason(_issue(1, is_pr=True), "1.6.2"), "pull_request"
    )
    self.assertEqual(
        bot.issue_skip_reason(_issue(1, state="closed"), "1.6.2"),
        "state:closed",
    )
    self.assertEqual(
        bot.issue_skip_reason(_issue(1, locked=True), "1.6.2"), "locked"
    )
    self.assertEqual(
        bot.issue_skip_reason(_issue(1, labels=["bot:ignore"]), "1.6.2"),
        "label:bot:ignore",
    )
    self.assertEqual(
        bot.issue_skip_reason(_issue(1, labels=["Resolved"]), "1.6.2"),
        "label:Resolved",
    )
    self.assertEqual(
        bot.issue_skip_reason(
            _issue(1, labels=["stat:fixed-in:v1.6.2"]), "1.6.2"
        ),
        "already_labeled:stat:fixed-in:v1.6.2",
    )
    self.assertEqual(
        bot.issue_skip_reason(
            _issue(1, labels=["stat:fixed-in:v1.6.3"]), "1.6.2"
        ),
        "already_labeled:stat:fixed-in:v1.6.3",
    )
    self.assertIsNone(
        bot.issue_skip_reason(
            _issue(1, labels=["stat:fixed-in:v1.5.18"]), "1.6.2"
        )
    )
    self.assertEqual(
        bot.issue_skip_reason(_issue(1, labels=["1.6.1", "1.6.2"]), "1.6.2"),
        "version_label:1.6.2",
    )
    self.assertIsNone(
        bot.issue_skip_reason(_issue(1, labels=["bug", "1.6.1"]), "1.6.2")
    )
    self.assertEqual(
        bot.issue_skip_reason(
            _issue(1, body="### Antigravity CLI Version\n\nagy 1.6.2\n"),
            "1.6.2",
        ),
        "reported_version:1.6.2",
    )
    self.assertIsNone(
        bot.issue_skip_reason(
            _issue(1, body="### Antigravity CLI Version\n\n1.5.31\n"), "1.6.2"
        )
    )

  def test_extract_template_cli_version_handles_crlf_and_long_blank_tail(self):
    self.assertEqual(
        bot.extract_template_cli_version(
            "###\tAntigravity CLI Version  \r\n\r\n  agy 1.6.2  \r\n"
        ),
        (1, 6, 2),
    )
    self.assertIsNone(
        bot.extract_template_cli_version(
            "### Antigravity CLI Version" + "\n" * 65_000
        )
    )

  def test_bot_marker_ignores_human_spoof(self):
    marker = bot.fixed_marker("1.6.2")
    self.assertFalse(
        bot.has_bot_fixed_marker([_comment(marker, user_type="User")], "1.6.2")
    )
    self.assertTrue(
        bot.has_bot_fixed_marker([_comment(marker, user_type="Bot")], "1.6.2")
    )
    self.assertFalse(
        bot.has_bot_fixed_marker([_comment(marker, user_type="Bot")], "1.6.3")
    )

  def test_sanitize_md_text_escapes_injection(self):
    out = bot.sanitize_md_text("![x](https://evil.test) | <script>\n`hi`")
    self.assertNotIn("\n", out)
    self.assertIn("\\!\\[x\\]", out)
    self.assertIn("\\|", out)
    self.assertIn("\\<script\\>", out)


class ApplyAndSweepTest(unittest.TestCase):

  def test_validate_matches_strict(self):
    sec = bot.parse_changelog_section(SAMPLE_CHANGELOG, "1.6.2")
    _, records = bot.validate_matches(
        version="1.6.2",
        changelog_sha256=sec.sha256,
        raw_matches=[
            {"issue_number": 10, "bullet_index": 2},
            {"issue_number": 10, "bullet_index": 0},
            {"issue_number": 11, "bullet_index": 1},
        ],
        changelog_text=SAMPLE_CHANGELOG,
    )
    self.assertEqual(records, [bot.MatchRecord(10, 2), bot.MatchRecord(11, 1)])

    with self.assertRaises(bot.BotError):
      bot.validate_matches(
          version="1.6.2",
          changelog_sha256="deadbeef",
          raw_matches=[],
          changelog_text=SAMPLE_CHANGELOG,
      )

    for bad_matches in (
        {"issue_number": 10, "bullet_index": 0},
        [{"issue_number": True, "bullet_index": 0}],
        [{"issue_number": 10, "bullet_index": False}],
        [{"issue_number": 10, "bullet_index": 99}],
        [{"issue_number": -1, "bullet_index": 0}],
        [{"issue_number": 10}],
        [{"issue_number": 10, "bullet_index": 0, "extra": "nope"}],
    ):
      with self.assertRaises(bot.BotError):
        bot.validate_matches(
            version="1.6.2",
            changelog_sha256=sec.sha256,
            raw_matches=bad_matches,
            changelog_text=SAMPLE_CHANGELOG,
        )

  def test_apply_dry_run_soft_close_and_close_modes(self):
    sec = bot.parse_changelog_section(SAMPLE_CHANGELOG, "1.6.2")
    issues = [_issue(1), _issue(2), _issue(3, labels=["bot:ignore"]), _issue(4)]
    comments = {2: [_comment(bot.fixed_marker("1.6.2"), user_type="Bot")]}
    records = [
        bot.MatchRecord(1, 2),
        bot.MatchRecord(2, 2),
        bot.MatchRecord(3, 2),
        bot.MatchRecord(4, 0),
    ]

    gh_dry = FakeGitHubClient(issues, comments)
    applied_dry, skipped_dry = bot.apply_matches(
        gh_dry,
        sec,
        records,
        mode="dry-run",
        max_actions=10,
        stale_days=7,
        ignore_label="bot:ignore",
        sleep_seconds=0,
    )
    self.assertEqual(applied_dry, [1, 4])
    self.assertEqual(
        skipped_dry, [(2, "already_commented"), (3, "label:bot:ignore")]
    )
    self.assertEqual(gh_dry.created_comments, [])
    self.assertEqual(gh_dry.added_labels, [])
    self.assertEqual(gh_dry.closed_issues, [])

    gh = FakeGitHubClient(issues, comments)
    applied, skipped = bot.apply_matches(
        gh,
        sec,
        records,
        mode="soft-close",
        max_actions=1,
        stale_days=7,
        ignore_label="bot:ignore",
        sleep_seconds=0,
    )
    self.assertEqual(applied, [1])
    self.assertEqual(
        skipped,
        [(2, "max_actions:1"), (3, "max_actions:1"), (4, "max_actions:1")],
    )
    self.assertEqual(gh.closed_issues, [])
    self.assertEqual(
        gh.added_labels,
        [(1, ["stat:fixed-in:v1.6.2", "stat:awaiting response"])],
    )
    self.assertIn(sec.bullets[2], gh.created_comments[0][1])
    self.assertIn(bot.fixed_marker("1.6.2"), gh.created_comments[0][1])
    self.assertIn("/releases/tag/1.6.2", gh.created_comments[0][1])

    gh2 = FakeGitHubClient(issues, comments)
    applied2, skipped2 = bot.apply_matches(
        gh2,
        sec,
        records,
        mode="close",
        max_actions=10,
        stale_days=7,
        ignore_label="bot:ignore",
        sleep_seconds=0,
    )
    self.assertEqual(applied2, [1, 4])
    self.assertEqual(
        skipped2, [(2, "already_commented"), (3, "label:bot:ignore")]
    )
    self.assertEqual(gh2.closed_issues, [(1, "completed"), (4, "completed")])
    self.assertEqual(
        gh2.added_labels,
        [(1, ["stat:fixed-in:v1.6.2"]), (4, ["stat:fixed-in:v1.6.2"])],
    )

  def test_rejects_non_positive_limits(self):
    sec = bot.parse_changelog_section(SAMPLE_CHANGELOG, "1.6.2")
    gh = FakeGitHubClient([])
    with self.assertRaises(bot.BotError):
      bot.apply_matches(
          gh,
          sec,
          [],
          mode="dry-run",
          max_actions=0,
          stale_days=7,
          ignore_label="bot:ignore",
          sleep_seconds=0,
      )
    with self.assertRaises(bot.BotError):
      bot.sweep_stale_issues(
          gh,
          mode="dry-run",
          stale_days=0,
          max_actions=10,
          ignore_label="bot:ignore",
          sleep_seconds=0,
      )

  def test_sweep_stale_issues(self):
    now = datetime.datetime(2026, 12, 20, 0, 0, 0, tzinfo=datetime.timezone.utc)
    lbls = ["stat:awaiting response", "stat:fixed-in:v1.6.1"]
    issues = [
        _issue(1, labels=lbls),
        _issue(2, labels=lbls),
        _issue(3, labels=lbls),
        _issue(4, labels=lbls),
        _issue(5, labels=lbls),
        _issue(6, labels=["stat:awaiting response", "stat:fixed-in:v1.6.0"]),
        _issue(7, labels=lbls + ["bot:ignore"]),
        _issue(8, labels=["stat:awaiting response"]),
    ]
    marker = bot.fixed_marker("1.6.1")
    comments = {
        1: [_comment(marker, user_type="Bot", created_at="2026-12-10T00:00:00Z")],
        2: [
            _comment(marker, user_type="Bot", created_at="2026-12-10T00:00:00Z"),
            _comment(
                "Still broken!",
                user_type="User",
                created_at="2026-12-11T00:00:00Z",
            ),
        ],
        3: [_comment(marker, user_type="Bot", created_at="2026-12-17T00:00:00Z")],
        4: [
            _comment(
                "Fixed in 1.6.1!",
                user_type="User",
                created_at="2026-12-01T00:00:00Z",
            )
        ],
        5: [
            _comment(marker, user_type="Bot", created_at="2026-12-01T00:00:00Z"),
            _comment(
                bot.auto_closed_marker("1.6.1"),
                user_type="Bot",
                created_at="2026-12-08T00:00:00Z",
            ),
        ],
        6: [_comment(marker, user_type="Bot", created_at="2026-12-10T00:00:00Z")],
        7: [_comment(marker, user_type="Bot", created_at="2026-12-10T00:00:00Z")],
    }

    gh = FakeGitHubClient(issues, comments)
    closed, skipped = bot.sweep_stale_issues(
        gh,
        mode="close",
        stale_days=7,
        max_actions=10,
        ignore_label="bot:ignore",
        sleep_seconds=0,
        now=now,
    )
    self.assertEqual(closed, [(1, "1.6.1")])
    self.assertEqual(gh.closed_issues, [(1, "completed")])
    self.assertIn(bot.auto_closed_marker("1.6.1"), gh.created_comments[0][1])
    self.assertEqual(
        dict(skipped),
        {
            2: "human_reply_after_marker",
            3: "not_stale:3d<7d",
            4: "no_bot_marker",
            5: "previously_auto_closed:1.6.1",
            6: "label_removed:stat:fixed-in:v1.6.1",
            7: "label:bot:ignore",
        },
    )


if __name__ == "__main__":
  unittest.main()
