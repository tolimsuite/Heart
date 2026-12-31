import React, { useCallback, useEffect, useState } from 'react';
import { ProDescriptions } from '@ant-design/pro-components';
import { Alert, Button, Card, Collapse, Descriptions, Drawer, Space, Tabs, Tag, Tooltip, Typography } from 'antd';
import dayjs from 'dayjs';
import { getModelRegistryDetail, type ModelRegistryDetailResponse } from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';
import {
  AVAILABILITY_LABELS,
  EVIDENCE_STATUS_LABELS,
  FIELD_LABELS as L,
  FIELD_TOOLTIPS as T,
  GENERATE_MODE_LABELS,
  HARNESS_PRODUCT_LABELS,
  MODALITY_LABELS,
  STATUS_LABELS,
  boolLabel,
  enumLabel,
  registrySourceLabel,
} from './labels';
import { FieldLabel } from './FieldLabel';

interface Props {
  open: boolean;
  routeKey: string | null;
  onClose: () => void;
  onEdit: (detail: ModelRegistryDetailResponse) => void;
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—';
  const parsed = dayjs(value);
  return parsed.isValid() ? parsed.format('YYYY-MM-DD HH:mm:ss') : String(value);
}

function jsonBlock(value: unknown): string {
  try {
    return JSON.stringify(value ?? null, null, 2);
  } catch {
    return String(value);
  }
}

function fieldLabel(key: string) {
  return <FieldLabel label={L[key] ?? key} tooltip={T[key]} />;
}

function enumValue(map: Record<string, string>, value: string | null | undefined, empty = '—') {
  if (value === null || value === undefined || value === '') {
    return <Typography.Text type="secondary">{empty}</Typography.Text>;
  }
  return (
    <Tooltip title={'原值：' + value}>
      <span>{enumLabel(map, value, empty)}</span>
    </Tooltip>
  );
}

export default function ModelDetailDrawer({ open, routeKey, onClose, onEdit }: Props) {
  const [detail, setDetail] = useState<ModelRegistryDetailResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  const load = useCallback(async (key: string) => {
    setLoading(true);
    setErrorText(null);
    try {
      const response = await getModelRegistryDetail(key);
      setDetail(response);
    } catch (error: unknown) {
      setDetail(null);
      if (isApiRequestError(error)) {
        setErrorText(`${error.message}${error.code ? `（${error.code}）` : ''}`);
        if (!error.notified && error.status !== 401) feedback.error(error.message);
      } else {
        setErrorText((error as Error)?.message ?? '加载详情失败');
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open && routeKey) {
      void load(routeKey);
    } else if (!open) {
      setDetail(null);
      setErrorText(null);
    }
  }, [open, routeKey, load]);

  const capabilities = detail?.model?.capability_definitions ?? [];
  const flatData = detail
    ? {
        ...detail.model,
        route_key: detail.route_key,
        revision: detail.revision,
        source: detail.source,
        enabled: detail.enabled,
        overridden: detail.overridden,
        created_by: detail.created_by,
        updated_by: detail.updated_by,
        created_at: detail.created_at,
        updated_at: detail.updated_at,
      }
    : {};

  return (
    <Drawer
      title="模型详情"
      width={920}
      open={open}
      onClose={onClose}
      destroyOnHidden
      extra={(
        <Space>
          <Button onClick={() => routeKey && void load(routeKey)} loading={loading}>刷新</Button>
          <Button type="primary" disabled={!detail} onClick={() => detail && onEdit(detail)}>编辑</Button>
        </Space>
      )}
    >
      {errorText ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message="加载模型详情失败"
          description={errorText}
          action={<Button size="small" onClick={() => routeKey && void load(routeKey)}>重试</Button>}
        />
      ) : null}
      {detail ? (
        <Tabs
          defaultActiveKey="overview"
          items={[
            {
              key: 'overview',
              label: '概览',
              children: (
                <>
                  <ProDescriptions
                    title="基本信息"
                    dataSource={flatData}
                    column={2}
                    bordered
                    size="small"
                    loading={loading}
                  >
                    <ProDescriptions.Item label={fieldLabel('route_key')} dataIndex="route_key" copyable span={2} />
                    <ProDescriptions.Item label={fieldLabel('display_name')} dataIndex="display_name" render={(_, record) => record.display_name || '—'} />
                    <ProDescriptions.Item label={fieldLabel('provider')} dataIndex="provider" />
                    <ProDescriptions.Item label={fieldLabel('vendor')} dataIndex="vendor" />
                    <ProDescriptions.Item label={fieldLabel('model_name')} dataIndex="model_name" />
                    <ProDescriptions.Item label={fieldLabel('modality')} dataIndex="modality" render={(_, record) => enumValue(MODALITY_LABELS, record.modality)} />
                    <ProDescriptions.Item label={fieldLabel('task')} dataIndex="task" render={(_, record) => record.task || '—'} />
                    <ProDescriptions.Item label={fieldLabel('harness_product')} dataIndex="harness_product" render={(_, record) => enumValue(HARNESS_PRODUCT_LABELS, record.harness_product)} />
                    <ProDescriptions.Item label={fieldLabel('status')} dataIndex="status" render={(_, record) => enumValue(STATUS_LABELS, record.status)} />
                    <ProDescriptions.Item label={fieldLabel('enabled')} dataIndex="enabled" render={(_, record) => (record.enabled ? '启用' : '停用')} />
                    <ProDescriptions.Item
                      label={fieldLabel('source')}
                      dataIndex="source"
                      render={(_, record) => (
                        <Tooltip title={'配置来源（source）：' + (record.source || '—')}>
                          <span>{registrySourceLabel(record.source)}</span>
                        </Tooltip>
                      )}
                    />
                    <ProDescriptions.Item label={fieldLabel('revision')} dataIndex="revision" />
                    <ProDescriptions.Item label={fieldLabel('updated_by')} dataIndex="updated_by" render={(_, record) => record.updated_by || '—'} />
                    <ProDescriptions.Item label={fieldLabel('updated_at')} dataIndex="updated_at" render={(_, record) => formatDateTime(record.updated_at)} />
                  </ProDescriptions>

                  <Collapse
                    style={{ marginTop: 12 }}
                    size="small"
                    items={[
                      {
                        key: 'more',
                        label: '更多配置信息',
                        children: (
                          <ProDescriptions dataSource={flatData} column={2} bordered size="small" loading={loading}>
                            <ProDescriptions.Item label={fieldLabel('availability')} dataIndex="availability" render={(_, record) => enumValue(AVAILABILITY_LABELS, record.availability)} />
                            <ProDescriptions.Item label={fieldLabel('priority')} dataIndex="priority" />
                            <ProDescriptions.Item label={fieldLabel('region')} dataIndex="region" render={(_, record) => record.region || '—'} />
                            <ProDescriptions.Item label={fieldLabel('version')} dataIndex="version" render={(_, record) => record.version || '—'} />
                            <ProDescriptions.Item label={fieldLabel('overridden')} dataIndex="overridden" render={(_, record) => boolLabel(record.overridden)} />
                            <ProDescriptions.Item label={fieldLabel('created_by')} dataIndex="created_by" render={(_, record) => record.created_by || '—'} />
                            <ProDescriptions.Item label={fieldLabel('created_at')} dataIndex="created_at" render={(_, record) => formatDateTime(record.created_at)} span={2} />
                          </ProDescriptions>
                        ),
                      },
                    ]}
                  />
                </>
              ),
            },
            {
              key: 'capabilities',
              label: (
                <>
                  <FieldLabel label={L.capability_definitions} tooltip={T.capability_definitions} />（{capabilities.length}）
                </>
              ),
              children: (
                <>
                  {capabilities.length === 0 ? (
                    <Typography.Text type="secondary">（暂无能力定义）</Typography.Text>
                  ) : (
                    capabilities.map((capability, index) => (
                      <Card
                        key={`${capability.code ?? 'cap'}-${index}`}
                        size="small"
                        style={{ marginBottom: 12 }}
                        title={(
                          <Space wrap>
                            <Typography.Text strong>{capability.label || capability.code || `能力 #${index + 1}`}</Typography.Text>
                            <Tooltip title={'生成方式（generateMode）原值：' + (capability.generateMode || '—')}>
                              <Tag color="processing">{enumLabel(GENERATE_MODE_LABELS, capability.generateMode)}</Tag>
                            </Tooltip>
                            {capability.enabled ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>}
                            {capability.defaultCapability ? <Tag color="blue">默认能力</Tag> : null}
                          </Space>
                        )}
                      >
                        <Descriptions size="small" column={2}>
                          <Descriptions.Item label={<FieldLabel label={L['capability.code']} tooltip={T['capability.code']} />}>{capability.code || '—'}</Descriptions.Item>
                          <Descriptions.Item label={<FieldLabel label={L['capability.generateMode']} tooltip={T['capability.generateMode']} />}>{enumValue(GENERATE_MODE_LABELS, capability.generateMode)}</Descriptions.Item>
                          <Descriptions.Item label={<FieldLabel label={L['capability.evidenceStatus']} tooltip={T['capability.evidenceStatus']} />}>{enumValue(EVIDENCE_STATUS_LABELS, capability.evidenceStatus)}</Descriptions.Item>
                          <Descriptions.Item label={<FieldLabel label={L['capability.bindings']} tooltip={T['capability.bindings']} />}>{(capability.bindings ?? []).length}</Descriptions.Item>
                        </Descriptions>
                        <Collapse
                          size="small"
                          items={[
                            {
                              key: 'parameters',
                              label: <><FieldLabel label={L['capability.parameters']} tooltip={T['capability.parameters']} />（{(capability.parameters ?? []).length}）</>,
                              children: <pre className="heart-json">{jsonBlock(capability.parameters)}</pre>,
                            },
                            {
                              key: 'rules',
                              label: <><FieldLabel label={L['capability.rules']} tooltip={T['capability.rules']} />（{(capability.rules ?? []).length}）</>,
                              children: <pre className="heart-json">{jsonBlock(capability.rules)}</pre>,
                            },
                            {
                              key: 'presentation',
                              label: <FieldLabel label={L['capability.presentation']} tooltip={T['capability.presentation']} />,
                              children: <pre className="heart-json">{jsonBlock(capability.presentation)}</pre>,
                            },
                            {
                              key: 'bindings',
                              label: <><FieldLabel label={L['capability.bindings']} tooltip={T['capability.bindings']} />（{(capability.bindings ?? []).length}）</>,
                              children: <pre className="heart-json">{jsonBlock(capability.bindings)}</pre>,
                            },
                          ]}
                        />
                      </Card>
                    ))
                  )}
                </>
              ),
            },
            {
              key: 'raw',
              label: '原始 JSON',
              children: (
                <>
                  <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
                    模型条目（model）的完整原始 JSON，未做任何字段裁剪。
                  </Typography.Paragraph>
                  <pre className="heart-json">{jsonBlock(detail.model)}</pre>
                </>
              ),
            },
          ]}
        />
      ) : loading ? (
        <Typography.Text type="secondary">正在加载 {routeKey} 的详情…</Typography.Text>
      ) : null}
    </Drawer>
  );
}
