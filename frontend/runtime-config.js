// Both applications initialize HTTP clients before mounting routes/components.
export const publicConfig = { apiBase: '/', knowledgeBase: '/kb-api', features: {} };

export async function loadPublicConfig() {
  const response = await fetch('/app-config.json', { cache: 'no-store', credentials: 'same-origin' });
  if (!response.ok) throw new Error('Public application configuration is unavailable');
  const value = await response.json();
  // Accept relative paths only; a config response cannot redirect credentials to another origin.
  if (!/^\/(?!\/)/.test(value.apiBase) || !/^\/(?!\/)/.test(value.knowledgeBase)) {
    throw new Error('Invalid application API prefix');
  }
  Object.assign(publicConfig, { apiBase: value.apiBase, knowledgeBase: value.knowledgeBase,
    // 独立同行页只用公开的导航标记；能否操作始终由会员网关与业务 API 判断。
    features: { queuedAdmission: value.features?.queuedAdmission === true,
      localPlanning: value.features?.localPlanning === true } });
  return publicConfig;
}
