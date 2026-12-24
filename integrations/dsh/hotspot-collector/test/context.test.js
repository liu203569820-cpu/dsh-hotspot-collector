import assert from 'node:assert/strict';
import { test } from 'node:test';
import { analyzeContext } from '../lib/writing/context.js';

function analyze(lines, options = {}) {
  return analyzeContext({ text: lines.join('\n'), self: '我方', ...options });
}

test('收尾、拒绝和等待不会附加相反的回复指示', () => {
  for (const status of ['已经解决了','不用回复了','稍等一下']) {
    for (let n=0;n<=10;n++) {
      const value=analyze(['甲：@我方 七点集合吗？',...Array(n).fill('乙：照片找到了'),'甲：[回复 #1] '+status]);
      assert.ok(['skip','wait'].includes(value.action));
      assert.deepEqual(value.thread,[1,n+2]);
      assert.doesNotMatch(value.cautions.join(''),/优先回应/);
    }
  }
});

test('定位直接提问，保持原始行号，忽略无关新话题', () => {
  const value = analyze(['[20:00] 乙：晚饭吃什么？', '', '[20:01] 甲：@我方，文件在哪里？', '丙：已经订座了']);
  assert.equal(value.action, 'reply');
  assert.equal(value.focus, 3);
  assert.deepEqual(value.thread, [3]);
  assert.ok(value.cautions.includes('优先回应具体求助或问题'));
});

test('有目标时只选该成员，发言明确指向其他人时留给对方', () => {
  const lines = ['甲：最终版2', '乙：@我方 吃面吗？'];
  assert.equal(analyze(lines, { target: '甲' }).focus, 1);
  assert.equal(analyze(lines, { target: '乙' }).focus, 2);
  assert.equal(analyze(['甲：乙，想喝什么？', '乙：我在楼下'], { target: '甲' }).action, 'skip');
  assert.equal(analyze(['甲：我方，能帮我找文件吗？', '乙：我在楼下']).focus, 1);
  assert.equal(analyze(lines, { target: '丙' }).focus, null);
});

test('明确相连的更新控制是否继续，引用跨过并行消息', () => {
  const transcript = ['甲：@我方，文件在哪里？', '乙：午饭到了'];
  for (const [message, action] of [
    ['已经解决了，谢谢', 'skip'],
    ['别再回复了', 'skip'],
    ['先等我确认', 'wait'],
  ]) {
    const value = analyze([...transcript, '甲：[回复 #1] ' + message]);
    assert.equal(value.action, action);
    assert.equal(value.focus, 1);
    assert.deepEqual(value.thread, [1, 3]);
  }
  assert.equal(analyze([transcript[0], '甲：解决了']).action, 'skip');
  assert.equal(analyze([...transcript, '甲：已经解决了']).action, 'review');
  assert.equal(analyze([...transcript, '甲：「@我方，文件在哪里？」 等我回复']).action, 'wait');
});

test('保留玩笑和求助的边界，只传简短提示', () => {
  const value = analyze(['甲：@我方 哈哈，那个文件还能找回吗？', '乙：晚饭', '甲：我不舒服，别玩梗了']);
  assert.equal(value.action, 'reply');
  assert.deepEqual(value.thread, [1]);
  assert.deepEqual(value.cautions, ['优先回应具体求助或问题', '尊重停梗和不适信号']);
  const playful = analyze(['甲：哈哈，又把最终版写成最终版3了'], { target: '甲' });
  assert.deepEqual(playful.cautions, ['玩笑熟悉度需自行确认']);
});

test('问题、否定和引用中的状态不会直接结案', () => {
  const opening = '甲：@我方，文件修好了吗？';
  for (const message of ['还没解决', '还没解决了吧？', '我说的是“解决了”这几个字', '没有说不用回复']) {
    const value = analyze([opening, '甲：[回复 #1] ' + message]);
    assert.equal(value.action, 'reply');
  }
  assert.equal(analyze([opening, '乙：[回复 #1] 已经解决了']).action, 'review');
  assert.equal(analyze([opening, '我方：@甲 请发下文件名']).action, 'wait');
  assert.equal(analyze([opening, '乙：@我方，今晚吃什么？']).action, 'review');
  assert.equal(analyze([opening, '甲：已经解决了', '乙：@我方，今晚吃什么？']).focus, 3);
});

test('用户名、地址和引用都要求清晰边界', () => {
  for (const message of ['@我方新号 你在吗？', 'name@我方，人在吗？', '有人说“@我方，人在吗？”']) {
    assert.equal(analyze(['甲：' + message, '乙：到了']).action, 'review');
  }
  assert.equal(analyze(['甲：[回复 #2] 文件在哪？', '乙：一个文件']).action, 'review');
  assert.equal(analyze(['甲：[回复 #9] 文件在哪？'], { target: '甲' }).action, 'review');
  assert.equal(analyze(['甲：[回复 #9999] 文件在哪？'], { target: '甲' }).action, 'review');
  assert.equal(analyze(['甲：文件', '乙：文件', '丙：「文件」找到了吗？'], { target: '丙' }).action, 'review');
});

test('拒绝不可解析及超限输入', () => {
  for (const input of [
    null,
    { text: [] },
    { text: '甲：你好\n这行没有说话人' },
    { text: '[29:12] 甲：你好' },
    { text: '甲：@我方\u202E 你在吗？' },
    { text: '甲：' + '字'.repeat(601) },
    { text: ('甲：好\n').repeat(101) },
    { text: ' '.repeat(12001) },
  ]) {
    assert.equal(analyzeContext(input).action, 'review');
  }
  assert.equal(analyzeContext({ text: ' \r\n' }).action, 'skip');
  assert.equal(analyze(['甲：👨‍👩‍👧‍👦']).action, 'reply');
});

test('相同结构换身份、正文或时间仍确定，输出不带原文', () => {
  const counts = [0, 1, 3, 10, 30];
  for (const count of counts) {
    const speaker = '脱敏角色' + count;
    const self = '测试自己' + count;
    const privateText = 'DEMO_PRIVATE_' + count;
    const lineCount = count + 2;
    const lines = ['[9:15] ' + speaker + '：＠' + self + '，' + privateText + ' 在吗？'];
    lines.push(...Array.from({ length: count }, (_, index) => '其他人' + index + '：自己的话题？'));
    lines.push(speaker + '：[引用 #1] 稍等一下');
    const text = lines.join('\r\n');
    const early = analyzeContext({ text, self, now: 0 });
    const late = analyzeContext({ text, self, now: Number.MAX_SAFE_INTEGER });
    assert.deepEqual(early, late);
    assert.deepEqual(Object.keys(early).sort(), ['action', 'cautions', 'focus', 'reason', 'thread']);
    assert.equal(early.action, 'wait');
    assert.equal(early.focus, 1);
    assert.deepEqual(early.thread, [1, lineCount]);
    const output = JSON.stringify(early);
    for (const original of [speaker, self, privateText]) assert.ok(!output.includes(original));
  }
});
