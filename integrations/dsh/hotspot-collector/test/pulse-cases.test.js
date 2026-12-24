import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {mkdirSync, mkdtempSync, rmSync, writeFileSync} from 'node:fs';
import {dirname, join} from 'node:path';
import { fixtureTempDir } from './fixture-temp.js';
import {readTrends} from '../lib/writing/trends.js';

const hour = 60 * 60 * 1000;
const now = Date.parse('2026-12-13T12:00:00+08:00');
const iso = time => new Date(time).toISOString();
const places = ['旧车站', '小剧院', '图书馆', '运动场', '公园', '美术馆', '书店', '夜市'];
const occasions = ['下雨后', '打烊前', '周末上午'];
const positiveComments = [
  '朋友提议在附近分一份甜品，正好不用排队',
  '拍完那段路演，我们去吃了这里的甜品',
  '看完展还能坐下吃甜品，这一段有用',
  '附近那份甜品分量刚好，买过两次了',
  '我下班路过会带甜品回去，今天也买了',
  '这个点去还有甜品，上次带朋友去刚好赶上',
  '我带家里人去过，长辈也喜欢那份甜品',
  '这一带只有周末的小店会做这种甜品',
];
const otherComments = [
  '入口旁边现在可以寄存东西', '周日过来停车挺方便',
  '这条路改完后比去年好走', '我上次搭公交提前一站下车',
  '隔壁的空地周末会摆摊', '靠窗那几个座位下午有太阳',
  '我朋友说晚上还有一班车', '早一点到可以坐靠里的长椅',
];
const matchOrder = [0, 4, 2, 6, 1, 5, 3, 7];

function writeJson(path, record) {
  mkdirSync(dirname(path), {recursive: true});
  writeFileSync(path, JSON.stringify(record));
}

function writeSample(root, platform, time, items, splitModes) {
  const observedAt = iso(time);
  const sources = [{platform, status: 'ok', count: items.length, reads: items.length, failures: 0}];
  if (platform === 'bilibili') {
    const slot = Math.floor(time / (2 * hour));
    writeJson(join(root, '_culture', `${slot}.json`), {
      v: 1, started_at: observedAt, finished_at: observedAt, sources, items,
    });
    return;
  }
  const local = iso(time + 8 * hour);
  const date = local.slice(0, 10);
  const mode = splitModes && Number(local.slice(11, 13)) >= 12 ? 'special' : 'daily';
  writeJson(join(root, date, mode, 'report.json'), {
    date, mode, status: 'complete', inspected: items.length, finished_at: observedAt, sources, items,
  });
}

function archive(t, ratios, {platform = 'bilibili', splitModes = false, edit = () => {}} = {}) {
  const root = mkdtempSync(join(fixtureTempDir(), 'pulse-cases-'));
  t.after(() => rmSync(root, {recursive: true}));
  const offsets = platform === 'bilibili' || splitModes ? [42, 30, 18, 6] : [42, 18];
  const postsPerSample = 8 / offsets.length;
  for (const [period, matches] of ratios.entries()) {
    if (matches === null) continue;
    for (const [sample, hoursAgo] of offsets.entries()) {
      const time = now - ((2 - period) * 48 + hoursAgo) * hour;
      const items = Array.from({length: postsPerSample}, (_, position) => {
        const index = sample * postsPerSample + position;
        const id = period * 8 + index + 1;
        const topic = `${occasions[period]}去${places[index]}`;
        const hits = matchOrder.indexOf(index) < matches;
        const item = {
          platform, id, status: 'ok', position: position + 1,
          title: `${topic}，记录街边的变化`,
          url: platform === 'bilibili'
            ? `https://www.bilibili.com/video/BV${String(id).padStart(10, '0')}`
            : `https://www.douyin.com/video/${id}`,
          observed_at: iso(time), published_at: iso(time - 2 * hour),
          comment_sample: {ok: true, count: 1},
          comments: [{text: `${topic}那次，${(hits ? positiveComments : otherComments)[index]}`, published_at: iso(time - hour)}],
        };
        edit(item, {period, index, hits});
        return item;
      });
      writeSample(root, platform, time, items, splitModes);
    }
  }
  return root;
}

async function pulse(t, ratios, options) {
  const result = await readTrends({days: 7, term: '甜品', lane: 'culture'}, archive(t, ratios, options), now);
  assert.deepEqual(result.rejected, []);
  assert.ok(result.eligible > 0);
  assert.ok(result.pulse, 'readTrends should return a pulse for a short term');
  return result.pulse;
}

for (const [expected, ratios] of [
  ['fresh', [0, 0, 5]],
  ['rising', [1, 2, 6]],
  ['fading', [6, 4, 1]],
  ['steady', [4, 4, 4]],
]) {
  test(`independent Bilibili samples support ${expected} for ${ratios.join(', ')}`, async t => {
    assert.equal((await pulse(t, ratios)).history, expected);
  });
}

test('radar reports support the same rising reading as culture snapshots', async t => {
  assert.equal((await pulse(t, [1, 2, 6], {platform: 'douyin'})).history, 'rising');
});

test('separately sparse daily and special radar reports cannot establish a rise together', async t => {
  const result = await pulse(t, [1, 2, 6], {platform: 'douyin', splitModes: true});
  assert.equal(result.history, 'unknown');
});

function assertNoDirection(result) {
  assert.ok(['unknown', 'steady', 'mixed'].includes(result.history), `unexpected history: ${result.history}`);
}

test('a missing middle period cannot establish a rise or a decline', async t => {
  for (const ratios of [[0, null, 6], [6, null, 0]]) assertNoDirection(await pulse(t, ratios));
});

for (const [label, rewrite] of [
  ['copied comments', (item, index) => {
    item.comments[0].text = index % 2 ? '散场后去买甜品！' : '散场后，去买甜品。';
  }],
  ['titles alone', item => {
    item.title += '，附近新开了甜品店';
    item.comments = [];
    delete item.comment_sample;
  }],
  ['backfilled old comments', item => {
    item.published_at = iso(now - 148 * hour);
    item.comments[0].published_at = iso(now - 147 * hour);
  }],
  ['questions about the meaning', (item, index) => {
    item.comments[0].text = `在${places[index]}听见有人提到甜品，放这儿是什么意思？`;
  }],
  ['one thread repeated across samples', item => {
    item.id = 99999;
    item.url = 'https://www.bilibili.com/video/BV9999999999';
    item.title = '逛完旧街后讨论附近能吃些什么';
    item.published_at = iso(now - 146 * hour);
  }],
]) {
  test(`${label} cannot establish a rise or a decline`, async t => {
    for (const {ratios, editedPeriod} of [
      {ratios: [0, 0, 5], editedPeriod: 2},
      {ratios: [1, 2, 6], editedPeriod: 2},
      {ratios: [6, 4, 1], editedPeriod: 0},
    ]) {
      const result = await pulse(t, ratios, {
        edit(item, {period, index, hits}) {
          if (hits && period === editedPeriod) rewrite(item, index);
        },
      });
      assertNoDirection(result);
    }
  });
}

test('two current threads can show fatigue alongside steady natural use', async t => {
  const result = await pulse(t, [4, 4, 4], {
    edit(item, {period, index}) {
      if (period !== 2) return;
      if (index === 3) item.comments[0].text = '每段剪辑都插甜品，我已经看腻了';
      if (index === 7) item.comments[0].text = '别再刷甜品了，讨论区都快变成广告墙了';
    },
  });
  assert.equal(result.history, 'steady');
  assert.equal(result.tone, 'fatigue');
});

test('fatigue repeated under a single thread does not establish fatigue across threads', async t => {
  const result = await pulse(t, [4, 4, 4], {
    edit(item, {period, index}) {
      if (period !== 2 || index !== 3) return;
      const published_at = item.comments[0].published_at;
      item.comments = [
        {text: '每段剪辑都插甜品，我已经看腻了', published_at},
        {text: '别再刷甜品了，到处都是一样的配字', published_at},
        {text: '甜品这个梗玩烂了，我想看看原来的内容', published_at},
      ];
      item.comment_sample.count = item.comments.length;
    },
  });
  assert.ok(['unknown', 'neutral'].includes(result.tone), `unexpected tone: ${result.tone}`);
});
