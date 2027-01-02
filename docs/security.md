# Security model

**Firmhand can change files and run commands without asking for approval.** The model acts through mlld
scripts. Stopping a turn does not undo a write, a network request or a Git push. After an interruption,
inspect the workspace before retrying. Browser snapshots are not backups.

For an untrusted repository or unattended work, run the **whole application** in a container or VM. Mount only
what the task needs, use separate credentials and restrict network access. Review changes, including Git hooks
and configuration, before running anything on your host.

## What runs where

- **Terminal, `--chat` and `-p`:** the Python host runs model scripts in a separate mlld process with the
  workspace box enabled and a [limited set of environment variables](../src/firmhand/runtime/shellenv.py).
  The host keeps provider credentials out of that process. Environment filtering does not prevent file access.
- **Browser and ACP:** model scripts run unboxed by default and can inherit your environment, including
  API keys. `shell_environment_policy` can filter variables, but unboxed commands can still use files, network
  access and credentials available to your OS account.
- **[Standalone launcher](../agent/README.md#standalone-workspace-execution):** `agent/direct.sh` defaults to
  `MLLD_BOX=on`. For `mlld-config.json` in the current directory or an ancestor, use `firmhand -p`. Standalone
  refuses those projects unless a [private owner](native-application.md#executable-contract-private) independently
  grants the matching root and the box is enabled.

The workspace box does not isolate Firmhand itself. Use a trusted installation and mlld executable. Local shell
shortcuts (`!` and `!!`) run with your own permissions. `!` shares the command and output with the model;
`!!` keeps them local. Git actions in the Workbench can use your credentials, hooks and signing configuration.

## Project trust and policy

Trusting a folder lets Firmhand include project instructions (`AGENTS.md` or `CLAUDE.md`) and skill metadata
in a new session. Declining does **not** prevent scripts from reading or changing files. Files, web pages and
tool results can contain misleading instructions that influence the model.

In an mlld project, the shared governor checks each proposed script against project policy history as a
potential write, even for a read-only task. Only an allow verdict permits execution. Project policy also applies
inside the script. A configured `pre_bash` hook can block the whole mlld script; it does not review each command
inside it. Treat hooks as executable code running with your permissions.

## Credentials and history

A browser preview contains only runtime-released entries. It is not a log tail or a replay stream. The runtime
may release some output without disclosing success, failure or timeout. Never retry just to recover status.

Firmhand redacts output marked `.secret` and withholds protected tool results from the model. **It does not scan
for credentials.** A key pasted into a prompt or script, or printed without a label, can reach logs, history or
the provider. Use the login commands rather than putting credentials in messages.

Keep `~/.firmhand` (or `$FIRMHAND_HOME`) private. It holds saved credentials, session tapes, logs and attachments.
Project policy tapes under `.llm/tapes/firmhand/` can also contain commands and output. Editing `transcript.json`
changes working context, not recorded history. Review exports before sharing them.

Check the destination before authorizing an account or provider change. For a terminal resume,
`--allow-account-change` permits sending existing context to the new destination for that invocation.

## Connected clients and services

- **Browser:** `firmhand web` listens on `127.0.0.1`. Its launch URL contains an access token. Anyone with that
  URL can control the running service. Don't share it or expose the port through a proxy.
- **ACP:** trust the client that starts `firmhand acp`. It can submit prompts and supply MCP servers.
  `session/request_permission` confirms a context transfer, not individual script executions.
- **MCP:** review servers in your configuration and those supplied by ACP clients. Local servers can run code
  as you. Remote servers receive the arguments sent to them. Results can become part of the conversation.
- **Other network requests:** the browser client can send public link hostnames to Google's favicon
  service. `firmhand models --sync` contacts the configured catalog.

Do not report vulnerabilities in public issues. See [SECURITY.md](../SECURITY.md).
