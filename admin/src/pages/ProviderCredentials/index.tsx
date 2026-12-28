import React, { useCallback, useRef, useState } from 'react';
import { PageContainer, ProTable, type ActionType, type ProColumns } from '@ant-design/pro-components';
import { Alert, Badge, Button, Popconfirm, Tag, Tooltip, Typography } from 'antd';
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import {
  deleteProviderCredential,
  listProviderCredentials,
  type ProviderCredentialItem,
} from '../../services/modelRegistry';
import { feedback } from '../../utils/feedback';
import { isApiRequestError } from '../../services/http';
import {
  CREDENTIAL_FIELD_LABELS as CL,
  CREDENTIAL_FIELD_TOOLTIPS as CT,
  STATUS_LABELS,
  credentialSourceLabel,
  enumLabel,
} from '../GatewayModels/labels';
import CredentialFormDrawer, { type CredentialFormState } from './CredentialFormDrawer';
import AppearanceControl from '../../components/AppearanceControl';

function formatTime(value?: string | null): string {
  if (!value) return '—';
  const parsed = dayjs(value);
  return parsed.isValid() ? parsed.format('YYYY-MM-DD HH:mm:ss') : String(value);
}

export default function ProviderCredentialsPage() {
  const actionRef = useRef<ActionType>();
  const [formState, setFormState] = useState<CredentialFormState | null>(null);
  const [deleteLoading, setDeleteLoading] = useState<string | null>(null);
  const [count, setCount] = useState<number | null>(null);

  const fetchList = useCallback(async (params: Record<string, any>) => {
    try {
      const provider = typeof params.provider === 'string' ? params.provider.trim() : '';
      const result = await listProviderCredentials(provider || undefined);
      setCount(result.count);
      return { data: result.items, total: result.count, success: true };
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '加载接入渠道凭证失败');
      }
      return { data: [], total: 0, success: false };
    }
  }, []);

  const handleDelete = async (record: ProviderCredentialItem) => {
    setDeleteLoading(record.env_name);
    try {
      const response = await deleteProviderCredential(record.env_name);
      feedback.success(`已删除凭证引用 ${response.env_name}`);
      actionRef.current?.reload();
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        if (!error.notified) feedback.error(error.message);
      } else {
        feedback.error((error as Error)?.message ?? '删除凭证引用失败');
      }
    } finally {
      setDeleteLoading(null);
    }
  };

  const columns: ProColumns<ProviderCredentialItem>[] = [
    {
      title: CL.provider,
      tooltip: CT.provider,
      dataIndex: 'provider',
      hideInTable: true,
      fieldProps: { placeholder: '按接入渠道精确过滤，例如 tencent' },
    },
    {
      title: CL.env_name,
      tooltip: CT.env_name,
      dataIndex: 'env_name',
      hideInSearch: true,
      width: 230,
      copyable: true,
      ellipsis: true,
      fixed: 'left',
    },
    {
      title: CL.provider,
      tooltip: CT.provider,
      dataIndex: 'provider',
      hideInSearch: true,
      width: 110,
      ellipsis: true,
    },
    {
      title: CL.status,
      tooltip: CT.status,
      dataIndex: 'status',
      hideInSearch: true,
      width: 90,
      render: (_, record) => (
        <Badge
          status={record.status === 'active' ? 'success' : 'default'}
          text={enumLabel(STATUS_LABELS, record.status)}
        />
      ),
    },
    {
      title: CL.source,
      tooltip: CT.source,
      dataIndex: 'source',
      hideInSearch: true,
      width: 115,
      render: (_, record) => (
        <Tooltip title={'凭证来源（source）：' + (record.source || '—')}>
          <Tag color={record.source === 'vault' ? 'purple' : 'blue'}>{credentialSourceLabel(record.source)}</Tag>
        </Tooltip>
      ),
    },
    {
      title: CL.version,
      tooltip: CT.version,
      dataIndex: 'version',
      hideInSearch: true,
      width: 70,
      align: 'right',
    },
    {
      title: CL.rotated,
      tooltip: CT.rotated,
      dataIndex: 'rotated',
      hideInSearch: true,
      width: 105,
      render: (_, record) => (
        <Tooltip
          title={
            '已轮换（rotated）：' + (record.rotated ? '是' : '否') + '；最近轮换时间（rotated_at）：' +
            (record.rotated_at ? formatTime(record.rotated_at) : '尚未轮换')
          }
        >
          <Badge
            status={record.rotated ? 'processing' : 'default'}
            text={record.rotated ? '已轮换' : '未轮换'}
          />
        </Tooltip>
      ),
    },
    {
      title: CL.updated_by,
      tooltip: CT.updated_by,
      dataIndex: 'updated_by',
      hideInSearch: true,
      width: 130,
      ellipsis: true,
      render: (_, record) => record.updated_by || <Typography.Text type="secondary">—</Typography.Text>,
    },
    {
      title: CL.updated_at,
      tooltip: CT.updated_at,
      dataIndex: 'updated_at',
      hideInSearch: true,
      width: 150,
      render: (_, record) => formatTime(record.updated_at),
    },
    {
      title: CL.created_at,
      tooltip: CT.created_at,
      dataIndex: 'created_at',
      hideInSearch: true,
      width: 150,
      render: (_, record) => formatTime(record.created_at),
    },
    {
      title: '操作',
      valueType: 'option',
      width: 130,
      fixed: 'right',
      render: (_, record) => [
        <Button
          key="edit"
          type="link"
          size="small"
          onClick={() => setFormState({ mode: 'edit', record, nonce: Date.now() })}
        >
          编辑
        </Button>,
        <Popconfirm
          key="delete"
          title="确认删除该凭证引用？"
          description={`环境变量名：${record.env_name}。只删除凭证引用记录，不删除外部密钥本身。`}
          okText="确认删除"
          okButtonProps={{ danger: true }}
          cancelText="取消"
          onConfirm={() => handleDelete(record)}
        >
          <Button type="link" size="small" danger loading={deleteLoading === record.env_name}>
            删除
          </Button>
        </Popconfirm>,
      ],
    },
  ];

  return (
    <PageContainer
      header={{
        title: '接入渠道凭证',
        subTitle: '凭证引用（环境变量 / Vault）· 不保存、不返回明文密钥',
        extra: [<AppearanceControl key="appearance" />],
      }}
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="只保存密钥引用"
        description="列表不会返回密钥明文。保存时提交接入渠道与密钥引用；密钥引用必须是环境变量引用（env:大写变量名）或 Vault 引用（vault:路径[#字段]），不能填写明文密钥。"
      />
      <ProTable<ProviderCredentialItem>
        headerTitle={`凭证引用${count === null ? '' : `（${count}）`}`}
        actionRef={actionRef}
        rowKey="env_name"
        columns={columns}
        request={fetchList}
        search={{ labelWidth: 'auto', defaultCollapsed: false }}
        pagination={false}
        options={{ reload: false, density: false, setting: true, fullScreen: false }}
        scroll={{ x: 1340 }}
        toolBarRender={() => [
          <Button key="refresh" icon={<ReloadOutlined />} onClick={() => actionRef.current?.reload()}>
            刷新
          </Button>,
          <Button
            key="create"
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => setFormState({ mode: 'create', nonce: Date.now() })}
          >
            添加凭证
          </Button>,
        ]}
      />

      {formState ? (
        <CredentialFormDrawer
          key={formState.nonce}
          state={formState}
          onClose={() => setFormState(null)}
          onSaved={() => {
            setFormState(null);
            actionRef.current?.reload();
          }}
        />
      ) : null}
    </PageContainer>
  );
}
