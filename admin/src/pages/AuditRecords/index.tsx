import React, { useCallback, useMemo, useRef } from 'react';
import { PageContainer, ProTable, type ActionType, type ProColumns } from '@ant-design/pro-components';
import { Alert, Button, Tag, Tooltip, Typography } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { listModelRegistryAudit, type ModelRegistryAuditItem } from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';
import {
  ACTION_LABELS,
  AUDIT_FIELD_LABELS as AL,
  AUDIT_FIELD_TOOLTIPS as AT,
  actionLabel,
} from '../GatewayModels/labels';
import AppearanceControl from '../../components/AppearanceControl';

const ACTION_VALUE_ENUM: Record<string, { text: string }> = Object.fromEntries(
  Object.entries(ACTION_LABELS).map(([value, text]) => [value, { text }]),
);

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

function detailSummary(detail: Record<string, any> | null | undefined): string {
  if (!detail || Object.keys(detail).length === 0) return '{}';
  try {
    const text = JSON.stringify(detail);
    return text.length > 180 ? `${text.slice(0, 180)}…` : text;
  } catch {
    return String(detail);
  }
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
        <Typography.Text code type="secondary" style={{ fontSize: 12 }}>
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
        extra: [<AppearanceControl key="appearance" />],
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
          expandedRowRender: (record) => (
            <pre className="heart-json">{JSON.stringify(record.detail ?? {}, null, 2)}</pre>
          ),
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
