import React from 'react';
import { QuestionCircleOutlined } from '@ant-design/icons';
import { Tooltip } from 'antd';

export interface FieldLabelProps {
  label: string;
  tooltip?: string;
  className?: string;
  style?: React.CSSProperties;
}

/** 中文字段标签 + 统一问号 tooltip（tooltip 内含原字段 key、含义、示例/默认值）。 */
export function FieldLabel({ label, tooltip, className, style }: FieldLabelProps) {
  if (!tooltip) return <span className={className} style={style}>{label}</span>;
  return (
    <span className={className} style={{ display: 'inline-flex', alignItems: 'center', gap: 4, ...style }}>
      <span>{label}</span>
      <Tooltip title={tooltip}>
        <QuestionCircleOutlined
          aria-label={`${label}说明`}
          style={{ color: 'var(--ant-color-text-tertiary)', fontSize: 12, cursor: 'help' }}
        />
      </Tooltip>
    </span>
  );
}
