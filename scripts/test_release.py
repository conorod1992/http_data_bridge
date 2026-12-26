"""Verify release retries using temporary repositories and a local bare remote."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import release
from release import BOT, EMAIL, MANIFEST, git, prepare, remote_state
from set_release_version import current_version, set_release_version

STABLE = {"tag_name": "v1.1.2", "draft": False, "prerelease": False}
TARGET = "1.1.3"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "checkout"
        self.root.mkdir()
        remote = self.root.parent / "origin.git"
        self.git("init", "--bare", "--initial-branch=main", str(remote))
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Local fixture")
        self.git("config", "user.email", "fixture@example.org")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.autocrlf", "false")
        self.git("remote", "add", "origin", str(remote))
        self.manifest = self.root / MANIFEST
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_bytes(b'{\n  "name": "Test",\n  "version": "1.1.2"\n}\n')
        self.original = self.commit("source")

    def git(self, *args):
        return git(self.root, *args)

    def commit(self, title):
        self.git("add", ".")
        self.git("commit", "-m", title)
        self.git("push", "origin", "HEAD:main")
        return self.git("rev-parse", "HEAD")

    def bump(self, *, extra_file=False, extra_line=False, bot=True):
        if bot:
            self.git("config", "user.name", BOT)
            self.git("config", "user.email", EMAIL)
        set_release_version(TARGET, self.root)
        if extra_file:
            (self.root / "other").write_bytes(b"unexpected")
        if extra_line:
            self.manifest.write_bytes(self.manifest.read_bytes() + b"\n")
        return self.commit(f"chore: bump version to {TARGET}")

    def test_normal_publication_and_retry_without_duplicate_commit(self):
        self.git("checkout", "--detach")
        head = prepare(self.root, self.original, TARGET, [STABLE])
        self.assertNotEqual(head, self.original)
        self.assertEqual(current_version(self.root), TARGET)
        self.assertEqual(remote_state(self.root, head, "v1.1.3"), head)
        self.assertEqual(prepare(self.root, head, TARGET, [STABLE]), head)
        self.assertEqual(self.git("rev-parse", "HEAD^"), self.original)

    def test_resume_bump_without_tag(self):
        head = self.bump()
        self.assertEqual(prepare(self.root, head, TARGET, [STABLE]), head)
        self.assertEqual(remote_state(self.root, head, "v1.1.3"), head)

    def test_publication_interrupted_after_push_then_new_dispatch(self):
        run = subprocess.run
        creates = []

        def fake_cli(args, *rest, **kwargs):
            if args[0] == "git":
                return run(args, *rest, **kwargs)
            if args[:2] == ["gh", "api"]:
                self.assertIn("--paginate", args)
                self.assertIn("--slurp", args)
                pages = [[{**STABLE, "draft": True, "tag_name": "v1.2.0"}], [STABLE]]
                return subprocess.CompletedProcess(args, 0, json.dumps(pages).encode())
            self.assertEqual(args[:4], ["gh", "release", "create", "v1.1.3"])
            self.assertIn("--verify-tag", args)
            creates.append(args[args.index("--target") + 1])
            if len(creates) == 1:
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0)

        env = {
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_SHA": self.original,
            "GITHUB_REPOSITORY": "example/local",
            "TARGET_VERSION": TARGET,
        }
        with (
            patch.dict(os.environ, env),
            patch.object(release, "ROOT", self.root),
            patch.object(subprocess, "run", fake_cli),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                release.main()
            head = self.git("rev-parse", "HEAD")
            os.environ["GITHUB_SHA"] = head
            release.main()
        self.assertEqual(creates, [head, head])
        self.assertEqual(self.git("rev-parse", "HEAD^"), self.original)

    def test_resume_with_matching_annotated_tag(self):
        head = self.bump()
        self.git("tag", "-a", "v1.1.3", "-m", "target")
        self.git("push", "origin", "refs/tags/v1.1.3")
        self.assertEqual(prepare(self.root, head, TARGET, [STABLE]), head)

    def test_reject_conflicting_tag(self):
        head = self.bump()
        self.git("push", "origin", f"{self.original}:refs/tags/v1.1.3")
        with self.assertRaisesRegex(RuntimeError, "conflicts"):
            prepare(self.root, head, TARGET, [STABLE])
        self.assertEqual(remote_state(self.root, head, "v1.1.3"), self.original)

    def test_reject_human_bump(self):
        with self.assertRaisesRegex(RuntimeError, "version-only"):
            prepare(self.root, self.bump(bot=False), TARGET, [STABLE])

    def test_reject_unrelated_file(self):
        with self.assertRaisesRegex(RuntimeError, "version-only"):
            prepare(self.root, self.bump(extra_file=True), TARGET, [STABLE])

    def test_reject_other_manifest_edits(self):
        with self.assertRaisesRegex(RuntimeError, "manifest change"):
            prepare(self.root, self.bump(extra_line=True), TARGET, [STABLE])

    def test_reject_out_of_sequence_recovery(self):
        head = self.bump()
        with self.assertRaisesRegex(RuntimeError, "unpublished"):
            prepare(self.root, head, "1.1.4", [STABLE])
        with self.assertRaisesRegex(RuntimeError, "previous release"):
            prepare(self.root, head, TARGET, [{**STABLE, "tag_name": "v1.1.1"}])

    def test_check_published_draft_and_prerelease_duplicates(self):
        for extra in ({}, {"draft": True}, {"prerelease": True}):
            duplicate = {**STABLE, "tag_name": "v1.1.3", **extra}
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                prepare(self.root, self.original, TARGET, [duplicate, STABLE])

    def test_ignore_unrelated_draft_and_prerelease(self):
        releases = [
            {**STABLE, "tag_name": "v1.1.8", "draft": True},
            {**STABLE, "tag_name": "v1.1.9", "prerelease": True},
            STABLE,
            {**STABLE, "tag_name": "v1.0.0"},
        ]
        prepare(self.root, self.original, "1.1.10", releases)
        self.assertEqual(current_version(self.root), "1.1.10")

    def test_refuse_stale_ref_and_wrong_checkout(self):
        head = self.bump()
        with self.assertRaisesRegex(RuntimeError, "validated commit"):
            prepare(self.root, self.original, TARGET, [STABLE])
        self.git("checkout", "--detach", self.original)
        with self.assertRaisesRegex(RuntimeError, "main moved"):
            prepare(self.root, self.original, TARGET, [STABLE])
        self.assertIsNone(remote_state(self.root, head, "v1.1.3"))

    def test_first_release_must_match(self):
        with self.assertRaisesRegex(RuntimeError, "first release"):
            prepare(self.root, self.original, TARGET, [])
        self.assertEqual(prepare(self.root, self.original, "1.1.2", []), self.original)

    def test_invalid_or_non_increasing_version(self):
        for target in ("v1.2.3", "1.2.03", "1.2.3\n", "a", "1.2", "1.2.3-rc1"):
            with self.assertRaises(ValueError):
                prepare(self.root, self.original, target, [STABLE])
        with self.assertRaisesRegex(RuntimeError, "newer"):
            prepare(self.root, self.original, "1.0.0", [STABLE])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.original)
