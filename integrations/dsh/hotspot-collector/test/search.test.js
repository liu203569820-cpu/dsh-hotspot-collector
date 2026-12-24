import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdir, mkdtemp, readFile, rmdir, unlink, writeFile} from 'node:fs/promises';
import { fixtureTempDir } from './fixture-temp.js';
import {join} from 'node:path';
import {makeSearch, request} from '../lib/search.js';
import {searchArchive} from '../lib/writing/trends.js';

const now = Date.parse('2026-12-13T10:00:00+08:00');
const observed = '2026-12-13T09:30:00+08:00';
const recent = '2026-12-12T15:00:00+08:00';
const afterMidnight = '2026-12-06T16:00:00Z';
const beforeMidnight = '2026-12-06T15:59:59Z';
const keyword = '报名 表单';
const publicSources = ['bilibili', 'v2ex', 'dcloud'];
const quotaSources = [...publicSources, 'weibo', 'zhihu'];

function post(platform, id, title, published_at = recent) {
  const urls = {
    bilibili: `https://www.bilibili.com/video/BV${String(id).padStart(10, '0')}`,
    dcloud: `https://github.com/demo/forms/issues/${id}`,
    douyin: `https://www.douyin.com/video/${id}`,
    v2ex: `https://www.v2ex.com/t/${id}`,
  };
  return {platform, url: urls[platform], title, published_at, observed_at: observed};
}

function fixture({items = [], board = [], archives, discover, providers = {}} = {}) {
  const calls = [];
  const queries = [];
  const archive = async (terms, time) => {
    queries.push({terms, time});
    return archives ? archives() : {items, board, batches: 1, missing: 0, rejected: 0};
  };
  const api = async (path, body) => {
    const url = new URL(path, 'https://offline.invalid');
    if (url.pathname === '/api/discover') {
      calls.push({source: 'discover', query: url.searchParams.get('q'), body});
      return discover ? discover() : {works: []};
    }
    const [, source] = /^\/api\/problems\/sources\/([^/]+)\/search$/.exec(url.pathname) ?? [];
    calls.push({source: source ?? path, query: body?.query, body});
    if (!quotaSources.includes(source)) throw Error('unexpected API route');
    const provider = providers[source];
    return typeof provider === 'function' ? provider() : {
      platform: source, status: 'ok', items: [], observed_at: observed, ...provider,
    };
  };
  return {query: makeSearch({api, archive, clock: () => now}), calls, queries};
}

test('local stays local, public and quota reach only their ordered source tiers', async () => {
  for (const [scope, sources] of [['local', []], ['public', publicSources], ['quota', quotaSources]]) {
    const {query, calls, queries} = fixture();
    const result = await query(scope === 'local' ? {keyword} : {scope, keyword});
    assert.equal(result.scope, scope);
    assert.equal(result.state, 'no_match');
    assert.deepEqual(queries, [{terms: ['报名', '表单'], time: now}]);
    assert.deepEqual(calls.map(x => x.source), ['discover', ...sources]);
    assert.ok(calls.every(x => x.query === keyword));
    assert.equal(calls[0].body, undefined);
    assert.equal(new Set(calls.slice(1).map(x => x.body.request_id)).size, sources.length);
    for (const {body} of calls.slice(1)) {
      assert.equal(typeof body.request_id, 'string');
      assert.ok(body.request_id.length > 0);
      assert.deepEqual(Object.keys(body).sort(), ['query', 'request_id']);
    }
  }
});

test('local results include matching discover comments and keep truncated history visible', async () => {
  const item = post('douyin', 5, '活动现场与交流');
  const {query, calls} = fixture({
    items: [post('dcloud', 1, '报名表单上传失败')],
    discover: async () => ({history_truncated: true, works: [
      {...item, excerpt: '报名表单一直提示格式错误', matched_fields: ['comment']},
      {...post('douyin', 6, '周末活动'), excerpt: '讨论用户交流'},
    ]}),
  });
  const result = await query({keyword});
  assert.equal(result.state, 'thin');
  assert.equal(result.counts.posts, 2);
  assert.equal(result.counts.commentSnippets, 1);
  assert.equal(result.coverage.find(x => x.source === 'douyin').status, 'partial');
  assert.equal(result.items.find(x => x.url === item.url).kind, 'comment');
  assert.deepEqual(calls.map(x => x.source), ['discover']);
});

test('three verified recent originals across two sources stop escalation at the actual threshold', async () => {
  const local = [
    post('dcloud', 1, '报名表单上传失败'),
    post('dcloud', 2, '报名表单预览空白'),
  ];
  const third = post('bilibili', 3, '报名表单提交失败', afterMidnight);
  const {query, calls} = fixture({items: local, providers: {bilibili: {items: [third]}}});
  const result = await query({scope: 'quota', keyword});
  assert.equal(result.state, 'review');
  assert.equal(result.counts.posts, 3);
  assert.equal(result.counts.recentSources, 2);
  assert.ok(result.items.some(x => x.url === third.url && x.published === '2026-12-07'));
  assert.deepEqual(calls.map(x => x.source), ['discover', 'bilibili']);
  assert.deepEqual(result.coverage.filter(x => x.status === 'skipped').map(x => x.source), quotaSources.slice(1));

  const alreadyEnough = fixture({items: [...local, third]});
  assert.equal((await alreadyEnough.query({scope: 'public', keyword})).state, 'review');
  assert.deepEqual(alreadyEnough.calls.map(x => x.source), ['discover']);
});

test('old or undated posts, future observations and titles copied across sources cannot complete the threshold', async () => {
  const first = post('bilibili', 1, '报名表单上传失败');
  const second = post('v2ex', 2, '报名表单预览空白');
  const candidates = [
    post('dcloud', 3, '报名表单提交失败', beforeMidnight),
    post('dcloud', 3, '报名表单提交失败', null),
    post('dcloud', 3, '报名表单提交失败', '2026-12-13T10:00:01+08:00'),
    post('dcloud', 3, '报名表单提交失败', '2026-12-13T09:30:01+08:00'),
    {...post('dcloud', 3, '报名表单提交失败'), observed_at: '2026-12-13T10:00:01+08:00'},
    post('dcloud', 3, '转载：报名表单上传失败'),
    {...first, url: first.url + '?utm_source=mirror#reply', title: '报名表单同一链接'},
  ];
  for (const [index, candidate] of candidates.entries()) {
    for (const items of [[first, second, candidate], [candidate, second, first]]) {
      const {query, calls} = fixture({items});
      const result = await query({scope: 'public', keyword});
      assert.equal(result.state, 'thin', candidate.title);
      assert.equal(result.counts.posts, index < 2 ? 3 : 2);
      assert.equal(result.counts.recentSources, 2);
      assert.deepEqual(calls.map(x => x.source), ['discover', ...publicSources]);
    }
  }

  const {query} = fixture({items: [first, post('bilibili', 2, second.title), post('bilibili', 3, '报名表单权限')]});
  const oneSource = await query({keyword});
  assert.equal(oneSource.state, 'thin');
  assert.equal(oneSource.counts.recentSources, 1);
});

test('a URL alias can join previously distinct title groups', async () => {
  const first = post('bilibili', 1, '报名表单上传失败');
  const second = post('v2ex', 2, '报名表单提交错误');
  const third = post('dcloud', 3, '报名表单提示超时');
  const bridge = {...second, title: `转载：${first.title}`, published_at: afterMidnight};
  for (const items of [[first, second, third, bridge], [bridge, third, second, first]]) {
    const {query, calls} = fixture({items});
    const result = await query({scope: 'public', keyword});
    assert.equal(result.state, 'thin');
    assert.equal(result.counts.posts, 2);
    assert.deepEqual(calls.map(x => x.source), ['discover', ...publicSources]);
  }
});

test('an explicit standalone repost cannot vote as a recent original', async () => {
  const {query, calls} = fixture({items: [
    post('bilibili', 1, '报名表单上传失败'),
    post('v2ex', 2, '报名表单提交错误'),
    post('dcloud', 3, '转载：报名表单提示超时'),
  ]});
  const result = await query({scope: 'public', keyword});
  assert.equal(result.state, 'thin');
  assert.equal(result.counts.recentPosts, 2);
  assert.deepEqual(calls.map(x => x.source), ['discover', ...publicSources]);
});

test('provider observation timestamps cannot substitute for publication and uncertain coverage stays unknown', async () => {
  const bilibili = post('bilibili', 1, '报名表单上传失败', null);
  const v2ex = post('v2ex', 2, '报名表单预览空白', null);
  const dcloud = post('dcloud', 3, '报名表单提交失败', null);
  const undated = fixture({providers: {
    bilibili: {items: [bilibili]}, v2ex: {items: [v2ex]}, dcloud: {items: [dcloud]},
  }});
  const hints = await undated.query({scope: 'public', keyword});
  assert.equal(hints.counts.posts, 3);
  assert.equal(hints.counts.recentSources, 0);
  assert.equal(hints.state, 'thin');
  assert.ok(hints.items.every(x => x.published === null));

  const failed = fixture({discover: async () => {throw Error('offline');}, providers: {
    bilibili: {status: 'unavailable', items: [bilibili]},
    v2ex: async () => {throw Object.assign(Error('quota'), {status: 429});},
    dcloud: {platform: 'weibo', items: [dcloud]},
  }});
  const result = await failed.query({scope: 'public', keyword});
  assert.equal(result.state, 'unknown');
  assert.equal(result.counts.posts, 0);
  assert.deepEqual(result.coverage.slice(1).map(x => [x.source, x.status]), [
    ['douyin', 'unavailable'], ['bilibili', 'unavailable'], ['v2ex', 'limited'], ['dcloud', 'unavailable'],
  ]);
});

test('equal in-flight searches share a lookup and provider failures may be retried', async () => {
  const {promise: entered, resolve: started} = Promise.withResolvers();
  const {promise: gate, resolve: release} = Promise.withResolvers();
  let attempts = 0;
  const {query, calls, queries} = fixture({providers: {bilibili: async () => {
    attempts++;
    if (attempts > 1) return {platform: 'bilibili', status: 'ok', items: [], observed_at: observed};
    started();
    await gate;
    throw Error('transient');
  }}});
  const first = query({scope: 'public', keyword});
  await entered;
  const second = query({scope: 'public', keyword: '  报名  表单  '});
  release();
  const [a, b] = await Promise.all([first, second]);
  assert.deepEqual(a, b);
  assert.equal(a.coverage.find(x => x.source === 'bilibili').status, 'unavailable');
  assert.equal(attempts, 1);
  assert.equal(queries.length, 1);
  assert.deepEqual(calls.map(x => x.source), ['discover', ...publicSources]);
  const retry = await query({scope: 'public', keyword});
  assert.equal(retry.coverage.find(x => x.source === 'bilibili').status, 'ok');
  assert.equal(attempts, 2);
  assert.equal(queries.length, 2);
});

test('concurrent public and quota searches reuse public routes and can retry a shared failure', async () => {
  const {promise: entered, resolve: started} = Promise.withResolvers();
  const {promise: gate, resolve: release} = Promise.withResolvers();
  let attempts = 0;
  const {query, calls} = fixture({providers: {bilibili: async () => {
    attempts++;
    if (attempts > 1) return {platform: 'bilibili', status: 'ok', items: [], observed_at: observed};
    started();
    await gate;
    throw Error('shared transient failure');
  }}});
  const publicQuery = query({scope: 'public', keyword});
  await entered;
  const quotaQuery = query({scope: 'quota', keyword});
  setImmediate(release);
  const [publicResult, quotaResult] = await Promise.all([publicQuery, quotaQuery]);
  assert.deepEqual(calls.filter(x => x.source !== 'discover').map(x => x.source), quotaSources);
  for (const result of [publicResult, quotaResult]) {
    assert.equal(result.coverage.find(x => x.source === 'bilibili').status, 'unavailable');
  }
  assert.deepEqual(publicResult.coverage.slice(2).map(x => x.source), publicSources);
  assert.deepEqual(quotaResult.coverage.slice(2).map(x => x.source), quotaSources);
  const retry = await query({scope: 'public', keyword});
  assert.equal(retry.coverage.find(x => x.source === 'bilibili').status, 'ok');
  assert.equal(attempts, 2);
});

test('invalid search input never touches a source and invalid public links cannot become evidence', async () => {
  const {query, calls, queries} = fixture();
  for (const args of [null, [], {}, {keyword, scope: '../quota'}, {keyword, scope: 'constructor'},
    {keyword, messages: []}, {keyword: 'https://example.invalid'}, {keyword: '秘密\n报名'},
    {keyword: '报名\u202e表单'}, {keyword: '某人@example.invalid'}, {keyword: '13800138000'},
    {keyword: 'example.invalid'}, {keyword: '表'.repeat(81)}]) {
    await assert.rejects(async () => query(args));
  }
  assert.deepEqual(calls, []);
  assert.deepEqual(queries, []);
  assert.deepEqual(request({keyword: 'Ｖ２ＥＸ 表单 表单'}).terms, ['v2ex', '表单']);

  const item = post('v2ex', 1, '报名表单上传失败');
  const hostile = fixture({items: [
    {...item, url: 'https://www.v2ex.com.evil.invalid/t/1'},
    {...item, url: 'https://name@www.v2ex.com/t/1'},
    {...item, url: 'javascript:alert(1)'},
    {...item, title: '报名表单 <script>内容</script>'},
  ]});
  assert.equal((await hostile.query({keyword})).counts.posts, 0);
  assert.deepEqual(hostile.calls.map(x => x.source), ['discover']);
});

test('archive keeps delta reply context across snapshots and keeps unrelated ranked posts as leads', async t => {
  const dir = await mkdtemp(join(fixtureTempDir(), 'offline-search-'));
  const archive = join(dir, '_culture');
  await mkdir(archive);
  const files = [];
  t.after(async () => {
    for (const file of files) await unlink(file);
    await rmdir(archive);
    await rmdir(dir);
  });
  const saved = post('bilibili', 1, '报名表单上传失败');
  const ranked = post('bilibili', 2, '报名表单预览空白');
  const parent = '上传后看到什么提示';
  const text = '报名表单一直提示格式错误';
  const create = async (time, comments) => {
    const slot = Math.floor(Date.parse(time) / 7_200_000);
    const file = join(archive, `${slot}.json`);
    const body = JSON.stringify({v: 1, started_at: time, finished_at: time, sources: [], items: [
      {...saved, position: 1, comments}, {...ranked, position: 2, comments: []},
    ]});
    await writeFile(file, body);
    files.push(file);
    return [file, body];
  };
  const old = await create('2026-12-13T05:00:00+08:00', [
    {text, parent, published_at: '2026-12-13T04:00:00+08:00'},
    {text: '报名表单未来留言', published_at: '2026-12-13T11:00:00+08:00'},
  ]);
  const latest = await create('2026-12-13T09:00:00+08:00', []);
  const result = await searchArchive(['报名', '表单'], now, dir, archive);
  assert.ok(result.board.some(x => x.url === ranked.url));
  assert.deepEqual(result.items.map(x => x.url), [saved.url]);
  const [match] = result.items;
  assert.equal(match.excerpt, text);
  assert.equal(match.parent, parent);
  assert.equal(match.comment_day, '2026-12-13');
  assert.equal(Date.parse(match.published_at), Date.parse(recent));
  assert.equal((await searchArchive(['未来留言'], now, dir, archive)).items.length, 0);
  for (const [file, body] of [old, latest]) assert.equal(await readFile(file, 'utf8'), body);
});
