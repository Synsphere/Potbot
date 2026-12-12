import test from 'node:test';
import assert from 'node:assert/strict';
import { apiSetupRequest, projectApiSetup, projectSetupProvider, setupCapability } from '../src/lib/server/api-setup.ts';

const labels = {openai:'OpenAI',anthropic:'Anthropic (Claude)',gemini:'Google Gemini',xai:'xAI (Grok)',evolink:'EvoLink'};
const vars = {openai:'OPENAI_API_KEY',anthropic:'ANTHROPIC_API_KEY',gemini:'GEMINI_API_KEY',xai:'XAI_API_KEY',evolink:'EVOLINK_API_KEY'};
function entry(id) { return { id,label:labels[id], configured:false,status:'missing',source:null,editable:true,environmentVariable:vars[id] }; }
function sample() { return {schema:'potbot-api-setup/v1',scope:'operator_credential_profile',profile:'default',storage:'native_os_credential_vault',secretsExposed:false,providers:Object.keys(labels).map(entry)}; }
const workspaceId = '11111111-1111-4111-8111-111111111111';

test('strict status projection permits exact five providers, never raw extra fields',()=>{
  const data = sample(); data.providers[0].privateKey = 'do-not-return';
  const projected = projectApiSetup(data,workspaceId);
  assert.equal(projected?.providers.length,5);
  assert.equal(JSON.stringify(projected).includes('do-not-return'),false);
  assert.equal(projected?.workspaceId,workspaceId);
});

test('status projection rejects duplicated/missing providers and fake storage',()=>{
  const data = sample(); data.providers[1]=data.providers[0];
  assert.equal(projectApiSetup(data,workspaceId),null);
  data.providers=Object.keys(labels).map(entry); data.storage='insecure_file';
  assert.equal(projectApiSetup(data,workspaceId),null);
});

test('provider projection refuses unknown provider ID and altered environment mapping',()=>{
  assert.equal(projectSetupProvider({...entry('openai'),id:'malicious'}),null);
  assert.equal(projectSetupProvider({...entry('openai'),environmentVariable:'POTBOT_API_SETUP_TOKEN'}),null);
  assert.equal(projectSetupProvider({...entry('openai'),source:'secret'}),null);
});

test('setup projects registered compatible identities without their endpoint or credentials', () => {
  const compatible = { ...entry('openai'), id: 'compatible-team', label: 'compatible-team',
    environmentVariable: 'POTBOT_COMPATIBLE_TEAM_API_KEY', base_url: 'https://private.example/v1', key: 'private-key' };
  const input = sample();
  input.providers.push(compatible);
  const projected = projectApiSetup(input, workspaceId);
  assert.equal(projected?.providers.length, 6);
  assert.equal(projected?.providers[5].id, compatible.id);
  assert.doesNotMatch(JSON.stringify(projected), /private/);
  assert.equal(projectSetupProvider({ ...compatible, id: 'compatible-team\n' }), null);
  input.providers[0] = { ...compatible, id: 'compatible-other', environmentVariable: 'POTBOT_COMPATIBLE_OTHER_API_KEY' };
  assert.equal(projectApiSetup(input, workspaceId), null);
});

test('server-side setup capability validation rejects unsafe values',()=>{
  assert.equal(setupCapability({POTBOT_UI_SETUP_TOKEN:'private-'+ 'x'.repeat(50)}),'private-'+ 'x'.repeat(50));
  for(const key of ['', 'short', 'line\nbreak', 'unsafe key', 'x'.repeat(4097)])
    assert.equal(setupCapability({POTBOT_UI_SETUP_TOKEN:key}),null);
});

test('setup bridge uses its canonical origin and never exposes backend denial details', async t => {
  const origin = 'http://127.0.0.1:3100';
  const env = { POTBOT_UI_PUBLIC_ORIGIN: origin, POTBOT_UI_COOKIE_SECRET: 's'.repeat(64),
    POTBOT_UI_BACKEND_URL: 'http://127.0.0.1:8765', POTBOT_UI_BACKEND_TOKEN: 'fixture-access',
    POTBOT_UI_WORKSPACE_ID: workspaceId, POTBOT_UI_SETUP_TOKEN: 't'.repeat(64),
    POTBOT_UI_WORKSPACES_JSON: '' };
  const saved = Object.fromEntries(Object.keys(env).map(key => [key, process.env[key]]));
  Object.assign(process.env, env);
  t.after(() => { for (const key of Object.keys(env)) {
    if (saved[key] === undefined) delete process.env[key]; else process.env[key] = saved[key];
  }});
  let denied = true, sent = 0;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    sent++;
    assert.equal(url, 'http://127.0.0.1:8765/v1/ui/setup/apis');
    assert.equal(init.headers.Origin, origin);
    assert.equal(init.headers['X-Potbot-Setup-Token'], env.POTBOT_UI_SETUP_TOKEN);
    return denied ? Response.json({ error: 'private fixture diagnostic' }, { status: 404 }) : Response.json(sample());
  });
  const request = () => new Request('http://localhost:3100/api/ui/setup/apis', {
    headers: { 'X-Potbot-Workspace': workspaceId },
  });
  const failure = await apiSetupRequest(request(), 'GET');
  assert.equal(failure.status, 403);
  const body = await failure.text();
  assert.match(body, /Restart managed Potbot/);
  assert.doesNotMatch(body, /private fixture diagnostic/);
  denied = false;
  const success = await apiSetupRequest(request(), 'GET');
  assert.equal(success.status, 200);
  assert.equal((await success.json()).providers.length, 5);
  assert.equal(sent, 2);
});
