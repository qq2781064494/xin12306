import axios from 'axios';

// 图形挑战由票务服务生成。图片元素不能附加会员登录头，受保护场景用现有 Axios 拦截器取图。
export function captchaPath(challenge) {
  return '/business/kaptcha/image-code/' + encodeURIComponent(challenge);
}

export async function captchaBlob(challenge, signal) {
  const {data} = await axios.get(captchaPath(challenge), {responseType: 'blob', signal, timeout: 12000});
  if (data?.type !== 'image/jpeg' || !data.size) throw new Error('验证码加载失败');
  return data;
}
