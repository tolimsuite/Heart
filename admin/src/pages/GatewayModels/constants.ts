import {
  AVAILABILITY_LABELS,
  EVIDENCE_STATUS_LABELS,
  GENERATE_MODE_LABELS,
  HARNESS_PRODUCT_LABELS,
  MODALITY_LABELS,
  PROTOCOL_LABELS,
  STATUS_LABELS,
} from './labels';

export { registrySourceLabel } from './labels';

function optionsOf(labels: Record<string, string>) {
  return Object.entries(labels).map(([value, label]) => ({ value, label }));
}

function valueEnumOf(labels: Record<string, string>) {
  return Object.fromEntries(Object.entries(labels).map(([value, text]) => [value, { text }]));
}

/** value 仍是接口枚举原值；label 统一为中文，原值在字段 tooltip 中说明。 */
export const MODALITY_OPTIONS = optionsOf(MODALITY_LABELS);

export const MODALITY_VALUE_ENUM: Record<string, { text: string }> = valueEnumOf(MODALITY_LABELS);

export const STATUS_OPTIONS = optionsOf(STATUS_LABELS);

export const EVIDENCE_STATUS_OPTIONS = optionsOf(EVIDENCE_STATUS_LABELS);

export const STATUS_VALUE_ENUM: Record<string, { text: string }> = valueEnumOf(STATUS_LABELS);

export const AVAILABILITY_OPTIONS = optionsOf(AVAILABILITY_LABELS);

export const HARNESS_PRODUCT_OPTIONS = optionsOf(HARNESS_PRODUCT_LABELS);

/** 来自真实 registry 观测（2026-12-25：176 条，仅切换 modality 时作为 harness_product 的默认，可手动修改）。值保持接口原值。 */
export const MODALITY_DEFAULT_HARNESS_PRODUCT: Record<string, string> = {
  text: 'tokenhub.text',
  image: 'tokenhub.image',
  video: 'tokenhub.video',
  audio: 'tokenhub.audio',
  '3d': 'tokenhub.3d',
  multimodal: 'tokenhub.text',
};

export const PROTOCOL_OPTIONS = optionsOf(PROTOCOL_LABELS);

export const GENERATE_MODE_OPTIONS = optionsOf(GENERATE_MODE_LABELS);
