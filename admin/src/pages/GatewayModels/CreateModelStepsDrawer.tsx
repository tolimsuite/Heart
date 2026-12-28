import React, { useEffect, useMemo, useState } from 'react';
import { StepsForm } from '@ant-design/pro-components';
import { Alert, Drawer, Select, Space, Tag, Typography } from 'antd';
import { BasicFields, CapabilitiesFields } from './ModelFields';
import { buildCopyInitialValues, buildCreateInitialValues, buildModelEntry, type ModelFormValues } from './modelForm';
import {
  createModelRegistry,
  getModelRegistryDetail,
  validateModelRegistry,
  validationIssuesFromError,
  type ModelRegistryDetailResponse,
  type ModelRegistryValidationIssue,
} from '../../services/modelRegistry';
import {
  registryTemplateOptions,
  uniqueProviders,
  uniqueVendors,
  useRegistryCatalog,
} from './registryCatalog';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';

interface Props {
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
  copyFromRouteKey?: string | null;
}

export default function CreateModelStepsDrawer({ open, onClose, onSaved, copyFromRouteKey = null }: Props) {
  const [issues, setIssues] = useState<ModelRegistryValidationIssue[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [templateDetail, setTemplateDetail] = useState<ModelRegistryDetailResponse | null>(null);
  const [templateNonce, setTemplateNonce] = useState(0);
  const [templateLoading, setTemplateLoading] = useState(false);
  const [templateError, setTemplateError] = useState<string | null>(null);
  const [pickedRouteKey, setPickedRouteKey] = useState<string | undefined>(undefined);
  const catalog = useRegistryCatalog(open);
  const providerSuggestions = useMemo(() => uniqueProviders(catalog.items), [catalog.items]);
  const vendorSuggestions = useMemo(() => uniqueVendors(catalog.items), [catalog.items]);
  const templateOptions = useMemo(() => registryTemplateOptions(catalog.items), [catalog.items]);
  const initialValues = useMemo(
    () => (templateDetail ? buildCopyInitialValues(templateDetail) : buildCreateInitialValues()),
    [templateDetail, templateNonce],
  );

  const showTemplateError = (error: unknown) => {
    let messageText: string;
    if (isApiRequestError(error)) {
      messageText = error.message;
      if (!error.notified) feedback.error(error.message);
    } else {
      messageText = (error as Error)?.message ?? '读取模板模型失败';
      feedback.error(messageText);
    }
    setTemplateError(messageText);
  };

  const handleSelectTemplate = async (routeKey?: string) => {
    if (!routeKey) {
      setPickedRouteKey(undefined);
      setTemplateDetail(null);
      setTemplateError(null);
      setIssues([]);
      setTemplateNonce((value) => value + 1);
      return;
    }
    setPickedRouteKey(routeKey);
    setTemplateLoading(true);
    setTemplateError(null);
    try {
      const detail = await getModelRegistryDetail(routeKey);
      setTemplateDetail(detail);
      setIssues([]);
      setTemplateNonce((value) => value + 1);
      feedback.success(`已载入模板 ${detail.route_key}，请填写新的路由键与上游模型名`);
    } catch (error: unknown) {
      showTemplateError(error);
    } finally {
      setTemplateLoading(false);
    }
  };

  useEffect(() => {
    if (!open || !copyFromRouteKey) return undefined;
    let cancelled = false;
    setPickedRouteKey(copyFromRouteKey);
    setTemplateLoading(true);
    setTemplateError(null);
    getModelRegistryDetail(copyFromRouteKey)
      .then((detail) => {
        if (cancelled) return;
        setTemplateDetail(detail);
        setIssues([]);
        setTemplateNonce((value) => value + 1);
      })
      .catch((error: unknown) => {
        if (!cancelled) showTemplateError(error);
      })
      .finally(() => {
        if (!cancelled) setTemplateLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // Only reload the seed when the drawer opens or the requested copy source changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, copyFromRouteKey]);

  const handleFinish = async (values: ModelFormValues) => {
    setIssues([]);
    let entry;
    try {
      entry = buildModelEntry(values);
    } catch (error: any) {
      feedback.error(error?.message ?? '表单数据无法转换为模型条目');
      return false;
    }
    setSubmitting(true);
    try {
      const validation = await validateModelRegistry(entry, 'create');
      if (validation && validation.valid === false) {
        setIssues(validation.errors ?? []);
        return false;
      }
      const created = await createModelRegistry(entry);
      feedback.success(`已创建 ${created.route_key}，修订号 ${created.revision}`);
      onSaved();
      return true;
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (error.status === 422) {
          const nextIssues = validationIssuesFromError(error);
          setIssues(nextIssues);
          if (nextIssues.length === 0) feedback.error(error.message);
          return false;
        }
        if (error.status === 409) {
          const details = error.details as { route_key?: string; current_revision?: number };
          setIssues([
            {
              path: 'route_key',
              message: `${error.message}（route_key=${details?.route_key ?? entry.route_key}）`,
              code: error.code || 'conflict',
            },
          ]);
          return false;
        }
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '创建失败');
      }
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Drawer
      title="添加模型"
      width={1120}
      open={open}
      onClose={onClose}
      destroyOnHidden
      maskClosable={false}
      keyboard={false}
      styles={{ body: { paddingTop: 12 } }}
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="从已有模型复制（模板预填，来自真实 Heart 注册表）"
        description="选择一条已有模型作为模板，将预填接入渠道、厂商、输出模态、任务类型、编排管线、上游接入设置、价格、限流、模型能力标记与能力定义。路由键与上游模型名会清空，必须重新填写；展示名称自动追加「（副本）」。所有字段可继续编辑，提交时仍先校验再创建。"
      />
      <Space wrap style={{ marginBottom: 12 }}>
        <Typography.Text strong>模板：</Typography.Text>
        <Select
          aria-label="从已有模型复制"
          style={{ width: 560, maxWidth: '100%' }}
          showSearch
          optionFilterProp="label"
          allowClear
          loading={catalog.loading || templateLoading}
          value={pickedRouteKey}
          placeholder={catalog.loading ? '正在加载真实 Heart 注册表模型列表…' : `搜索/选择已有模型（${catalog.items.length} 条）`}
          options={templateOptions}
          onChange={(value) => void handleSelectTemplate(value)}
          notFoundContent={catalog.loading ? '加载中…' : '无匹配模型'}
        />
        {templateDetail ? (
          <Tag color="blue">模板 · {templateDetail.route_key}（修订号 {templateDetail.revision}）</Tag>
        ) : null}
      </Space>
      {catalog.errorText ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message="模板列表加载失败"
          description={catalog.errorText}
        />
      ) : null}
      {templateError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message="读取模板模型失败"
          description={templateError}
        />
      ) : null}
      {issues.length > 0 ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={`服务端校验失败（${issues.length} 项）`}
          description={(
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {issues.map((issue, index) => (
                <li key={`${issue.path}-${index}`}>
                  <Typography.Text code>{issue.path || '(body)'}</Typography.Text>{' '}
                  <span>{issue.message}</span>{' '}
                  <Typography.Text type="secondary">[{issue.code}]</Typography.Text>
                </li>
              ))}
            </ul>
          )}
        />
      ) : null}
      {templateLoading && !templateDetail ? (
        <Alert
          type="info"
          showIcon
          message={`正在读取模板 ${pickedRouteKey ?? copyFromRouteKey ?? ''} 的完整定义…`}
        />
      ) : (
        <StepsForm<ModelFormValues>
          key={templateNonce}
          onFinish={handleFinish}
          stepsProps={{ size: 'small' }}
          submitter={{ searchConfig: { submitText: '校验并创建', resetText: '清空' } }}
        >
          <StepsForm.StepForm name="basic" title="基础信息" initialValues={initialValues}>
            <BasicFields providerSuggestions={providerSuggestions} vendorSuggestions={vendorSuggestions} />
          </StepsForm.StepForm>
          <StepsForm.StepForm name="capabilities" title="能力定义" initialValues={initialValues}>
            <CapabilitiesFields templateOptions={templateOptions} />
          </StepsForm.StepForm>
        <StepsForm.StepForm name="review" title="校验并创建">
          <Alert
            type="info"
            showIcon
            message="提交前会先调用 Heart 校验（创建模式）"
            description="校验通过后才会提交并创建模型；若服务端返回 422，会在此抽屉顶部显示服务端校验错误的位置、说明和错误码原文。每个启用的能力需恰好有 1 个默认能力，且每个启用的能力需恰好有 1 个启用的默认上游绑定。"
          />
        </StepsForm.StepForm>
        </StepsForm>
      )}
    </Drawer>
  );
}
