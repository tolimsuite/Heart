import React, { useEffect } from 'react';
import { App as AntdApp, ConfigProvider } from 'antd';
import type { RequestConfig, RunTimeLayoutConfig } from '@umijs/max';
import { setFeedbackApi } from './utils/feedback';
import { AppearanceProvider, useAppearance } from './theme/appearance';
import { HEART_PRO_LAYOUT_TOKEN } from './theme';
import GlobalHeaderActions from './components/GlobalHeaderActions';

export const request: RequestConfig = {
  timeout: 60_000,
};

// Umi layout 插件默认注入 navTheme="dark"；运行时覆盖为浅色。
// token 引用 antd CSS 变量：colorBgLayout 随本地外观偏好变化，header/sider 用 colorBgContainer。
export const layout: RunTimeLayoutConfig = () => ({
  navTheme: 'light',
  token: HEART_PRO_LAYOUT_TOKEN,
  actionsRender: () => [<GlobalHeaderActions key="heart-global-header-actions" />],
});

function FeedbackBridge() {
  const { message } = AntdApp.useApp();
  useEffect(() => {
    setFeedbackApi(message);
  }, [message]);
  return null;
}

function AuthGate({ children }: { children: React.ReactNode }) {
  const pathname = typeof window !== 'undefined' ? window.location.pathname : '/';
  const search = typeof window !== 'undefined' ? window.location.search : '';
  const locationKey = `${pathname}${search}`;
  const isLoginRoute = pathname === '/login';
  const [verifiedKey, setVerifiedKey] = React.useState(isLoginRoute ? locationKey : '');

  useEffect(() => {
    if (isLoginRoute) {
      setVerifiedKey(locationKey);
      return;
    }
    let active = true;
    setVerifiedKey((previous) => (previous === locationKey ? previous : ''));
    fetch('/auth/session', {
      method: 'GET',
      credentials: 'include',
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    })
      .then(async (response) => {
        if (!active) return;
        const data = response.ok ? await response.json().catch(() => null) : null;
        if (data?.authenticated === true) {
          setVerifiedKey(locationKey);
          return;
        }
        window.location.replace(`/login?from=${encodeURIComponent(locationKey)}`);
      })
      .catch(() => {
        if (!active) return;
        window.location.replace('/login');
      });
    return () => {
      active = false;
    };
  }, [isLoginRoute, locationKey]);

  if (isLoginRoute) return <>{children}</>;
  if (verifiedKey !== locationKey) {
    return (
      <div
        style={{
          minHeight: '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: 'var(--ant-color-text-secondary)',
        }}
      >
        正在检查登录状态…
      </div>
    );
  }
  return <>{children}</>;
}

/** 读取 AppearanceProvider 的本地偏好，把 ConfigProvider 的 token.colorBgLayout 换成所选背景。 */
function HeartThemeRoot({ children }: { children: React.ReactNode }) {
  const { themeConfig } = useAppearance();
  return <ConfigProvider theme={themeConfig}>{children}</ConfigProvider>;
}

export function rootContainer(container: React.ReactNode) {
  return (
    <AppearanceProvider>
      <HeartThemeRoot>
        <AntdApp>
          <FeedbackBridge />
          <AuthGate>{container}</AuthGate>
        </AntdApp>
      </HeartThemeRoot>
    </AppearanceProvider>
  );
}
