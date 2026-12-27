import test from 'node:test';
import assert from 'node:assert/strict';
import axios from 'axios';
import {comparePlans, decisionFacts, interpretMandate, mandateDraft, mandateFeedback, mandatePayload, queryPrivateContext, railwayDateTime,
  reviewMandate, writeTrip} from '../src/utils/trips.mjs';

test('跨年与跨时区的计划使用实际乘车时刻', () => {
  assert.equal(railwayDateTime('2026-12-31T16:02:00Z'), '2027-01-01 00:02');
  assert.equal(railwayDateTime('2027-01-01T00:02:00+08:00'), '2027-01-01 00:02');
});

test('本人建议区分组合跨度、本人等待和陪同是否已同意', () => {
  const change = decisionFacts({prior_gap: 148, gap: 23, limit: 30, wait: 0, solo_over: 0});
  assert.match(change, /原车将相差 148 分钟.*相差 23 分钟.*无需等待/);
  const full = {prior_gap: null, gap: 19, limit: 30, wait: 19, solo_over: 4};
  assert.match(decisionFacts({...full, company: 'UNCONFIRMED'}), /独等上限 4 分钟，尚需对方同意/);
  assert.match(decisionFacts({...full, company: 'ACCEPTED'}), /独等上限 4 分钟，已有全程陪同承诺/);
});

test('服务端改变路径顺序时不串用成员的车次或表态', () => {
  // 这两个 ID 转为 JavaScript Number 后无法区分。
  const [a, b] = ['900000000000000001', '900000000000000002'];
  const path = (member_id, train) => ({member_id, legs: [{train}]});
  const rows = comparePlans({participants: [a, b],
    active: {paths: [path(a, 'G1'), path(b, 'G1225')]},
    pending: {paths: [path(b, 'G1584'), path(a, 'G7')], confirmed: [b], changed: [a, b]}});
  assert.deepEqual(rows.map(r => [r.active.legs[0].train, r.pending.legs[0].train, r.confirmed]),
    [['G1', 'G7', false], ['G1225', 'G1584', true]]);
});

test('新委托默认不披露，编辑期间保留原修订及精确预算', () => {
  const scope = {id: 'out', max_gap: 30, latest: '14:00'};
  const first = mandateDraft(scope, null);
  assert.equal(first.share, false);
  assert.equal(mandatePayload(first).budget, null);
  const old = {revision: 1, start: '北京南', budget: 115};
  const draft = mandateDraft(scope, old);
  old.revision = 2;
  assert.equal(draft.budget, 1.15);
  assert.equal(mandatePayload(draft).revision, 1);
  assert.equal(mandatePayload(draft).budget, 115);
});

test('零元上限从模型审核到编辑和提交都保持为零', () => {
  const scope = {id: 'out', max_gap: 30, latest: '14:00'};
  const draft = mandateDraft(scope, null);
  const reviewed = reviewMandate(draft, draft, {budget: 0});
  assert.equal(reviewed.next.budget, 0);
  assert.deepEqual(reviewed.applied, ['预算']);
  assert.equal(mandatePayload(reviewed.next).budget, 0);
  assert.equal(mandateDraft(scope, {budget: 0}).budget, 0);
  assert.equal(mandatePayload(draft).budget, null);
});

test('模型只建议本人可核对的行程字段，不能签字、修改授权或覆盖提取期间的手工输入', () => {
  const before = mandateDraft({id: 'out', max_gap: 30, latest: '14:00'}, {revision: 2, transfer: true});
  const edited = {...before, earliest: '08:30'};
  const result = reviewMandate(edited, before, {
    start: '北京南', budget: 51235, earliest: '06:30', latest: null, transfer: false, solo_wait: 0,
    share: true, scope_id: 'other', revision: 6, access_token: 'bad', decision: 'CONFIRM'
  });
  assert.deepEqual(result.next, {...edited, start: '北京南', budget: 512.35, transfer: false, solo_wait: 0});
  assert.equal(mandatePayload(result.next).budget, 51235);
  assert.equal(edited.start, '');
  assert.deepEqual(reviewMandate(edited, before, {budget: -1, transfer: 'false'}).applied, []);
});

test('提取仅发送一次文本和议题，不发送委托或查票请求，失败不保存', async t => {
  const previous = axios.defaults.adapter;
  t.after(() => { axios.defaults.adapter = previous; });
  const requests = [];
  axios.defaults.adapter = async req => {
    requests.push(req);
    throw new Error('模型超时');
  };
  await assert.rejects(interpretMandate('trip', 'scope', '  预算 80 元  '), /模型超时/);
  assert.equal(requests.length, 1);
  const request = requests[0];
  assert.equal(request.url, '/agent-api/trips/trip/me/interpret');
  assert.ok(request.headers.get('X-Operation-Id'));
  assert.deepEqual(JSON.parse(request.data), {scope_id: 'scope', text: '预算 80 元'});
});

test('提取遗漏后手工补齐，以及第二次提取的采纳各归原稿；等待中的编辑与默认值不归因', () => {
  const form = mandateDraft({id: 'out', max_gap: 30, latest: '14:00'}, null);
  const first = reviewMandate(form, form, {start: '北京南', transfer: false}, 'one');
  const edited = {...first.next, budget: 0};
  const second = reviewMandate({...edited, latest: '13:29'}, edited, {seat_type: '3', latest: '13:00'}, 'two', first.origins);
  const saved = {...second.next, seat_type: '1', share: true};
  // 包含原稿漏掉后补填的零预算；异步响应没有覆盖 latest，也不把空白或私人值传出去。
  const {feedback, changed} = mandateFeedback(saved, second.origins, 'two', 'misunderstood', 'bad');
  assert.deepEqual(feedback, {latest_draft_id: 'two', sources: {start: 'one', transfer: 'one', budget: 'one', seat_type: 'two'},
    applied: ['start', 'seat_type', 'transfer'], reason: 'misunderstood', rating: 'bad'});
  assert.deepEqual(changed, ['席别', '预算']);
  assert.equal(second.next.latest, '13:29');
});

test('改主意、恢复原值、只评价和未启用反馈时不混用旧标记', () => {
  const form = mandateDraft({id: 'out', max_gap: 30, latest: '14:00'}, {budget: 5000});
  const first = reviewMandate(form, form, {budget: 0}, 'one');
  const second = reviewMandate(first.next, first.next, {budget: 500}, 'two', first.origins);
  const corrected = mandateFeedback({...second.next, budget: null}, second.origins, 'two', 'changed_mind');
  assert.deepEqual(corrected.feedback, {latest_draft_id: 'two', sources: {budget: 'two'}, applied: ['budget'], reason: 'changed_mind'});
  assert.equal(mandateFeedback(second.next, second.origins, 'two', 'misunderstood').feedback.reason, 'unspecified');
  const empty = reviewMandate(form, form, {}, 'three');
  assert.deepEqual(mandateFeedback(form, empty.origins, 'three', '', 'bad').feedback,
    {latest_draft_id: 'three', sources: {}, applied: [], reason: 'unspecified', rating: 'bad'});
  assert.equal(mandateFeedback(form, second.origins), undefined);
});

test('参考资料只发送本次私有范围，默认不授权模型，响应须匹配来源且引用可见原文', async t => {
  const previous = axios.defaults.adapter;
  t.after(() => { axios.defaults.adapter = previous; });
  const requests = [];
  const response = {kind: 'memory', model_status: 'MODEL', coverage: 'suggestions',
    items: [{id: 'M1', text: '平时选二等座'}],
    recommendations: [{id: 'M1', field: 'seat_type', value: '2'}, {id: 'OTHER', field: 'seat_type', value: '1'}]};
  axios.defaults.adapter = async req => {
    requests.push(req);
    return {data: response};
  };
  const args = {scope_id: 'out', kind: 'memory', target: ' 本人会话 ', query: ' 席别 ', credential: 'secret',
    share: true, member_id: 'not-me', access_token: 'ticket-token'};
  const own = await queryPrivateContext('trip', args);
  assert.equal(requests[0].url, '/agent-api/trips/trip/me/context');
  assert.equal(requests[0].method, 'post');
  assert.ok(requests[0].headers.get('X-Operation-Id'));
  assert.deepEqual(JSON.parse(requests[0].data), {scope_id: 'out', kind: 'memory', target: '本人会话',
    query: '席别', credential: 'secret', allow_model: false});
  assert.equal(own.status, 'OFF');
  assert.deepEqual(own.items[0].suggestions, []);
  assert.ok(!JSON.stringify(own).includes('secret'));
  const consented = await queryPrivateContext('trip', {...args, allow_model: true});
  assert.deepEqual(consented.items[0].suggestions, [response.recommendations[0]]);
  assert.equal(JSON.parse(requests[1].data).allow_model, true);
  await assert.rejects(queryPrivateContext('trip', {...args, kind: 'rule'}), /资料来源不符/);
});

test('知识证据显式保留版本，模型降级或缺少依据时不显示建议', async t => {
  const previous = axios.defaults.adapter;
  t.after(() => { axios.defaults.adapter = previous; });
  const body = {kind: 'rule', target: '公开规则', query: '儿童乘车', credential: 'knowledge', allow_model: true};
  const result = {kind: 'rule', coverage: 'unverified', model_status: 'FALLBACK', release_id: '2026-03',
    items: [{id: 'E1', document_id: 'D2', version_id: 'V3', text: '示例原文'}],
    recommendations: [{id: 'E1', field: 'rule', value: '不应展示'}]};
  axios.defaults.adapter = async () => ({data: result});
  const evidence = await queryPrivateContext('trip', body);
  assert.equal(evidence.release, result.release_id);
  assert.deepEqual(evidence.items, [{...result.items[0], suggestions: []}]);
  result.model_status = 'MODEL';
  result.coverage = 'no_evidence';
  const empty = await queryPrivateContext('trip', body);
  assert.deepEqual(empty.items[0].suggestions, []);
});

test('只在本人授权时申请只读权限，不把凭据带到后续动作；授权失败不提交', async t => {
  const previous = axios.defaults.adapter;
  t.after(() => { axios.defaults.adapter = previous; });
  const sent = [];
  axios.defaults.adapter = async req => {
    sent.push({url: req.url, body: JSON.parse(req.data), operation: req.headers.get('X-Operation-Id')});
    return {data: req.url === '/ticketing-auth/delegations' ? {accessToken: 'tmcp_mock'} : {}};
  };
  const body = {scope_id: 'out', revision: 1};
  await writeTrip('/trips/1/me/mandate', body, 'PUT', true);
  await writeTrip('/trips/1/me/mandate', body, 'PUT');
  assert.deepEqual(sent.map(item => item.url), ['/ticketing-auth/delegations',
    '/agent-api/trips/1/me/mandate', '/agent-api/trips/1/me/mandate']);
  assert.deepEqual(sent[0].body, {scopes: ['rail:read'], orderIds: [], requestIds: [], ttlSeconds: 3600});
  assert.equal(sent[1].body.access_token, 'tmcp_mock');
  assert.ok(sent[1].operation);
  assert.notEqual(sent[1].operation, sent[2].operation);
  assert.equal(sent[2].body.access_token, undefined);
  assert.equal(body.access_token, undefined);
  axios.defaults.adapter = async req => { sent.push(req.url); return {data: {}}; };
  await assert.rejects(writeTrip('/trips/1/me/mandate', body, 'PUT', true));
  assert.deepEqual(sent.slice(3), ['/ticketing-auth/delegations']);
});
