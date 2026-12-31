import React from 'react';
import type { ModelRegistrySummary } from '../../services/modelRegistry';
import { uniqueProviders } from './registryCatalog';

interface Props {
  items: ModelRegistrySummary[];
  loading: boolean;
  errorText: string | null;
}

interface SummaryMetric {
  key: string;
  label: string;
  value: number;
}

/** 统计必须基于 registryCatalog 的全量目录；加载中或失败时统一显示「—」，不猜测数值。 */
export default function RegistrySummaryBar({ items, loading, errorText }: Props) {
  const ready = !loading && !errorText;
  const enabledCount = items.filter((item) => item.enabled).length;
  const metrics: SummaryMetric[] = [
    { key: 'total', label: '模型总数', value: items.length },
    { key: 'enabled', label: '启用数', value: enabledCount },
    { key: 'disabled', label: '停用数', value: items.length - enabledCount },
    { key: 'provider', label: '接入渠道数', value: uniqueProviders(items).length },
    { key: 'config', label: '文件基线数', value: items.filter((item) => item.source === 'config').length },
    { key: 'database', label: '管理端覆盖数', value: items.filter((item) => item.source === 'database').length },
  ];

  return (
    <div className="heart-registry-summary">
      {metrics.map((metric) => (
        <div className="heart-registry-summary-item" key={metric.key}>
          <span className="heart-registry-summary-label">{metric.label}</span>
          <span className="heart-registry-summary-value">{ready ? metric.value : '—'}</span>
        </div>
      ))}
    </div>
  );
}
