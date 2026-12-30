# Releasing Firmhand

## Release blockers

The [PyPI workflow](../.github/workflows/release.yml) publishes the Python wheel and source distribution from
`mlld-lang/firmhand`. A successful local build does not establish a release channel. Before tagging:

- Confirm repository ownership, package name availability and PyPI trusted publishing settings.
- Verify the separate [mlld installation](../README.md#running) on macOS and Linux. The wheel includes the agent
  project, not the mlld executable. A passing `--version` check does not exercise mlld.

## Required checks

The release runs [the shared CI workflow](../.github/workflows/ci.yml) on the tagged commit. The `pypi` job
uses `needs: checks`, so a failed or cancelled check prevents publication. It cannot reuse a green result from
another commit on `main` or take the documentation-only shortcut.

[CI](ci.md) checks lint, JavaScript and workflow syntax, CI contracts, documentation assets, package builds,
installation and Python 3.9 runtime imports. The core and browser suites run on Linux and macOS with the pinned
mlld and fake model providers. The optional nightly live check is not a release gate.

## Platform targets

The CLI and browser interface support macOS and Linux, including Linux under WSL2. Native Windows is not supported.

## Before publishing

1. Resolve the [release blockers](#release-blockers) and review licensing and attribution.
2. Review the diff, update the changelog and match `__version__` in `src/firmhand/__init__.py` to `VERSION` in
   `src/firmhand/runtime/agent.py`.
3. Configure the PyPI trusted publisher for `release.yml` and the `pypi` environment. In GitHub, restrict release-tag
   creation and configure any required environment reviewers. The workflow files do not create these settings.
4. Push the matching `vX.Y.Z` tag only when publication is intended. After the shared checks, the workflow verifies
   the tag against the package version, builds with `uv build` and publishes with `uv publish`.
