import { defineConfig } from '@umijs/max';

// 默认代理真实 Heart 8000；仅验收隔离实例时可以用 HEART_ADMIN_API_TARGET 临时覆盖。
const heartApiTarget = process.env.HEART_ADMIN_API_TARGET || 'http://127.0.0.1:8000';

export default defineConfig({
  antd: {},
  request: {},
  layout: {
    title: 'Heart 管理端',
    locale: false,
  },
  title: 'Heart 管理端',
  routes: [
    { path: '/', redirect: '/gateway/models' },
    {
      path: '/gateway/models',
      name: '模型注册表',
      icon: 'DatabaseOutlined',
      component: './GatewayModels',
    },
    {
      path: '/gateway/credentials',
      name: '接入凭证',
      icon: 'KeyOutlined',
      component: './ProviderCredentials',
    },
    {
      path: '/gateway/audit',
      name: '审计记录',
      icon: 'AuditOutlined',
      component: './AuditRecords',
    },
    {
      path: '/gateway/righthand',
      name: 'RightHand 对接',
      icon: 'LinkOutlined',
      component: './RightHandIntegration',
    },
    { path: '/login', layout: false, component: './Login' },
    { path: '*', layout: false, component: './NotFound' },
  ],
  proxy: {
    '/api': { target: heartApiTarget, changeOrigin: false },
    '/auth': { target: heartApiTarget, changeOrigin: false },
  },
  history: { type: 'browser' },
  hash: true,
  npmClient: 'npm',
  mfsu: false,
});