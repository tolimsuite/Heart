import React from 'react';
import { Alert, Tooltip, Typography } from 'antd';
import type { ModelRegistryReloadResponse } from '../../services/modelRegistry';
import { formatDateTime } from './ModelDetailDrawer';
import { FIELD_LABELS as L, FIELD_TOOLTIPS as T, boolLabel } from './labels';

interface Props {
  record: ModelRegistryReloadResponse | null;
}

interface ReloadField {
  key: string;
  label: string;
  tooltip: string;
  value: string;
}

function countText(value: number | null | undefined): string {
  return value === undefined || value === null ? '—' : String(value);
}

/** 只展示重载接口真实返回的字段；没有重载记录时全部显示「—」，不编造数值。 */
export default function RegistryReloadPanel({ record }: Props) {
  const fields: ReloadField[] = [
    {
      key: 'reloaded',
      label: L.reloaded,
      tooltip: T.reloaded,
      value: record ? boolLabel(record.reloaded, '已重载', '未重载') : '—',
    },
    {
      key: 'registry_version',
      label: L.registry_version,
      tooltip: T.registry_version,
      value: record?.registry_version ? record.registry_version : '—',
    },
    { key: 'base_count', label: L.base_count, tooltip: T.base_count, value: countText(record?.base_count) },
    { key: 'override_count', label: L.override_count, tooltip: T.override_count, value: countText(record?.override_count) },
    { key: 'effective_count', label: L.effective_count, tooltip: T.effective_count, value: countText(record?.effective_count) },
    {
      key: 'degraded',
      label: L.degraded,
      tooltip: T.degraded,
      value: record ? boolLabel(record.degraded) : '—',
    },
    {
      key: 'refreshed_at',
      label: L.refreshed_at,
      tooltip: T.refreshed_at,
      value: record ? formatDateTime(record.refreshed_at) : '—',
    },
  ];

  return (
    <div className="heart-registry-reload">
      <div className="heart-registry-reload-title">最近一次重载</div>
      <div className="heart-registry-reload-fields">
        {fields.map((field) => (
          <div className="heart-registry-reload-field" key={field.key}>
            <Tooltip title={field.tooltip}>
              <span className="heart-registry-summary-label">{field.label}</span>
            </Tooltip>
            <Typography.Text className="heart-registry-reload-value">{field.value}</Typography.Text>
          </div>
        ))}
      </div>
      {record?.degraded ? (
        <Alert
          type="warning"
          showIcon
          message="本次重载以降级方式完成"
          description="重载结果标记为降级（degraded），部分数据源可能不可用，请检查文件基线与数据库覆盖后重试。"
        />
      ) : null}
    </div>
  );
}
