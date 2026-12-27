import axios from 'axios';
import {clockText, dateText} from './journey.mjs';

// 铁路业务使用北京时间；运行日不能替代乘客实际上、下车的日期。
export function railwayDateTime(iso) {
  if (!iso) return '';
  const time = Date.parse(iso);
  if (!Number.isFinite(time)) return '';
  const local = new Date(time + 8 * 3600000).toISOString();
  return dateText(local) + ' ' + clockText(local);
}

export const scopeStatus = {
  COLLECTING: '收集委托', NEGOTIATING: '协商中', PENDING: '待确认',
  AGREED: '已达成', BLOCKED: '待处理', EXPIRED: '已过期', COMPLETED: '已结束'
};

export const tripStatus = {
  INVITING: '邀请中', ACTIVE: '进行中', PAUSED: '已暂停',
  COMPLETED: '已完成', EXPIRED: '已过期', STOPPED: '已停止'
};

// 这是本人建议的解释，不表示全部成员已经签字，也不能把等待 0 分钟当作信息缺失。
export function decisionFacts({gap, limit, prior_gap, wait, solo_over, company}) {
  const parts = [];
  if (Number.isInteger(prior_gap)) parts.push('沿用原车将相差 ' + prior_gap + ' 分钟。');
  parts.push('建议组合到站相差 ' + gap + ' 分钟，上限 ' + limit + ' 分钟。');
  parts.push(wait === 0 ? '你无需等待。' : '你需等待 ' + wait + ' 分钟。');
  if (solo_over > 0) {
    parts.push('超出独等上限 ' + solo_over + ' 分钟，' +
      (company === 'ACCEPTED' ? '已有全程陪同承诺。' : '尚需对方同意陪同。'));
  }
  return parts.join('');
}

// 保持成员 ID 为字符串，以成员而非返回顺序对齐两个版本的行程。
export function comparePlans(scope) {
  return scope.participants.map(id => ({
    id,
    active: scope.active?.paths.find(path => path.member_id === id),
    pending: scope.pending?.paths.find(path => path.member_id === id),
    changed: scope.pending?.changed.includes(id),
    confirmed: scope.pending?.confirmed.includes(id),
  }));
}

export function mandateDraft(scope, current) {
  // 编辑期间保留开始时的修订；轮询看到新委托不能替用户更新 revision。
  return {
    scope_id: scope.id, revision: 0, start: '', seat_type: '2',
    earliest: '00:00', latest: scope.latest, solo_wait: scope.max_gap,
    accompanied_wait: scope.max_gap, transfer: false, min_transfer: 30,
    share: false, prefer_late: false, ...current,
    budget: current?.budget == null ? null : current.budget / 100
  };
}

export function mandatePayload(draft) {
  // 仅在提交边界把输入的元还原为分，空预算与零元不能混用。
  return {...draft, start: draft.start.trim(),
    budget: draft.budget == null ? null : Math.round(draft.budget * 100)};
}

export const modelProviders = {codex: 'Codex CLI'};

export function modelName(provider, name) {
  const label = modelProviders[provider] || '';
  return [label, name === label ? '' : name].filter(Boolean).join(' · ');
}

// 只允许修改行程条件。授权、共享、议题和版本都只能来自本人操作或已有委托。
const preferenceFields = {
  start: '出发站', seat_type: '席别', earliest: '最早出发', latest: '最晚到达',
  solo_wait: '独自等待', accompanied_wait: '陪同等待', budget: '预算',
  transfer: '同站中转', min_transfer: '换乘时间', prefer_late: '出发偏好'
};

export function reviewMandate(draft, before, fields, draftId, previous = {}) {
  const next = {...draft};
  const applied = [];
  // 来源只在本次编辑窗口保留，不写进私人委托。再次提取只替换实际覆盖的字段。
  const origins = {};
  for (const [key, label] of Object.entries(preferenceFields)) {
    // 模型等待期间本人新输入的内容优先。null 表示没有识别出该字段，不清空原值。
    const value = fields?.[key];
    if (before[key] !== draft[key]) continue;
    if (value == null) {
      // 上次已应用或本人已补过的字段仍归原稿，未改过的缺项只在保存时确实补填才上报。
      const old = previous[key];
      if (old && (old.applied || old.shown !== draft[key])) origins[key] = old;
      else if (draftId) origins[key] = {draftId, applied: false, shown: draft[key]};
      continue;
    }
    if (key === 'budget') {
      // 零元是明确上限；只有null表示未识别或未限制，不能丢掉本人限制。
      if (!Number.isSafeInteger(value) || value < 0 || value > 10000000) continue;
      next.budget = value / 100;
    } else if (typeof value === typeof draft[key]) {
      next[key] = value;
    } else continue;
    applied.push(label);
    if (draftId) origins[key] = {draftId, applied: true, shown: next[key]};
  }
  return {next, applied, origins};
}

export function mandateFeedback(draft, origins, latest, reason, rating) {
  // 只传字段名与草稿编号，最终值由服务端从成功保存的委托核对。0、false 都是有效值。
  if (!latest) return;
  const sources = {}, applied = [], changed = [];
  for (const [key, label] of Object.entries(preferenceFields)) {
    const origin = origins[key];
    if (!origin || (key === 'min_transfer' && !draft.transfer)) continue;
    const edited = key === 'start' ? draft.start.trim() !== origin.shown.trim() : draft[key] !== origin.shown;
    if (!origin.applied && (!edited || draft[key] == null || draft[key] === '')) continue;
    sources[key] = origin.draftId;
    if (origin.applied) applied.push(key);
    if (edited) changed.push(label);
  }
  const feedback = {latest_draft_id: latest, sources, applied, reason: changed.length && reason || 'unspecified'};
  if (rating) feedback.rating = rating;
  return {feedback, changed};
}

const timeout = 12000;

export async function interpretMandate(tripId, scopeId, text, signal) {
  // 独立的只读提取请求，不发送已有委托、身份凭据或查票授权；允许模型冷启动。
  const {data} = await axios.post('/agent-api/trips/' + tripId + '/me/interpret',
    {scope_id: scopeId, text: text.trim()},
    {signal, timeout: 120000, headers: {'X-Operation-Id': crypto.randomUUID()}});
  return data;
}

export async function queryPrivateContext(tripId, {scope_id, kind, target, query, credential, allow_model}, signal) {
  // 会话、问题、短期凭据仅随本次 POST 发送；不复用查票授权，也不把资料写回共同任务。
  const {data} = await axios.post('/agent-api/trips/' + tripId + '/me/context', {
    scope_id, kind, target: target.trim(), query: query.trim(), credential: credential.trim(),
    allow_model: allow_model === true
  }, {signal, timeout: 120000, headers: {'X-Operation-Id': crypto.randomUUID()}});
  if (data.kind !== kind || !Array.isArray(data.items)) throw new Error('资料来源不符');
  // 引用必须落在本次返回的原文中。未允许模型、无证据或模型降级时只显示来源资料。
  const recommendations = allow_model === true && data.model_status === 'MODEL' && data.coverage !== 'no_evidence'
    ? data.recommendations || [] : [];
  return {
    coverage: data.coverage, release: data.release_id, status: allow_model === true ? data.model_status : 'OFF',
    items: data.items.map(({id, text, document_id, version_id}) => ({
      id, text, document_id, version_id,
      suggestions: recommendations.filter(item => item.id === id)
    }))
  };
}

export async function readTrip(path, signal) {
  const {data} = await axios.get('/agent-api' + path, {signal, timeout});
  return data;
}

export async function writeTrip(path, body = {}, method = 'POST', grant = false, signal) {
  let data = body;
  if (grant) {
    // 仅在本人同意时请求查票权限。令牌只在这一次调用中使用，不进入表单或浏览器缓存。
    const {data: access} = await axios.post('/ticketing-auth/delegations', {
      scopes: ['rail:read'], orderIds: [], requestIds: [], ttlSeconds: 3600
    }, {timeout, signal});
    if (!access.accessToken) throw new Error('授权失败');
    data = {...body, access_token: access.accessToken};
  }
  const response = await axios({
    url: '/agent-api' + path, method, data, timeout, signal,
    headers: {'X-Operation-Id': crypto.randomUUID()}
  });
  return response.data;
}
