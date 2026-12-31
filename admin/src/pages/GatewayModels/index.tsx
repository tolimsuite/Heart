import React, { useCallback, useMemo, useRef, useState } from 'react';
import { PageContainer, ProTable, type ActionType, type ProColumns } from '@ant-design/pro-components';
import { Alert, Button, Dropdown, Popconfirm, Switch, Tag, Tooltip, Typography } from 'antd';
import type { MenuProps } from 'antd';
import { DownOutlined, PlusOutlined, ReloadOutlined, SyncOutlined } from '@ant-design/icons';
import { history } from '@umijs/max';
import {
  deleteModelRegistry,
  getModelRegistryDetail,
  listModelRegistry,
  reloadModelRegistry,
  updateModelRegistryStatus,
  type ModelRegistryDetailResponse,
  type ModelRegistryReloadResponse,
  type ModelRegistrySummary,
} from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';
import { MODALITY_VALUE_ENUM, STATUS_VALUE_ENUM, registrySourceLabel } from './constants';
import { FIELD_LABELS as L, FIELD_TOOLTIPS as T } from './labels';
import CreateModelStepsDrawer from './CreateModelStepsDrawer';
import ModelDetailDrawer, { formatDateTime } from './ModelDetailDrawer';
import ModelFormDrawer, { type ModelEditState } from './ModelFormDrawer';
import RegistryReloadPanel from './RegistryReloadPanel';
import RegistrySummaryBar from './RegistrySummaryBar';
import { uniqueProviders, uniqueVendors } from './registryCatalog';
import { useRefreshableRegistryCatalog } from './useRefreshableRegistryCatalog';

const COLUMNS_STATE_STORAGE_KEY = 'heart-gateway-models-columns-v3';

const DEFAULT_COLUMNS_STATE = {
  provider: { show: false },
  capability_revision: { show: false },
  updated: { show: false },
  capability_count: { show: false },
  revision: { show: false },
  updated_by: { show: false },
  updated_at: { show: false },
};

const SEARCH_SPAN = { xs: 24, sm: 12, md: 8, lg: 8, xl: 6, xxl: 6 };

export default function GatewayModelsPage() {
  const actionRef = useRef<ActionType>();
  // 来自审计记录「在模型列表中查看」的跳转参数；只在挂载时读取一次，重置后清空并移除 URL 参数。
  const initialRouteKey = useMemo(() => {
    if (typeof window === 'undefined') return '';
    return (new URLSearchParams(window.location.search).get('route_key') || '').trim();
  }, []);
  const [routeKeyFilter, setRouteKeyFilter] = useState(initialRouteKey);
  const [createOpen, setCreateOpen] = useState(false);
  const [copyFromKey, setCopyFromKey] = useState<string | null>(null);
  const [editState, setEditState] = useState<ModelEditState | null>(null);
  const [detailState, setDetailState] = useState<{ open: boolean; routeKey: string | null }>({
    open: false,
    routeKey: null,
  });
  const [statusLoading, setStatusLoading] = useState<string | null>(null);
  const [editLoading, setEditLoading] = useState<string | null>(null);
  const [deleteLoading, setDeleteLoading] = useState<string | null>(null);
  const [reloadLoading, setReloadLoading] = useState(false);
  const [reloadRecord, setReloadRecord] = useState<ModelRegistryReloadResponse | null>(null);
  const [pendingDeleteKey, setPendingDeleteKey] = useState<string | null>(null);

  /** 清除来自审计记录的 route_key 筛选：同时去掉 URL 参数，避免刷新后再次带入。 */
  const clearRouteKeyFilter = useCallback(() => {
    if (!routeKeyFilter) return;
    setRouteKeyFilter('');
    if (typeof window !== 'undefined' && window.location.search) {
      const url = new URL(window.location.href);
      url.searchParams.delete('route_key');
      history.replace(`${url.pathname}${url.search}${url.hash}`);
    }
  }, [routeKeyFilter]);

  const catalog = useRefreshableRegistryCatalog();
  const catalogUnavailable = Boolean(catalog.errorText);
  const vendorOptions = useMemo(
    () => uniqueVendors(catalog.items).map((value) => ({ value, label: value })),
    [catalog.items],
  );
  const providerOptions = useMemo(
    () => uniqueProviders(catalog.items).map((value) => ({ value, label: value })),
    [catalog.items],
  );

  const fetchList = useCallback(async (params: Record<string, any>) => {
    try {
      const result = await listModelRegistry({
        keyword: typeof params.keyword === 'string' ? params.keyword.trim() : undefined,
        vendor: typeof params.vendor === 'string' ? params.vendor.trim() : undefined,
        provider: typeof params.provider === 'string' ? params.provider.trim() : undefined,
        modality: params.modality || undefined,
        status: params.status || undefined,
        page: Number(params.current) || 1,
        page_size: Number(params.pageSize) || 20,
      });
      return { data: result.items, total: result.total, success: true };
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '加载模型注册表失败');
      }
      return { data: [], total: 0, success: false };
    }
  }, []);

  const openDetail = (record: ModelRegistrySummary) => {
    setDetailState({ open: true, routeKey: record.route_key });
  };

  const openCopy = (record: ModelRegistrySummary) => {
    setCopyFromKey(record.route_key);
    setCreateOpen(true);
  };

  const openEdit = useCallback(async (routeKey: string) => {
    setEditLoading(routeKey);
    try {
      const detail = await getModelRegistryDetail(routeKey);
      setDetailState({ open: false, routeKey: null });
      setEditState({ detail, nonce: Date.now() });
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '加载模型详情失败');
      }
    } finally {
      setEditLoading(null);
    }
  }, []);

  const handleToggleStatus = async (record: ModelRegistrySummary) => {
    const nextStatus = record.enabled ? 'disabled' : 'active';
    setStatusLoading(record.route_key);
    try {
      const response = await updateModelRegistryStatus(record.route_key, nextStatus, record.revision);
      feedback.success(
        nextStatus === 'disabled'
          ? `已停用 ${record.route_key}（修订号 ${response.revision}）`
          : `已启用 ${record.route_key}（修订号 ${response.revision}）`,
      );
      catalog.refresh();
      actionRef.current?.reload();
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (error.status === 409) {
          const details = error.details as { expected_revision?: number; current_revision?: number };
          const expected = details?.expected_revision ?? record.revision;
          const current = details?.current_revision;
          feedback.error(
            `该模型已被其他操作修改：提交时基于修订号 ${expected}，服务器当前修订号为 ${current ?? '未知'}。已刷新列表，请重试。`,
          );
          actionRef.current?.reload();
        } else if (!error.notified) {
          feedback.error(error.message);
        }
      } else {
        feedback.error((error as Error)?.message ?? '启停操作失败');
      }
    } finally {
      setStatusLoading(null);
    }
  };

  const handleDelete = async (record: ModelRegistrySummary) => {
    setDeleteLoading(record.route_key);
    try {
      const response = await deleteModelRegistry(record.route_key, record.revision);
      feedback.success(
        response.reverted_to === 'config'
          ? `已删除 ${response.route_key} 的管理端覆盖（原修订号 ${response.previous_revision}），已回退文件基线`
          : `已删除 ${response.route_key}（原修订号 ${response.previous_revision}），已从注册表移除`,
      );
      catalog.refresh();
      actionRef.current?.reload();
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (error.status === 409) {
          const details = error.details as { expected_revision?: number; current_revision?: number };
          const expected = details?.expected_revision ?? record.revision;
          const current = details?.current_revision;
          feedback.error(
            `删除冲突：该模型已被其他操作修改（提交时基于修订号 ${expected}，服务器当前修订号为 ${current ?? '未知'}）。已刷新列表，请重试。`,
          );
          actionRef.current?.reload();
        } else if (!error.notified) {
          feedback.error(error.message);
        }
      } else {
        feedback.error((error as Error)?.message ?? '删除失败');
      }
    } finally {
      setDeleteLoading(null);
    }
  };

  const handleReload = async () => {
    setReloadLoading(true);
    try {
      const response = await reloadModelRegistry();
      setReloadRecord(response);
      const summary = `文件基线 ${response.base_count} 条，管理端覆盖 ${response.override_count} 条，生效模型 ${response.effective_count} 条`;
      if (response.degraded) {
        feedback.warning(`注册表已重载，但结果为降级：${summary}`);
      } else {
        feedback.success(`注册表已重载：${summary}`);
      }
      catalog.refresh();
      actionRef.current?.reload();
    } catch (error: unknown) {
      if (!isApiRequestError(error) || !error.notified) {
        feedback.error((error as Error)?.message ?? '重载注册表失败');
      }
    } finally {
      setReloadLoading(false);
    }
  };

  const openHistory = (record: ModelRegistrySummary) => {
    history.push(`/gateway/audit?route_key=${encodeURIComponent(record.route_key)}`);
  };

  const handleMoreAction = (key: string, record: ModelRegistrySummary) => {
    if (key === 'copy') openCopy(record);
    else if (key === 'history') openHistory(record);
    else if (key === 'delete') setPendingDeleteKey(record.route_key);
  };

  const columns: ProColumns<ModelRegistrySummary>[] = [
    {
      title: L.keyword,
      tooltip: T.keyword,
      dataIndex: 'keyword',
      hideInTable: true,
      fieldProps: { placeholder: '搜索路由键、接入渠道、厂商、上游模型名、展示名称' },
    },
    {
      title: L.vendor,
      tooltip: T.vendor,
      dataIndex: 'vendor',
      hideInTable: true,
      valueType: catalogUnavailable ? undefined : 'select',
      fieldProps: catalogUnavailable
        ? { placeholder: '例如 hunyuan' }
        : {
            allowClear: true,
            showSearch: true,
            optionFilterProp: 'label',
            placeholder: '选择或搜索厂商',
            options: vendorOptions,
            loading: catalog.loading,
            notFoundContent: catalog.loading ? '正在加载目录…' : '没有匹配的厂商',
          },
    },
    {
      title: L.provider,
      tooltip: T.provider,
      dataIndex: 'provider',
      hideInTable: true,
      valueType: catalogUnavailable ? undefined : 'select',
      fieldProps: catalogUnavailable
        ? { placeholder: '例如 tencent' }
        : {
            allowClear: true,
            showSearch: true,
            optionFilterProp: 'label',
            placeholder: '选择或搜索接入渠道',
            options: providerOptions,
            loading: catalog.loading,
            notFoundContent: catalog.loading ? '正在加载目录…' : '没有匹配的接入渠道',
          },
    },
    {
      title: L.modality,
      tooltip: T.modality,
      dataIndex: 'modality',
      hideInTable: true,
      valueEnum: MODALITY_VALUE_ENUM,
      fieldProps: { allowClear: true, placeholder: '请选择输出模态' },
    },
    {
      title: L.status,
      tooltip: T.status,
      dataIndex: 'status',
      hideInTable: true,
      valueEnum: STATUS_VALUE_ENUM,
      fieldProps: { placeholder: '请选择状态' },
    },
    {
      title: '模型',
      key: 'model',
      hideInSearch: true,
      width: 260,
      fixed: 'left',
      render: (_, record) => {
        const primaryText = record.display_name || record.model_name || '—';
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
            <Typography.Text strong ellipsis={{ tooltip: primaryText }} style={{ maxWidth: '100%' }}>
              {primaryText}
            </Typography.Text>
            <Typography.Text
              type="secondary"
              copyable={{ text: record.route_key }}
              ellipsis={{ tooltip: record.route_key }}
              style={{ fontSize: 12, maxWidth: '100%' }}
            >
              {record.route_key}
            </Typography.Text>
          </div>
        );
      },
    },
    {
      title: L.vendor,
      tooltip: T.vendor,
      dataIndex: 'vendor',
      width: 96,
      ellipsis: true,
      hideInSearch: true,
    },
    {
      title: L.modality,
      tooltip: T.modality,
      dataIndex: 'modality',
      width: 92,
      valueEnum: MODALITY_VALUE_ENUM,
      hideInSearch: true,
    },
    {
      title: L.status,
      tooltip: T.enabled,
      dataIndex: 'enabled',
      hideInSearch: true,
      width: 92,
      render: (_, record) => {
        const loading = statusLoading === record.route_key;
        const control = (
          <Switch
            size="small"
            checked={record.enabled}
            loading={loading}
            disabled={loading}
            checkedChildren="启用"
            unCheckedChildren="停用"
            onChange={record.enabled ? undefined : () => void handleToggleStatus(record)}
          />
        );
        if (!record.enabled) return control;
        return (
          <Popconfirm
            title="确认停用该模型？"
            description={(
              <div>
                <div>路由键：{record.route_key}</div>
                <div>当前修订号：{record.revision}</div>
                <div>停用后该模型不再参与路由。</div>
              </div>
            )}
            okText="确认停用"
            okButtonProps={{ danger: true, loading }}
            cancelText="取消"
            onConfirm={() => void handleToggleStatus(record)}
          >
            <span className="heart-gateway-models-status-switch">{control}</span>
          </Popconfirm>
        );
      },
    },
    {
      title: '能力 / 修订',
      tooltip: T.capability_count + '；' + T.revision,
      key: 'capability_revision',
      width: 108,
      hideInSearch: true,
      render: (_, record) => (
        <Typography.Text style={{ whiteSpace: 'nowrap' }}>
          {record.capability_count ?? '—'} · rev {record.revision ?? '—'}
        </Typography.Text>
      ),
    },
    {
      title: L.source,
      tooltip: T.source,
      dataIndex: 'source',
      hideInSearch: true,
      width: 96,
      render: (_, record) => (
        <Tooltip
          title={'配置来源（source）：' + registrySourceLabel(record.source) + '；' + (record.source === 'database' ? '管理端数据库覆盖（database），可编辑/删除。' : '文件基线（config），只读不可删除。')}
        >
          <Tag color={record.source === 'database' ? 'blue' : 'default'}>{registrySourceLabel(record.source)}</Tag>
        </Tooltip>
      ),
    },
    {
      title: '更新',
      key: 'updated',
      width: 132,
      hideInSearch: true,
      render: (_, record) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
          <Typography.Text
            ellipsis={{ tooltip: formatDateTime(record.updated_at) }}
            style={{ fontSize: 12, maxWidth: '100%' }}
          >
            {formatDateTime(record.updated_at)}
          </Typography.Text>
          <Typography.Text type="secondary" ellipsis={{ tooltip: record.updated_by || '—' }} style={{ fontSize: 12 }}>
            {record.updated_by || '—'}
          </Typography.Text>
        </div>
      ),
    },
    {
      title: L.provider,
      tooltip: T.provider,
      dataIndex: 'provider',
      width: 100,
      ellipsis: true,
      hideInSearch: true,
    },
    {
      title: L.capability_count,
      tooltip: T.capability_count,
      dataIndex: 'capability_count',
      width: 96,
      align: 'right',
      hideInSearch: true,
    },
    {
      title: L.revision,
      tooltip: T.revision,
      dataIndex: 'revision',
      width: 90,
      align: 'right',
      hideInSearch: true,
    },
    {
      title: L.updated_by,
      tooltip: T.updated_by,
      dataIndex: 'updated_by',
      hideInSearch: true,
      width: 112,
      ellipsis: true,
      render: (_, record) => record.updated_by || <Typography.Text type="secondary">—</Typography.Text>,
    },
    {
      title: L.updated_at,
      tooltip: T.updated_at,
      dataIndex: 'updated_at',
      hideInSearch: true,
      width: 132,
      render: (_, record) => formatDateTime(record.updated_at),
    },
    {
      title: '操作',
      key: 'operation',
      valueType: 'option',
      width: 148,
      fixed: 'right',
      render: (_, record) => {
        const menuItems: MenuProps['items'] = [
          { key: 'copy', label: '复制' },
          { key: 'history', label: '历史' },
          { type: 'divider' },
          record.source === 'database'
            ? { key: 'delete', label: '删除', danger: true, disabled: deleteLoading === record.route_key }
            : {
                key: 'delete',
                label: (
                  <Tooltip title="文件基线不可删除">
                    <span>删除</span>
                  </Tooltip>
                ),
                danger: true,
                disabled: true,
              },
        ];
        return (
          <div className="heart-gateway-models-actions">
            <Button key="detail" type="link" size="small" onClick={() => openDetail(record)}>
              查看详情
            </Button>
            <Button
              key="edit"
              type="link"
              size="small"
              loading={editLoading === record.route_key}
              onClick={() => void openEdit(record.route_key)}
            >
              编辑
            </Button>
            <Popconfirm
              key="more-confirm"
              open={pendingDeleteKey === record.route_key}
              title="确认删除该模型的管理端覆盖？"
              description={(
                <div>
                  <div>路由键：{record.route_key}</div>
                  <div>当前修订号：{record.revision}</div>
                  <div>只删除管理端数据库中的覆盖记录，不会修改 configs/models 文件。</div>
                </div>
              )}
              okText="确认删除"
              okButtonProps={{ danger: true, loading: deleteLoading === record.route_key }}
              cancelText="取消"
              onOpenChange={(open) => {
                if (!open) setPendingDeleteKey(null);
              }}
              onConfirm={async () => {
                await handleDelete(record);
                setPendingDeleteKey(null);
              }}
            >
              <Dropdown
                trigger={['click']}
                menu={{
                  items: menuItems,
                  onClick: ({ key }) => handleMoreAction(key, record),
                }}
              >
                <Button type="link" size="small">
                  更多 <DownOutlined />
                </Button>
              </Dropdown>
            </Popconfirm>
          </div>
        );
      },
    },
  ];
  return (
    <PageContainer
      header={{
        title: '模型注册表',
        subTitle: 'Heart 模型注册表 · 管理接口',
      }}
    >
      <div className="heart-gateway-models-overview">
        <RegistrySummaryBar items={catalog.items} loading={catalog.loading} errorText={catalog.errorText} />
        <RegistryReloadPanel record={reloadRecord} />
      </div>

      {routeKeyFilter ? (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message={`已按路由键筛选：${routeKeyFilter}（来自审计记录）`}
          action={
            <Button size="small" onClick={clearRouteKeyFilter}>
              清除筛选
            </Button>
          }
        />
      ) : null}

      <ProTable<ModelRegistrySummary>
        key={routeKeyFilter ? 'models-route-key-filtered' : 'models-plain'}
        actionRef={actionRef}
        rowKey="route_key"
        columns={columns}
        request={fetchList}
        form={routeKeyFilter ? { initialValues: { keyword: routeKeyFilter } } : undefined}
        onReset={clearRouteKeyFilter}
        search={{
          labelWidth: 'auto',
          span: SEARCH_SPAN,
          defaultCollapsed: false,
          className: 'heart-gateway-models-search',
          // 返回长度 1 的数组时 ProTable 会直接渲染该节点、绕过默认的 flex gap 容器，
          // 因此这里自己给出 flex + gap，保证「重置 / 查询 / 展开收起」横排且有间距。
          optionRender: (_searchConfig, _props, dom) => [<span key="heart-search-actions" className="heart-gateway-models-search-actions">{dom}</span>],
        }}
        pagination={{ defaultPageSize: 20, showSizeChanger: true, pageSizeOptions: [10, 20, 50, 100] }}
        options={{ reload: false, density: false, setting: true, fullScreen: false }}
        columnsState={{
          persistenceKey: COLUMNS_STATE_STORAGE_KEY,
          persistenceType: 'localStorage',
          defaultValue: DEFAULT_COLUMNS_STATE,
        }}
        scroll={{ x: 'max-content' }}
        toolBarRender={() => [
          <Button key="refresh" icon={<ReloadOutlined />} onClick={() => actionRef.current?.reload()}>
            刷新
          </Button>,
          <Popconfirm
            key="reload"
            title="确认重载注册表？"
            description="将重新读取 configs/models 文件基线与数据库中的管理端覆盖，重载期间模型路由可能短暂受影响。"
            okText="确认重载"
            okButtonProps={{ loading: reloadLoading }}
            cancelText="取消"
            onConfirm={() => void handleReload()}
          >
            <Button icon={<SyncOutlined />} loading={reloadLoading}>
              重载注册表
            </Button>
          </Popconfirm>,
          <Button
            key="create"
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => {
              setCopyFromKey(null);
              setCreateOpen(true);
            }}
          >
            添加模型
          </Button>,
        ]}
      />

      {createOpen ? (
        <CreateModelStepsDrawer
          open
          copyFromRouteKey={copyFromKey}
          onClose={() => {
            setCreateOpen(false);
            setCopyFromKey(null);
          }}
          onSaved={() => {
            setCreateOpen(false);
            setCopyFromKey(null);
            catalog.refresh();
            actionRef.current?.reload();
          }}
        />
      ) : null}

      {editState ? (
        <ModelFormDrawer
          key={editState.nonce}
          state={editState}
          onClose={() => setEditState(null)}
          onSaved={() => {
            setEditState(null);
            catalog.refresh();
            actionRef.current?.reload();
          }}
          onRefreshDetail={(detail: ModelRegistryDetailResponse) => {
            setEditState({ detail, nonce: Date.now() });
          }}
        />
      ) : null}

      <ModelDetailDrawer
        open={detailState.open}
        routeKey={detailState.routeKey}
        onClose={() => setDetailState({ open: false, routeKey: null })}
        onEdit={(detail: ModelRegistryDetailResponse) => {
          setDetailState({ open: false, routeKey: null });
          setEditState({ detail, nonce: Date.now() });
        }}
      />
    </PageContainer>
  );
}
