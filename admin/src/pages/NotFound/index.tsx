import React from 'react';
import { Button, Result } from 'antd';

export default function NotFoundPage() {
  return (
    <Result
      status="404"
      title="404"
      subTitle="页面不存在"
      extra={(
        <Button type="primary" href="/gateway/models">
          返回网关管控
        </Button>
      )}
    />
  );
}
