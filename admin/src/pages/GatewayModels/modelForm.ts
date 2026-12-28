import type { ModelCapabilityDefinition, ModelEntry, ModelRegistryDetailResponse } from '../../services/modelRegistry';

export interface BindingFormValue {
  _origCode?: string;
  code?: string;
  protocol?: string;
  upstreamModel?: string;
  apiSuffix?: string;
  apiVersion?: string;
  taskQuerySuffix?: string;
  defaultBinding?: boolean;
  enabled?: boolean;
  capabilityText?: string;
  presentationText?: string;
  fixedParametersText?: string;
  parameterMappingText?: string;
  mappingsText?: string;
}

export interface CapabilityFormValue {
  _origCode?: string;
  code?: string;
  label?: string;
  generateMode?: string;
  enabled?: boolean;
  defaultCapability?: boolean;
  evidenceStatus?: string;
  sourceUrlsText?: string;
  parametersText?: string;
  rulesText?: string;
  presentationText?: string;
  bindings?: BindingFormValue[];
}

export interface ModelFormValues {
  provider?: string;
  model_name?: string;
  route_key?: string;
  vendor?: string;
  display_name?: string;
  modality?: string;
  task?: string;
  harness_product?: string;
  availability?: string;
  priority?: number;
  status?: string;
  region?: string;
  version?: string;
  capabilitiesText?: string;
  priceText?: string;
  rateLimitText?: string;
  upstreamText?: string;
  capability_definitions?: CapabilityFormValue[];
}

export function toJsonText(value: unknown, fallback = '{}'): string {
  if (value === undefined || value === null) return fallback;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return fallback;
  }
}

export function parseJsonText<T>(text: unknown, fallback: T, label: string): T {
  const raw = String(text ?? '').trim();
  if (!raw) return fallback;
  try {
    return JSON.parse(raw) as T;
  } catch (error: any) {
    throw new Error(`${label} 不是合法 JSON：${error?.message ?? error}`);
  }
}

export function jsonFieldRule(kind: 'object' | 'array', label: string) {
  return {
    validator: async (_: unknown, value: unknown) => {
      const raw = String(value ?? '').trim();
      if (!raw) return;
      let parsed: unknown;
      try {
        parsed = JSON.parse(raw);
      } catch (error: any) {
        throw new Error(`${label} 不是合法 JSON：${error?.message ?? error}`);
      }
      if (kind === 'array' && !Array.isArray(parsed)) throw new Error(`${label} 必须是 JSON 数组`);
      if (kind === 'object' && (parsed === null || Array.isArray(parsed) || typeof parsed !== 'object')) {
        throw new Error(`${label} 必须是 JSON 对象`);
      }
    },
  };
}

export function newBindingForm(): BindingFormValue {
  return {
    code: 'default',
    protocol: 'openai-compatible-text',
    upstreamModel: '',
    apiSuffix: '/chat/completions',
    apiVersion: 'v1',
    taskQuerySuffix: '',
    defaultBinding: true,
    enabled: true,
    capabilityText: '{}',
    presentationText: '{}',
    fixedParametersText: '{}',
    parameterMappingText: '{}',
    mappingsText: '[]',
  };
}

export function newCapabilityForm(first: boolean): CapabilityFormValue {
  return {
    code: first ? 'chat' : '',
    label: first ? 'Chat' : '',
    generateMode: first ? 'chat' : undefined,
    enabled: true,
    defaultCapability: first,
    evidenceStatus: 'DECLARED',
    sourceUrlsText: '[]',
    parametersText: '[]',
    rulesText: '[]',
    presentationText: '{}',
    bindings: [newBindingForm()],
  };
}

export function buildCreateInitialValues(): ModelFormValues {
  return {
    provider: '',
    model_name: '',
    route_key: '',
    vendor: '',
    display_name: '',
    modality: 'text',
    task: 'chat',
    harness_product: 'tokenhub.text',
    availability: 'on_demand',
    priority: 0,
    status: 'active',
    region: 'global',
    version: 'v1',
    capabilitiesText: '{}',
    priceText: '{}',
    rateLimitText: '{}',
    upstreamText: '',
    capability_definitions: [newCapabilityForm(true)],
  };
}

export function buildEditInitialValues(detail: ModelRegistryDetailResponse): ModelFormValues {
  const model = detail.model;
  return {
    provider: model.provider ?? '',
    model_name: model.model_name ?? '',
    route_key: detail.route_key ?? model.route_key ?? '',
    vendor: model.vendor ?? '',
    display_name: model.display_name ?? '',
    modality: model.modality ?? undefined,
    task: model.task ?? '',
    harness_product: model.harness_product ?? undefined,
    availability: model.availability ?? 'on_demand',
    priority: model.priority ?? 0,
    status: model.status ?? 'active',
    region: model.region ?? 'global',
    version: model.version ?? 'v1',
    capabilitiesText: toJsonText(model.capabilities, '{}'),
    priceText: toJsonText(model.price, '{}'),
    rateLimitText: toJsonText(model.rate_limit, '{}'),
    upstreamText: model.upstream ? toJsonText(model.upstream, '{}') : '',
    capability_definitions: buildCapabilityFormValues(model.capability_definitions),
  };
}

export function buildCapabilityFormValues(capabilities: ModelCapabilityDefinition[] | undefined): CapabilityFormValue[] {
  return (capabilities ?? []).map((capability) => ({
    _origCode: capability.code,
    code: capability.code ?? '',
    label: capability.label ?? '',
    generateMode: capability.generateMode ?? undefined,
    enabled: capability.enabled !== false,
    defaultCapability: Boolean(capability.defaultCapability),
    evidenceStatus: capability.evidenceStatus ?? '',
    sourceUrlsText: toJsonText(capability.sourceUrls, '[]'),
    parametersText: toJsonText(capability.parameters, '[]'),
    rulesText: toJsonText(capability.rules, '[]'),
    presentationText: toJsonText(capability.presentation, '{}'),
    bindings: (capability.bindings ?? []).map((binding) => ({
      _origCode: binding.code,
      code: binding.code ?? '',
      protocol: binding.protocol ?? undefined,
      upstreamModel: binding.upstreamModel ?? '',
      apiSuffix: binding.apiSuffix ?? '',
      apiVersion: binding.apiVersion ?? '',
      taskQuerySuffix: binding.taskQuerySuffix ?? '',
      defaultBinding: Boolean(binding.defaultBinding),
      enabled: binding.enabled !== false,
      capabilityText: toJsonText(binding.capability, '{}'),
      presentationText: toJsonText(binding.presentation, '{}'),
      fixedParametersText: toJsonText(binding.fixedParameters, '{}'),
      parameterMappingText: toJsonText(binding.parameterMapping, '{}'),
      mappingsText: toJsonText(binding.mappings, '[]'),
    })),
  }));
}

/** Build create-wizard initial values from a real registry detail (copy/template prefill). */
export function buildCopyInitialValues(detail: ModelRegistryDetailResponse): ModelFormValues {
  const base = buildEditInitialValues(detail);
  return {
    ...base,
    route_key: '',
    model_name: '',
    display_name: base.display_name ? `${base.display_name}（副本）` : '',
  };
}


function matchingOriginal<T extends { code?: string }>(items: T[] | undefined, originalCode?: string, code?: string): T | undefined {
  if (!items || items.length === 0) return undefined;
  if (originalCode !== undefined) {
    const byOriginal = items.find((item) => item.code === originalCode);
    if (byOriginal) return byOriginal;
  }
  return code ? items.find((item) => item.code === code) : undefined;
}

export function buildModelEntry(values: ModelFormValues, detail?: ModelRegistryDetailResponse): ModelEntry {
  const original = detail?.model;
  const entry: ModelEntry = original ? (JSON.parse(JSON.stringify(original)) as ModelEntry) : { provider: '', model_name: '', route_key: '' };

  entry.provider = String(values.provider ?? '').trim();
  entry.model_name = String(values.model_name ?? '').trim();
  entry.route_key = detail ? detail.route_key : String(values.route_key ?? '').trim();
  entry.vendor = String(values.vendor ?? '').trim();
  entry.display_name = String(values.display_name ?? '').trim();
  entry.modality = values.modality ?? '';
  entry.task = String(values.task ?? '').trim();
  entry.harness_product = values.harness_product ?? '';
  entry.availability = values.availability ?? 'on_demand';
  entry.priority = Number(values.priority ?? 0);
  entry.status = values.status ?? 'active';
  entry.region = String(values.region ?? 'global').trim() || 'global';
  entry.version = String(values.version ?? 'v1').trim() || 'v1';

  entry.capabilities = parseJsonText<Record<string, any>>(values.capabilitiesText, {}, '模型能力标记');
  entry.price = parseJsonText<Record<string, any>>(values.priceText, {}, '价格');
  entry.rate_limit = parseJsonText<Record<string, any>>(values.rateLimitText, {}, '限流');
  const upstreamText = String(values.upstreamText ?? '').trim();
  if (upstreamText) {
    entry.upstream = parseJsonText<Record<string, any>>(upstreamText, {}, '上游接入设置');
  } else {
    delete entry.upstream;
  }

  entry.capability_definitions = (values.capability_definitions ?? []).map((capabilityForm) => {
    const originalCapability = matchingOriginal(original?.capability_definitions, capabilityForm._origCode, capabilityForm.code);
    const base: Record<string, any> = originalCapability ? JSON.parse(JSON.stringify(originalCapability)) : {};
    return {
      ...base,
      code: String(capabilityForm.code ?? '').trim(),
      label: String(capabilityForm.label ?? '').trim(),
      generateMode: capabilityForm.generateMode ?? '',
      enabled: capabilityForm.enabled !== false,
      defaultCapability: Boolean(capabilityForm.defaultCapability),
      evidenceStatus: String(capabilityForm.evidenceStatus ?? '').trim(),
      sourceUrls: parseJsonText<string[]>(capabilityForm.sourceUrlsText, [], '来源链接'),
      parameters: parseJsonText<any[]>(capabilityForm.parametersText, [], '参数定义'),
      rules: parseJsonText<any[]>(capabilityForm.rulesText, [], '参数规则'),
      presentation: parseJsonText<Record<string, any>>(capabilityForm.presentationText, {}, '展示配置'),
      bindings: (capabilityForm.bindings ?? []).map((bindingForm) => {
        const originalBinding = matchingOriginal(originalCapability?.bindings, bindingForm._origCode, bindingForm.code);
        const bindingBase: Record<string, any> = originalBinding ? JSON.parse(JSON.stringify(originalBinding)) : {};
        return {
          ...bindingBase,
          code: String(bindingForm.code ?? '').trim(),
          protocol: bindingForm.protocol ?? '',
          upstreamModel: String(bindingForm.upstreamModel ?? '').trim(),
          apiSuffix: String(bindingForm.apiSuffix ?? '').trim(),
          apiVersion: String(bindingForm.apiVersion ?? '').trim(),
          taskQuerySuffix: String(bindingForm.taskQuerySuffix ?? '').trim(),
          defaultBinding: Boolean(bindingForm.defaultBinding),
          enabled: bindingForm.enabled !== false,
          capability: parseJsonText<Record<string, any>>(bindingForm.capabilityText, {}, '上游绑定能力配置'),
          presentation: parseJsonText<Record<string, any>>(bindingForm.presentationText, {}, '上游绑定展示配置'),
          fixedParameters: parseJsonText<Record<string, any>>(bindingForm.fixedParametersText, {}, '上游绑定固定参数'),
          parameterMapping: parseJsonText<Record<string, any>>(bindingForm.parameterMappingText, {}, '上游绑定参数映射'),
          mappings: parseJsonText<any[]>(bindingForm.mappingsText, [], '上游绑定值映射'),
        };
      }),
    };
  });

  return entry;
}

const DIRECT_TOP_LEVEL = new Set([
  'provider', 'model_name', 'route_key', 'vendor', 'display_name', 'modality', 'task',
  'harness_product', 'availability', 'priority', 'status', 'region', 'version',
]);

const CAPABILITY_DIRECT = new Set(['code', 'label', 'generateMode', 'enabled', 'defaultCapability', 'evidenceStatus']);
const BINDING_DIRECT = new Set(['code', 'protocol', 'upstreamModel', 'apiSuffix', 'apiVersion', 'taskQuerySuffix', 'defaultBinding', 'enabled']);

/** Best-effort mapping of a server issue path to a form field path (for inline errors). */
export function issuePathToFormName(path: string): (string | number)[] | null {
  if (!path) return null;
  if (DIRECT_TOP_LEVEL.has(path)) return [path];
  if (path === 'capabilities') return ['capabilitiesText'];
  if (path === 'price') return ['priceText'];
  if (path === 'rate_limit') return ['rateLimitText'];
  if (path === 'upstream' || path.startsWith('upstream.')) return ['upstreamText'];
  if (path === 'capability_definitions') return ['capability_definitions'];
  if (!path.startsWith('capability_definitions.')) return null;
  const parts = path.split('.');
  const capIndex = Number(parts[1]);
  if (!Number.isInteger(capIndex) || capIndex < 0) return null;
  if (parts.length === 2) return ['capability_definitions', capIndex];
  const capField = parts[2];
  if (CAPABILITY_DIRECT.has(capField)) return ['capability_definitions', capIndex, capField];
  if (capField === 'sourceUrls') return ['capability_definitions', capIndex, 'sourceUrlsText'];
  if (capField === 'parameters') return ['capability_definitions', capIndex, 'parametersText'];
  if (capField === 'rules') return ['capability_definitions', capIndex, 'rulesText'];
  if (capField === 'bindings') {
    if (parts.length === 3) return ['capability_definitions', capIndex, 'bindings'];
    const bindingIndex = Number(parts[3]);
    if (!Number.isInteger(bindingIndex) || bindingIndex < 0) return null;
    if (parts.length === 4) return ['capability_definitions', capIndex, 'bindings', bindingIndex];
    const bindingField = parts[4];
    if (BINDING_DIRECT.has(bindingField)) {
      return ['capability_definitions', capIndex, 'bindings', bindingIndex, bindingField];
    }
    if (bindingField === 'capability') return ['capability_definitions', capIndex, 'bindings', bindingIndex, 'capabilityText'];
    if (bindingField === 'presentation') return ['capability_definitions', capIndex, 'bindings', bindingIndex, 'presentationText'];
    if (bindingField === 'fixedParameters') return ['capability_definitions', capIndex, 'bindings', bindingIndex, 'fixedParametersText'];
    if (bindingField === 'parameterMapping') return ['capability_definitions', capIndex, 'bindings', bindingIndex, 'parameterMappingText'];
    if (bindingField === 'mappings') return ['capability_definitions', capIndex, 'bindings', bindingIndex, 'mappingsText'];
    return ['capability_definitions', capIndex, 'bindings', bindingIndex];
  }
  if (capField === 'presentation') return ['capability_definitions', capIndex, 'presentationText'];
  return ['capability_definitions', capIndex];
}
