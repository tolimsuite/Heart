import { message as staticMessage } from 'antd';

type FeedbackApi = {
  success: (content: any) => any;
  error: (content: any) => any;
  warning: (content: any) => any;
  info: (content: any) => any;
};

let active: FeedbackApi = staticMessage as unknown as FeedbackApi;

export function setFeedbackApi(api: FeedbackApi): void {
  active = api;
}

/** Message bridge so antd's contextual App message can be used from non-component modules. */
export const feedback: FeedbackApi = {
  success: (content: any) => active.success(content),
  error: (content: any) => active.error(content),
  warning: (content: any) => active.warning(content),
  info: (content: any) => active.info(content),
};
