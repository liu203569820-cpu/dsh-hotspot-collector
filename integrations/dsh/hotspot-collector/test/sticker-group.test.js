import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { fixtureTempDir } from './fixture-temp.js';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { test } from 'node:test';
import { prepare, prepareTool } from '../lib/writing/prepare.js';
import { library } from '../lib/writing/sticker-store.js';

const input = {
  scene: 'group', redacted: true, self: '我方', target: '甲',
  text: '甲：上线终于通过啦！',
};
const request = { intent: 'celebrate', group_style: 'common' };

function evaluate(patch, transcript = input.text, store, leads) {
  const context = { ...input, text: transcript };
  const base = prepare(context);
  const { stickers, ...textPlan } = prepare({ ...context, sticker: { ...request, ...patch } }, store, leads);
  assert.deepEqual(textPlan, base);
  assert.equal(textPlan.send_allowed, false);
  return stickers;
}

function noLookups() {
  const calls = [];
  return {
    calls,
    search(...args) {
      calls.push(args);
      throw Error('unexpected lookup');
    },
  };
}

function candidate(...args) {
  return [{ title: '一起庆祝', tags: ['庆祝'], options: args[0] }];
}

test('贴图群语境字段可选且闭合，无图调用和无证据默认值保留历史行为', () => {
  const sticker = prepareTool.parameters.properties.sticker;
  assert.deepEqual(sticker.required, ['intent', 'group_style']);
  assert.deepEqual(sticker.properties.tone.enum, ['playful', 'neutral', 'serious', 'sarcastic']);
  const store = noLookups();
  assert.equal(prepare(input, store).stickers, undefined);
  for (const bad of [
    { relationship: 'family' }, { tone: 'teasing' }, { target_of_joke: 'everyone' },
    { inside_joke: 'false' }, { avoid_tags: '动物' }, { avoid_tags: ['  '] },
    { avoid_tags: ['含\n换行'] }, { avoid_tags: ['太'.repeat(17)] }, { avoid_tags: Array(17).fill('动物') },
    { avoid_tags: Array(1) },
  ]) {
    assert.equal(evaluate(bad, input.text, store).reason, 'invalid_sticker');
  }
  assert.deepEqual(store.calls, []);
  const existing = evaluate({}, input.text, { search: candidate });
  assert.equal(existing.mode, 'optional');
  const context = { relationship: 'unknown', tone: 'neutral', target_of_joke: 'none', inside_joke: false };
  const explicit = evaluate({ ...context, avoid_tags: [] }, input.text, { search: candidate });
  assert.equal(Object.hasOwn(existing.candidates[0].options,'context'),false);
  const {context:sent, ...legacy}=explicit.candidates[0].options;
  assert.deepEqual(sent,context);
  assert.deepEqual(legacy,existing.candidates[0].options);
  assert.equal(explicit.mode,existing.mode);
});

test('调用者判断只做否决，已知熟人、玩笑语气和素材词均不能绕过旧门槛', () => {
  const close = { relationship: 'close', tone: 'playful', target_of_joke: 'situation' };
  const store = noLookups();
  for (const [patch, reason] of [
    [{ tone: 'serious' }, 'context_risk'],
    [{ tone: 'sarcastic' }, 'context_risk'],
    [{ ...close, target_of_joke: 'other' }, 'person_directed_joke'],
    [{ ...close, inside_joke: true, relationship: 'peer', term: '击掌' }, 'relationship_boundary'],
    [{ ...close, inside_joke: true, tone: 'neutral', term: '击掌' }, 'relationship_boundary'],
    [{ ...close, inside_joke: true }, 'inside_joke_requires_match'],
    [{ relationship: 'unknown', intent: 'hug' }, 'relationship_boundary'],
    [{ ...close, group_style: 'unknown' }, 'insufficient_evidence'],
    [{ ...close, group_style: 'rare' }, 'rare'],
    [{ ...close, recent_image: true }, 'recent_image'],
    [{ ...close, conflict: true }, 'context_risk'],
  ]) {
    assert.equal(evaluate(patch, input.text, store).reason, reason, JSON.stringify(patch));
  }
  assert.equal(evaluate(close, '甲：不用回复了', store).reason, 'not_draft');
  assert.deepEqual(store.calls, []);
  assert.equal(evaluate(close, input.text, { search: candidate }).mode, 'optional');
  const inside = evaluate({ ...close, inside_joke: true, term: '击掌' }, input.text, { search: candidate });
  assert.equal(inside.mode, 'optional');
  assert.equal(inside.candidates[0].options.term, '击掌');
  assert.equal(inside.candidates[0].options.limit, 3);
});

test('明显的正式请托、收口、反讽、对人起哄和切题信号优先', () => {
  const store = noLookups();
  const playful = { relationship: 'close', tone: 'playful', target_of_joke: 'situation' };
  for (const transcript of [
    '甲：烦请于下午三点前审核合同',
    '甲：先别玩这种梗',
    '甲：本次讨论就到这里',
    '甲：我说的是反讽',
    '甲：哈哈你连这都不会',
    '甲：一起庆祝一下\n乙：[回复 #1] 请于明天下午提交申请材料',
    '甲：一起庆祝一下\n乙：[回复 #1] 我们别拿当事人当笑话',
  ]) {
    assert.equal(evaluate(playful, transcript, store).reason, 'context_risk', transcript);
  }
  const transcript = '甲：上线终于通过啦\n乙：[回复 #1] 另外，说一下周末安排';
  assert.equal(evaluate(playful, transcript, store).reason, 'topic_changed');
  assert.deepEqual(store.calls, []);
  for (const row of [
    '乙：烦请于下午三点前审核合同',
    '乙：[回复 #1] 原文是“烦请于下午三点前审核合同”',
    '乙：[回复 #1] @丙 烦请审核附件',
    '乙：另外，说一下周末安排',
  ]) {
    assert.equal(evaluate(playful, input.text + '\n' + row, { search: candidate }).mode, 'optional', row);
  }
});

test('核准库按规范化标签过滤在三张截断之前，缺图仍只用文字', () => {
  const root = mkdtempSync(join(fixtureTempDir(), 'sticker-group-'));
  const store = library(root);
  store.initialize();
  const db = new DatabaseSync(join(root, 'stickers.sqlite3'));
  try {
    const insert = db.prepare('INSERT INTO stickers VALUES (?, ?, ?, ?, ?, ?)');
    // Metadata-only fixtures exercise the approved search iterator without reading images.
    for (const [index, label] of ['脸', '动物', '动画', 'ＭＯＯＤ', 'Mood', 'mood', 'mOoD'].entries()) {
      insert.run('s_' + String(index).repeat(64), 'celebrate', 'png',
        JSON.stringify({ title: '击掌', description: '击掌庆祝', tags: [label], license: 'original', source: '测试' }),
        index, 1);
    }
  } finally {
    db.close();
  }
  assert.deepEqual(store.search({ intent: 'celebrate', term: '击掌', limit: 3 }, true).map(item => item.tags[0]),
    ['mOoD', 'mood', 'Mood']);
  assert.deepEqual(store.search({ intent: 'celebrate', term: '击掌', avoid_tags: [' ＭｏｏＤ ', '动'], limit: 3 }, true)
    .map(item => item.tags[0]), ['动画', '动物', '脸']);
  assert.deepEqual(store.search({ avoid_tags: ['mood', '动画', '动物', '脸'] }, true), []);
  const leads = noLookups();
  const query = { term: '击掌', avoid_tags: ['脸', '动物', '动画', 'mood'] };
  assert.deepEqual(evaluate(query, input.text, store, leads), { mode: 'none', reason: 'no_match', candidates: [] });
  assert.deepEqual(evaluate({
    inside_joke: true, relationship: 'close', tone: 'playful', term: '击掌',
  }, input.text, { search: () => [] }, leads), { mode: 'none', reason: 'no_match', candidates: [] });
  assert.deepEqual(leads.calls, []);
});
