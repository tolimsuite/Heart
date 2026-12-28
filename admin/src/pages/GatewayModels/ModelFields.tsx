import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ProFormDigit,
  ProFormGroup,
  ProFormList,
  ProFormSelect,
  ProFormSwitch,
  ProFormText,
  ProFormTextArea,
} from '@ant-design/pro-components';
import { AutoComplete, Card, Form, Select, Typography } from 'antd';
import {
  AVAILABILITY_OPTIONS,
  EVIDENCE_STATUS_OPTIONS,
  GENERATE_MODE_OPTIONS,
  HARNESS_PRODUCT_OPTIONS,
  MODALITY_DEFAULT_HARNESS_PRODUCT,
  MODALITY_OPTIONS,
  PROTOCOL_OPTIONS,
  STATUS_OPTIONS,
} from './constants';
import { FIELD_LABELS as L, FIELD_TOOLTIPS as T } from './labels';
import { FieldLabel } from './FieldLabel';
import { buildCapabilityFormValues, jsonFieldRule, newBindingForm, newCapabilityForm } from './modelForm';
import { getModelRegistryDetail } from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';

const JSON_TEXT_STYLE: React.CSSProperties = { fontFamily: 'monospace', fontSize: 12 };

export interface BasicFieldsProps {
  routeKeyDisabled?: boolean;
  providerSuggestions?: string[];
  vendorSuggestions?: string[];
}

export function BasicFields({ routeKeyDisabled = false, providerSuggestions = [], vendorSuggestions = [] }: BasicFieldsProps) {
  const form = Form.useFormInstance();
  const watchedModality = Form.useWatch('modality', form);
  const previousModality = useRef<string | undefined>(typeof watchedModality === 'string' ? watchedModality : undefined);
  const providerOptions = useMemo(() => providerSuggestions.map((value) => ({ value })), [providerSuggestions]);
  const vendorOptions = useMemo(() => vendorSuggestions.map((value) => ({ value })), [vendorSuggestions]);

  useEffect(() => {
    const current = typeof watchedModality === 'string' ? watchedModality : undefined;
    const previous = previousModality.current;
    previousModality.current = current;
    if (!previous || previous === current) return;
    const defaultHarness = MODALITY_DEFAULT_HARNESS_PRODUCT[current ?? ''];
    if (defaultHarness) form.setFieldsValue({ harness_product: defaultHarness });
  }, [watchedModality, form]);

  return (
    <>
      <Typography.Title level={5} style={{ marginTop: 0 }}>
        基础信息
      </Typography.Title>
      <ProFormGroup>
        <Form.Item
          name="provider"
          label={L.provider}
          tooltip={T.provider}
          rules={[{ required: true, message: '接入渠道（provider）必填' }]}
        >
          <AutoComplete
            style={{ width: 220 }}
            placeholder="例如 tencent（可直接输入或选择建议）"
            options={providerOptions}
            allowClear
            filterOption={(inputValue, option) => String(option?.value ?? '').toLowerCase().includes(inputValue.toLowerCase())}
          />
        </Form.Item>
        <ProFormText
          name="model_name"
          label={L.model_name}
          tooltip={T.model_name}
          width="sm"
          placeholder="例如 hy4-flash（复制模板时需重新填写）"
          rules={[{ required: true, message: '上游模型名（model_name）必填' }]}
        />
        <Form.Item
          name="vendor"
          label={L.vendor}
          tooltip={T.vendor}
          rules={[{ required: true, message: '厂商（vendor）必填' }]}
        >
          <AutoComplete
            style={{ width: 220 }}
            placeholder="例如 hunyuan（可直接输入或选择建议）"
            options={vendorOptions}
            allowClear
            filterOption={(inputValue, option) => String(option?.value ?? '').toLowerCase().includes(inputValue.toLowerCase())}
          />
        </Form.Item>
      </ProFormGroup>
      <ProFormGroup>
        <ProFormText
          name="route_key"
          label={L.route_key}
          tooltip={T.route_key}
          width="md"
          placeholder="例如 tencent:heart-admin-demo"
          fieldProps={{ disabled: routeKeyDisabled, maxLength: 200 }}
          rules={[{ required: true, message: '路由键（route_key）必填' }]}
        />
        <ProFormText
          name="display_name"
          label={L.display_name}
          tooltip={T.display_name}
          width="md"
          placeholder="展示名称，例如 Hy4 flash（副本）"
        />
      </ProFormGroup>
      <ProFormGroup>
        <ProFormSelect
          name="modality"
          label={L.modality}
          tooltip={T.modality}
          width="sm"
          options={MODALITY_OPTIONS}
          rules={[{ required: true, message: '输出模态（modality）必填' }]}
        />
        <ProFormText
          name="task"
          label={L.task}
          tooltip={T.task}
          width="sm"
          placeholder="例如 chat"
          rules={[{ required: true, message: '任务类型（task）必填' }]}
        />
        <ProFormSelect
          name="harness_product"
          label={L.harness_product}
          tooltip={T.harness_product}
          width="md"
          options={HARNESS_PRODUCT_OPTIONS}
          rules={[{ required: true, message: '编排管线（harness_product）必填' }]}
        />
      </ProFormGroup>
      <ProFormGroup>
        <ProFormSelect
          name="availability"
          label={L.availability}
          tooltip={T.availability}
          width="sm"
          options={AVAILABILITY_OPTIONS}
        />
        <ProFormDigit
          name="priority"
          label={L.priority}
          tooltip={T.priority}
          width="sm"
          fieldProps={{ precision: 0 }}
        />
        <ProFormSelect name="status" label={L.status} tooltip={T.status} width="sm" options={STATUS_OPTIONS} />
        <ProFormText name="region" label={L.region} tooltip={T.region} width="sm" placeholder="例如 global" />
        <ProFormText name="version" label={L.version} tooltip={T.version} width="sm" placeholder="例如 v1" />
      </ProFormGroup>
      <Typography.Title level={5}>高级配置（JSON 文本）</Typography.Title>
      <ProFormTextArea
        name="capabilitiesText"
        label={L.capabilitiesText}
        tooltip={T.capabilitiesText}
        fieldProps={{ rows: 3, style: JSON_TEXT_STYLE }}
        rules={[jsonFieldRule('object', L.capabilitiesText)]}
      />
      <ProFormTextArea
        name="upstreamText"
        label={L.upstreamText}
        tooltip={T.upstreamText}
        fieldProps={{
          rows: 3,
          style: JSON_TEXT_STYLE,
          placeholder: '例如 {"base_url": "https://tokenhub.tencentmaas.com/v1", "api_key_env": "TENCENT_API_KEY"}',
        }}
        rules={[jsonFieldRule('object', L.upstreamText)]}
      />
      <ProFormTextArea
        name="priceText"
        label={L.priceText}
        tooltip={T.priceText}
        fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
        rules={[jsonFieldRule('object', L.priceText)]}
      />
      <ProFormTextArea
        name="rateLimitText"
        label={L.rateLimitText}
        tooltip={T.rateLimitText}
        fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
        rules={[jsonFieldRule('object', L.rateLimitText)]}
      />
    </>
  );
}

export interface CapabilitiesFieldsProps {
  templateOptions?: { value: string; label: string }[];
}

export function CapabilitiesFields({ templateOptions = [] }: CapabilitiesFieldsProps) {
  const form = Form.useFormInstance();
  const [templateLoading, setTemplateLoading] = useState(false);
  const [loadedTemplateKey, setLoadedTemplateKey] = useState<string | undefined>(undefined);

  const handleLoadTemplate = async (routeKey?: string) => {
    if (!routeKey) {
      setLoadedTemplateKey(undefined);
      return;
    }
    setTemplateLoading(true);
    try {
      const detail = await getModelRegistryDetail(routeKey);
      const capabilities = detail.model.capability_definitions ?? [];
      if (capabilities.length === 0) {
        feedback.warning(`${routeKey} 没有能力定义，未载入模板`);
        return;
      }
      form.setFieldsValue({ capability_definitions: buildCapabilityFormValues(capabilities) });
      setLoadedTemplateKey(routeKey);
      feedback.success(`已从 ${routeKey} 载入 ${capabilities.length} 个能力模板，可继续编辑`);
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '载入能力模板失败');
      }
    } finally {
      setTemplateLoading(false);
    }
  };

  return (
    <>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 12 }}>
        <Typography.Text strong>从模板载入：</Typography.Text>
        <Select
          aria-label="从模板载入"
          style={{ width: 420, maxWidth: '100%' }}
          showSearch
          optionFilterProp="label"
          allowClear
          loading={templateLoading}
          value={loadedTemplateKey}
          placeholder={templateOptions.length ? `搜索 ${templateOptions.length} 条真实 Heart 注册表模型，载入其能力定义` : '暂无可用的注册表模板'}
          options={templateOptions}
          onChange={(value) => void handleLoadTemplate(value)}
          notFoundContent={templateLoading ? '加载模板中…' : '无匹配模型'}
        />
        <Typography.Text type="secondary">
          选择真实模型后，其能力定义（能力代码、参数定义、参数规则、展示配置、上游绑定等 JSON）会载入此处，可继续编辑。
        </Typography.Text>
      </div>
      <ProFormList
        name="capability_definitions"
        label={<FieldLabel label={L.capability_definitions} tooltip={T.capability_definitions} />}
        min={1}
        copyIconProps={{ tooltipText: '复制该能力' }}
        deleteIconProps={{ tooltipText: '删除该能力' }}
        creatorButtonProps={{ creatorButtonText: '添加能力' }}
        creatorRecord={() => newCapabilityForm(false)}
        itemRender={({ listDom, action }, { index }) => (
          <Card
            size="small"
            style={{ marginBottom: 12, background: 'var(--ant-color-fill-alter)' }}
            title={`能力 #${index + 1}`}
            extra={action}
          >
            {listDom}
          </Card>
        )}
      >
        <ProFormGroup>
          <ProFormText
            name="code"
            label={L['capability.code']}
            tooltip={T['capability.code']}
            width="sm"
            rules={[{ required: true, message: '能力代码（code）必填' }]}
          />
          <ProFormText name="label" label={L['capability.label']} tooltip={T['capability.label']} width="sm" />
          <ProFormSelect
            name="generateMode"
            label={L['capability.generateMode']}
            tooltip={T['capability.generateMode']}
            width="md"
            options={GENERATE_MODE_OPTIONS}
            fieldProps={{ showSearch: true, optionFilterProp: 'label' }}
            rules={[{ required: true, message: '生成方式（generateMode）必填' }]}
          />
        </ProFormGroup>
        <ProFormGroup>
          <ProFormSwitch name="enabled" label={L['capability.enabled']} tooltip={T['capability.enabled']} />
          <ProFormSwitch
            name="defaultCapability"
            label={L['capability.defaultCapability']}
            tooltip={T['capability.defaultCapability']}
          />
          <ProFormSelect
            name="evidenceStatus"
            label={L['capability.evidenceStatus']}
            tooltip={T['capability.evidenceStatus']}
            width="sm"
            options={EVIDENCE_STATUS_OPTIONS}
            fieldProps={{ allowClear: true, placeholder: '请选择证据状态' }}
          />
        </ProFormGroup>
        <ProFormTextArea
          name="sourceUrlsText"
          label={L['capability.sourceUrlsText']}
          tooltip={T['capability.sourceUrlsText']}
          fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
          rules={[jsonFieldRule('array', L['capability.sourceUrlsText'])]}
        />
        <ProFormTextArea
          name="parametersText"
          label={L['capability.parametersText']}
          tooltip={T['capability.parametersText']}
          fieldProps={{ rows: 4, style: JSON_TEXT_STYLE }}
          rules={[jsonFieldRule('array', L['capability.parametersText'])]}
        />
        <ProFormTextArea
          name="rulesText"
          label={L['capability.rulesText']}
          tooltip={T['capability.rulesText']}
          fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
          rules={[jsonFieldRule('array', L['capability.rulesText'])]}
        />
        <ProFormTextArea
          name="presentationText"
          label={L['capability.presentationText']}
          tooltip={T['capability.presentationText']}
          fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
          rules={[jsonFieldRule('object', L['capability.presentationText'])]}
        />
        <ProFormList
          name="bindings"
          label={<FieldLabel label={L['capability.bindings']} tooltip={T['capability.bindings']} />}
          copyIconProps={{ tooltipText: '复制该上游绑定' }}
          deleteIconProps={{ tooltipText: '删除该上游绑定' }}
          creatorButtonProps={{ creatorButtonText: '添加上游绑定' }}
          creatorRecord={() => newBindingForm()}
          itemRender={({ listDom, action }, { index }) => (
            <Card size="small" type="inner" style={{ marginBottom: 12 }} title={`上游绑定 #${index + 1}`} extra={action}>
              {listDom}
            </Card>
          )}
        >
          <ProFormGroup>
            <ProFormText
              name="code"
              label={L['binding.code']}
              tooltip={T['binding.code']}
              width="sm"
              rules={[{ required: true, message: '绑定代码（code）必填' }]}
            />
            <ProFormSelect
              name="protocol"
              label={L['binding.protocol']}
              tooltip={T['binding.protocol']}
              width="md"
              options={PROTOCOL_OPTIONS}
              fieldProps={{ showSearch: true, optionFilterProp: 'label' }}
              rules={[{ required: true, message: '上游协议（protocol）必填' }]}
            />
            <ProFormText
              name="upstreamModel"
              label={L['binding.upstreamModel']}
              tooltip={T['binding.upstreamModel']}
              width="md"
              placeholder="例如 hy4-flash"
            />
          </ProFormGroup>
          <ProFormGroup>
            <ProFormText
              name="apiSuffix"
              label={L['binding.apiSuffix']}
              tooltip={T['binding.apiSuffix']}
              width="md"
              placeholder="例如 /chat/completions"
            />
            <ProFormText
              name="apiVersion"
              label={L['binding.apiVersion']}
              tooltip={T['binding.apiVersion']}
              width="xs"
              placeholder="例如 v1"
            />
            <ProFormText
              name="taskQuerySuffix"
              label={L['binding.taskQuerySuffix']}
              tooltip={T['binding.taskQuerySuffix']}
              width="md"
              placeholder="例如 /tasks/{task_id}"
            />
          </ProFormGroup>
          <ProFormGroup>
            <ProFormSwitch name="enabled" label={L['binding.enabled']} tooltip={T['binding.enabled']} />
            <ProFormSwitch
              name="defaultBinding"
              label={L['binding.defaultBinding']}
              tooltip={T['binding.defaultBinding']}
            />
          </ProFormGroup>
          <ProFormTextArea
            name="capabilityText"
            label={L['binding.capabilityText']}
            tooltip={T['binding.capabilityText']}
            fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
            rules={[jsonFieldRule('object', L['binding.capabilityText'])]}
          />
          <ProFormTextArea
            name="presentationText"
            label={L['binding.presentationText']}
            tooltip={T['binding.presentationText']}
            fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
            rules={[jsonFieldRule('object', L['binding.presentationText'])]}
          />
          <ProFormTextArea
            name="fixedParametersText"
            label={L['binding.fixedParametersText']}
            tooltip={T['binding.fixedParametersText']}
            fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
            rules={[jsonFieldRule('object', L['binding.fixedParametersText'])]}
          />
          <ProFormTextArea
            name="parameterMappingText"
            label={L['binding.parameterMappingText']}
            tooltip={T['binding.parameterMappingText']}
            fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
            rules={[jsonFieldRule('object', L['binding.parameterMappingText'])]}
          />
          <ProFormTextArea
            name="mappingsText"
            label={L['binding.mappingsText']}
            tooltip={T['binding.mappingsText']}
            fieldProps={{ rows: 2, style: JSON_TEXT_STYLE }}
            rules={[jsonFieldRule('array', L['binding.mappingsText'])]}
          />
        </ProFormList>
      </ProFormList>
    </>
  );
}
