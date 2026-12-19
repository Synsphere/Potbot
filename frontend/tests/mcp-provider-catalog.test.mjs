import test from 'node:test';
import assert from 'node:assert/strict';
import { projectAvailableMcpProvider, projectAvailableMcpProviders } from '../src/lib/mcp-discovery.ts';
import { workspaceId, principalId, other } from './mcp-discovery-fixtures.mjs';
import { availableProvider as provider, availableProviders as catalog } from './mcp-provider-fixtures.mjs';

test('available MCP profiles preserve exact endpoints and expose only public credential schemas', () => {
  assert.deepEqual(projectAvailableMcpProvider({ ...provider, apiKey: 'PRIVATE', installed: true, tools: ['invented'], configurationSchema: provider.configurationSchema.map(field => ({ ...field, value: 'PRIVATE' })) }), provider);
  assert.deepEqual(projectAvailableMcpProviders({ ...catalog, setupToken: 'PRIVATE' }, workspaceId, principalId), catalog);
  assert.deepEqual(projectAvailableMcpProviders({ ...catalog, providers: [] }, workspaceId, principalId), { ...catalog, providers: [] });
  assert.equal(projectAvailableMcpProviders(catalog, other, principalId), null);
  assert.equal(projectAvailableMcpProviders(catalog, workspaceId, other), null);
  assert.equal(projectAvailableMcpProviders({ ...catalog, providers: [provider, provider] }, workspaceId), null);
});

test('available profiles cannot become authority or a caller-supplied endpoint', () => {
  for (const patch of [{ executable: true }, { source: 'user' }, { id: '../escape' }, { transport: 'stdio' }, { endpoint: 'http://mcp.example/mcp' },
    { endpoint: 'https://user:PRIVATE@mcp.example/mcp' }, { endpoint: 'https://mcp.example/mcp?token=PRIVATE' }, { endpoint: 'https://mcp.example/mcp#PRIVATE' },
    { endpoint: 'https://mcp.example:8443/mcp' }, { docsUrl: 'javascript:alert(1)' }, { configurationSchema: undefined }]) {
    assert.equal(projectAvailableMcpProvider({ ...provider, ...patch }), null);
  }
  for (const patch of [{ encrypted: false }, { default: 'PRIVATE' }, { secret_reference: 'secret://providers/another-mcp' }, { secret_reference: null },
    { environment_variable: '$(secret)' }, { choices: ['duplicate', 'duplicate'] }]) {
    assert.equal(projectAvailableMcpProvider({ ...provider, configurationSchema: [{ ...provider.configurationSchema[0], ...patch }] }), null);
  }
  assert.equal(projectAvailableMcpProvider({ ...provider, configurationSchema: [...provider.configurationSchema, ...provider.configurationSchema] }), null);
});
