import assert from 'node:assert/strict';
import { test } from 'node:test';
import { assessFit } from '../lib/writing/context.js';

const opening = '甲：@我，老电影配饭就是电子榨菜';
const natural = '乙：[回复 #1] 我留着彩蛋，下顿饭也拿它当电子榨菜';
const fit = (lines, options = {}) => assessFit({ text: lines.join('\n'), word: '电子榨菜', ...options });

test('先判断是否应参与、等待或确认对象', () => {
  for (const [message, expected] of [
    ['已经解决了', 'skip'], ['不用回复了', 'skip'], ['稍等一下', 'wait'],
  ]) {
    assert.equal(fit([opening, natural, `甲：[回复 #1] ${message}`]).decision, expected);
  }
  assert.equal(fit([opening, natural, '其他人：@我 另外有事找你']).decision, 'review');
  assert.equal(fit(['甲：@乙 老电影配饭就是电子榨菜', natural], { target: '甲' }).decision, 'skip');
  assert.equal(fit([opening, '我：[回复 #1] 收到了']).decision, 'wait');
  assert.equal(fit(['甲：[回复 #9] 老电影配饭就是电子榨菜'], { target: '甲' }).decision, 'review');
  assert.equal(fit([
    '乙：[回复 #9] 下顿饭准备用它当电子榨菜',
    '甲：[回复 #1] @我，老电影配饭就是电子榨菜',
  ]).decision, 'review');
});

test('明确链路能跨过无关发言，群内仍自然使用的老梗可考虑', () => {
  const value = fit([opening, '', '丙：快递来了', natural], { history: 'fading' });
  assert.equal(value.decision, 'consider');
  assert.deepEqual(value.lines, [1, 4]);
  assert.equal(value.speakers, 2);
  assert.equal(value.uses, 2);
  assert.ok(value.cautions.includes('普通说法也合适'));
  assert.equal(fit([opening, '乙：这部老电影配饭刚好，可以当电子榨菜']).decision, 'consider');
  assert.equal(fit([opening, natural], { history: 'mixed' }).decision, 'review');
  assert.equal(fit([opening, natural], { tone: 'fatigue' }).decision, 'plain');
  assert.equal(fit([opening], { history: 'rising', tone: 'neutral' }).decision, 'plain');
});

test('排除转述、自己、复读、解释、刷屏及错位接话', () => {
  for (const row of [
    '我：老电影配饭刚好，可以当电子榨菜',
    '乙：[回复 #1] 这里有人说“电子榨菜”',
    '乙：[回复 #1] 原话：这个正好拿来当电子榨菜',
    '乙：[回复 #1] 转发 这个正好拿来当电子榨菜',
    '乙：[回复 #1] 电子榨菜指的是下饭看的东西',
    '乙：[回复 #1] 确实，老电影配饭就是电子榨菜！',
    '乙：[回复 #1] 电子榨菜电子榨菜电子榨菜',
    '乙：[回复 #1] 顺便，拿发票当电子榨菜',
    '乙：[回复 #1] @丙 下顿饭也拿它当电子榨菜',
    '乙：客户终于签了，今天开个电子榨菜',
  ]) {
    const value = fit([opening, row], { target: '甲' });
    assert.equal(value.decision, 'plain', row);
    assert.deepEqual(value.lines, [1], row);
  }
  assert.equal(fit(['甲：@我，老电影配饭就是“电子榨菜”', natural]).decision, 'plain');
  assert.equal(fit(['甲：@我，老电影配饭就是"电子榨菜"', natural]).decision, 'plain');
  assert.equal(fit(['甲：@我，老电影配饭就是＂电子榨菜＂', natural]).decision, 'plain');
  assert.equal(fit([opening, '甲：老电影配饭也会用它当电子榨菜'], { target: '甲' }).decision, 'plain');
});

test('停梗、求助、投诉、不适或嘲讽优先用普通说法', () => {
  assert.equal(fit([opening, '甲：别再提电子榨菜了', natural], { history: 'rising', tone: 'neutral' }).decision, 'plain');
  assert.equal(fit(['甲：我不喜欢这个梗', opening, natural.replace('#1', '#2')], { history: 'rising' }).decision, 'plain');
  assert.equal(fit([opening, '丙：[回复 #1] 这个不好笑，停梗', natural]).decision, 'plain');
  for (const message of ['请帮我看看电子榨菜怎么处理', '我要投诉这电子榨菜', '受伤了还什么电子榨菜', '呵呵，你也配看电子榨菜']) {
    const value = fit([`甲：@我，${message}`, natural]);
    assert.equal(value.decision, 'plain', message);
    assert.equal(value.uses, 0, message);
  }
});

test('结果只有决策、中文提示和行号计数，输入错误保守处理', () => {
  const value = fit([
    '匿名人一：@匿名自己，内部说明甲拿来当电子榨菜',
    '匿名人二：[回复 #1] 内部说明乙放到下顿饭当电子榨菜',
  ], { self: '匿名自己' });
  assert.equal(value.decision, 'consider');
  assert.deepEqual(Object.keys(value), ['decision', 'reason', 'speakers', 'uses', 'lines', 'cautions']);
  assert.doesNotMatch(JSON.stringify(value), /匿名|内部说明|电子榨菜/u);
  assert.equal(assessFit(null).decision, 'review');
  assert.equal(fit([opening], { word: [] }).decision, 'review');
  assert.equal(fit([opening], { history: 'other' }).decision, 'review');
  assert.equal(fit([opening], { word: '' }).decision, 'plain');
});
