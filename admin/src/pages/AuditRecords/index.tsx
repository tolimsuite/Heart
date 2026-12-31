import React, { useCallback, useMemo, useRef } from 'react';
import { PageContainer, ProTable, type ActionType, type ProColumns } from '@ant-design/pro-components';
import { Alert, Button, Collapse, Descriptions, Space, Tag, Tooltip, Typography } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import { history } from '@umijs/max';
import dayjs from 'dayjs';
import { listModelRegistryAudit, type ModelRegistryAuditItem } from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';
import {
  ACTION_LABELS,
  AUDIT_FIELD_LABELS as AL,
  AUDIT_FIELD_TOOLTIPS as AT,
  FIELD_LABELS,
  FIELD_TOOLTIPS,
  STATUS_LABELS,
  actionLabel,
  boolLabel,
  enumLabel,
  registrySourceLabel,
  type LabelDict,
} from '../GatewayModels/labels';
import { FieldLabel } from '../GatewayModels/FieldLabel';

const ACTION_VALUE_ENUM: Record<string, { text: string }> = Object.fromEntries(
  Object.entries(ACTION_LABELS).map(([value, text]) => [value, { text }]),
);

// 审计 detail 只含标量字段，这里补齐 labels.ts 未登记的 key，不改动已有文案。
const DETAIL_FIELD_LABELS: LabelDict = {
  ...FIELD_LABELS,
  ...AL,
  previous_revision: '原修订号',
  reverted_to: '回退到',
  base_count: '文件基线数',
  override_count: '管理端覆盖数',
  effective_count: '生效模型数',
};

const DETAIL_FIELD_TOOLTIPS: LabelDict = {
  ...FIELD_TOOLTIPS,
  ...AT,
  previous_revision: '原修订号（previous_revision）：本次动作发生前的模型修订号。',
  reverted_to: '回退到（reverted_to）：删除管理端覆盖后模型回到的状态；文件基线（config）或已移除（removed）。',
  base_count: '文件基线数（base_count）：重载后配置文件中的模型数量。',
  override_count: '管理端覆盖数（override_count）：重载后管理端数据库中的覆盖记录数量。',
  effective_count: '生效模型数（effective_count）：重载后实际参与路由的模型数量。',
};

const REVERTED_TO_LABELS: LabelDict = {
  config: '文件基线',
  removed: '已移除',
};

function actionColor(action: string): string {
  if (action.endsWith('.created')) return 'green';
  if (action.endsWith('.updated')) return 'blue';
  if (action.endsWith('.status_changed')) return 'orange';
  if (action.endsWith('.deleted')) return 'red';
  if (action.endsWith('.reloaded')) return 'purple';
  return 'default';
}

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—';
  const parsed = dayjs(value);
  return parsed.isValid() ? parsed.format('YYYY-MM-DD HH:mm:ss') : String(value);
}

function toIso(value: unknown): string | undefined {
  if (!value) return undefined;
  const text = String(value).trim();
  if (!text) return undefined;
  const parsed = dayjs(text);
  return parsed.isValid() ? parsed.toISOString() : text;
}

function jsonBlock(value: unknown): string {
  try {
    return JSON.stringify(value ?? null, null, 2);
  } catch {
    return String(value);
  }
}

function detailFieldLabel(key: string): string {
  return DETAIL_FIELD_LABELS[key] ?? key;
}

function detailValueText(key: string, value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'boolean') return boolLabel(value);
  if (key === 'status') return enumLabel(STATUS_LABELS, String(value));
  if (key === 'source') return registrySourceLabel(String(value));
  if (key === 'reverted_to') return enumLabel(REVERTED_TO_LABELS, String(value));
  if (typeof value === 'object') return jsonBlock(value);
  return String(value);
}

function detailFieldNode(key: string): React.ReactNode {
  if (key in DETAIL_FIELD_LABELS) {
    return <FieldLabel label={DETAIL_FIELD_LABELS[key]} tooltip={DETAIL_FIELD_TOOLTIPS[key]} />;
  }
  return <FieldLabel label={key} tooltip={`未登记的字段（${key}）：labels.ts 中暂无中文标签，按原字段名展示。`} />;
}

function detailValueNode(key: string, value: unknown): React.ReactNode {
  if (value === null || value === undefined || value === '') {
    return <Typography.Text type="secondary">—</Typography.Text>;
  }
  if (typeof value === 'object') {
    return <pre className="heart-json">{jsonBlock(value)}</pre>;
  }
  const text = detailValueText(key, value);
  const raw = String(value);
  if (text === raw) return text;
  return (
    <Tooltip title={`原值：${raw}`}>
      <span>{text}</span>
    </Tooltip>
  );
}

function detailSummary(detail: Record<string, any> | null | undefined): string {
  const entries = Object.entries(detail ?? {});
  if (entries.length === 0) return '{}';
  const text = entries.map(([key, value]) => `${detailFieldLabel(key)}：${detailValueText(key, value)}`).join(' · ');
  return text.length > 180 ? `${text.slice(0, 180)}…` : text;
}

export default function AuditRecordsPage() {
  const actionRef = useRef<ActionType>();
  const initialRouteKey = useMemo(() => {
    if (typeof window === 'undefined') return '';
    return new URLSearchParams(window.location.search).get('route_key') || '';
  }, []);

  const fetchAudit = useCallback(async (params: Record<string, any>) => {
    try {
      const result = await listModelRegistryAudit({
        route_key: typeof params.route_key === 'string' ? params.route_key.trim() : undefined,
        action: params.action || undefined,
        actor: typeof params.actor === 'string' ? params.actor.trim() : undefined,
        created_from: toIso(params.created_from),
        created_to: toIso(params.created_to),
        page: Number(params.current) || 1,
        page_size: Number(params.pageSize) || 20,
      });
      return { data: result.items, total: result.total, success: true };
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '加载审计记录失败');
      }
      return { data: [], total: 0, success: false };
    }
  }, []);

  const columns: ProColumns<ModelRegistryAuditItem>[] = [
    {
      title: AL.route_key,
      tooltip: AT.route_key,
      dataIndex: 'route_key',
      hideInTable: true,
      fieldProps: { placeholder: '按路由键过滤，例如 tencent:hy4-flash' },
    },
    {
      title: AL.action,
      tooltip: AT.action,
      dataIndex: 'action',
      hideInTable: true,
      valueEnum: ACTION_VALUE_ENUM,
      fieldProps: { allowClear: true, showSearch: true, placeholder: '请选择动作' },
    },
    {
      title: AL.actor,
      tooltip: AT.actor,
      dataIndex: 'actor',
      hideInTable: true,
      fieldProps: { placeholder: '操作人用户 ID，例如 heart-gateway-ui-verifier' },
    },
    {
      title: AL.created_range,
      tooltip: AT.created_range,
      dataIndex: 'created_range',
      hideInTable: true,
      valueType: 'dateTimeRange',
      fieldProps: {
        showTime: true,
        format: 'YYYY-MM-DD HH:mm:ss',
        placeholder: ['开始时间', '结束时间'],
      },
      search: {
        transform: (value: any) => ({ created_from: value?.[0], created_to: value?.[1] }),
      },
    },
    {
      title: AL.created_at,
      tooltip: AT.created_at,
      dataIndex: 'created_at',
      hideInSearch: true,
      width: 165,
      render: (_, record) => formatDateTime(record.created_at),
    },
    { title: AL.actor, tooltip: AT.actor, dataIndex: 'actor', hideInSearch: true, width: 135, ellipsis: true },
    {
      title: AL.action,
      tooltip: AT.action,
      dataIndex: 'action',
      hideInSearch: true,
      width: 270,
      render: (_, record) => (
        <Tooltip title={'动作（action）原值：' + (record.action || '—')}>
          <Tag color={actionColor(record.action || '')}>{actionLabel(record.action)}</Tag>
        </Tooltip>
      ),
    },
    {
      title: AL.route_key,
      tooltip: AT.route_key,
      dataIndex: 'route_key',
      hideInSearch: true,
      width: 250,
      copyable: true,
      ellipsis: true,
      render: (_, record) => record.route_key || '—',
    },
    {
      title: AL.revision,
      tooltip: AT.revision,
      dataIndex: 'revision',
      hideInSearch: true,
      width: 95,
      align: 'right',
      render: (_, record) => (record.revision === null || record.revision === undefined ? '—' : record.revision),
    },
    {
      title: AL.detail,
      tooltip: AT.detail,
      dataIndex: 'detail',
      hideInSearch: true,
      width: 280,
      ellipsis: true,
      render: (_, record) => (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {detailSummary(record.detail)}
        </Typography.Text>
      ),
    },
  ];

  return (
    <PageContainer
      header={{
        title: '审计记录',
        subTitle: '模型注册表审计 · 按创建时间倒序',
      }}
    >
      {initialRouteKey ? (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message={`已按路由键筛选：${initialRouteKey}（来自模型列表「历史」）`}
        />
      ) : null}
      <ProTable<ModelRegistryAuditItem>
        headerTitle="模型注册表审计"
        actionRef={actionRef}
        rowKey="id"
        columns={columns}
        request={fetchAudit}
        form={{ initialValues: initialRouteKey ? { route_key: initialRouteKey } : undefined }}
        dateFormatter="string"
        search={{ labelWidth: 'auto', span: 8, defaultCollapsed: false }}
        pagination={{ defaultPageSize: 20, showSizeChanger: true, pageSizeOptions: [10, 20, 50, 100] }}
        options={{ reload: false, density: false, setting: true, fullScreen: false }}
        scroll={{ x: 1310 }}
        expandable={{
          expandedRowRender: (record) => {
            const entries = Object.entries(record.detail ?? {});
            return (
              <Space direction="vertical" size={8} style={{ width: '100%' }}>
                <Descriptions size="small" column={2} bordered>
                  {entries.map(([key, value]) => (
                    <Descriptions.Item key={key} label={detailFieldNode(key)}>
                      {detailValueNode(key, value)}
                    </Descriptions.Item>
                  ))}
                </Descriptions>
                <Collapse
                  size="small"
                  items={[
                    {
                      key: 'raw',
                      label: '原始 JSON',
                      children: <pre className="heart-json">{jsonBlock(record.detail)}</pre>,
                    },
                  ]}
                />
                {record.route_key && record.route_key !== '*' ? (
                  <Button
                    size="small"
                    onClick={() => history.push(`/gateway/models?route_key=${encodeURIComponent(record.route_key as string)}`)}
                  >
                    在模型列表中查看
                  </Button>
                ) : null}
              </Space>
            );
          },
          rowExpandable: (record) => Boolean(record.detail && Object.keys(record.detail).length > 0),
        }}
        toolBarRender={() => [
          <Button key="refresh" icon={<ReloadOutlined />} onClick={() => actionRef.current?.reload()}>
            刷新
          </Button>,
        ]}
      />
    </PageContainer>
  );
}
