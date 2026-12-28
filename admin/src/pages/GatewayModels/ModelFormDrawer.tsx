import React, { useMemo, useRef, useState } from 'react';
import { DrawerForm, type ProFormInstance } from '@ant-design/pro-components';
import { Alert, Button, Typography } from 'antd';
import { BasicFields, CapabilitiesFields } from './ModelFields';
import { buildEditInitialValues, buildModelEntry, issuePathToFormName, type ModelFormValues } from './modelForm';
import {
  getModelRegistryDetail,
  updateModelRegistry,
  validateModelRegistry,
  validationIssuesFromError,
  type ModelRegistryDetailResponse,
  type ModelRegistryValidationIssue,
} from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';
import { registryTemplateOptions, uniqueProviders, uniqueVendors, useRegistryCatalog } from './registryCatalog';
import { registrySourceLabel } from './labels';

export interface ModelEditState {
  detail: ModelRegistryDetailResponse;
  nonce: number;
}

interface Props {
  state: ModelEditState;
  onClose: () => void;
  onSaved: () => void;
  onRefreshDetail: (detail: ModelRegistryDetailResponse) => void;
}

interface ConflictState {
  expectedRevision?: number;
  currentRevision?: number;
  message: string;
}

export default function ModelFormDrawer({ state, onClose, onSaved, onRefreshDetail }: Props) {
  const formRef = useRef<ProFormInstance<ModelFormValues>>();
  const [issues, setIssues] = useState<ModelRegistryValidationIssue[]>([]);
  const [conflict, setConflict] = useState<ConflictState | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const initialValues = useMemo(() => buildEditInitialValues(state.detail), [state.detail]);
  const catalog = useRegistryCatalog(true);
  const providerSuggestions = useMemo(() => uniqueProviders(catalog.items), [catalog.items]);
  const vendorSuggestions = useMemo(() => uniqueVendors(catalog.items), [catalog.items]);
  const templateOptions = useMemo(() => registryTemplateOptions(catalog.items), [catalog.items]);

  const applyIssuesToForm = (nextIssues: ModelRegistryValidationIssue[]) => {
    const fields = nextIssues
      .map((issue) => ({ name: issuePathToFormName(issue.path), errors: [issue.message] }))
      .filter((item): item is { name: (string | number)[]; errors: string[] } => Array.isArray(item.name));
    if (fields.length > 0) {
      try {
        formRef.current?.setFields(fields as any);
      } catch {
        // The server issue list below the header still shows the original error text.
      }
    }
  };

  const handleFinish = async (values: ModelFormValues) => {
    setIssues([]);
    setConflict(null);
    let entry;
    try {
      entry = buildModelEntry(values, state.detail);
    } catch (error: any) {
      feedback.error(error?.message ?? '表单数据无法转换为模型条目');
      return false;
    }
    setSubmitting(true);
    try {
      const validation = await validateModelRegistry(entry, 'update');
      if (validation && validation.valid === false) {
        setIssues(validation.errors ?? []);
        return false;
      }
      const saved = await updateModelRegistry(state.detail.route_key, state.detail.revision, entry);
      feedback.success(`已保存 ${saved.route_key}，修订号 ${saved.revision}`);
      onSaved();
      return true;
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (error.status === 422) {
          const nextIssues = validationIssuesFromError(error);
          setIssues(nextIssues);
          if (nextIssues.length > 0) applyIssuesToForm(nextIssues);
          else feedback.error(error.message);
          return false;
        }
        if (error.status === 409) {
          const details = error.details as { expected_revision?: number; current_revision?: number };
          setConflict({
            expectedRevision: details?.expected_revision,
            currentRevision: details?.current_revision,
            message: error.message,
          });
          return false;
        }
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '保存失败');
      }
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  const handleRefreshDetail = async () => {
    setRefreshing(true);
    try {
      const fresh = await getModelRegistryDetail(state.detail.route_key);
      setConflict(null);
      setIssues([]);
      onRefreshDetail(fresh);
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '刷新详情失败');
      }
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <DrawerForm<ModelFormValues>
      title={`编辑模型 · 修订号 ${state.detail.revision}`}
      open
      width={1120}
      formRef={formRef}
      initialValues={initialValues}
      onFinish={handleFinish}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onClose();
      }}
      drawerProps={{ destroyOnClose: true, maskClosable: false, keyboard: false }}
      submitter={{
        searchConfig: { submitText: '校验并保存', resetText: '取消' },
        resetButtonProps: { onClick: () => onClose() },
        submitButtonProps: { loading: submitting },
      }}
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message={`将按期望修订号 ${state.detail.revision} 更新 ${state.detail.route_key}`}
        description={`配置来源：${registrySourceLabel(state.detail.source)}；启用状态：${state.detail.enabled ? '启用' : '停用'}。保存前先校验（更新模式），校验失败（422）会展示服务端字段错误；修订号冲突（409）表示数据已被更新，请刷新最新详情后重试。`}
      />
      {conflict ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message="保存失败：修订号冲突（409）"
          description={`你提交的期望修订号是 ${conflict.expectedRevision ?? '?'}，服务端当前修订号是 ${conflict.currentRevision ?? '?'}。请刷新最新详情后重试，不会自动覆盖。`}
          action={(
            <Button size="small" type="primary" loading={refreshing} onClick={handleRefreshDetail}>
              刷新最新详情
            </Button>
          )}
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
      <BasicFields routeKeyDisabled providerSuggestions={providerSuggestions} vendorSuggestions={vendorSuggestions} />
      <CapabilitiesFields templateOptions={templateOptions} />
    </DrawerForm>
  );
}
