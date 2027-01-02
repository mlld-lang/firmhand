# Benchmark runs (Harbor)

`firmhand.integrations.harbor:FirmhandAgent` uploads the packaged standalone mlld agent. No Python or Firmhand
installation is needed in the task image. Put mlld (merged #772, `8a57c28efc` or newer) on its PATH, or pass
`--ak mlld_binary=/host/path/to/mlld` to upload an executable built for the **container's** OS, architecture and
libc. Harbor uploads one file: if `mlld` is a wrapper, supply the `mlld-cli` binary instead. The image needs
a POSIX shell, standard Unix utilities, `sha256sum` and `flock` (or Perl).

Use a Python 3.12+ virtual environment on the benchmark host. From the root of a trusted Firmhand checkout,
install this checkout alongside Harbor. Replace the example task directory and proxy URL with your own:

```bash
python -m pip install . harbor
harbor run -p tasks/example -a firmhand.integrations.harbor:FirmhandAgent -m gpt-6-astra \
  --ak reasoning_effort=high --ak api_base=http://proxy:8080/v1
```

For OpenAI Responses, `api_base` includes `/v1`. A custom benchmark proxy must be unkeyed. Only that proxy can
use plain HTTP on the benchmark network. Official endpoints use the provider key from the task environment.
Tools run in `/app` (override with `--ak workdir=...`). Standalone mode refuses workspaces with an ancestor
`mlld-config.json` rather than bypass the hosted project policy checks.

The trial's `harness/` directory contains `result.json`, `stderr.log` and `sessions/<id>/` with the native tape,
transcript and `.state/meta.json`. Harbor polls that metadata during execution and reads it again on exit.

If the mlld bridge reports `path must be shorter than SUN_LEN`, set `TMPDIR` to a short, writable private
directory in the environment that runs the launcher. The limit applies to the Unix socket path.

The adapter defaults to `mlld_box: off` inside the task image. Use an isolated task environment. For
comparability, the adapter also defaults to:

- one JSON response per request (no streaming) and no `prompt_cache_key`;
- no ChatGPT sign-in;
- flat prices for the cost in the model's status line ($10 / $1 / $50 per million input / cached input / output
  tokens), whatever the built-in price table says.

A benchmark session has no context window recorded, so the status line shows the context size without `/ <window>`.
