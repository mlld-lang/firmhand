// Optional command and passive-observer capabilities, only for the credential-free test owner.
import {dirname, join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {owner} from './project-host.mjs';

const agent = dirname(fileURLToPath(import.meta.url));
const env = process.env;

function configure(params) {
    params.payload.view = env.TEST_VIEW || 'redacted';
    if (env.TEST_COMMANDS === 'yes') params.filepath = join(agent, 'controlled-workspace.mld');
    if (env.TEST_WATCH === 'yes') params.hostModules['@firmhand/observer'] = {notify: ['instance']};
}

function observe(state, args, mlld) {
    const {id, cache} = state.binding;
    const payload = {recipient: {session: id, cache, role: 'owner'}, session: id, instance: args.instance};
    const script = `import { @notify } from ${JSON.stringify(join(agent, 'passive.mld'))}
=> @notify(@input.sdk.session, @input.sdk.instance)`;
    const params = {filePath: join(env.MLLD_FIRMHAND_SESSION, 'reader.mld'), script, payload, tape: false};
    mlld(['serve', 'live', '--stdio'], JSON.stringify({method: 'process', id: 1, params}) + '\n');
    return true;
}

owner(configure, observe);