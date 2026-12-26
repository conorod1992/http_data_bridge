"""Publish a validated main commit or resume its interrupted version bump."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from set_release_version import (
    ROOT,
    SEMVER,
    SPECS,
    current_version,
    set_release_version,
)

MANIFEST = SPECS[0].path
BOT = "github-actions[bot]"
EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
MAIN = "refs/heads/main"


def git(root: Path, *args: str) -> str:
    """Keep failures (including inaccessible remotes) distinct from missing refs."""
    return subprocess.run(
        ["git", *args],
        cwd=root,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.rstrip("\n")


def version_key(version: str) -> tuple[int, ...]:
    if not SEMVER.fullmatch(version):
        raise ValueError(f"Expected X.Y.Z without leading zeros, got {version!r}")
    return tuple(map(int, version.split(".")))


def remote_state(root: Path, expected: str, tag: str) -> str | None:
    """Check main and resolve the target tag, including annotated tags."""
    ref = f"refs/tags/{tag}"
    refs = git(root, "ls-remote", "origin", MAIN, ref, ref + "^{}")
    targets = {name: sha for sha, name in (line.split() for line in refs.splitlines())}
    if targets.get(MAIN) != expected:
        raise RuntimeError(
            "main moved or is missing. Start a new run from current main."
        )
    return targets.get(ref + "^{}", targets.get(ref))


def verify_bump(root: Path, old: str, new: str) -> None:
    """Recovery accepts exactly the version-only commit made by this workflow."""
    identity = git(root, "show", "-s", "--format=%an%n%ae%n%cn%n%ce%n%B", "HEAD")
    if (
        identity != f"{BOT}\n{EMAIL}\n{BOT}\n{EMAIL}\nchore: bump version to {new}"
        or len(git(root, "show", "-s", "--format=%P", "HEAD").split()) != 1
        or git(root, "diff", "--name-only", "HEAD^", "HEAD") != MANIFEST
        or git(root, "diff", "--summary", "HEAD^", "HEAD")
    ):
        raise RuntimeError("Expected the workflow's version-only commit on main.")
    before = subprocess.check_output(["git", "show", f"HEAD^:{MANIFEST}"], cwd=root)
    old_line = f'  "version": "{old}"'.encode()
    after = subprocess.check_output(["git", "show", f"HEAD:{MANIFEST}"], cwd=root)
    if (
        before.count(old_line) != 1
        or before.replace(old_line, f'  "version": "{new}"'.encode()) != after
    ):
        raise RuntimeError("Unexpected manifest change or previous release version.")


def prepare(
    root: Path,
    source: str,
    target: str,
    releases: list[dict],
) -> str:
    """Validate the release state, then publish the version commit and tag together."""
    requested = version_key(target)
    current = current_version(root)
    tag = f"v{target}"
    if git(root, "rev-parse", "HEAD") != source or git(
        root, "status", "--porcelain", "-uno"
    ):
        raise RuntimeError("Release requires a clean checkout of the validated commit.")
    if any(row["tag_name"] == tag for row in releases):
        raise RuntimeError(f"A release or draft for {tag} already exists.")
    stable = [
        row["tag_name"]
        for row in releases
        if not row["draft"] and not row["prerelease"]
    ]
    if any(not name.startswith("v") for name in stable):
        raise RuntimeError("Unexpected published release tag.")
    latest = max((name[1:] for name in stable), key=version_key, default=None)
    tagged = remote_state(root, source, tag)
    if tagged is not None and (current != target or tagged != source):
        raise RuntimeError(f"Tag {tag} conflicts with the intended release commit.")

    if latest is None:
        if current != target:
            raise RuntimeError("The first release must publish the tracked version.")
    elif requested <= version_key(latest):
        raise RuntimeError(f"Target must be newer than v{latest}.")
    elif current == latest:
        set_release_version(target, root)
        git(root, "diff", "--check")
        git(root, "add", "--", MANIFEST)
        git(
            root,
            "-c",
            f"user.name={BOT}",
            "-c",
            f"user.email={EMAIL}",
            "commit",
            "-m",
            f"chore: bump version to {target}",
        )
        verify_bump(root, latest, target)
    elif current == target:
        verify_bump(root, latest, target)
    else:
        raise RuntimeError(
            f"Review the unpublished version {current} before advancing."
        )

    head = git(root, "rev-parse", "HEAD")
    if tagged is None:
        if remote_state(root, source, tag) is not None:
            raise RuntimeError(
                "Tag appeared while preparing the release. Check and retry."
            )
        git(root, "push", "--atomic", "origin", f"HEAD:{MAIN}", f"HEAD:refs/tags/{tag}")
    if remote_state(root, head, tag) != head:
        raise RuntimeError("Tag does not point to the intended release commit.")
    return head


def main() -> None:
    if (
        os.environ.get("GITHUB_REF") != MAIN
        or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
    ):
        raise RuntimeError("Use the manual Release workflow from main.")
    target = os.environ["TARGET_VERSION"]
    version_key(target)
    pages = json.loads(
        subprocess.check_output(
            [
                "gh",
                "api",
                "--paginate",
                "--slurp",
                f"repos/{os.environ['GITHUB_REPOSITORY']}/releases?per_page=100",
            ]
        )
    )
    head = prepare(
        ROOT, os.environ["GITHUB_SHA"], target, [row for page in pages for row in page]
    )
    tag = f"v{target}"
    subprocess.run(
        [
            "gh",
            "release",
            "create",
            tag,
            "--verify-tag",
            "--target",
            head,
            "--title",
            tag,
            "--generate-notes",
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
