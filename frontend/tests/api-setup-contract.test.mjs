import test from 'node:test';
import assert from 'node:assert/strict';
import { apiSetupRequest, projectApiSetup, projectSetupProvider, setupCapability } from '../src/lib/server/api-setup.ts';
import { configurationValues, filterProviders } from '../src/lib/provider-setup.ts';

const workspaceId = '11111111-1111-4111-8111-111111111111';
function entry(id = 'openai', changes = {}) {
  const variable = id.toUpperCase().replaceAll('-', '_') + '_API_KEY';
  return { id, label: id, configured: false, status: 'missing', source: null, editable: true,
    credentialConfigured: false, credentialEditable: true, configurationEditable: true,
    environmentVariable: variable, access: 'api', adapter: 'openai', operations: ['chat'],
    docsUrl: 'https://provider.example/docs', notes: 'Account eligibility must be checked.',
    authType: 'api_key', credentialLabel: 'API key', configuration: {}, routes: [],
    modelDiscoverySupported: true, reasoningSupported: true,
    configurationSchema: [{ name: 'api_key', kind: 'string', description: 'Provider credential',
      required: true, secret: true, encrypted: true, environment_variable: variable,
      secret_reference: 'secret://providers/' + id, default: null, choices: [] }], ...changes };
}
function sample(providers = ['openai', 'anthropic', 'gemini', 'xai', 'evolink'].map(id => entry(id))) {
  return { schema: 'potbot-api-setup/v1', scope: 'operator_credential_profile', profile: 'default',
    storage: 'native_os_credential_vault', secretsExposed: false, providers };
}
function publicField(name, kind = 'string', required = true) {
  return { name, kind, description: name, required, secret: false, encrypted: false,
    environment_variable: null, secret_reference: null, default: null, choices: [] };
}

test('catalogue projects a dynamic provider inventory without raw secrets or vault references', () => {
  const providers = Array.from({ length: 135 }, (_, index) => entry('provider-' + index));
  providers[0].privateKey = 'never-return-this-secret';
  const projected = projectApiSetup(sample(providers), workspaceId);
  assert.equal(projected?.providers.length, 135);
  assert.equal(projected?.workspaceId, workspaceId);
  assert.doesNotMatch(JSON.stringify(projected), /never-return-this-secret|secret:\/\/providers/);
});

test('status projection rejects duplicate identities, fake storage, and mismatched workspace', () => {
  assert.equal(projectApiSetup(sample([entry(), entry()]), workspaceId), null);
  assert.equal(projectApiSetup({ ...sample(), storage: 'insecure_file' }, workspaceId), null);
  assert.equal(projectApiSetup({ ...sample(), workspaceId: 'another-workspace' }, workspaceId), null);
});

test('provider IDs are syntax bounded while backend catalogue remains the authority', () => {
  assert.equal(projectSetupProvider(entry('new-official-provider'))?.id, 'new-official-provider');
  for (const id of ['../openai', 'openai\n', '', 'a'.repeat(101)])
    assert.equal(projectSetupProvider(entry(id)), null);
  assert.equal(projectSetupProvider({ ...entry(), environmentVariable: 'OTHER_CREDENTIAL' }), null);
  assert.equal(projectSetupProvider({ ...entry(), source: 'secret' }), null);
});

test('secret configuration values, literal secret defaults and unsafe official links fail closed', () => {
  const credential = entry();
  assert.equal(projectSetupProvider({ ...credential, configuration: { api_key: 'leaked' } }), null);
  const field = { ...credential.configurationSchema[0], default: 'leaked' };
  assert.equal(projectSetupProvider({ ...credential, configurationSchema: [field] }), null);
  for (const docsUrl of ['javascript:alert(1)', 'https://user:password@provider.example/', 'http://provider.example/'])
    assert.equal(projectSetupProvider({ ...credential, docsUrl }), null);
});

test('schema preserves typed options and route-specific OAuth entitlement labels', () => {
  const oauth = entry('meshy-mcp', { access: 'mcp', adapter: 'mcp', operations: ['tool_call'],
    authType: 'access_token', credentialLabel: 'OAuth access token', modelDiscoverySupported: false,
    reasoningSupported: false, routes: [{ id: 'meshy-free', label: 'Meshy Free Studio', access: 'mcp',
      entitlement: 'Eligible Studio account credits', constraints: 'Download limits apply.', link: 'https://provider.example/free' }] });
  const result = projectSetupProvider(oauth);
  assert.equal(result.authType, 'access_token');
  assert.equal(result.modelDiscoverySupported, false);
  assert.equal(result.routes[0].entitlement, 'Eligible Studio account credits');
  assert.equal(filterProviders([result], 'download', 'mcp').length, 1);
  assert.equal(filterProviders([result], '', 'api').length, 0);
});

test('configuration submissions preserve omitted secrets and respect independently editable options', () => {
  const provider = entry('cloudflare', { configured: true, credentialConfigured: true });
  provider.configurationSchema.push(publicField('account_id'));
  provider.configuration.account_id = 'current-account';
  assert.deepEqual(configurationValues(provider, { account_id: 'new-account', api_key: '' }), { account_id: 'new-account' });
  assert.deepEqual(configurationValues({ ...provider, credentialEditable: false }, { api_key: 'ignored', account_id: 'new-account' }), { account_id: 'new-account' });
  assert.deepEqual(configurationValues({ ...provider, configurationEditable: false }, { api_key: 'replacement', account_id: 'ignored' }), { api_key: 'replacement' });
  assert.throws(() => configurationValues(provider, { account_id: '' }), /required/);
  assert.throws(() => configurationValues(provider, { api_key: 'contains space' }), /credential/);
  assert.throws(() => configurationValues(entry(), {}), /API key/i);
});

test('optional local endpoint configuration does not invent a required credential', () => {
  const provider = entry('ollama-local', { authType: 'optional', configurationSchema: [
    { ...entry().configurationSchema[0], required: false }, publicField('endpoint_url', 'url') ] });
  assert.deepEqual(configurationValues(provider, { endpoint_url: 'http://127.0.0.1:11434' }), { endpoint_url: 'http://127.0.0.1:11434' });
});

test('server-side setup capability validation rejects unsafe values', () => {
  assert.equal(setupCapability({ POTBOT_UI_SETUP_TOKEN: 'private-' + 'x'.repeat(50) }), 'private-' + 'x'.repeat(50));
  for (const key of ['', 'short', 'line\nbreak', 'unsafe key', 'x'.repeat(4097)])
    assert.equal(setupCapability({ POTBOT_UI_SETUP_TOKEN: key }), null);
});

function provision(t) {
  const origin = 'http://127.0.0.1:3100';
  const env = { POTBOT_UI_PUBLIC_ORIGIN: origin, POTBOT_UI_COOKIE_SECRET: 's'.repeat(64),
    POTBOT_UI_BACKEND_URL: 'http://127.0.0.1:8765', POTBOT_UI_BACKEND_TOKEN: 'fixture-access',
    POTBOT_UI_WORKSPACE_ID: workspaceId, POTBOT_UI_SETUP_TOKEN: 't'.repeat(64), POTBOT_UI_WORKSPACES_JSON: '' };
  const saved = Object.fromEntries(Object.keys(env).map(key => [key, process.env[key]]));
  Object.assign(process.env, env);
  t.after(() => { for (const key of Object.keys(env)) {
    if (saved[key] === undefined) delete process.env[key]; else process.env[key] = saved[key];
  } });
  return { origin, env };
}

test('setup bridge uses canonical origin and never exposes backend denial details', async t => {
  const { origin, env } = provision(t);
  let denied = true;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url, 'http://127.0.0.1:8765/v1/ui/setup/apis');
    assert.equal(init.headers.Origin, origin);
    assert.equal(init.headers['X-Potbot-Setup-Token'], env.POTBOT_UI_SETUP_TOKEN);
    return denied ? Response.json({ error: 'private fixture diagnostic' }, { status: 404 }) : Response.json(sample());
  });
  const request = () => new Request('http://localhost:3100/api/ui/setup/apis', { headers: { 'X-Potbot-Workspace': workspaceId } });
  const failure = await apiSetupRequest(request(), 'GET');
  assert.equal(failure.status, 403);
  assert.doesNotMatch(await failure.text(), /private fixture diagnostic/);
  denied = false;
  const success = await apiSetupRequest(request(), 'GET');
  assert.equal(success.status, 200);
  assert.equal((await success.json()).providers.length, 5);
});

test('setup bridge forwards schema values and never reflects credential values', async t => {
  const { origin } = provision(t);
  let calls = 0;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls++;
    assert.equal(url, 'http://127.0.0.1:8765/v1/ui/setup/apis/cloudflare');
    assert.deepEqual(JSON.parse(init.body), { values: { account_id: 'account', api_key: 'private-token' }, confirm: true, replace: false });
    const provider = entry('cloudflare', { configured: true, credentialConfigured: true, configuration: { account_id: 'account' } });
    provider.configurationSchema.push(publicField('account_id'));
    return Response.json({ ...provider, api_key: 'private-token' });
  });
  const request = new Request(origin + '/api/ui/setup/apis/cloudflare', { method: 'PUT',
    headers: { Origin: origin, 'X-Potbot-Workspace': workspaceId, 'Content-Type': 'application/json' },
    body: JSON.stringify({ values: { account_id: 'account', api_key: 'private-token' }, confirm: true, replace: false }) });
  const response = await apiSetupRequest(request, 'PUT', 'cloudflare');
  assert.equal(response.status, 200);
  assert.doesNotMatch(await response.text(), /private-token/);
  assert.equal(calls, 1);
});
