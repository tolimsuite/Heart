import React, { useState } from 'react';
import { Button, ColorPicker, Drawer, Space, Typography, theme as antdTheme } from 'antd';
import { BgColorsOutlined, BulbOutlined, CheckOutlined, UndoOutlined } from '@ant-design/icons';
import {
  APPEARANCE_COPY as C,
  normalizeHexColor,
  useAppearance,
} from '../theme/appearance';
import { APPEARANCE_PRESETS, resolvePresetSwatch } from '../theme';

/** 相对亮度判断：深色时给出「建议浅色」提示（不改变任何 token）。 */
function isDarkColor(value: string): boolean {
  const match = /^#([0-9a-f]{6})$/i.exec(value.trim());
  if (!match) return false;
  const n = Number.parseInt(match[1], 16);
  const luminance =
    (0.2126 * ((n >> 16) & 255) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255)) / 255;
  return luminance < 0.45;
}

/** PageContainer header extra 中的「外观」入口：token 预设 + 自定义取色。 */
export default function AppearanceControl() {
  const { preference, setPreset, setCustomColor, reset } = useAppearance();
  const { token } = antdTheme.useToken();
  const [open, setOpen] = useState(false);

  const currentColor = String(token.colorBgLayout).toUpperCase();
  const activePresetKey =
    preference.mode === 'default'
      ? 'default'
      : preference.mode === 'preset'
        ? preference.preset
        : null;
  const activePresetLabel = APPEARANCE_PRESETS.find((preset) => preset.key === activePresetKey)?.label;
  const currentKind = activePresetLabel ?? C.customTag;

  return (
    <>
      <Button icon={<BgColorsOutlined />} onClick={() => setOpen(true)}>
        {C.trigger}
      </Button>
      <Drawer
        title={(
          <Space size={8}>
            <BgColorsOutlined style={{ color: token.colorPrimary }} />
            <span>{C.drawerTitle}</span>
          </Space>
        )}
        width={420}
        open={open}
        onClose={() => setOpen(false)}
        footer={(
          <div className="heart-appearance-footer">
            <Button icon={<UndoOutlined />} onClick={reset}>{C.reset}</Button>
            <Button type="primary" onClick={() => setOpen(false)}>{C.done}</Button>
          </div>
        )}
      >
        <Typography.Text type="secondary" className="heart-appearance-intro">{C.intro}</Typography.Text>
        <div className="heart-appearance-current">
          <span
            className="heart-appearance-current-swatch"
            style={{ backgroundColor: currentColor }}
            aria-hidden="true"
          />
          <div>
            <div className="heart-appearance-current-label">{C.currentLabel}</div>
            <div className="heart-appearance-current-value" data-testid="heart-appearance-current-value">
              {currentColor}
            </div>
          </div>
          <span className="heart-appearance-current-kind">{currentKind}</span>
        </div>
        <Typography.Title level={5} className="heart-appearance-section-title">{C.presetsTitle}</Typography.Title>
        <div className="heart-appearance-preset-grid" role="group" aria-label={C.presetsGroup}>
          {APPEARANCE_PRESETS.map((preset) => {
            const presetColor = String(resolvePresetSwatch(preset.key) ?? '').toUpperCase();
            const selected = activePresetKey === preset.key;
            return (
              <button
                key={preset.key}
                type="button"
                className={`heart-appearance-preset${selected ? ' is-active' : ''}`}
                aria-pressed={selected}
                aria-label={`${preset.label} ${presetColor}`}
                onClick={() => setPreset(preset.key)}
              >
                <span
                  className="heart-appearance-swatch"
                  style={{ backgroundColor: presetColor }}
                  aria-hidden="true"
                >
                  {selected ? <CheckOutlined /> : null}
                </span>
                <span>
                  <span className="heart-appearance-preset-name">{preset.label}</span>
                  <span className="heart-appearance-preset-value">{presetColor}</span>
                </span>
              </button>
            );
          })}
        </div>
        <Typography.Title level={5} className="heart-appearance-section-title">{C.customTitle}</Typography.Title>
        <div className="heart-appearance-custom">
          <div>
            <div className="heart-appearance-custom-title">{C.customHintTitle}</div>
            <div className="heart-appearance-custom-hint">{C.customHint}</div>
          </div>
          <ColorPicker
            value={currentColor}
            format="hex"
            disabledAlpha
            showText
            onChange={(color) => {
              const next = normalizeHexColor(color.toHexString());
              if (next) setCustomColor(next);
            }}
          />
        </div>
        {isDarkColor(currentColor) ? (
          <div className="heart-appearance-light-hint" role="status">
            <BulbOutlined />
            <span>{C.lightHint}</span>
          </div>
        ) : null}
      </Drawer>
    </>
  );
}
