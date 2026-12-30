"""Conservative change routing, parallel shard execution, and the single required CI result. Standard library only."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import time


CHECKS = ('scope', 'quality', 'mlld', 'core', 'browser', 'runtime-python39', 'install-script')


def documentation(path):
    p = PurePosixPath(path)
    if len(p.parts) == 1:
        return p.name in {'LICENSE', 'CHANGELOG.md', 'CONTRIBUTING.md', 'CODE_OF_CONDUCT.md', 'SECURITY.md'} or (
            p.name.startswith('README') and p.suffix == '.md')
    return p.parts[0] == 'docs' and p.suffix.lower() in {'.md', '.png', '.jpg', '.jpeg', '.svg', '.webp', '.gif'}


def full_checks(event_name, ref, workflow, event, changed):
    # Reusable release checks must validate the release ref even when its last change was documentation.
    if workflow != 'CI' or event_name not in {'push', 'pull_request'}:
        return True
    if event_name == 'push' and ref != 'refs/heads/main':
        return True
    if event_name == 'pull_request':
        base = event.get('pull_request', {}).get('base', {}).get('sha')
    else:
        base = event.get('before')
    if not isinstance(base, str) or not re.fullmatch(r'[0-9a-f]{40}', base) or base == '0' * 40:
        return True
    try:
        paths = changed(base)
    except (OSError, subprocess.CalledProcessError):
        return True
    return not paths or not all(documentation(path) for path in paths)


def failures(needs):
    errors = []
    if set(needs) != set(CHECKS):
        errors.append('Missing or unexpected check results')
    scope = needs.get('scope', {})
    full = scope.get('outputs', {}).get('full')
    if full not in {'true', 'false'}:
        errors.append('Change scope was not determined')
    for name in CHECKS:
        result = needs.get(name, {}).get('result', 'missing')
        allowed = {'success', 'skipped'} if full == 'false' and name not in {'scope', 'quality'} else {'success'}
        if result not in allowed:
            errors.append(f'{name}: {result}')
    return errors


def changed_files(base):
    # No rename detection: moving source code into docs is still a source-code deletion, not a docs-only change.
    output = subprocess.check_output(
        ['git', 'diff', '--name-only', '--no-renames', '-z', base, 'HEAD', '--'], stderr=subprocess.DEVNULL)
    return [os.fsdecode(path) for path in output.split(b'\0') if path]


def prepare_chrome(binary, platform, temporary):
    binary = Path(binary).resolve(strict=True)
    if platform != 'macOS':
        return binary
    if binary.parent.name != 'MacOS' or binary.parent.parent.name != 'Contents':
        raise ValueError('Chrome must be inside Contents/MacOS on macOS')
    bundle = binary.parents[2]
    if bundle.suffix == '.app':
        return binary
    # setup-chrome flattens the bundle; Chrome's renderer requires a real .app parent on macOS.
    target = Path(temporary) / 'Chrome for Testing.app'
    shutil.copytree(bundle, target, symlinks=True)
    return target / binary.relative_to(bundle)


def run_parallel(shards, command, group=(1, 1)):
    if shards < 1 or not command:
        raise ValueError('parallel requires shards >= 1 and a command')

    number, count = group
    if not 1 <= number <= count:
        raise ValueError('parallel requires 1 <= group number <= group count')
    total = shards * count
    first = (number - 1) * shards + 1

    def run_one(index):
        cmd = [arg.replace('{shard}', str(index)) for arg in command]
        for arg in cmd:
            if arg.startswith('--junitxml='):
                Path(arg.split('=', 1)[1]).parent.mkdir(parents=True, exist_ok=True)
        cmd.append(f'--shard={index}/{total}')
        # A stalled worker may never exit. Surface progress and faulthandler traces while it is alive.
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as proc:
            for line in proc.stdout:
                print(f'[{index}/{total}] {line.rstrip()}', flush=True)
            return proc.wait()

    started = time.monotonic()
    print(f'Starting {shards} parallel shards', flush=True)
    failed = False
    with ThreadPoolExecutor(max_workers=shards) as pool:
        running = {pool.submit(run_one, i): i for i in range(first, first + shards)}
        while running:
            done, _ = wait(running, timeout=30, return_when=FIRST_COMPLETED)
            for future in done:
                index = running.pop(future)
                code = future.result()
                print(f'=== Shard {index}/{total} (exit {code}) ===')
                failed = failed or code != 0
            elapsed = int(time.monotonic() - started)
            remaining = ', '.join(map(str, running.values())) or 'none'
            print(f'[{elapsed}s] {shards - len(running)}/{shards} finished; running: {remaining}', flush=True)
    return int(failed)


def parse_parallel_args(argv):
    parser = argparse.ArgumentParser(prog='ci.py parallel', allow_abbrev=False)
    parser.add_argument('--shards', type=int, required=True)
    parser.add_argument('--group', type=int, nargs=2, metavar=('INDEX', 'COUNT'), default=(1, 1))
    if '--' not in argv:
        parser.error('expected -- followed by a command')
    split = argv.index('--')
    args = parser.parse_args(argv[:split])
    return args.shards, argv[split + 1:], args.group


def main():
    if sys.argv[1:2] == ['parallel']:
        return run_parallel(*parse_parallel_args(sys.argv[2:]))
    if sys.argv[1:] == ['chrome']:
        binary = prepare_chrome(os.environ['CHROME_BINARY'], os.environ['RUNNER_OS'], os.environ['RUNNER_TEMP'])
        with open(os.environ['GITHUB_ENV'], 'a') as output:
            output.write(f'FIRMHAND_CHROME={binary}\n')
        print(f'Test browser: {binary}')
        return 0
    if sys.argv[1:] == ['scope']:
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        event_name, workflow = os.environ['GITHUB_EVENT_NAME'], os.environ['GITHUB_WORKFLOW']
        full = full_checks(event_name, os.environ['GITHUB_REF'], workflow, event, changed_files)
        # Core and browser wait for the entire interpreter matrix, including any queued macOS runner.
        platforms = ['ubuntu-latest']
        if event_name != 'pull_request' or workflow != 'CI':
            platforms.append('macos-latest')
        # Keep the limited macOS pool at one runner per Python version.
        core = []
        for platform in platforms:
            groups = 3 if platform == 'ubuntu-latest' else 1
            for number in range(1, groups + 1):
                core.append(dict(os=platform, group=number, groups=groups))
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write(f'core={json.dumps(core)}\n')
            output.write(f'full={str(full).lower()}\n')
            output.write(f'platforms={json.dumps(platforms)}\n')
        print('Full checks required' if full else 'Documentation-only: quick checks are sufficient')
        return 0
    if sys.argv[1:] == ['result']:
        needs = json.loads(os.environ['CI_NEEDS'])
        errors = failures(needs)
        rows = ['## CI result', '', '| Check | Result |', '| --- | --- |']
        rows += [f"| {name} | {needs.get(name, {}).get('result', 'missing')} |" for name in CHECKS]
        if needs.get('scope', {}).get('outputs', {}).get('full') == 'false':
            rows += ['', 'Documentation-only change: platform and browser jobs are intentionally skipped.']
        rows += ['', *(errors or ['All required checks passed.'])]
        summary = '\n'.join(rows) + '\n'
        print(summary)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
                output.write(summary)
        return int(bool(errors))
    raise SystemExit('Usage: ci.py scope|result|chrome|parallel')


if __name__ == '__main__':
    sys.exit(main())
