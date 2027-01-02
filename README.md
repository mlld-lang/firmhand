# Firmhand

**A coding agent written in [mlld](https://github.com/mlld-lang/mlld), with one tool: mlld.**

The model writes mlld scripts to explore your project, edit files and run commands. It also controls its own
working context. You can steer a running task, inspect the scripts and results, and resume or fork a session.

Firmhand is an experimental fork of Microsoft's [Freehand](https://github.com/microsoft/FreeHand), under active
development. Freehand's published benchmark results are its own. Firmhand has not been benchmarked.

## Running

Use macOS or Linux (including WSL2), Python 3.10+ and [uv](https://docs.astral.sh/uv/).

**Install [mlld](https://github.com/mlld-lang/mlld) separately.** All clients require the build that merged
[mlld #772](https://github.com/mlld-lang/mlld/pull/772) (`8a57c28efc`) or later. Some earlier builds also report
2.2.0 but lack required features. Put `mlld` on `PATH` or set `FIRMHAND_MLLD_BIN` to its absolute path.

From a trusted checkout of this branch, run `sh install.sh` to install `firmhand` with `uv tool`.
To try it without installing, run `uv run firmhand` in the checkout instead.

### Choose a provider

Run `firmhand` for interactive setup, or choose **one** of these commands to set the default for new sessions:

```sh
firmhand login chatgpt --default     # sign in through your browser
firmhand login openai --default      # enter an OpenAI API key
firmhand login anthropic --default   # enter an Anthropic API key
```

The terminal won't silently switch from a ChatGPT subscription to API billing. See the
[provider guide](agent/README.md#providers) for compatible endpoints, local servers and GitHub Copilot.

**`firmhand --check`** checks local configuration and mlld without calling a model.
**`firmhand check`** makes live requests to your provider and can incur charges.

### Work on a project

Run Firmhand from the directory where you want it to work:

```sh
firmhand                              # interactive terminal; /help lists commands and keys
firmhand -p "Explain this repository"  # one headless task
firmhand -c                           # continue the latest session here
firmhand --sessions                   # list sessions for this directory
firmhand --resume SESSION_ID          # resume a specific session
firmhand sessions diagnostics ID      # inspect private provider rejections offline
```

## How it works

The terminal, headless CLI, browser, ACP and standalone clients use the same mlld loop and script governor.
A script can return permitted output with **status unavailable**. That is not an exit code. Each script starts
with fresh bindings. File changes persist. In the terminal, use `/tool` to inspect the latest script and its
result, or `/context` to see the current working transcript.

In a terminal conversation, `/btw QUESTION` asks the same model and account a separate, billed question, even
while a command runs. It sends up to eight recent dialogue messages (1,500 characters each), without tools,
images, private reasoning or pending input. The answer and usage appear separately, not in the main conversation.
`/btw cancel` stops just that question. The provider may still charge for work already done.

Editing `transcript.json` changes what the model sees next. It doesn't erase the session's recorded history.
Resuming a session reconstructs the conversation from its mlld tape without rerunning scripts. Forking creates
a separate conversation, not a copy of your workspace. A private legacy policy store or missing project
evidence cannot be resumed. Preserve the original and start a new session rather than resetting policy.

## Security

**Model scripts can change files without asking first.** The native terminal and headless CLI enable mlld's
workspace box and restrict the environment passed to scripts. Other clients can run scripts unboxed. The box
doesn't isolate the entire application. For untrusted projects, use a separate container or VM.

Trusting a folder lets Firmhand include project instructions and skills in the conversation. Declining doesn't
prevent scripts from running. Project policy can separately restrict execution.

Keep `~/.firmhand` (or `$FIRMHAND_HOME`) private. It holds settings, credentials and session history. In mlld
projects, policy tapes under `.llm/tapes/firmhand/` can also contain commands and output.

## Further reading

- [Agent guide](agent/README.md) — current commands, providers, session recovery and execution boundaries.
- [Standalone launcher](agent/README.md#standalone-workspace-execution) — experimental execution without Python.
  Use `firmhand -p` instead if the working directory or an ancestor contains `mlld-config.json`.
- [Security guide](docs/security.md) — browser access, local files and MCP servers.
- [Native application](docs/native-application.md) and [plugins](docs/plugins.md) — design proposals, not current APIs.
- [Native roadmap](docs/native-application-roadmap.md) and [board](https://github.com/orgs/mlld-lang/projects/1).

## Acknowledgments

Firmhand began as a fork of [Freehand](https://github.com/microsoft/FreeHand), developed by Microsoft.
Freehand's design gave us the starting point for Firmhand: a minimal harness, a single tool and a model that
manages its own context. We're grateful to the Freehand authors and contributors for sharing their work under
the MIT license.

Firmhand is independently maintained and is not affiliated with or endorsed by Microsoft.

## License

[MIT](LICENSE). The license preserves Microsoft's original copyright notice and credits Firmhand contributors
for their changes.
