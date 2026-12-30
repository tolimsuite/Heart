import React, { useCallback, useRef, useState } from 'react';
import { PageContainer, ProTable, type ActionType, type ProColumns } from '@ant-design/pro-components';
import { Badge, Button, Dropdown, Popconfirm, Tag, Tooltip, Typography } from 'antd';
import type { MenuProps } from 'antd';
import { DownOutlined, LoginOutlined, PlusOutlined, ReloadOutlined, SyncOutlined } from '@ant-design/icons';
import { history } from '@umijs/max';
import {
  deleteModelRegistry,
  getModelRegistryDetail,
  listModelRegistry,
  logoutHeartSession,
  reloadModelRegistry,
  updateModelRegistryStatus,
  type ModelRegistryDetailResponse,
  type ModelRegistrySummary,
} from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';
import { MODALITY_VALUE_ENUM, STATUS_VALUE_ENUM, registrySourceLabel } from './constants';
import { FIELD_LABELS as L, FIELD_TOOLTIPS as T } from './labels';
import CreateModelStepsDrawer from './CreateModelStepsDrawer';
import ModelDetailDrawer, { formatDateTime } from './ModelDetailDrawer';
import ModelFormDrawer, { type ModelEditState } from './ModelFormDrawer';
import { invalidateRegistryCatalog } from './registryCatalog';
import AppearanceControl from '../../components/AppearanceControl';

const COLUMNS_STATE_STORAGE_KEY = 'heart-gateway-models-columns-v2';

const DEFAULT_COLUMNS_STATE = {
  provider: { show: false },
  capability_count: { show: false },
  revision: { show: false },
  updated_by: { show: false },
  updated_at: { show: false },
};

export default function GatewayModelsPage() {
  const actionRef = useRef<ActionType>();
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
  const [pendingConfirm, setPendingConfirm] = useState<{
    kind: 'status' | 'delete';
    record: ModelRegistrySummary;
  } | null>(null);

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
      actionRef.current?.reload();
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (error.status === 409) {
          const details = error.details as { expected_revision?: number; current_revision?: number };
          feedback.error(
            `修订号冲突（409）：期望修订号=${details?.expected_revision ?? record.revision}，当前修订号=${details?.current_revision ?? '?'}，已刷新列表，请重试。`,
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
          ? `已删除 ${response.route_key} 的管理端覆盖（原修订号=${response.previous_revision}），已回退文件基线`
          : `已删除 ${response.route_key}（原修订号=${response.previous_revision}），已从注册表移除`,
      );
      invalidateRegistryCatalog();
      actionRef.current?.reload();
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (error.status === 409 && error.code === 'conflict') {
          const details = error.details as { expected_revision?: number; current_revision?: number };
          feedback.error(
            `删除冲突（409）：期望修订号=${details?.expected_revision ?? record.revision}，当前修订号=${details?.current_revision ?? '?'}，已刷新列表，请重试。`,
          );
          actionRef.current?.reload();
        } else if (!error.notified) {
          feedback.error(error.message);
          if (error.status === 409) actionRef.current?.reload();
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
      feedback.success(
        `注册表已重载：文件基线 ${response.base_count} 条，管理端覆盖 ${response.override_count} 条，生效模型 ${response.effective_count} 条`,
      );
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
    else if (key === 'status' || key === 'delete') {
      setPendingConfirm({ kind: key, record });
    }
  };

  const handleLogout = async () => {
    try {
      const response = await logoutHeartSession();
      feedback.success('已退出 BrainID 管理员会话');
      const logoutUrl = typeof response?.logout_url === 'string' ? response.logout_url.trim() : '';
      window.location.assign(logoutUrl || '/login');
    } catch (error: unknown) {
      if (!isApiRequestError(error) || !error.notified) {
        feedback.error((error as Error)?.message ?? '退出登录失败');
      }
      window.location.assign('/login');
    }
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
      fieldProps: { placeholder: '例如 hunyuan' },
    },
    {
      title: L.provider,
      tooltip: T.provider,
      dataIndex: 'provider',
      hideInTable: true,
      fieldProps: { placeholder: '例如 tencent' },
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
      width: 244,
      render: (_, record) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
          <Typography.Text strong ellipsis={{ tooltip: record.display_name || '—' }} style={{ maxWidth: '100%' }}>
            {record.display_name || '—'}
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
      ),
    },
    {
      title: L.vendor,
      tooltip: T.vendor,
      dataIndex: 'vendor',
      width: 80,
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
      width: 76,
      render: (_, record) => (
        <Badge status={record.enabled ? 'success' : 'default'} text={record.enabled ? '启用' : '停用'} />
      ),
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
      width: 144,
      fixed: 'right',
      render: (_, record) => {
        const pending = pendingConfirm?.record.route_key === record.route_key ? pendingConfirm : null;
        const isDelete = pending?.kind === 'delete';
        const menuItems: MenuProps['items'] = [
          { key: 'copy', label: '复制' },
          { key: 'history', label: '历史' },
          { key: 'status', label: record.enabled ? '停用' : '启用', danger: record.enabled },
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
          <div style={{ display: 'flex', alignItems: 'center', gap: 4, whiteSpace: 'nowrap' }}>
            <Button key="detail" type="link" size="small" style={{ paddingInline: 0, fontSize: 12 }} onClick={() => openDetail(record)}>
              查看详情
            </Button>
            <Button
              key="edit"
              type="link"
              size="small"
              style={{ paddingInline: 0, fontSize: 12 }}
              loading={editLoading === record.route_key}
              onClick={() => void openEdit(record.route_key)}
            >
              编辑
            </Button>
            <Popconfirm
              key="more-confirm"
              open={Boolean(pending)}
              title={isDelete ? '确认删除该模型的管理端覆盖？' : record.enabled ? '确认停用该模型？' : '确认启用该模型？'}
              description={
                <div>
                  <div>
                    路由键（<Typography.Text type="secondary">route_key</Typography.Text>）：{record.route_key}
                  </div>
                  <div>
                    期望修订号（<Typography.Text type="secondary">expected_revision</Typography.Text>）：{record.revision}
                  </div>
                  {isDelete ? <div>只删除管理端数据库中的覆盖记录，不会修改 configs/models 文件。</div> : null}
                </div>
              }
              okText={isDelete ? '确认删除' : '确认'}
              okButtonProps={{
                danger: isDelete,
                loading: isDelete ? deleteLoading === record.route_key : statusLoading === record.route_key,
              }}
              cancelText="取消"
              onOpenChange={(open) => {
                if (!open) setPendingConfirm(null);
              }}
              onConfirm={async () => {
                const action = pending;
                if (!action) return;
                if (action.kind === 'delete') await handleDelete(record);
                else await handleToggleStatus(record);
                setPendingConfirm(null);
              }}
            >
              <Dropdown
                trigger={['click']}
                menu={{
                  items: menuItems,
                  onClick: ({ key }) => handleMoreAction(key, record),
                }}
              >
                <Button type="link" size="small" style={{ paddingInline: 0, fontSize: 12 }}>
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
        title: '网关管控',
        subTitle: 'Heart 模型注册表 · 管理接口',
        extra: [
          <AppearanceControl key="appearance" />,
          <Button key="logout" size="small" icon={<LoginOutlined />} onClick={() => void handleLogout()}>
            退出登录
          </Button>,
        ],
      }}
    >
      <ProTable<ModelRegistrySummary>
        headerTitle="模型注册表"
        actionRef={actionRef}
        rowKey="route_key"
        columns={columns}
        request={fetchList}
        search={{ labelWidth: 'auto', span: 8, defaultCollapsed: false }}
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
          <Button key="reload" icon={<SyncOutlined />} loading={reloadLoading} onClick={() => void handleReload()}>
            重载注册表
          </Button>,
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
            invalidateRegistryCatalog();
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
            invalidateRegistryCatalog();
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