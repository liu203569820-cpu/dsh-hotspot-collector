import assert from 'node:assert/strict';
import { test } from 'node:test';
import { prepare } from '../lib/writing/prepare.js';
import { stickerGate, stickerIntents } from '../lib/writing/sticker-fit.js';

function evaluate(lines, sticker = {}, overrides = {}) {
  const input = { scene: 'group', redacted: true, self: '我方', target: '甲', text: lines.join('\n'), ...overrides };
  const plan = prepare(input);
  const actual = stickerGate({ ...input, sticker: { intent: 'celebrate', group_style: 'common', ...sticker } }, plan);
  assert.deepEqual(Object.keys(actual).sort(), ['allowed', 'reason']);
  return actual;
}

const milestone = '甲：这次上线终于通过了！';
const images = ['乙：[回复 #1] [表情包]', '丙：[回复 #1] [贴纸]'];

test('普通反应无需候选词，私聊要有已知习惯，意图和习惯使用闭集', () => {
  assert.deepEqual(stickerIntents, [
    'celebrate', 'laugh', 'curious', 'surprise', 'comfort', 'cheer', 'thanks', 'agree', 'awkward', 'tired', 'hug', 'wave',
  ]);
  for (const intent of stickerIntents) {
    for (const scene of ['group', 'reply']) {
      assert.deepEqual(evaluate([milestone], { intent }, { scene }), { allowed: true, reason: 'common' });
      assert.equal(evaluate([milestone], { intent, group_style: 'unknown' }, { scene }).allowed, false);
      assert.equal(evaluate([milestone], { intent, group_style: 'rare' }, { scene }).allowed, false);
    }
  }
  assert.equal(evaluate(['甲：多亏你提醒，谢谢你！'], { intent: 'thanks' }).allowed, true);
  for (const sticker of [{ intent: 'clap' }, { group_style: 'frequent' }, { sensitive: 'false' }]) {
    assert.equal(evaluate([milestone], sticker).reason, 'invalid_sticker');
  }
});

test('同题两名非己方实际发图才构成群聊观察，表情符号和并行话题无效', () => {
  const unknown = { group_style: 'unknown' };
  assert.deepEqual(evaluate([milestone, ...images], unknown), { allowed: true, reason: 'thread_images' });
  assert.equal(evaluate([milestone, ...images], { group_style: 'rare' }).reason, 'rare');
  for (const otherImages of [
    ['乙：[回复 #1] 🎉', '丙：[回复 #1] [表情]'],
    ['乙：[回复 #1] “[表情包]”', '丙：[回复 #1] 转发 [贴纸]'],
    [images[0], '乙：[回复 #1] [图片]'],
    ['乙：[图片]', '丙：[图片]'],
    ['乙：[回复 #1] [图片]', '丙：[回复 #1] [照片]'],
    [images[0], '丙：[回复 #1] 现在说别的，今晚聚餐', '丁：[回复 #3] [贴纸]'],
    [images[0], '丙：[回复 #9] [贴纸]'],
    [images[0], '丙：[回复 #1] @乙 [贴纸]'],
    [images[0], '丙：[回复 #1] 乙，[贴纸]'],
    [images[0], '丙：[回复 #1] 另外，今天聚会', '丁：[回复 #3] [贴纸]'],
    [images[0], '丙：[回复 #1] 甲，另外，今天聚会', '丁：[回复 #3] [贴纸]'],
    ['我方：[图片]', ...images],
  ]) {
    assert.equal(evaluate([milestone, ...otherImages], unknown).allowed, false, otherImages.join(' / '));
  }
});

test('风险、拒图及已有己方发图优先于出图倾向', () => {
  for (const wording of [
    '我现在有点烦，这事让我不太好受', '到此为止吧', '顺便先别发图', '只回文字就好', '我说真的', '我是认真的', '这个要投诉',
    '求助，文件找不到了', '这事涉及隐私', '我不舒服', '这是在嘲讽', '他们已经吵架了', '帮我看看文件',
  ]) {
    assert.equal(evaluate(['甲：' + wording]).allowed, false, wording);
  }
  for (const key of ['sensitive', 'conflict', 'recent_image']) {
    assert.equal(evaluate([milestone, ...images], { [key]: true }).allowed, false);
  }
  assert.equal(evaluate(['我方：[图片]', milestone]).reason, 'recent_image');
  assert.equal(evaluate(['甲：图就别发了', milestone]).reason, 'context_risk');
  assert.equal(evaluate(['甲：别发表情包', milestone]).reason, 'context_risk');
  assert.equal(evaluate([milestone, '乙：[回复 #1] 请勿发表情包']).reason, 'context_risk');
  assert.equal(evaluate([milestone, '乙：我来提交投诉']).allowed, true);
  assert.equal(evaluate([milestone, '乙：只回文字就好']).allowed, true);
  assert.equal(evaluate([milestone, '乙：[回复 #1] 这是段“我不舒服”的台词']).allowed, true);
});

test('只有合格拟稿能通过，meme avoid 仅阻止带词请求', () => {
  assert.equal(evaluate([milestone], {}, { word: '热词' }).reason, 'meme_avoid');
  assert.equal(evaluate([
    '甲：@我方，老电影配饭就是电子榨菜',
    '乙：[回复 #1] 彩蛋留到下顿，电子榨菜得省着吃',
  ], {}, { word: '电子榨菜' }).allowed, true);
  assert.equal(evaluate([milestone], {}, { word: ' ' }).allowed, true);
  assert.equal(evaluate([milestone], {}, { scene: 'post' }).reason, 'not_draft');
  assert.equal(evaluate([milestone], {}, { redacted: false }).reason, 'not_draft');
  assert.equal(evaluate(['甲：稍等一下']).reason, 'not_draft');
  assert.equal(evaluate(['甲：[回复 #9] 真的上线啦']).reason, 'not_draft');
  assert.equal(evaluate(['甲：不用回复了']).reason, 'not_draft');
});

test('插入源文、角色、行间空白或无关图片不污染返回或形成发图习惯', () => {
  for (let n = 0; n <= 20; n++) {
    const secret = 'DEMO_PRIVATE_' + n;
    const target = '成员' + n;
    const self = '自己' + n;
    const related = `${target}：${secret} 的文件送到了`;
    const unrelated = Array.from({ length: n }, (_, index) => `路人${index}：[图片]`);
    const result = evaluate([related, '', ...unrelated], { group_style: 'unknown' }, { target, self });
    assert.deepEqual(result, { allowed: false, reason: 'insufficient_evidence' });
    for (const original of [secret, target, self]) assert.ok(!JSON.stringify(result).includes(original));
  }
});
