# Arc to Dia agent guide

Adapted from the [OpenBlade agent guide](https://github.com/OpenBladeProject/openblade-core/blob/main/AGENTS.md)
and its [versioning rules](https://github.com/OpenBladeProject/openblade-core/blob/main/VERSIONING.md)
for this macOS migration utility.

## Working approach

- Inspect Git status, the affected code and existing tests first. Use the Trail
  graph for orientation when the repository has one. Keep changes small and
  preserve unrelated work, artifacts and worktrees.
- Use a dedicated Git worktree based on main for edits, builds and tests. Keep
  the primary checkout for inspection and fast-forwarding landed work.
- Split independent review or investigation when useful. Give each worker a
  bounded scope and keep overlapping edits with one owner. Check findings
  against the code and reuse evidence from the same revision.
- Reuse authorization within its scope. A request to change or test the code
  does not authorize a live migration, Keychain access, or closing browsers.

## Migration safety

- Keep Arc read-only. Keep the CLI and SwiftUI assistant on the shared Python
  migration path. Preserve preview, confirmation, Sync guidance and backups.
- Stage writes before switching profiles. Stop on uncertain database conversion
  or browser state. Test interruption and recovery at each affected boundary.
  Report incomplete restoration and where to find the backup.
- Use temporary profiles and synthetic secrets. Keep real browser data, tokens,
  personal paths, local runtimes and build output out of Git and logs.
- Distinguish source inspection, fixture results and live browser verification.
  Report the architectures and migration paths actually exercised.

## Changes and reviews

- Use existing issue tracking when available. Prefer focused pull requests
  unless the user specifies direct publication. Describe version impact, the
  exact version change and the reason. Seek independent review of the final
  product diff by a different model before merging. Recheck material fixes.
- Fix shared behavior in its authoritative layer and add focused regression
  tests. Use native macOS controls and accessible labels. Inspect changed
  screens when possible. Write concise UI text and documentation for browser
  users. Explain data loss, recovery steps and prerequisites where they matter.
- Keep the README and changelog aligned with user-visible changes. Record
  changes under Unreleased, link implementing PRs when available, credit outside
  contributors, and move entries to a dated section when publishing.
- Prefer authenticated gh for GitHub operations. Verify remote commits, tags
  and published assets. Fast-forward the clean primary checkout after landing.
  Remove only clean task worktrees and branches whose commits are preserved.

## Versioning and commits

Use purpose branches such as `feat/`, `fix/`, `docs/`, `chore/` or `refactor/`.
Commit coherent slices separately. Preserve LF endings and run
`git diff --check`, including the staged diff.

Use Conventional Commits with a lowercase imperative summary, no trailing
period and a subject of at most 72 characters where practical. Use
`type(optional-scope): imperative summary`. Valid types are feat, fix, perf,
refactor, docs, test, build, ci, chore and revert. Choose a real component as
the scope. Put motivation and risks in the body. Reserve the BREAKING CHANGE
footer for breaking changes.

Use SemVer. Keep the bundle version in `Arc2Dia.command` aligned with the
release tag and increment the build number for each release. Prepare releases
with `chore(release): prepare vX.Y.Z`.

## Verification

Run the focused tests, then `python3 -B -m unittest -v` with the project
dependencies installed. Check shell syntax and build the affected app.
For releases, build from the tagged commit with `./Arc2Dia.command --release`.
Unpack the ZIP in a fresh location and check its signature, native slices,
bundled runtime and offline startup. Verify the published checksum and tag.
Never infer Intel runtime success from an Apple silicon test.
