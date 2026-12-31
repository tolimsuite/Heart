/** 集中维护 Heart 管理端可见中文标签、枚举文案与字段 tooltip。原字段 key 仅出现在说明/调试值中，不改接口与提交值。 */

export type LabelDict = Record<string, string>;

export const FIELD_LABELS: LabelDict = {
  keyword: '搜索',
  route_key: '路由键',
  display_name: '展示名称',
  provider: '接入渠道',
  vendor: '厂商',
  model_name: '上游模型名',
  modality: '输出模态',
  task: '任务类型',
  harness_product: '编排管线',
  availability: '可用性',
  priority: '优先级',
  status: '状态',
  region: '区域',
  version: '版本',
  capabilities: '模型能力标记',
  capabilitiesText: '模型能力标记',
  upstream: '上游接入设置',
  upstreamText: '上游接入设置',
  price: '价格',
  priceText: '价格',
  rate_limit: '限流',
  rateLimitText: '限流',
  capability_definitions: '能力定义',
  capability_count: '能力数',
  revision: '修订号',
  source: '配置来源',
  updated_by: '更新人',
  updated_at: '更新时间',
  created_by: '创建人',
  created_at: '创建时间',
  enabled: '启用状态',
  overridden: '是否有管理端覆盖',
  'capability.code': '能力代码',
  'capability.label': '能力名称',
  'capability.generateMode': '生成方式',
  'capability.enabled': '启用状态',
  'capability.defaultCapability': '默认能力',
  'capability.evidenceStatus': '证据状态',
  'capability.sourceUrls': '来源链接',
  'capability.sourceUrlsText': '来源链接',
  'capability.parameters': '参数定义',
  'capability.parametersText': '参数定义',
  'capability.rules': '参数规则',
  'capability.rulesText': '参数规则',
  'capability.presentation': '展示配置',
  'capability.presentationText': '展示配置',
  'capability.bindings': '上游绑定',
  'binding.code': '绑定代码',
  'binding.protocol': '上游协议',
  'binding.upstreamModel': '上游模型名',
  'binding.apiSuffix': '接口路径后缀',
  'binding.apiVersion': '接口版本',
  'binding.taskQuerySuffix': '任务查询后缀',
  'binding.defaultBinding': '默认绑定',
  'binding.enabled': '启用状态',
  'binding.capability': '能力配置',
  'binding.capabilityText': '能力配置',
  'binding.presentation': '展示配置',
  'binding.presentationText': '展示配置',
  'binding.fixedParameters': '固定参数',
  'binding.fixedParametersText': '固定参数',
  'binding.parameterMapping': '参数映射',
  'binding.parameterMappingText': '参数映射',
  'binding.mappings': '值映射',
  'binding.mappingsText': '值映射',
  env_name: '环境变量名',
  rotated: '已轮换',
  rotated_at: '最近轮换时间',
  secret_reference: '密钥引用',
  actor: '操作人',
  action: '动作',
  detail: '详情',
  created_range: '时间范围',
  reloaded: '重载结果',
  registry_version: '注册表版本',
  base_count: '文件基线条数',
  override_count: '管理端覆盖条数',
  effective_count: '生效模型条数',
  degraded: '是否降级',
  refreshed_at: '重载时间',
};

export const FIELD_TOOLTIPS: LabelDict = {
  keyword: '搜索（keyword）：按路由键、接入渠道、厂商、上游模型名或展示名称模糊搜索；示例：hy4-flash；默认留空。',
  route_key: '路由键（route_key）：模型的唯一路由标识，RightHand 用它引用这个模型；示例：tencent:hy4-flash；新建/复制时必须重新填写，不能与现有模型重复。',
  display_name: '展示名称（display_name）：列表和详情里显示给操作人员的名称；示例：Hy4 flash；可留空，复制模板时自动追加「（副本）」。',
  provider: '接入渠道（provider）：模型所属的接入渠道；示例：tencent；可手动输入，默认取模板值。',
  vendor: '厂商（vendor）：模型供应商；示例：hunyuan、deepseek；可手动输入，默认取模板值。',
  model_name: '上游模型名（model_name）：实际路由到的模型名称；示例：hy4-flash；必填，复制模板时会清空，需要重新填写。',
  modality: '输出模态（modality）：模型产物的类型；可选文本、图片、视频、音频、3D、多模态；默认文本（text）。',
  task: '任务类型（task）：模型执行的任务分类；示例：chat、text_to_image；新建默认 chat，可从模板带入。',
  harness_product: '编排管线（harness_product）：任务使用的编排产品；示例：TokenHub 文本编排（tokenhub.text）、视频编排（tokenhub.video）；默认随输出模态联动，可手动修改。',
  availability: '可用性（availability）：模型是否常驻可用；可选按需（on_demand）或常驻（always_on）；默认按需。',
  priority: '优先级（priority）：整数，数值越大优先级越高；示例：500；默认 0。',
  status: '状态（status）：模型是否启用；可选启用（active）或停用（disabled）；默认启用。',
  region: '区域（region）：模型部署或接入的区域；示例：cn-guangzhou、global；默认 global。',
  version: '版本（version）：模型配置的版本号；示例：v1；默认 v1。',
  capabilitiesText: '模型能力标记（capabilities）：模型级能力 JSON 对象；示例：{"max_duration_ms":600000,"input_modalities":["text","image"]}；默认 {}。可随模板预填并继续编辑。',
  capabilities: '模型能力标记（capabilities）：模型级能力 JSON 对象；示例：{"max_duration_ms":600000,"input_modalities":["text","image"]}；默认 {}。可随模板预填并继续编辑。',
  upstreamText: '上游接入设置（upstream）：上游接口配置 JSON 对象；示例：{"base_url":"https://tokenhub.tencentmaas.com/v1","api_key_env":"TENCENT_API_KEY"}；留空表示不设置。',
  upstream: '上游接入设置（upstream）：上游接口配置 JSON 对象；示例：{"base_url":"https://tokenhub.tencentmaas.com/v1","api_key_env":"TENCENT_API_KEY"}；留空表示不设置。',
  priceText: '价格（price）：计费配置 JSON 对象；示例：{"currency":"CNY","source":"tencent_tokenhub_cli_2026-12-20"}；默认 {}。可随模板预填并继续编辑。',
  price: '价格（price）：计费配置 JSON 对象；示例：{"currency":"CNY","source":"tencent_tokenhub_cli_2026-12-20"}；默认 {}。可随模板预填并继续编辑。',
  rateLimitText: '限流（rate_limit）：限流配置 JSON 对象；示例：{"tpm":1000000,"qpm":300}；默认 {}。可随模板预填并继续编辑。',
  rate_limit: '限流（rate_limit）：限流配置 JSON 对象；示例：{"tpm":1000000,"qpm":300}；默认 {}。可随模板预填并继续编辑。',
  capability_definitions: '能力定义（capability_definitions）：模型支持的能力列表，每项包含能力代码、生成方式、参数定义、参数规则、展示配置和上游绑定；至少 1 项，可从模板载入。',
  capability_count: '能力数（capability_count）：模型定义的能力数量；由能力定义列表自动统计。',
  revision: '修订号（revision）：模型每次保存后递增的版本号，用于并发更新校验；由服务端自动维护，文件基线为 0。',
  source: '配置来源（source）：配置文件基线（config）或管理端数据库覆盖（database）；管理端来源可删除/覆盖，文件基线只读。',
  updated_by: '更新人（updated_by）：最近一次修改该模型的用户；由服务端自动记录。',
  updated_at: '更新时间（updated_at）：最近一次修改该模型的时间；由服务端自动记录。',
  created_by: '创建人（created_by）：首次创建该模型的用户；由服务端自动记录。',
  created_at: '创建时间（created_at）：该模型首次创建的时间；由服务端自动记录。',
  enabled: '启用状态（enabled）：模型当前是否启用；启用后可用于业务请求，停用则不参与路由。',
  overridden: '是否有管理端覆盖（overridden）：存在管理端数据库覆盖记录时为是，否则为否。',
  'capability.code': '能力代码（code）：能力在模型内的唯一标识；示例：chat、video_generation；必填。',
  'capability.label': '能力名称（label）：给操作人员看的能力名称；示例：对话、视频生成；可留空。',
  'capability.generateMode': '生成方式（generateMode）：对应任务的标准化生成模式；示例：文生视频、对话；必填。',
  'capability.enabled': '启用状态（enabled）：该能力是否启用；默认启用。',
  'capability.defaultCapability': '默认能力（defaultCapability）：是否为模型默认能力；每个模型启用的能力中必须恰好有 1 个默认能力。',
  'capability.evidenceStatus': '证据状态（evidenceStatus）：能力声明的可信程度；已声明（DECLARED）或已验证（VERIFIED），默认已声明。',
  'capability.sourceUrls': '来源链接（sourceUrls）：能力声明的来源地址，JSON 字符串数组；示例：["https://..."]；默认 []。',
  'capability.sourceUrlsText': '来源链接（sourceUrls）：能力声明的来源地址，JSON 字符串数组；示例：["https://..."]；默认 []。',
  'capability.parameters': '参数定义（parameters）：能力可接收的参数列表，JSON 数组；每项含 name、label、type、required、widget 等；默认 []。',
  'capability.parametersText': '参数定义（parameters）：能力可接收的参数列表，JSON 数组；每项含 name、label、type、required、widget 等；默认 []。',
  'capability.rules': '参数规则（rules）：参数之间的约束规则，JSON 数组；示例：[{"when":"...","then":{}}]；默认 []。',
  'capability.rulesText': '参数规则（rules）：参数之间的约束规则，JSON 数组；示例：[{"when":"...","then":{}}]；默认 []。',
  'capability.presentation': '展示配置（presentation）：能力在界面上的展示方式，JSON 对象；默认 {}。',
  'capability.presentationText': '展示配置（presentation）：能力在界面上的展示方式，JSON 对象；默认 {}。',
  'capability.bindings': '上游绑定（bindings）：能力调用上游时使用的协议和参数映射；每个启用的能力需恰好 1 个启用的默认绑定。',
  'binding.code': '绑定代码（code）：上游绑定的唯一标识；示例：default；必填。',
  'binding.protocol': '上游协议（protocol）：调用上游使用的协议；示例：TokenHub 视频协议、OpenAI 兼容文本；必填。',
  'binding.upstreamModel': '上游模型名（upstreamModel）：实际发给上游的模型标识；示例：hy4-flash；可留空，默认沿用上游配置。',
  'binding.apiSuffix': '接口路径后缀（apiSuffix）：拼在上游地址后的接口路径；示例：/chat/completions；可留空。',
  'binding.apiVersion': '接口版本（apiVersion）：上游接口版本；示例：v1；可留空。',
  'binding.taskQuerySuffix': '任务查询后缀（taskQuerySuffix）：轮询异步任务时追加的查询路径；示例：/tasks/{task_id}；可留空。',
  'binding.defaultBinding': '默认绑定（defaultBinding）：是否为该能力的默认上游绑定；默认 true；每个启用的能力需恰好 1 个启用的默认绑定。',
  'binding.enabled': '启用状态（enabled）：该上游绑定是否启用；默认启用。',
  'binding.capability': '能力配置（capability）：绑定层覆盖的能力配置 JSON 对象；默认 {}。',
  'binding.capabilityText': '能力配置（capability）：绑定层覆盖的能力配置 JSON 对象；默认 {}。',
  'binding.presentation': '展示配置（presentation）：绑定层覆盖的展示配置 JSON 对象；默认 {}。',
  'binding.presentationText': '展示配置（presentation）：绑定层覆盖的展示配置 JSON 对象；默认 {}。',
  'binding.fixedParameters': '固定参数（fixedParameters）：每次请求都附加的固定参数 JSON 对象；默认 {}。',
  'binding.fixedParametersText': '固定参数（fixedParameters）：每次请求都附加的固定参数 JSON 对象；默认 {}。',
  'binding.parameterMapping': '参数映射（parameterMapping）：表单参数到上游参数的映射 JSON 对象；默认 {}。',
  'binding.parameterMappingText': '参数映射（parameterMapping）：表单参数到上游参数的映射 JSON 对象；默认 {}。',
  'binding.mappings': '值映射（mappings）：参数取值转换规则 JSON 数组；默认 []。',
  'binding.mappingsText': '值映射（mappings）：参数取值转换规则 JSON 数组；默认 []。',
  env_name: '环境变量名（env_name）：凭证记录的唯一键；大写字母开头，仅允许大写字母、数字、下划线，长度 2–128；示例：TENCENT_API_KEY_UI；无默认值，编辑时不可修改。',
  provider_credential: '接入渠道（provider）：凭证所属的接入渠道；示例：tencent；保存时自动转小写；必填。',
  rotated: '已轮换（rotated）：凭证引用是否更新过；保存新版本后显示为已轮换。',
  rotated_at: '最近轮换时间（rotated_at）：凭证最近一次更新引用的时间；未轮换时显示「尚未轮换」。',
  secret_reference: '密钥引用（secret_reference）：环境变量引用（env:大写变量名，如 env:TENCENT_API_KEY）或 Vault 引用（vault:路径[#字段]）；不是明文密钥，编辑时需重新填写。',
  actor: '操作人（actor）：审计日志中的用户 ID；示例：heart-gateway-ui-verifier；按操作人精确筛选。',
  action: '动作（action）：审计记录的动作类型；可选创建模型、更新模型、启停模型、删除模型、重载注册表；默认不限。',
  detail: '详情（detail）：该动作的详细内容；点击行左侧的「+」展开完整 JSON。',
  created_range: '时间范围（created_from / created_to）：按审计记录的创建时间筛选；示例：2026-12-25 00:00:00 ～ 23:59:59；默认不限。',
  reloaded: '重载结果（reloaded）：最近一次「重载注册表」是否成功执行；未重载过时显示 —。',
  registry_version: '注册表版本（registry_version）：最近一次重载后 Heart 注册表的版本标识；仅重载接口返回，列表接口不提供。',
  base_count: '文件基线条数（base_count）：最近一次重载读取到的 configs/models 文件基线模型数量。',
  override_count: '管理端覆盖条数（override_count）：最近一次重载读取到的数据库管理端覆盖记录数量。',
  effective_count: '生效模型条数（effective_count）：最近一次重载后实际生效的模型数量。',
  degraded: '是否降级（degraded）：最近一次重载是否以降级方式完成；为是时说明部分数据源不可用，需检查。',
  refreshed_at: '重载时间（refreshed_at）：最近一次重载完成的时间；由服务端记录。',
};

export const CREDENTIAL_FIELD_LABELS: LabelDict = {
  env_name: '环境变量名',
  provider: '接入渠道',
  status: '状态',
  source: '凭证来源',
  version: '版本',
  rotated: '已轮换',
  rotated_at: '最近轮换时间',
  created_at: '创建时间',
  updated_at: '更新时间',
  updated_by: '更新人',
  secret_reference: '密钥引用',
};

export const CREDENTIAL_FIELD_TOOLTIPS: LabelDict = {
  env_name: FIELD_TOOLTIPS.env_name,
  provider: '接入渠道（provider）：凭证所属的接入渠道；示例：tencent；保存时自动转小写；必填。',
  status: '状态（status）：凭证当前状态；启用（active）表示可被使用，停用（disabled）表示暂不可用。',
  source: '凭证来源（source）：环境变量引用（env）或 Vault 密钥库引用（vault）；由服务端根据引用类型识别。',
  version: '版本（version）：凭证每次保存递增的版本号；由服务端维护，首次保存为 1。',
  rotated: '已轮换（rotated）：凭证引用是否更新过；保存新版本后显示为已轮换，未更新显示为未轮换。',
  rotated_at: FIELD_TOOLTIPS.rotated_at,
  created_at: '创建时间（created_at）：凭证记录首次创建的时间；由服务端自动记录。',
  updated_at: '更新时间（updated_at）：凭证记录最近一次更新的时间；由服务端自动记录。',
  updated_by: '更新人（updated_by）：最近一次修改凭证的用户；由服务端自动记录。',
  secret_reference: FIELD_TOOLTIPS.secret_reference,
};

export const AUDIT_FIELD_LABELS: LabelDict = {
  route_key: '路由键',
  action: '动作',
  actor: '操作人',
  created_range: '时间范围',
  created_at: '时间',
  revision: '修订号',
  detail: '详情',
};

export const AUDIT_FIELD_TOOLTIPS: LabelDict = {
  route_key: '路由键（route_key）：按模型路由键精确筛选审计记录；示例：tencent:hy4-flash；默认不限。',
  action: '动作（action）：按审计动作筛选；可选创建模型、更新模型、启停模型、删除模型、重载注册表；默认不限。',
  actor: '操作人（actor）：审计日志中的用户 ID；示例：heart-gateway-ui-verifier；默认不限。',
  created_range: '时间范围（created_from / created_to）：按审计创建时间筛选；示例：2026-12-25 00:00:00 ～ 23:59:59；默认不限。',
  created_at: '时间（created_at）：审计记录创建时间，按倒序排列；由服务端自动记录。',
  revision: '修订号（revision）：该动作发生后的模型修订号；为空时显示 —。',
  detail: '详情（detail）：该动作的详细内容；点击行左侧的「+」展开完整 JSON。',
};

export const MODALITY_LABELS: LabelDict = {
  text: '文本',
  image: '图片',
  video: '视频',
  audio: '音频',
  '3d': '3D',
  multimodal: '多模态',
};

export const STATUS_LABELS: LabelDict = {
  active: '启用',
  disabled: '停用',
};

export const AVAILABILITY_LABELS: LabelDict = {
  on_demand: '按需',
  always_on: '常驻',
};

export const HARNESS_PRODUCT_LABELS: LabelDict = {
  'tokenhub.text': 'TokenHub 文本编排',
  'tokenhub.image': '图片编排',
  'tokenhub.video': '视频编排',
  'tokenhub.audio': '音频编排',
  'tokenhub.3d': '3D 编排',
  'tokenhub.embedding': '向量编排',
  seedance_mock: 'Seedance 模拟',
};

export const PROTOCOL_LABELS: LabelDict = {
  'tokenhub-video': 'TokenHub 视频协议',
  'tokenhub-image': 'TokenHub 图片协议',
  'tokenhub-audio': 'TokenHub 音频协议',
  'tokenhub-3d': 'TokenHub 3D 协议',
  'openai-compatible-text': 'OpenAI 兼容文本',
  'openai-compatible-embedding': 'OpenAI 兼容向量',
};

export const GENERATE_MODE_LABELS: LabelDict = {
  text_to_video: '文生视频',
  chat: '对话',
  '3d_generation': '3D 生成',
  text_to_image: '文生图',
  image_to_image: '图生图',
  '3d_texture': '3D 贴图',
  translation: '翻译',
  multimodal_understanding: '多模态理解',
  roleplay: '角色扮演',
  '3d_edit': '3D 编辑',
  '3d_animation': '3D 动画',
  speech_to_text: '语音转文字',
  simultaneous_interpretation: '同声传译',
  voice_chat: '语音对话',
  text_to_speech: '语音合成',
  multimodal_embedding: '多模态向量',
  text_embedding: '文本向量',
  image_to_video: '图生视频',
  omni_video: '全能视频',
  motion_control: '动作控制',
  text_to_music: '文生音乐',
  first_last_frame_to_video: '首尾帧生视频',
  reference_to_video: '参考生视频',
  previs_video: '预演视频',
  dubbing: '配音',
  motion_generation: '动作生成',
};

export const EVIDENCE_STATUS_LABELS: LabelDict = {
  DECLARED: '已声明',
  VERIFIED: '已验证',
};

export const REGISTRY_SOURCE_LABELS: LabelDict = {
  config: '文件基线',
  database: '管理端',
};

export const CREDENTIAL_SOURCE_LABELS: LabelDict = {
  env: '环境变量引用',
  vault: 'Vault 密钥库引用',
};

export const ACTION_LABELS: LabelDict = {
  'admin.model_registry.created': '创建模型',
  'admin.model_registry.updated': '更新模型',
  'admin.model_registry.status_changed': '启停模型',
  'admin.model_registry.deleted': '删除模型',
  'admin.model_registry.reloaded': '重载注册表',
};

export function enumLabel(map: LabelDict, value: string | number | null | undefined, empty = '—'): string {
  if (value === null || value === undefined || value === '') return empty;
  const key = String(value);
  return map[key] ?? key;
}

export function boolLabel(value: boolean | null | undefined, trueText = '是', falseText = '否'): string {
  if (value === null || value === undefined) return '—';
  return value ? trueText : falseText;
}

export function labelFor(dict: LabelDict, key: string): string {
  return dict[key] ?? FIELD_LABELS[key] ?? key;
}

export function tooltipFor(dict: LabelDict, key: string): string {
  return dict[key] ?? FIELD_TOOLTIPS[key] ?? '';
}

export function registrySourceLabel(source: string | null | undefined): string {
  return enumLabel(REGISTRY_SOURCE_LABELS, source, '—');
}

export function credentialSourceLabel(source: string | null | undefined): string {
  return enumLabel(CREDENTIAL_SOURCE_LABELS, source, '—');
}

export function actionLabel(action: string | null | undefined): string {
  return enumLabel(ACTION_LABELS, action, '—');
}
