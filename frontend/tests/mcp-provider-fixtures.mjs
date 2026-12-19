import { scope } from './mcp-discovery-fixtures.mjs';

export const availableProvider = {
  id: 'future-mcp', name: 'Future OAuth MCP', source: 'flowproviders', transport: 'streamable_http',
  endpoint: 'https://mcp.example/exact/v2/mcp', docsUrl: 'https://docs.example/mcp', notes: 'Uses the selected account plan.',
  configurationSchema: [{ name: 'api_key', kind: 'string', description: 'Provider API credential', required: true, secret: true, encrypted: true,
    environment_variable: 'FUTURE_MCP_ACCESS_TOKEN', secret_reference: 'secret://providers/future-mcp', default: null, choices: [] }],
  executable: false,
};
export const availableProviders = { ...scope, providers: [availableProvider] };
