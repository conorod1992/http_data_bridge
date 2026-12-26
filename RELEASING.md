# Releasing HTTP Data Bridge

Run **Actions → Release → Run workflow** on `main`. Enter the next `X.Y.Z` without a `v` prefix or leading zeros. Leave `custom_components/http_data_bridge/manifest.json` at the latest published version during development. For a repository with no stable releases, the first publication must match the tracked version.

## What the workflow checks

1. The reusable **Validate** workflow runs on the selected commit with read-only permissions. Release waits for successful validation.
2. The release job checks out that exact commit, confirms it is still the tip of `main` and checks the requested version against published releases, drafts and tags.
3. For a new release, the workflow stages the manifest version and verifies that the commit contains only that change. It pushes the bump and its `vX.Y.Z` tag together in one atomic Git push.
4. It checks the remote branch and tag again, then asks GitHub to create release notes for that existing tag.

## If publication stops

- **Validation failed or nothing was pushed.** Fix the cause and start a fresh run on current `main`.
- **The version bump landed but GitHub has no release or draft.** Start a **new workflow dispatch on current `main` with the same version**. A rerun of an old job can still point at the previous commit. Recovery checks the single-parent bot commit, message, previous published version and exact manifest diff. The target tag can be missing or already point at that same commit. A retry never advances the version a second time.
- **A release or draft exists, the tag points elsewhere or another commit followed the bump.** Inspect the release, tag and history before proceeding. The workflow stops to avoid overwriting a tag or publishing unrelated work. If the correct release is already live, verify its contents and finish there.

## Local verification

Run `python scripts/set_release_version.py --check` and `python -m unittest discover -s scripts -p 'test_*.py'`. The tests use disposable local Git repositories and simulate GitHub publication, including a failure after the push. See [the test guide](tests_core/README.md) for the full validation matrix.
