/** Value-blind projections of the backend's FlowProviders catalogue. */
export type ConfigurationField = {
  name: string; kind: "string" | "url" | "choice"; description: string;
  required: boolean; secret: boolean; encrypted: boolean;
  environment_variable: string | null; default: string | null; choices: string[];
};
export type AccessRoute = {
  id: string; label: string; access: string; entitlement: string; constraints: string; link: string;
};
export type ProviderSetup = {
  id: string; label: string; configured: boolean; status: string;
  source: "native_vault" | "environment" | null; editable: boolean;
  environmentVariable: string | null; credentialConfigured: boolean; credentialEditable: boolean; configurationEditable: boolean;
  access: string; adapter: string; operations: string[]; docsUrl: string | null; notes: string;
  authType: "api_key" | "access_token" | "optional" | "none"; credentialLabel: string;
  configurationSchema: ConfigurationField[]; configuration: Record<string, string>; routes: AccessRoute[];
  modelDiscoverySupported: boolean; reasoningSupported: boolean;
};
export type ApiSetup = {
  schema: "potbot-api-setup/v1"; workspaceId: string; scope: "operator_credential_profile";
  storage: "native_os_credential_vault"; profile: string; secretsExposed: false; providers: ProviderSetup[];
};

export const PROVIDER_ID = /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/;
const FIELD_NAME = /^[a-z][a-z0-9_]*$/;
const STATES = ["configured", "missing", "invalid_environment", "invalid_vault", "vault_unavailable",
  "configuration_required", "invalid_configuration", "ready", "external", "unavailable", "retired"] as const;

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw Error("object");
  return value as Record<string, unknown>;
}
function text(value: unknown, maximum = 4096, empty = false): string {
  if (typeof value !== "string" || (!empty && !value.length) || value.length > maximum || /[\x00-\x1f\x7f]/.test(value)) throw Error("text");
  return value;
}
function flag(value: unknown): boolean { if (typeof value !== "boolean") throw Error("boolean"); return value; }
function choice<T extends string>(value: unknown, choices: readonly T[]): T {
  if (typeof value !== "string" || !choices.includes(value as T)) throw Error("choice");
  return value as T;
}
function list<T>(value: unknown, maximum: number, project: (item: unknown) => T): T[] {
  if (!Array.isArray(value) || value.length > maximum) throw Error("list");
  return value.map(project);
}
function unique<T>(items: T[], key: (item: T) => string): T[] {
  if (new Set(items.map(key)).size !== items.length) throw Error("duplicate");
  return items;
}
function environment(value: unknown): string | null {
  if (value === null) return null;
  const name = text(value, 120);
  if (!/^[A-Z][A-Z0-9_]*$/.test(name)) throw Error("environment");
  return name;
}
function publicLink(value: unknown): string {
  const link = text(value, 2048), url = new URL(link);
  if (url.protocol !== "https:" || url.username || url.password) throw Error("link");
  return link;
}
export function validProviderId(value: unknown): value is string {
  return typeof value === "string" && value.length <= 100 && PROVIDER_ID.test(value);
}
function field(value: unknown): ConfigurationField {
  const raw = object(value), name = text(raw.name, 80), secret = flag(raw.secret), encrypted = flag(raw.encrypted);
  if (!FIELD_NAME.test(name) || secret && (!encrypted || raw.default !== null)) throw Error("field");
  const kind = choice(raw.kind, ["string", "url", "choice"]), choices = unique(list(raw.choices, 100, item => text(item, 256)), item => item);
  const fallback = raw.default === null ? null : text(raw.default, 4096, true);
  if (kind === "choice" && (!choices.length || fallback !== null && !choices.includes(fallback))) throw Error("choices");
  return { name, kind, description: text(raw.description, 1024), required: flag(raw.required), secret, encrypted,
    environment_variable: environment(raw.environment_variable), default: fallback, choices };
}

/** Discard unknown properties, secret references and all undeclared stored values. */
export function projectSetupProvider(value: unknown): ProviderSetup | null {
  try {
    const p = object(value);
    if (!validProviderId(p.id)) throw Error("provider");
    const fields = unique(list(p.configurationSchema, 32, field), item => item.name);
    const configured: Record<string, string> = {};
    for (const [name, value] of Object.entries(object(p.configuration))) {
      const declared = fields.find(item => item.name === name);
      if (!declared || declared.secret) throw Error("private configuration");
      const stored = text(value, 4096, true);
      if (declared.kind === "choice" && !declared.choices.includes(stored)) throw Error("choice");
      configured[name] = stored;
    }
    const variable = environment(p.environmentVariable);
    const credential = fields.find(item => item.name === "api_key");
    if (credential && (!credential.secret || credential.environment_variable !== variable)) throw Error("credential");
    const source = p.source === null ? null : choice(p.source, ["native_vault", "environment"]);
    const routes = unique(list(p.routes, 256, item => {
      const route = object(item);
      return { id: text(route.id, 160), label: text(route.label, 240), access: text(route.access, 80),
        entitlement: text(route.entitlement, 1024, true), constraints: text(route.constraints, 4096, true), link: publicLink(route.link) };
    }), item => item.id);
    return {
      id: p.id, label: text(p.label, 240), configured: flag(p.configured), status: choice(p.status, STATES),
      source, editable: flag(p.editable), environmentVariable: variable,
      credentialConfigured: flag(p.credentialConfigured), credentialEditable: flag(p.credentialEditable), configurationEditable: flag(p.configurationEditable),
      access: text(p.access, 80), adapter: text(p.adapter, 80), operations: unique(list(p.operations, 64, item => text(item, 80)), item => item),
      docsUrl: p.docsUrl === null ? null : publicLink(p.docsUrl), notes: text(p.notes, 4096, true),
      authType: choice(p.authType, ["api_key", "access_token", "optional", "none"]), credentialLabel: text(p.credentialLabel, 120),
      configurationSchema: fields, configuration: configured, routes,
      modelDiscoverySupported: flag(p.modelDiscoverySupported), reasoningSupported: flag(p.reasoningSupported),
    };
  } catch { return null; }
}

export function projectApiSetup(value: unknown, workspaceId: string): ApiSetup | null {
  try {
    const raw = object(value);
    if (raw.schema !== "potbot-api-setup/v1" || raw.scope !== "operator_credential_profile" ||
        raw.storage !== "native_os_credential_vault" || raw.secretsExposed !== false ||
        raw.workspaceId !== undefined && raw.workspaceId !== workspaceId) throw Error("scope");
    const providers = unique(list(raw.providers, 1024, item => {
      const result = projectSetupProvider(item); if (!result) throw Error("provider"); return result;
    }), item => item.id);
    if (!providers.length) throw Error("empty catalogue");
    return { schema: "potbot-api-setup/v1", workspaceId, scope: "operator_credential_profile",
      storage: "native_os_credential_vault", profile: text(raw.profile, 64), secretsExposed: false, providers };
  } catch { return null; }
}

export function fieldLabel(provider: ProviderSetup, field: ConfigurationField): string {
  return field.name === "api_key" ? provider.credentialLabel : field.name.replaceAll("_", " ").replace(/^./, value => value.toUpperCase());
}
export function filterProviders(providers: ProviderSetup[], query: string, access: string): ProviderSetup[] {
  const needle = query.trim().toLowerCase();
  return providers.filter(provider => (!access || provider.access === access) && (!needle ||
    [provider.id, provider.label, provider.access, provider.notes, ...provider.operations,
      ...provider.routes.flatMap(route => [route.label, route.entitlement, route.constraints])].join(" ").toLowerCase().includes(needle)));
}
/** Empty secret inputs preserve existing credentials; only declared fields can be submitted. */
export function configurationValues(provider: ProviderSetup, draft: Record<string, string>): Record<string, string> {
  const values: Record<string, string> = {};
  for (const field of provider.configurationSchema) {
    if (field.secret && !provider.credentialEditable) continue;
    if (!field.secret && !provider.configurationEditable) continue;
    const value = draft[field.name] ?? (field.secret ? "" : provider.configuration[field.name] ?? field.default ?? "");
    if (field.secret && !value) continue;
    if (field.secret && !/^[!-~]{1,4096}$/.test(value)) throw Error("Enter a credential containing 1–4096 visible ASCII characters.");
    if (!field.secret && field.required && !value) throw Error(`${fieldLabel(provider, field)} is required.`);
    if (value.length > 4096 || /[\x00-\x1f\x7f]/.test(value)) throw Error(`${fieldLabel(provider, field)} has an invalid value.`);
    if (field.kind === "choice" && !field.choices.includes(value)) throw Error(`Choose a value for ${fieldLabel(provider, field)}.`);
    values[field.name] = value;
  }
  if (provider.configurationSchema.some(field => field.secret && field.required) &&
      !provider.credentialConfigured && !values.api_key) throw Error(`Enter ${provider.credentialLabel.toLowerCase()}.`);
  return values;
}
