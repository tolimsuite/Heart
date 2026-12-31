import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { PageContainer, ProTable, type ProColumns } from '@ant-design/pro-components';
import { Alert, Button, Card, Col, Descriptions, Empty, Row, Select, Space, Statistic, Switch, Table, Tag, Tooltip, Typography, theme } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { ReloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import {
  getRightHandIntegration,
  type RightHandIntegrationCheck,
  type RightHandIntegrationResponse,
  type RightHandRecentCall,
  type RightHandTopError,
} from '../../services/righthandIntegration';
import { isApiRequestError } from '../../services/http';
import { feedback } from '../../utils/feedback';

const CHECK_LABELS: Record<string, string> = {
  health: 'Heart 健康',
  auth_enabled: '认证已启用',
  service_token_configured: '服务令牌已配置',
  default_tenant: '默认租户',
  allowed_tenants: '服务令牌租户白名单',
  task_engine: '任务引擎',
  scheduler_enabled: '调度器',
  task_timeout_ms: '任务超时（ms）',
  registry: '模型注册表',
};

const LIMIT_OPTIONS = [
  { value: 20, label: '最近 20 条' },
  { value: 50, label: '最近 50 条' },
  { value: 100, label: '最近 100 条' },
];

const AUTO_REFRESH_INTERVAL_MS = 30_000;

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—';
  const parsed = dayjs(value);
  return parsed.isValid() ? parsed.format('YYYY-MM-DD HH:mm:ss') : String(value);
}

function summarize(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try {
    const text = JSON.stringify(value);
    if (text === undefined) return String(value);
    return text.length > 240 ? `${text.slice(0, 240)}…` : text;
  } catch {
    return String(value);
  }
}

function statusColor(status: string | null | undefined): string {
  const normalized = String(status || '').toLowerCase();
  if (normalized === 'success' || normalized === 'succeeded') return 'green';
  if (normalized === 'failed' || normalized === 'timeout') return 'red';
  if (normalized === 'canceled') return 'orange';
  if (normalized === 'running' || normalized === 'polling') return 'blue';
  if (normalized === 'queued' || normalized === 'pending') return 'default';
  return 'default';
}

function checkLabel(key: string): string {
  return CHECK_LABELS[key] || key;
}

export default function RightHandIntegrationPage() {
  const { token } = theme.useToken();
  const [limit, setLimit] = useState<number>(20);
  const [data, setData] = useState<RightHandIntegrationResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await getRightHandIntegration(limit);
      setData(result);
    } catch (raw: unknown) {
      const message = isApiRequestError(raw)
        ? raw.message
        : (raw as Error)?.message ?? '加载 RightHand 对接自检失败';
      setError(message);
      if (!(isApiRequestError(raw) && raw.notified)) {
        feedback.error(message);
      }
    } finally {
      setLoading(false);
    }
  }, [limit]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!autoRefresh) return undefined;
    const timer = window.setInterval(() => {
      void load();
    }, AUTO_REFRESH_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [autoRefresh, load]);

  const checks = useMemo(() => {
    const map: Record<string, RightHandIntegrationCheck> = {};
    for (const item of data?.checks ?? []) map[item.key] = item;
    return map;
  }, [data]);

  const registryValue = (checks.registry?.value ?? null) as {
    count?: number;
    version?: string;
    source?: string;
    degraded?: boolean;
  } | null;

  const checkColumns: ColumnsType<RightHandIntegrationCheck> = [
    {
      title: '状态',
      dataIndex: 'ok',
      width: 90,
      render: (ok: boolean) => <Tag color={ok ? 'green' : 'red'}>{ok ? '通过' : '需处理'}</Tag>,
    },
    {
      title: '检查项',
      dataIndex: 'key',
      width: 240,
      render: (key: string) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{checkLabel(key)}</Typography.Text>
          <Typography.Text type="secondary" code>{key}</Typography.Text>
        </Space>
      ),
    },
    {
      title: '当前值',
      dataIndex: 'value',
      render: (value: unknown) => <Typography.Text style={{ wordBreak: 'break-word' }}>{summarize(value)}</Typography.Text>,
    },
    {
      title: '详情',
      dataIndex: 'details',
      width: 260,
      render: (details: unknown) => {
        const text = summarize(details);
        return (
          <Tooltip title={text}>
            <Typography.Text type="secondary" ellipsis style={{ maxWidth: 240 }}>
              {text}
            </Typography.Text>
          </Tooltip>
        );
      },
    },
  ];

  const callColumns: ProColumns<RightHandRecentCall>[] = [
    {
      title: '时间',
      tooltip: '原始字段 time',
      dataIndex: 'time',
      width: 180,
      render: (_, record) => formatDateTime(record.time),
    },
    {
      title: '追踪 ID',
      tooltip: '原始字段 trace_id',
      dataIndex: 'trace_id',
      width: 220,
      render: (_, record) =>
        record.trace_id ? (
          <Typography.Text copyable>{record.trace_id}</Typography.Text>
        ) : (
          '—'
        ),
    },
    {
      title: '任务 ID',
      tooltip: '原始字段 task_id',
      dataIndex: 'task_id',
      width: 210,
      render: (_, record) =>
        record.task_id ? <Typography.Text copyable>{record.task_id}</Typography.Text> : '—',
    },
    {
      title: '路由与模型',
      tooltip: '原始字段 route_key / model',
      dataIndex: 'route_key',
      width: 260,
      render: (_, record) => (
        <Space direction="vertical" size={0}>
          <Typography.Text>{record.route_key || '—'}</Typography.Text>
          <Typography.Text type="secondary">{record.model || '—'}</Typography.Text>
        </Space>
      ),
    },
    {
      title: '状态',
      tooltip: '原始字段 status',
      dataIndex: 'status',
      width: 110,
      render: (_, record) => <Tag color={statusColor(record.status)}>{record.status || '—'}</Tag>,
    },
    {
      title: '耗时',
      tooltip: '原始字段 duration_ms',
      dataIndex: 'duration_ms',
      width: 120,
      render: (_, record) =>
        record.duration_ms === null || record.duration_ms === undefined
          ? '—'
          : `${record.duration_ms} ms`,
    },
    {
      title: '错误',
      tooltip: '原始字段 error_code / error_message',
      dataIndex: 'error_code',
      width: 240,
      render: (_, record) =>
        record.error_code ? (
          <Space direction="vertical" size={0}>
            <Tag color="red">{record.error_code}</Tag>
            {record.error_message ? (
              <Typography.Text type="secondary">{record.error_message}</Typography.Text>
            ) : null}
          </Space>
        ) : (
          '—'
        ),
    },
  ];

  const topErrorColumns: ColumnsType<RightHandTopError> = [
    { title: '排名', width: 70, render: (_value: unknown, _record: RightHandTopError, index: number) => index + 1 },
    {
      title: '错误码',
      dataIndex: 'error_code',
      render: (code: string) => <Typography.Text code>{code}</Typography.Text>,
    },
    { title: '次数', dataIndex: 'count', width: 80 },
    {
      title: '最近发生',
      dataIndex: 'last_seen',
      width: 190,
      render: (value: string | null) => formatDateTime(value),
    },
  ];

  const consumer = data?.consumer;

  return (
    <PageContainer
      title="RightHand 对接"
      subTitle="只读自检：Heart 当前运行配置、模型注册表与最近交互"
      extra={[
        <Space key="auto-refresh" size={4}>
          <Typography.Text type="secondary">自动刷新（30 秒）</Typography.Text>
          <Switch
            size="small"
            checked={autoRefresh}
            onChange={(checked: boolean) => setAutoRefresh(checked)}
          />
        </Space>,
        <Button
          key="refresh"
          icon={<ReloadOutlined />}
          loading={loading}
          onClick={() => void load()}
        >
          刷新
        </Button>,
      ]}
    >
      {error ? (
        <Alert
          type="error"
          showIcon
          message="加载 RightHand 对接自检失败"
          description={error}
          action={
            <Button size="small" onClick={() => void load()}>
              重试
            </Button>
          }
          style={{ marginBottom: 16 }}
        />
      ) : null}

      {!data && loading ? <Card loading bordered /> : null}

      {data ? (
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          <Row gutter={[16, 16]}>
            <Col xs={24} sm={12} lg={6}>
              <Card size="small">
                <Statistic
                  title="健康"
                  value={checks.health?.ok ? '健康' : '异常'}
                  valueStyle={{ color: checks.health?.ok ? token.colorSuccess : token.colorError }}
                />
              </Card>
            </Col>
            <Col xs={24} sm={12} lg={6}>
              <Card size="small">
                <Statistic
                  title="任务引擎"
                  value={String(checks.task_engine?.value ?? '—')}
                  valueStyle={{ color: checks.task_engine?.ok ? token.colorSuccess : token.colorError }}
                />
              </Card>
            </Col>
            <Col xs={24} sm={12} lg={6}>
              <Card size="small">
                <Statistic
                  title="调度器"
                  value={checks.scheduler_enabled?.ok ? '已启用' : '已停用'}
                  valueStyle={{ color: checks.scheduler_enabled?.ok ? token.colorSuccess : token.colorError }}
                />
              </Card>
            </Col>
            <Col xs={24} sm={12} lg={6}>
              <Card size="small">
                <Statistic
                  title="模型注册表"
                  value={registryValue?.count ?? '—'}
                  suffix={"条"}
                  valueStyle={{ color: checks.registry?.ok ? token.colorSuccess : token.colorError }}
                />
                <Typography.Text type="secondary">
                  {registryValue?.version ?? '—'} · {registryValue?.source ?? '—'}
                </Typography.Text>
              </Card>
            </Col>
          </Row>

          {consumer ? (
            <Card size="small" title="接入方（只读，不显示令牌明文）">
              <Descriptions
                size="small"
                column={{ xs: 1, sm: 2, lg: 3 }}
                items={[
                  { key: 'name', label: '名称', children: consumer.name },
                  {
                    key: 'token',
                    label: '服务令牌',
                    children: consumer.service_token_configured ? '已配置' : '未配置',
                  },
                  {
                    key: 'fingerprint',
                    label: '令牌指纹（sha256 前 12 位）',
                    children: consumer.service_token_fingerprint ? (
                      <Typography.Text code copyable>{consumer.service_token_fingerprint}</Typography.Text>
                    ) : (
                      '—'
                    ),
                  },
                  { key: 'auth', label: '认证已启用', children: consumer.auth_enabled ? '是' : '否' },
                  { key: 'tenant', label: '默认租户', children: consumer.default_tenant || '—' },
                  {
                    key: 'allowed',
                    label: '服务令牌租户白名单',
                    children: consumer.allowed_tenants.length ? consumer.allowed_tenants.join(', ') : '—',
                  },
                ]}
              />
            </Card>
          ) : null}

          <Card
            size="small"
            title="自检 checklist"
            extra={<Typography.Text type="secondary">生成时间 {formatDateTime(data.generated_at)}</Typography.Text>}
          >
            <Table<RightHandIntegrationCheck>
              rowKey="key"
              size="small"
              pagination={false}
              columns={checkColumns}
              dataSource={data.checks}
            />
          </Card>

          <Row gutter={[16, 16]}>
            <Col xs={24} lg={12}>
              <Card size="small" title="任务队列（task_queue_job）">
                <Row gutter={16}>
                  <Col span={8}>
                    <Statistic title="queued" value={data.queue.queued ?? '—'} />
                  </Col>
                  <Col span={8}>
                    <Statistic title="running（leased）" value={data.queue.running ?? '—'} />
                  </Col>
                  <Col span={8}>
                    <Statistic title="polling" value={data.queue.polling ?? '—'} />
                  </Col>
                </Row>
                <div style={{ marginTop: 12 }}>
                  {Object.entries(data.queue.state_counts || {}).length ? (
                    <Space wrap>
                      {Object.entries(data.queue.state_counts).map(([state, count]) => (
                        <Tag key={state}>{state}: {count}</Tag>
                      ))}
                    </Space>
                  ) : (
                    <Typography.Text type="secondary">当前无队列记录</Typography.Text>
                  )}
                </div>
                {!data.queue.available ? (
                  <Alert
                    type="warning"
                    showIcon
                    message="队列数据暂不可用"
                    description={data.queue.error || '请查看 Heart 日志'}
                    style={{ marginTop: 12 }}
                  />
                ) : null}
              </Card>
            </Col>
            <Col xs={24} lg={12}>
              <Card
                size="small"
                title={`最近 ${data.top_errors_window.hours} 小时错误码 Top ${data.top_errors_window.limit}`}
              >
                {data.top_errors.length ? (
                  <Table<RightHandTopError>
                    rowKey="error_code"
                    size="small"
                    pagination={false}
                    columns={topErrorColumns}
                    dataSource={data.top_errors}
                  />
                ) : (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={"当前窗口无错误码"}
                  />
                )}
                <Typography.Text type="secondary" style={{ display: 'block', marginTop: 8 }}>
                  窗口起点：{formatDateTime(data.top_errors_window.since)}
                </Typography.Text>
              </Card>
            </Col>
          </Row>

          <Card
            size="small"
            title={`最近交互（最近 ${data.recent_calls_limit} 条）`}
            extra={
              <Space>
                <Typography.Text type="secondary">数量</Typography.Text>
                <Select<number>
                  value={limit}
                  options={LIMIT_OPTIONS}
                  style={{ width: 130 }}
                  onChange={(value: number) => setLimit(value)}
                />
              </Space>
            }
          >
            <ProTable<RightHandRecentCall>
              rowKey={(record) => record.task_id || record.trace_id || record.time || ''}
              search={false}
              options={false}
              pagination={false}
              dataSource={data.recent_calls}
              columns={callColumns}
              scroll={{ x: 1400 }}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无交互记录" /> }}
            />
          </Card>
        </Space>
      ) : null}
    </PageContainer>
  );
}
