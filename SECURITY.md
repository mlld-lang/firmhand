# Security

[Report a vulnerability privately](https://github.com/mlld-lang/firmhand/security/advisories/new) using GitHub's
**Report a vulnerability** form. Include the affected version, client, operating system and steps to reproduce
with synthetic data. Do not include credentials, session files, logs or private project contents.

**Do not post vulnerability details in public issues, pull requests or discussions.** Firmhand is an independent
fork of [Microsoft Freehand](https://github.com/microsoft/FreeHand). Microsoft's reporting process is for
vulnerabilities affecting its products, not for issues specific to this fork.

## What to report

See the [security model](docs/security.md) for the boundaries of each client. Examples of issues to report:

- A script can bypass an enabled workspace restriction or a project policy denial.
- Firmhand sends existing context to a changed account without the required authorization.
- An untrusted project supplies instructions or skills automatically, or opening a folder runs repository code.
- The web service accepts unauthorized access or requests from an untrusted origin.
- Firmhand exposes provider credentials in logs, exports or model input, or fails to withhold a protected result.

The model can run scripts without per-command approval. An allowed script can change files, and unboxed commands
can access resources available to your account. A folder trust decision controls automatic context loading, not
which files a script may read. When reporting an unexpected effect, identify the client and the restriction you
expected to prevent it.
