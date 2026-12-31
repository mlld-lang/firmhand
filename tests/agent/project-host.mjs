// Test transport for one locked conversation. Only the parent sees this adapter or the grant file.
import {execFileSync} from 'node:child_process';
import {lstatSync, readFileSync, writeFileSync} from 'node:fs';
import {basename, dirname, join} from 'node:path';
import {isDeepStrictEqual as equal} from 'node:util';
import {fileURLToPath} from 'node:url';

const agent = dirname(fileURLToPath(import.meta.url));
const env = process.env;
const root = env.MLLD_FIRMHAND_ROOT;
const statePath = join(env.MLLD_FIRMHAND_TMP, 'owner.json');
const tool = 'harness:firmhand/mlld';
const input = readFileSync(0, 'utf8');
const frame = JSON.parse(input);
const [operation, sid, history, mode] = process.argv.slice(2);

function requireGrant(ok, error = 'Unexpected owner callback') {
    if (!ok) throw new Error(error);
}

function mlld(args, input) {
    return execFileSync(env.FIRMHAND_MLLD_BIN, args, {input, encoding: 'utf8', maxBuffer: 16 << 20});
}

function verifyScope(binding) {
    requireGrant(binding.workspace === root && binding.invocation === process.cwd() &&
        basename(env.MLLD_FIRMHAND_SESSION) === binding.id);
    // A new, nearer policy must not silently redirect an already authorized operation.
    let directory = process.cwd();
    while (directory !== root) {
        requireGrant(dirname(directory) !== directory &&
            !lstatSync(join(directory, 'mlld-config.json'), {throwIfNoEntry: false}));
        directory = dirname(directory);
    }
    requireGrant(lstatSync(join(root, 'mlld-config.json')).isFile());
}

function start() {
    const {payload, workspaceRun, hostModules} = frame.params;
    const {binding, meta} = payload;
    verifyScope(binding);
    requireGrant(payload.credential === 'none' && payload.id === sid && binding.id === sid &&
        binding.history === history && payload.directory === env.MLLD_FIRMHAND_SESSION &&
        binding.session === meta.mlld_session && binding.cache === meta.session_id &&
        workspaceRun.workspace === root && workspaceRun.invocationDirectory === process.cwd() &&
        equal(workspaceRun.host_session, {name: 'firmhand', host: 'firmhand', session: binding.session}));
    const phase = mode === 'new' ? 'initialize' : 'verify';
    const watch = env.TEST_WATCH === 'yes';
    if (watch) hostModules['@firmhand/observer'] = {notify: ['instance']};
    payload.commands = env.TEST_COMMANDS === 'yes';
    payload.view = env.TEST_VIEW || 'redacted';
    writeFileSync(statePath, JSON.stringify({binding, phase, watch, calls: [], tools: []}));
    console.log(JSON.stringify(frame));
}

function policy(state, verb, fields = {}) {
    const scope = {name: 'firmhand', host: 'firmhand', session: state.binding.session, basePath: root};
    const command = verb === 'check' ? ['check'] : ['tape', verb];
    const result = mlld([...command, '--lock-wait', '0', '--stdin', '--json'], JSON.stringify({...scope, ...fields}));
    return JSON.parse(result);
}

function write(state, verb, fields) {
    const opened = policy(state, 'open');
    requireGrant(opened.tape);
    let result, closed;
    try {
        if (verb) result = policy(state, verb, fields);
    } finally {
        closed = policy(state, 'close');
        requireGrant(closed.tape === opened.tape);
    }
    return result ?? {opened, closed};
}

function runs(state) {
    const checked = policy(state, 'verify');
    requireGrant(checked.verified === true && checked.files.length);
    return checked.files.map(file => `${file.runId}:${file.events}`);
}

function project(state, name, args) {
    const keys = ['check', 'record'].includes(name) ? ['binding', 'packet'] : ['binding'];
    requireGrant(equal(Object.keys(args).sort(), keys) && equal(args.binding, state.binding));
    const packet = args.packet;
    if (name === 'initialize' || name === 'verify') {
        requireGrant(state.phase === name);
        state.phase = 'ready';
        return name === 'initialize' ? write(state) : policy(state, 'verify');
    }
    if (name === 'witness') {
        requireGrant(state.phase === 'ready');
        return policy(state, 'verify');
    }
    if (name === 'check') {
        requireGrant(state.phase === 'attempt' && equal(Object.keys(packet).sort(), ['args', 'id']) &&
            equal(packet.args, state.args) && typeof packet.args.source === 'string' &&
            typeof packet.id === 'string' && packet.id && !state.tools.includes(packet.id));
        state.tools.push(packet.id);
        const result = write(state, 'check', {tool, toolUseId: packet.id, args: packet.args, labels: ['.op:tool:w']});
        requireGrant(result.toolUseId === packet.id && ['allow', 'deny', 'ask'].includes(result.verdict));
        state.phase = result.verdict === 'allow' ? 'record' : 'result';
        state.checked = runs(state);
        return {id: packet.id, verdict: result.verdict, check: result.check, checked: state.checked};
    }
    requireGrant(name === 'record' && state.phase === 'record' &&
        equal(Object.keys(packet).sort(), ['checked', 'id', 'status']) && packet.id === state.tools.at(-1) &&
        ['ok', 'withheld', 'error', 'timeout'].includes(packet.status) && equal(packet.checked, state.checked));
    const history = runs(state);
    requireGrant(state.checked.every(run => history.includes(run)), 'Project record failed: history changed');
    const fields = ['ok', 'withheld'].includes(packet.status)
        ? {value: {outcome: packet.status === 'ok' ? 'recorded' : 'withheld'}}
        : {outcome: 'failed', error: packet.status};
    const saved = write(state, 'record', {tool, toolUseId: packet.id, kind: 'tool_result', labels: [], ...fields});
    requireGrant(saved.event, 'Project record failed');
    state.phase = 'result';
    return {id: packet.id, saved: true};
}

function session(state, event) {
    requireGrant(state.phase === 'ready' || state.phase === 'result');
    if (event.function === 'save') {
        const records = JSON.parse(event.args.packet).records ?? [];
        const last = records.at(-1);
        if (last?.type === 'firmhand.attempt') {
            const call = records.at(-2);
            requireGrant(state.phase === 'ready' && call.kind === 'tool_call' &&
                call.toolUseId === last.data.call_id && last.data.session === state.binding.cache);
            state.attempt = last.data;
            state.args = call.args;
            state.phase = typeof call.args.source === 'string' ? 'attempt' : 'result';
        } else if (last?.type === 'firmhand.receipt') {
            requireGrant(state.phase === 'result' && equal(last.data, state.attempt));
            state.phase = 'ready';
            delete state.args;
            delete state.attempt;
        } else {
            requireGrant(state.phase === 'ready');
        }
    }
    return mlld(['--no-checkpoint', join(agent, 'session-store.mld')], input);
}

function observe(state, args) {
    requireGrant(state.watch && state.phase === 'ready' &&
        equal(Object.keys(args), ['instance']) && typeof args.instance === 'string');
    const {id, cache} = state.binding;
    const payload = {recipient: {session: id, cache, role: 'owner'}, session: id, instance: args.instance};
    const script = `import { @notify } from ${JSON.stringify(join(agent, 'passive.mld'))}
=> @notify(@input.sdk.session, @input.sdk.instance)`;
    const params = {filePath: join(env.MLLD_FIRMHAND_SESSION, 'reader.mld'), script, payload, tape: false};
    mlld(['serve', 'live', '--stdio'], JSON.stringify({method: 'process', id: 1, params}) + '\n');
    return true;
}

function callback(event) {
    const state = JSON.parse(readFileSync(statePath));
    const {requestId, callId, module, function: name, args} = event;
    requireGrant(event.type === 'host:call' && requestId === 1 && typeof callId === 'string' && callId &&
        !state.calls.includes(callId));
    verifyScope(state.binding);
    state.calls.push(callId);
    let output;
    if (module === '@firmhand/session') {
        output = session(state, event);
    } else {
        const watcher = module === '@firmhand/observer' && name === 'notify';
        requireGrant(watcher || module === '@firmhand/project');
        const value = watcher ? observe(state, args) : project(state, name, args);
        const params = {requestId, callId, value, labels: ['.untrusted']};
        output = 'reply\n' + JSON.stringify({method: 'host:result', id: 2, params});
    }
    writeFileSync(statePath, JSON.stringify(state));
    process.stdout.write(output);
}

if (operation === 'start') start();
else if (frame.event?.type === 'host:call') callback(frame.event);
else process.stdout.write(mlld(['--no-checkpoint', join(agent, 'session-store.mld')], input));
