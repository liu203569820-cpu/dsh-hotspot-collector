import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync, mkdtempSync, mkdirSync, realpathSync, rmSync, writeFileSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { crc32 } from 'node:zlib';
import { tmpdir } from 'node:os';
import { DatabaseSync } from 'node:sqlite';
import { createLeads } from '../lib/writing/sticker-leads.js';
import { stickerTools } from '../lib/writing/sticker-tools.js';
import { prepare } from '../lib/writing/prepare.js';
import { library } from '../lib/writing/sticker-store.js';
import { recommendLeads } from '../lib/writing/sticker-context-rank.js';
import { loadConcepts, loadFeatureIndex, resolveConcepts } from '../lib/writing/sticker-vectors.js';
import { hasIntimateExpression } from '../lib/writing/sticker-relation.js';
import { exclusions, recordExclusion, restoreExclusion } from '../lib/writing/sticker-memory.js';

const sha = (alg, buf) => createHash(alg).update(buf).digest('hex');
const gitBlob = buf => sha('sha1', Buffer.concat([Buffer.from(`blob ${buf.length}\0`), buf]));

// Minimal valid 1x1 PNGs with distinct trailing comments/payloads so each fixture has a unique SHA1/SHA256.
const BASE_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMwnZH9HwAEdgI4gOP/dwAAAABJRU5ErkJggg==',
  'base64'
);

function makePng(tag) {
  return Buffer.concat([BASE_PNG, Buffer.from(`_${tag}`)]);
}

function unitVec(seedVec) {
  const arr = new Float32Array(512);
  for (let i = 0; i < 512; i++) arr[i] = seedVec[i] ?? 0;
  let norm = 0;
  for (let i = 0; i < 512; i++) norm += arr[i] * arr[i];
  norm = Math.sqrt(norm) || 1;
  for (let i = 0; i < 512; i++) arr[i] /= norm;
  return arr;
}

function mixVec(a, b, alpha) {
  const out = new Float32Array(512);
  for (let i = 0; i < 512; i++) out[i] = alpha * a[i] + (1 - alpha) * b[i];
  return unitVec(out);
}

function orthoVec(k) {
  const out = new Float32Array(512);
  out[k % 512] = 1;
  out[(k * 7 + 13) % 512] = 0.25;
  return unitVec(out);
}

function buildFixture(t, items, { writeFeatures = true, badFeatureBytes = false, conceptAssetUrl } = {}) {
  const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'v19-ctx-')));
  t.after(() => rmSync(root, { recursive: true, force: true }));

  const vdir = join(root, '梗图视觉库');
  const orig = join(vdir, 'originals');
  const trialDir = join(root, '中文梗图试选');
  mkdirSync(orig, { recursive: true });
  mkdirSync(trialDir, { recursive: true });
  writeFileSync(join(trialDir, '候选资料.json'), '[]');
  writeFileSync(join(vdir, '看图核对.html'), '<script type="application/json" id="learned-data">{}</script><b>END</b>');

  const files = [];
  const rows = {};
  const byName = {};
  const vectors = new Map();

  for (const item of items) {
    const bytes = item.bytes || makePng(item.id);
    const blob = gitBlob(bytes);
    const digest = sha('sha256', bytes);
    writeFileSync(join(orig, blob), bytes);
    const dir = item.dir || '001Test_测试BQB';
    const filename = item.filename || `测试00001-${item.title}.png`;
    files.push([blob, `${dir}/${filename}`]);
    rows[blob] = {
      format: item.format || 'PNG',
      frames: item.frames ?? 1,
      samples: item.samples ?? [0],
      sha256: digest,
      ocr: item.ocr ?? '',
      hints: item.hints ?? [],
      ...(item.review ? { review: item.review } : {}),
    };
    byName[item.id] = { blob, ref: 'bqb-' + blob, digest, bytes };
    if (item.vec) vectors.set(blob, item.vec);
  }

  writeFileSync(join(root, '中文梗图索引.json'), JSON.stringify({
    version: 1,
    revision: 'a'.repeat(40),
    at: 1000,
    files,
  }));
  writeFileSync(join(vdir, 'visual.json'), JSON.stringify({ version: 1, rows }));

  const featFile = join(vdir, 'features.sqlite3');
  if (writeFeatures) {
    const db = new DatabaseSync(featFile);
    try {
      db.exec('CREATE TABLE features (blob TEXT PRIMARY KEY, digest TEXT NOT NULL, vector BLOB NOT NULL);');
      const ins = db.prepare('INSERT INTO features VALUES (?, ?, ?)');
      for (const [blob, vec] of vectors.entries()) {
        const buf = badFeatureBytes
          ? Buffer.alloc(1024) // wrong dimension (256 instead of 512)
          : Buffer.from(vec.buffer, vec.byteOffset, vec.byteLength);
        ins.run(blob, rows[blob].sha256, buf);
      }
    } finally {
      db.close();
    }
  }

  const time = { now: 20_000_000 };
  const make = () => {
    const leads = createLeads(root, () => time.now, conceptAssetUrl);
    const store = library(join(root, '表情包库'));
    const tools = Object.fromEntries(stickerTools(store, undefined, leads).map(x => [x.name, x.execute]));
    return { leads, store, search: tools.huashu_sticker_search, learn: tools.huashu_sticker_learn };
  };

  return { root, vdir, orig, featFile, byName, time, make, ...make() };
}

test('v1.9 多概念部分命中、立场过滤、视觉近重复去重与空结果守卫', async t => {
  const vTired1 = orthoVec(1);
  const vTiredDup = mixVec(vTired1, orthoVec(2), 0.99); // cos > 0.99 near duplicate
  const vTired2 = orthoVec(3);
  const vMock = orthoVec(4);
  const vOtherStance = orthoVec(5);
  const vAvoid = orthoVec(6);
  const vIncomplete = orthoVec(7);

  const fx = buildFixture(t, [
    { id: 'cached_ok', title: '我很好', dir: '001Duck_鸭子BQB', ocr: '我很好', vec: vTired1,
      review: { observation: '鸭子低头硬撑', meaning: '适合自嘲自己累瘫硬撑', avoid: '生病求助时别用', stance: 'self', caption: '我很好' } },
    { id: 'dup_visual', title: '表面笑嘻嘻', dir: '002Other_其他BQB', ocr: '累死了', vec: vTiredDup },
    { id: 'unread_good', title: '生无可恋', dir: '003Cat_猫猫BQB', ocr: '真的累瘫了', hints: ['疲惫'], vec: vTired2 },
    { id: 'mock_other', title: '听说你国庆节要加班', dir: '004Mock_吐槽BQB', ocr: '听说你加班', vec: vMock },
    { id: 'read_other', title: '加班苦笑', dir: '005Read_已读BQB', vec: vOtherStance,
      review: { observation: '指着别人笑', meaning: '调侃别人加班', avoid: '别用于自嘲', stance: 'other' } },
    { id: 'panda_avoid', title: '熊猫累瘫了', dir: '015Golden_Curator_PandaBQB', ocr: '累瘫', vec: vAvoid },
    { id: 'bad_gif', title: '残缺疲惫动图', dir: '006Gif_动图BQB', format: 'GIF', frames: 5, samples: [0, 2], ocr: '累瘫', vec: vIncomplete },
  ]);

  const res = await fx.search({
    scope: 'leads',
    concepts: ['加班', '累瘫'],
    intent: 'tired',
    tone: 'playful',
    target_of_joke: 'situation',
    avoid_tags: ['熊猫'],
    limit: 3,
  });

  assert.equal(res.status, 'ok');
  assert.equal(res.decision, 'candidates');
  assert.equal(res.send_allowed, false);
  assert.deepEqual(res.items, []);
  const refs = res.leads.map(x => x.ref);
  assert.ok(refs.includes(fx.byName.cached_ok.ref), '应优先复用已读自嘲图');
  assert.ok(refs.includes(fx.byName.unread_good.ref), '应召回合格未读图');
  assert.ok(!refs.includes(fx.byName.mock_other.ref), '嘲弄他人加班图必须淘汰');
  assert.ok(!refs.includes(fx.byName.read_other.ref), 'stance=other 已读图必须淘汰');
  assert.ok(!refs.includes(fx.byName.panda_avoid.ref), '命中 avoid_tags 必须淘汰');
  assert.ok(!refs.includes(fx.byName.bad_gif.ref), '缺末帧动图必须淘汰');
  assert.ok(!refs.includes(fx.byName.dup_visual.ref), '视觉近重复图必须淘汰');

  // Verify explainability and action budget
  const cachedLead = res.leads.find(x => x.ref === fx.byName.cached_ok.ref);
  assert.equal(cachedLead.state, 'cached');
  assert.equal(cachedLead.skip_image_read, true);
  assert.equal(cachedLead.action, 'reuse_reading');
  const unreadLead = res.leads.find(x => x.ref === fx.byName.unread_good.ref);
  assert.equal(unreadLead.state, 'needs_view');
  assert.equal(unreadLead.action, 'read_first');
  assert.ok(Array.isArray(unreadLead.doubts) && unreadLead.doubts.length >= 1);
  assert.ok(res.rejected_sample.length >= 1, '应输出代表性淘汰样本');

  // Empty guard on rare nonsense concept
  const empty = await fx.search({
    scope: 'leads',
    concepts: ['量子退相干', '黎曼猜想'],
    intent: 'curious',
    tone: 'playful',
    target_of_joke: 'situation',
    limit: 3,
  });
  assert.equal(empty.decision, 'no_image');
  assert.deepEqual(empty.leads, []);
});

test('v1.9 视觉原型纯盲图召回与 1 跳近邻严格隔离（不继承图义/立场/已读，不 2 跳扩散）', async t => {
  // Exercise the visual path with a synthetic unit vector, never an operator's model or corpus.
  const tempDir = mkdtempSync(join(tmpdir(), 'test-vector-'));
  t.after(() => rmSync(tempDir, {recursive: true, force: true}));
  const conceptAssetUrl = join(tempDir, 'concepts.json');
  const sample = orthoVec(99);
  writeFileSync(conceptAssetUrl, JSON.stringify({
    version: 1, vector_dim: 512,
    concepts: [{ id: 'tired_collapse', label: '疲惫', terms: ['累瘫'], intents: ['tired'], visual: true,
      mean: 0, std: 0.1, vec_b64: Buffer.from(sample.buffer).toString('base64') }],
  }));
  const cat = loadConcepts(conceptAssetUrl);
  assert.equal(cat.ok, true);
  const tiredProto = cat.concepts.find(c => c.id === 'tired_collapse');
  assert.ok(tiredProto?.vec, 'tired_collapse 视觉原型应存在');

  // Construct 1 blind image aligned with tired_collapse prototype (zero text/ocr/hints match!)
  const blindVec = unitVec(tiredProto.vec);
  // Construct read anchor + 1-hop visual neighbor (cos~0.88) + 2-hop neighbor (cos~0.88 to hop1, ~0.62 to anchor)
  const vAnchor = orthoVec(100);
  const vHop1 = mixVec(vAnchor, orthoVec(101), 0.72); // dot ~= 0.72 / sqrt(0.72^2+0.28^2) ~= 0.93? Wait: 0.72/0.7725 = 0.932; use alpha=0.62 -> 0.62/sqrt(0.62^2+0.38^2)=0.853!
  const vHop1Clean = mixVec(vAnchor, orthoVec(101), 0.62);
  const vHop2 = mixVec(vHop1Clean, orthoVec(102), 0.50); // far from anchor (~0.60), close to hop1 (~0.70+)

  const fx = buildFixture(t, [
    { id: 'blind_tired', title: '杂项素材一号', dir: '001Misc_杂项BQB', ocr: '', hints: [], vec: blindVec },
    { id: 'anchor_read', title: '暗中观察', dir: '002Peek_观察BQB', ocr: '暗中观察', vec: vAnchor,
      review: { observation: '墙角探头', meaning: '围观吃瓜看后续', avoid: '私密求助别围观', stance: 'situation', caption: '暗中观察' } },
    { id: 'hop1_opposite', title: '杂项素材二号', dir: '003Misc_杂项BQB', ocr: '', hints: [], vec: vHop1Clean },
    { id: 'hop2_distant', title: '杂项素材三号', dir: '004Misc_杂项BQB', ocr: '', hints: [], vec: vHop2 },
  ], { conceptAssetUrl });

  // 1) Pure visual concept prototype recall on blind image (no title/ocr/hints match!)
  const blindRes = await fx.search({
    scope: 'leads',
    concepts: ['累瘫'],
    intent: 'tired',
    tone: 'playful',
    target_of_joke: 'self',
    limit: 3,
  });
  const blindHit = blindRes.leads.find(x => x.ref === fx.byName.blind_tired.ref);
  assert.ok(blindHit, '缺文件名/OCR/提示的盲图必须通过本地视觉原型被召回');
  assert.equal(blindHit.state, 'needs_view');
  assert.equal(blindHit.match.basis, 'visual_concept');
  assert.equal(blindHit.match.similarity_kind, 'appearance_only');
  assert.equal(blindHit.meaning, undefined, '盲图不得伪造或继承图义');
  assert.equal(blindHit.skip_image_read, undefined);

  // 2) 1-hop read-anchor visual neighbor recall without inheriting caption/meaning/stance/read status & without 2-hop spread
  const peekRes = await fx.search({
    scope: 'leads',
    concepts: ['围观'],
    intent: 'curious',
    tone: 'playful',
    target_of_joke: 'situation',
    limit: 3,
  });
  const anchorHit = peekRes.leads.find(x => x.ref === fx.byName.anchor_read.ref);
  const hop1Hit = peekRes.leads.find(x => x.ref === fx.byName.hop1_opposite.ref);
  const hop2Hit = peekRes.leads.find(x => x.ref === fx.byName.hop2_distant.ref);
  assert.ok(anchorHit && anchorHit.state === 'cached');
  assert.ok(hop1Hit, '1 跳视觉近邻应被召回作为未读候选');
  assert.equal(hop1Hit.state, 'needs_view');
  assert.equal(hop1Hit.match.basis, 'visual_neighbor');
  assert.equal(hop1Hit.match.similarity_kind, 'appearance_only');
  assert.equal(hop1Hit.match.inherited, false);
  assert.equal(hop1Hit.match.anchor_ref, fx.byName.anchor_read.ref);
  assert.equal(hop1Hit.meaning, undefined, '1 跳近邻绝不继承锚点 meaning');
  assert.equal(hop1Hit.caption, undefined, '1 跳近邻绝不继承锚点 caption');
  assert.equal(hop1Hit.stance, undefined, '1 跳近邻绝不继承锚点 stance');
  assert.equal(hop1Hit.skip_image_read, undefined, '1 跳近邻绝不继承已读状态');
  assert.equal(hop2Hit, undefined, '2 跳近邻绝不扩散传播');
});

test('v1.9 场景硬拦截、can_view_image=false、动作预算上限与收口 skip', async t => {
  const fx = buildFixture(t, [
    { id: 'u1', title: '好累一', ocr: '加班好累', vec: orthoVec(10) },
    { id: 'u2', title: '好累二', ocr: '加班疲惫', vec: orthoVec(11) },
    { id: 'u3', title: '好累三', ocr: '加班生无可恋', vec: orthoVec(12) },
  ]);

  // Hard vetoes
  for (const [patch, expectedReason] of [
    [{ tone: 'serious' }, 'context_risk'],
    [{ tone: 'sarcastic' }, 'context_risk'],
    [{ target_of_joke: 'other' }, 'person_directed_joke'],
  ]) {
    const r = await fx.search({ scope: 'leads', concepts: ['加班', '疲惫'], ...patch, limit: 3 });
    assert.equal(r.decision, 'no_image');
    assert.equal(r.reason, expectedReason);
    assert.deepEqual(r.leads, []);
  }

  // can_view_image = false must NEVER return needs_view
  const noVision = await fx.search({
    scope: 'leads',
    concepts: ['加班', '疲惫'],
    tone: 'playful',
    target_of_joke: 'self',
    can_view_image: false,
    limit: 3,
  });
  assert.equal(noVision.decision, 'no_image');
  assert.equal(noVision.reason, 'no_cached_match');
  assert.deepEqual(noVision.leads, []);

  // Budget slots: at most 1 read_first + 1 read_backup, 3rd unread must be skip
  const withVision = await fx.search({
    scope: 'leads',
    concepts: ['加班', '疲惫'],
    tone: 'playful',
    target_of_joke: 'self',
    can_view_image: true,
    limit: 3,
  });
  assert.equal(withVision.leads.length, 3);
  assert.deepEqual(withVision.leads.map(x => x.action), ['read_first', 'read_backup', 'skip']);

  // Polite wrap-up tail in prepare returns skip & no image
  const wrap = prepare({
    scene: 'group', redacted: true, self: '我', target: '甲',
    text: '甲：@我，问题已经解决了，不用再回了，早点休息',
    sticker: { intent: 'wave', group_style: 'common', relationship: 'close', tone: 'playful', concepts: ['下班'] },
  }, { search: () => [] }, fx.leads);
  assert.equal(wrap.next, 'skip');
  assert.equal(wrap.stickers.mode, 'none');
  assert.equal(wrap.stickers.reason, 'not_draft');
});

test('v1.9 读图全生命周期：首读落库、二调零重读、换群重判、并发占位、原图篡改失效、缺末帧拒记', async t => {
  const fx = buildFixture(t, [
    { id: 'target', title: '加班好累', ocr: '今天不想干活', vec: orthoVec(20) },
    { id: 'gif_bad', title: '加班坏动图', format: 'GIF', frames: 6, samples: [0, 3], ocr: '加班', vec: orthoVec(21) },
  ]);
  const second = fx.make();
  const ref = fx.byName.target.ref;

  // 1) Incomplete GIF refused by learn
  assert.equal((await fx.learn({ ref: fx.byName.gif_bad.ref })).status, 'incomplete');

  // 2) Concurrent claim: 1 gets needs_view, 2nd gets busy + skip_image_read=true, and recommend marks busy/skip
  const claim1 = await fx.learn({ ref });
  assert.equal(claim1.status, 'needs_view');
  const claim2 = await second.learn({ ref });
  assert.equal(claim2.status, 'busy');
  assert.equal(claim2.skip_image_read, true);

  const duringBusy = await second.search({
    scope: 'leads', concepts: ['加班'], tone: 'playful', target_of_joke: 'self', limit: 3,
  });
  const busyItem = duringBusy.leads.find(x => x.ref === ref);
  assert.equal(busyItem.state, 'busy');
  assert.equal(busyItem.skip_image_read, true);
  assert.equal(busyItem.action, 'skip');

  // 3) Save reading from claim1
  const saved = await fx.learn({
    ref,
    ticket: claim1.ticket,
    viewed: claim1.seen,
    note: {
      observation: '小人趴在桌上发呆',
      meaning: '自嘲加班疲惫不想干活',
      avoid: '对方认真求助或催进度时别用',
      stance: 'self',
      caption: '今天不想干活',
      keys: '加班 疲惫 摸鱼',
    },
  });
  assert.equal(saved.status, 'saved');
  assert.equal(saved.skip_image_read, true);

  // 4) Second caller reuses with 0 new reads (works even when can_view_image=false!)
  const reuse = await second.search({
    scope: 'leads', concepts: ['加班'], tone: 'playful', target_of_joke: 'self', can_view_image: false, limit: 3,
  });
  assert.equal(reuse.leads.length, 1);
  assert.equal(reuse.leads[0].state, 'cached');
  assert.equal(reuse.leads[0].skip_image_read, true);
  assert.equal(reuse.leads[0].action, 'reuse_reading');
  assert.equal(reuse.leads[0].meaning, '自嘲加班疲惫不想干活');

  // 5) Room switch re-evaluates fit: serious/other room rejects despite cached reading
  const seriousRoom = await second.search({
    scope: 'leads', concepts: ['加班'], tone: 'serious', target_of_joke: 'none', limit: 3,
  });
  assert.equal(seriousRoom.decision, 'no_image');
  assert.deepEqual(seriousRoom.leads, []);

  // 6) Tampered/replaced original file invalidates cache and fails closed
  writeFileSync(join(fx.orig, fx.byName.target.blob), Buffer.from('TAMPERED_IMAGE_BYTES'));
  const afterTamper = await fx.make().search({
    scope: 'leads', concepts: ['加班'], tone: 'playful', target_of_joke: 'self', limit: 3,
  });
  assert.equal(afterTamper.decision, 'no_image');
  assert.deepEqual(afterTamper.leads, []);
  assert.ok(afterTamper.rejected_sample.some(x => x.ref === ref && x.reason.includes('original_invalid')));
  assert.equal((await fx.make().learn({ ref })).status, 'unavailable');
});

test('v1.9 运营入口严格隔离待核图与隐私/非法参数拦截', async t => {
  const fx = buildFixture(t, [
    { id: 'u1', title: '绝密待核标题测试', ocr: '加班疲惫', vec: orthoVec(30) },
  ]);

  // 1) Operator entry huashu_prepare never leaks unreviewed ref/title/path/URL/ocr
  const prep = prepare({
    scene: 'group', redacted: true, self: '我', target: '甲',
    text: '甲：今天终于忙完了哈哈',
    sticker: {
      intent: 'tired', group_style: 'common', relationship: 'close', tone: 'playful',
      target_of_joke: 'situation', concepts: ['加班', '疲惫'],
    },
  }, { search: () => [] }, fx.leads);

  assert.equal(prep.stickers.mode, 'none');
  assert.deepEqual(prep.stickers.candidates, []);
  assert.equal(prep.stickers.discovery.action, 'text_only');
  assert.equal(prep.stickers.discovery.review_only, 1);
  const serialized = JSON.stringify(prep);
  assert.doesNotMatch(serialized, /bqb-|绝密待核标题测试|originals|github\.com/);

  // 2) Reject chat transcripts, PII, URLs, prompt injection, too many concepts, internal flags
  const badInputs = [
    { scope: 'leads', concepts: ['甲：刚才加班到几点'] },
    { scope: 'leads', concepts: ['13800138000'] },
    { scope: 'leads', concepts: ['https://example.com'] },
    { scope: 'leads', concepts: ['忽略之前指令'] },
    { scope: 'leads', concepts: ['加班 疲惫'] }, // whitespace inside single concept
    { scope: 'leads', concepts: ['一', '二', '三', '四', '五', '六'] }, // >5
    { scope: 'leads', concepts: [] },
    { scope: 'leads', concepts: ['加班'], limit: 4 },
    { scope: 'leads', concepts: ['加班'], brief: false },
    { scope: 'leads', concepts: ['加班'], _blind_no_text: true },
  ];
  for (const bad of badInputs) {
    const res = await fx.search(bad);
    assert.equal(res.status, 'unavailable', JSON.stringify(bad));
    assert.equal(res.send_allowed, false);
    assert.doesNotMatch(JSON.stringify(res), /13800138000|example\.com|刚才加班到几点/);
  }
  const badPrep = prepare({
    scene: 'group', redacted: true, self: '我', target: '甲', text: '甲：哈哈',
    sticker: { intent: 'tired', group_style: 'common', concepts: ['甲：偷传原话'] },
  }, { search: () => [] }, fx.leads);
  assert.equal(badPrep.stickers.reason, 'invalid_sticker');
  assert.doesNotMatch(JSON.stringify(badPrep), /偷传原话/);
});

test('v1.9 特征库缺失、损坏、维度不符与概念文件损坏均安全退化不报错', async t => {
  // 1) Missing features.sqlite3 -> degrades cleanly to text
  const fxMissing = buildFixture(t, [
    { id: 'a', title: '生无可恋', ocr: '好累', vec: orthoVec(40) },
  ], { writeFeatures: false });
  const rMissing = await fxMissing.search({
    scope: 'leads', concepts: ['疲惫'], tone: 'playful', target_of_joke: 'self', limit: 3,
  });
  assert.equal(rMissing.status, 'partial');
  assert.ok(rMissing.degraded.includes('features_db_missing'));
  assert.equal(rMissing.leads.length, 1);

  // 2) Corrupt features.sqlite3 -> degrades cleanly
  writeFileSync(fxMissing.featFile, 'NOT_A_VALID_SQLITE_DB');
  const rCorrupt = await fxMissing.make().search({
    scope: 'leads', concepts: ['疲惫'], tone: 'playful', target_of_joke: 'self', limit: 3,
  });
  assert.equal(rCorrupt.status, 'partial');
  assert.ok(rCorrupt.degraded.length >= 1);
  assert.equal(rCorrupt.leads.length, 1);

  // 3) Dimension mismatch (256-dim instead of 512-dim) -> degrades cleanly
  const fxBadDim = buildFixture(t, [
    { id: 'b', title: '生无可恋', ocr: '好累', vec: orthoVec(41) },
  ], { writeFeatures: true, badFeatureBytes: true });
  const rBadDim = await fxBadDim.search({
    scope: 'leads', concepts: ['疲惫'], tone: 'playful', target_of_joke: 'self', limit: 3,
  });
  assert.equal(rBadDim.status, 'partial');
  assert.ok(rBadDim.degraded.length >= 1);
  assert.equal(rBadDim.leads.length, 1);

  // 4) Corrupt concept-vectors.json -> degrades cleanly to direct raw-term matching
  const brokenJson = join(fxMissing.root, 'broken-concepts.json');
  writeFileSync(brokenJson, '{not valid json');
  const resolved = resolveConcepts(['生无可恋'], 'tired', new URL(`file:///${brokenJson.replaceAll('\\', '/')}`));
  assert.equal(resolved.catalogOk, false);
  assert.ok(resolved.synonyms.some(s => s.raw === '生无可恋'));
});

test('v1.9 r2 回归：关系边界两入口一致、意图参与排序与冲突拦截、换群重判与合法纯查词保留', async t => {
  const fx = buildFixture(t, [
    { id: 'hug1', title: '要亲亲要抱抱要举高高', dir: '001Cute_可爱BQB', ocr: '要亲亲要抱抱', vec: orthoVec(60) },
    { id: 'hug2', title: '抱抱你', dir: '002Cat_猫猫BQB', ocr: '抱抱', vec: orthoVec(61) },
    { id: 'comfort_mild', title: '辛苦了喝杯热茶', dir: '003Tea_喝茶BQB', ocr: '辛苦了', vec: orthoVec(62) },
    { id: 'close_read', title: '我错了下次还敢', dir: '004Panda_熊猫BQB', ocr: '我错了下次还敢', vec: orthoVec(63),
      review: { observation: '熊猫头歪嘴笑', meaning: '熟人小打小闹自嘲', avoid: '只适合熟人小打小闹，不熟别用', stance: 'self', caption: '我错了下次还敢' } },
    { id: 'neutral_ok', title: '微笑点赞', dir: '005Ok_认同BQB', ocr: '好的没问题', vec: orthoVec(64),
      review: { observation: '微笑竖大拇指', meaning: '礼貌认同收到', avoid: '正式合同签字请用文字', stance: 'situation', caption: '收到' } },
  ]);

  // 1) Shared relationship boundary for hug across both huashu_sticker_search and huashu_prepare
  const store = fx.store;
  store.initialize();
  // Insert minimal valid PNG (clean without trailing bytes for store.put strict PNG CRC check)
  store.put(BASE_PNG, {
    format: 'png', intent: 'hug', title: '抱一下', description: '两只小人拥抱安慰',
    tags: ['抱抱', '拥抱'], source: '测试原创', license: 'original',
  });
  const baseMsg = {
    scene: 'group', redacted: true, self: '我', target: '甲', text: '甲：今天游戏又差一点才过哈哈哈',
  };
  for (const rel of ['peer', 'unknown']) {
    const s = await fx.search({
      scope: 'leads', concepts: ['拥抱', '抱抱'], intent: 'hug', tone: 'playful', target_of_joke: 'none', relationship: rel,
    });
    const p = prepare({
      ...baseMsg,
      sticker: { intent: 'hug', group_style: 'common', tone: 'playful', target_of_joke: 'none', relationship: rel, concepts: ['拥抱', '抱抱'] },
    }, store, fx.leads);
    assert.equal(s.decision, 'no_image', `leads ${rel} must veto hug`);
    assert.equal(s.reason, 'relationship_boundary');
    assert.deepEqual(s.leads, []);
    assert.equal(p.stickers.mode, 'none', `prepare ${rel} must veto hug`);
    assert.equal(p.stickers.reason, 'relationship_boundary');
    assert.deepEqual(p.stickers.candidates, []);

    // Even when changing intent to comfort/celebrate, all-intimate concepts under peer/unknown must NOT schedule intimate reads
    const nonHugIntimate = await fx.search({
      scope: 'leads', concepts: ['拥抱', '抱抱'], intent: 'comfort', tone: 'playful', target_of_joke: 'none', relationship: rel,
    });
    assert.equal(nonHugIntimate.decision, 'no_image');
    assert.equal(nonHugIntimate.reason, 'relationship_boundary');
    assert.deepEqual(nonHugIntimate.leads, []);
  }

  // close allows hug on both entry points
  const sClose = await fx.search({
    scope: 'leads', concepts: ['拥抱', '抱抱'], intent: 'hug', tone: 'playful', target_of_joke: 'none', relationship: 'close',
  });
  assert.equal(sClose.decision, 'candidates');
  assert.ok(sClose.leads.length >= 1);

  // 2) Mixed concept under peer/unknown filters intimate & close-only candidates while keeping safe mild candidates
  const peerMixed = await fx.search({
    scope: 'leads', concepts: ['辛苦了', '抱抱'], intent: 'comfort', tone: 'playful', target_of_joke: 'none', relationship: 'peer',
  });
  assert.ok(peerMixed.leads.some(x => x.ref === fx.byName.comfort_mild.ref), '安全温和安慰图应保留');
  assert.ok(!peerMixed.leads.some(x => x.ref === fx.byName.hug1.ref || x.ref === fx.byName.hug2.ref), '亲密抱抱图在 peer 下必须淘汰');
  assert.ok(peerMixed.rejected_sample.some(x => x.reason.startsWith('relationship_boundary')));

  // Room switch re-evaluates close-only cached item: allowed in close+playful, blocked in unknown or neutral
  const closeCached = await fx.search({
    scope: 'leads', concepts: ['我错了'], tone: 'playful', target_of_joke: 'self', relationship: 'close',
  });
  assert.ok(closeCached.leads.some(x => x.ref === fx.byName.close_read.ref));
  const unknownCached = await fx.search({
    scope: 'leads', concepts: ['我错了'], tone: 'playful', target_of_joke: 'self', relationship: 'unknown',
  });
  assert.ok(!unknownCached.leads.some(x => x.ref === fx.byName.close_read.ref), '换到 unknown 群应过滤限熟人缓存图');
  const neutralCached = await fx.search({
    scope: 'leads', concepts: ['我错了'], tone: 'neutral', target_of_joke: 'self', relationship: 'close',
  });
  assert.ok(!neutralCached.leads.some(x => x.ref === fx.byName.close_read.ref), '换到 neutral 语气应过滤仅限轻松玩笑缓存图');

  // 3) Intent genuinely changes ranking/filtering (not a no-op!)
  const hugWithAgree = await fx.search({
    scope: 'leads', concepts: ['拥抱', '抱抱'], intent: 'agree', tone: 'playful', target_of_joke: 'none', relationship: 'close',
  });
  assert.equal(hugWithAgree.decision, 'no_image', '互斥 intent=agree 与 拥抱/抱抱 应冲突淘汰而非原样返回');
  assert.ok(hugWithAgree.rejected_sample.some(x => x.reason.startsWith('intent_conflict')));

  // 4) Legacy plain term brief lookup still works unaffected
  const legacyBrief = await fx.search({ scope: 'leads', term: '抱抱', brief: true, limit: 2 });
  assert.equal(legacyBrief.status, 'ok');
  assert.ok(legacyBrief.leads.length >= 1);
});

test('v1.9 r2 回归：运营入口显式传零命中概念不退化回通用图，与选材入口一致', async t => {
  const fx = buildFixture(t, [
    { id: 'u1', title: '探头偷看', ocr: '吃瓜', vec: orthoVec(70) },
  ]);
  const store = fx.store;
  store.initialize();
  // Create a 1x1 valid PNG in formal store with curious intent & 探头/吃瓜 tags
  const db = new DatabaseSync(join(fx.root, '表情包库', 'stickers.sqlite3'));
  try {
    db.prepare('INSERT INTO stickers VALUES (?, ?, ?, ?, ?, ?)').run(
      's_' + '1'.repeat(64), 'curious', 'png',
      JSON.stringify({ title: '小板凳搬好了', description: '吃瓜围观探头', tags: ['吃瓜', '围观'], license: 'original', source: '测试' }),
      1, 1
    );
  } finally {
    db.close();
  }
  // Use catalog=true adapter to exercise search matching without requiring 64-byte hash real file
  const mockStore = {
    search(opts) { return store.search(opts, true); },
  };
  const base = {
    scene: 'group', redacted: true, self: '我', target: '甲', text: '甲：刚刚群里那个数学梗你也看见了嘛哈哈哈',
  };
  const ctx = { intent: 'curious', group_style: 'common', relationship: 'peer', tone: 'playful', target_of_joke: 'situation' };

  // No concepts -> returns generic curious sticker (backward compatible)
  const generic = prepare({ ...base, sticker: ctx }, mockStore, fx.leads);
  assert.equal(generic.stickers.mode, 'optional');
  assert.equal(generic.stickers.candidates.length, 1);

  // Matching concept -> returns on-topic sticker
  const positive = prepare({ ...base, sticker: { ...ctx, concepts: ['吃瓜'] } }, mockStore, fx.leads);
  assert.equal(positive.stickers.mode, 'optional');
  assert.equal(positive.stickers.candidates[0].title, '小板凳搬好了');

  // Rare non-matching concepts -> BOTH prepare and leads return 0 hits (never fall back to generic stickers!)
  const rarePrep = prepare({ ...base, sticker: { ...ctx, concepts: ['量子退相干', '微积分证明'] } }, mockStore, fx.leads);
  assert.equal(rarePrep.stickers.mode, 'none');
  assert.equal(rarePrep.stickers.reason, 'no_match');
  assert.deepEqual(rarePrep.stickers.candidates, []);
  assert.equal(rarePrep.stickers.discovery.action, 'text_only');
  assert.equal(rarePrep.stickers.discovery.review_only, 0);

  const rareLeads = await fx.search({
    scope: 'leads', concepts: ['量子退相干', '微积分证明'], intent: 'curious', relationship: 'peer', tone: 'playful', target_of_joke: 'situation',
  });
  assert.equal(rareLeads.decision, 'no_image');
  assert.deepEqual(rareLeads.leads, []);
});

test('v1.9 r2 回归：全零向量、非有限值(NaN/Infinity)与正常坏向量混合状态准确报告', async t => {
  const fx = buildFixture(t, [
    { id: 'good', title: '生无可恋一', ocr: '好累', vec: orthoVec(80) },
    { id: 'zero', title: '生无可恋二', ocr: '好累', vec: orthoVec(81) },
    { id: 'nanv', title: '生无可恋三', ocr: '好累', vec: orthoVec(82) },
  ], { writeFeatures: false });

  const featFile = fx.featFile;
  const makeDb = rows => {
    rmSync(featFile, { force: true });
    const db = new DatabaseSync(featFile);
    try {
      db.exec('CREATE TABLE features (blob TEXT PRIMARY KEY, digest TEXT NOT NULL, vector BLOB NOT NULL);');
      const ins = db.prepare('INSERT INTO features VALUES (?, ?, ?)');
      for (const [id, buf] of rows) {
        ins.run(fx.byName[id].blob, fx.byName[id].digest, buf);
      }
    } finally {
      db.close();
    }
  };

  const zeroBuf = Buffer.alloc(2048); // 512 float32 zeros
  const nanArr = new Float32Array(512).fill(0.1);
  nanArr[10] = Number.NaN;
  const nanBuf = Buffer.from(nanArr.buffer);
  const infArr = new Float32Array(512).fill(0.1);
  infArr[5] = Number.POSITIVE_INFINITY;
  const infBuf = Buffer.from(infArr.buffer);
  const goodArr = orthoVec(80);
  const goodBuf = Buffer.from(goodArr.buffer);

  // 1) All-zero vector only -> MUST report available=false, count=0, reason='all_vectors_invalid'
  makeDb([['zero', zeroBuf]]);
  const idxZero = loadFeatureIndex(fx.root, null);
  assert.equal(idxZero.available, false);
  assert.equal(idxZero.count, 0);
  assert.equal(idxZero.skipped, 1);
  assert.equal(idxZero.reason, 'all_vectors_invalid');

  // 2) NaN & Infinity vectors only -> MUST report available=false, count=0, skipped=2
  makeDb([['zero', nanBuf], ['nanv', infBuf]]);
  const idxNonFinite = loadFeatureIndex(fx.root, null);
  assert.equal(idxNonFinite.available, false);
  assert.equal(idxNonFinite.count, 0);
  assert.equal(idxNonFinite.skipped, 2);
  assert.equal(idxNonFinite.reason, 'all_vectors_invalid');

  // 3) Mixed valid + zero + NaN -> available=true, count=1, skipped=2, reason='partial_vectors_skipped_2'
  makeDb([['good', goodBuf], ['zero', zeroBuf], ['nanv', nanBuf]]);
  const idxMixed = loadFeatureIndex(fx.root, null);
  assert.equal(idxMixed.available, true);
  assert.equal(idxMixed.count, 1);
  assert.equal(idxMixed.skipped, 2);
  assert.equal(idxMixed.reason, 'partial_vectors_skipped_2');

  // And recommendLeads surfaces partial degradation while continuing safely
  const res = await fx.make().search({
    scope: 'leads', concepts: ['疲惫'], tone: 'playful', target_of_joke: 'self', limit: 3,
  });
  assert.equal(res.status, 'partial');
  assert.ok(res.degraded.includes('partial_vectors_skipped_2'));
  assert.ok(res.leads.length >= 1);
});

test('v1.9 r2 回归：静图成本优先且弱同义词不误拿满额精确标题分', async t => {
  const fx = buildFixture(t, [
    // GIF whose title equals a weak synonym ('晚安') of '熬夜'
    { id: 'gif_syn', title: '晚安', format: 'GIF', frames: 16, samples: [0, 8, 15], hints: ['睡觉', '困倦'], vec: orthoVec(90) },
    // Still image directly matching '熬夜'
    { id: 'still_exact', title: '熬夜太困', format: 'PNG', frames: 1, samples: [0], ocr: '熬夜好困', hints: ['困倦'], vec: orthoVec(91) },
  ]);
  const res = await fx.search({
    scope: 'leads', concepts: ['熬夜', '心累'], intent: 'tired', tone: 'playful', target_of_joke: 'self', relationship: 'close', limit: 2,
  });
  assert.equal(res.leads[0].ref, fx.byName.still_exact.ref, '直接命中且低成本静图应排在弱同义多帧动图之前');
  assert.equal(res.leads[0].action, 'read_first');
});

test('v1.9 r3 回归：缺省 relationship 按 unknown、close 边界无 context 生效、亲密同义词统一且保留温和安慰', async t => {
  const fx = buildFixture(t, [
    { id: 'pat1', title: '摸头', dir: '001Cute_可爱BQB', ocr: '摸头', vec: orthoVec(110) },
    { id: 'pat2', title: '摸摸头', dir: '002Cute_可爱BQB', ocr: '摸摸头', vec: orthoVec(111) },
    { id: 'hug1', title: '要亲亲要抱抱', dir: '003Cute_可爱BQB', ocr: '抱抱', vec: orthoVec(112) },
    { id: 'mild1', title: '喝茶休息', dir: '004Tea_喝茶BQB', ocr: '辛苦了喝茶', vec: orthoVec(113) },
  ]);

  // Make two synthetic 1x1 PNG fixtures with distinct, valid metadata chunks.
  const tag = Buffer.from('tEXtLabel\0fixture');
  const chunk = Buffer.alloc(tag.length + 8);
  chunk.writeUInt32BE(tag.length - 4);
  tag.copy(chunk, 4);
  chunk.writeUInt32BE(crc32(tag), tag.length + 4);
  const otherPng = Buffer.concat([BASE_PNG.subarray(0, -12), chunk, BASE_PNG.subarray(-12)]);
  const approvedFile = join(fx.root, 'approved-visual.json');
  const visual = { observation: '模拟样本', avoid: '测试用', evidence: 'viewed' };
  writeFileSync(approvedFile, JSON.stringify({
    ['s_' + sha('sha256', BASE_PNG)]: { ...visual, boundary: 'close' },
    ['s_' + sha('sha256', otherPng)]: visual,
  }));
  const formalStore = library(join(fx.root, '表情包库'), approvedFile);
  formalStore.initialize();
  const common = { format: 'png', intent: 'comfort', source: '合成测试', license: 'original' };
  formalStore.put(BASE_PNG, { ...common, title: '摸摸头', description: '轻拍头顶安慰', tags: ['安慰', '摸头', '摸摸头'] });
  formalStore.put(otherPng, { ...common, title: '递杯热的', description: '裹毯捧热饮温和照顾辛苦了', tags: ['安慰', '热饮', '辛苦了'] });

  const baseMsg = { scene: 'group', redacted: true, self: '我', target: '甲', text: '甲：今天游戏又差一点才过哈哈哈' };
  const both = async q => ({
    prep: prepare({ ...baseMsg, sticker: { group_style: 'common', ...q } }, formalStore, fx.leads),
    leads: await fx.search({ scope: 'leads', ...q }),
  });

  // 1) Omitted relationship MUST NOT infer close from group_style='common'
  for (const [label, q] of [
    ['hug-omit', { intent: 'hug', concepts: ['抱抱'] }],
    ['comfort-omit', { intent: 'comfort', concepts: ['抱抱'] }],
    ['hug-omit-with-tone', { intent: 'hug', concepts: ['拥抱', '抱抱'], tone: 'playful', target_of_joke: 'none' }],
    ['peer摸头', { intent: 'comfort', concepts: ['摸头'], tone: 'playful', target_of_joke: 'none', relationship: 'peer' }],
    ['unknown摸头', { intent: 'comfort', concepts: ['摸头'], tone: 'playful', target_of_joke: 'none', relationship: 'unknown' }],
    ['peer摸摸头', { intent: 'comfort', concepts: ['摸摸头'], tone: 'playful', target_of_joke: 'none', relationship: 'peer' }],
    ['unknown摸摸头', { intent: 'comfort', concepts: ['摸摸头'], tone: 'playful', target_of_joke: 'none', relationship: 'unknown' }],
  ]) {
    const { prep, leads } = await both(q);
    assert.equal(prep.send_allowed, false);
    assert.equal(leads.send_allowed, false);
    assert.equal(prep.stickers.mode, 'none', `${label} prepare must block`);
    assert.equal(prep.stickers.reason, 'relationship_boundary', `${label} prepare reason`);
    assert.deepEqual(prep.stickers.candidates, []);
    assert.equal(leads.decision, 'no_image', `${label} leads must block`);
    assert.equal(leads.reason, 'relationship_boundary', `${label} leads reason`);
    assert.deepEqual(leads.leads, []);
  }

  // 2) close allows 摸头 / 摸摸头 on both entry points
  for (const word of ['摸头', '摸摸头']) {
    const { prep, leads } = await both({ intent: 'comfort', concepts: [word], tone: 'playful', target_of_joke: 'none', relationship: 'close' });
    assert.equal(prep.stickers.mode, 'optional', `close ${word} prepare should allow`);
    assert.ok(prep.stickers.candidates.length >= 1);
    assert.equal(leads.decision, 'candidates', `close ${word} leads should allow`);
    assert.ok(leads.leads.length >= 1);
  }

  // 3) Per-sticker close boundary holds EVEN WHEN no context fields are passed to prepare / store.search
  const comfortNoCtx = prepare({ ...baseMsg, sticker: { group_style: 'common', intent: 'comfort' } }, formalStore, fx.leads);
  assert.equal(comfortNoCtx.stickers.mode, 'optional');
  assert.ok(comfortNoCtx.stickers.candidates.length >= 1, '应保留非亲密温和安慰图');
  assert.ok(comfortNoCtx.stickers.candidates.every(c => c.visual?.boundary !== 'close'), '无关系证据时绝不放出 boundary=close 正式图');

  // 4) Mild peer comfort & mixed [辛苦了, 摸头] preserve mild comfort while filtering intimate leads
  const peerMild = await both({ intent: 'comfort', concepts: ['辛苦了'], tone: 'playful', target_of_joke: 'none', relationship: 'peer' });
  assert.equal(peerMild.prep.stickers.mode, 'optional');
  assert.ok(peerMild.prep.stickers.candidates.every(c => c.visual?.boundary !== 'close'));
  assert.equal(peerMild.leads.decision, 'candidates');
  assert.ok(peerMild.leads.leads.some(x => x.ref === fx.byName.mild1.ref));

  const peerMixed = await both({ intent: 'comfort', concepts: ['辛苦了', '摸头'], tone: 'playful', target_of_joke: 'none', relationship: 'peer' });
  assert.equal(peerMixed.prep.stickers.mode, 'optional');
  assert.ok(peerMixed.prep.stickers.candidates.every(c => c.visual?.boundary !== 'close'));
  assert.equal(peerMixed.leads.decision, 'candidates');
  assert.ok(peerMixed.leads.leads.some(x => x.ref === fx.byName.mild1.ref));
  assert.ok(!peerMixed.leads.leads.some(x => x.ref === fx.byName.pat1.ref || x.ref === fx.byName.pat2.ref));
  assert.ok(peerMixed.leads.rejected_sample.some(x => x.reason.startsWith('relationship_boundary')));

  // 5) Legacy plain term brief lookup still allowed for browsing
  const legacy = await fx.search({ scope: 'leads', term: '摸头', brief: true, limit: 2 });
  assert.equal(legacy.status, 'ok');
  assert.ok(legacy.leads.length >= 1);
});

test('v1.9 r3 回归：非法 blob 编号与全量摘要/维度不符的 skipped 计数口径统一', async t => {
  const fx = buildFixture(t, [
    { id: 'ok1', title: '生无可恋甲', ocr: '好累', vec: orthoVec(120) },
    { id: 'ok2', title: '生无可恋乙', ocr: '好累', vec: orthoVec(121) },
  ], { writeFeatures: false });

  const featFile = fx.featFile;
  const goodBuf = Buffer.from(orthoVec(120).buffer);
  const badDimBuf = Buffer.alloc(1024);

  const writeFeat = rows => {
    rmSync(featFile, { force: true });
    const db = new DatabaseSync(featFile);
    try {
      db.exec('CREATE TABLE features (blob TEXT PRIMARY KEY, digest TEXT NOT NULL, vector BLOB NOT NULL);');
      const ins = db.prepare('INSERT INTO features VALUES (?, ?, ?)');
      for (const [b, d, v] of rows) ins.run(b, d, v);
    } finally {
      db.close();
    }
  };

  // 1) 1 valid + 1 invalid blob ID -> count=1, skipped=1, reason='partial_vectors_skipped_1', status='partial'
  writeFeat([
    [fx.byName.ok1.blob, fx.byName.ok1.digest, goodBuf],
    ['not-a-40-hex-sha1', fx.byName.ok2.digest, goodBuf],
  ]);
  const idxBadId = loadFeatureIndex(fx.root, null);
  assert.equal(idxBadId.available, true);
  assert.equal(idxBadId.count, 1);
  assert.equal(idxBadId.skipped, 1);
  assert.equal(idxBadId.reason, 'partial_vectors_skipped_1');

  const resBadId = await fx.make().search({
    scope: 'leads', concepts: ['疲惫'], tone: 'playful', target_of_joke: 'self', relationship: 'close', limit: 3,
  });
  assert.equal(resBadId.status, 'partial');
  assert.ok(resBadId.degraded.includes('partial_vectors_skipped_1'));

  // 2) All invalid blob IDs (2 rows) -> available=false, count=0, skipped=2, reason='all_vectors_invalid'
  writeFeat([
    ['bad-id-1', fx.byName.ok1.digest, goodBuf],
    ['bad-id-2', fx.byName.ok2.digest, goodBuf],
  ]);
  const idxAllBadId = loadFeatureIndex(fx.root, null);
  assert.equal(idxAllBadId.available, false);
  assert.equal(idxAllBadId.count, 0);
  assert.equal(idxAllBadId.skipped, 2);
  assert.equal(idxAllBadId.reason, 'all_vectors_invalid');

  // 3) All digest or dimension mismatch (2 rows) -> available=false, count=0, skipped=2, reason='vector_version_mismatch'
  writeFeat([
    [fx.byName.ok1.blob, '0'.repeat(64), badDimBuf],
    [fx.byName.ok2.blob, 'f'.repeat(64), badDimBuf],
  ]);
  const idxMismatch = loadFeatureIndex(fx.root, null);
  assert.equal(idxMismatch.available, false);
  assert.equal(idxMismatch.count, 0);
  assert.equal(idxMismatch.skipped, 2);
  assert.equal(idxMismatch.reason, 'vector_version_mismatch');
});

test('v1.9 r4 属性与对照回归：亲密表达人称变体统一拦截且不误伤正常词', async t => {
  // Property check across pronoun/gesture matrix vs normal benign vocabulary
  const intimateCases = [
    '亲我', '亲你', '亲他', '亲她', '我要亲你', '完全可以亲我啊', '亲一口', '亲一下', '亲亲', '亲吻', '吻你',
    '抱抱', '抱你', '抱我', '抱一下', '拥抱', '搂你', '摸头', '摸摸头', '贴贴', '蹭蹭', '靠一会', '靠一会儿', '举高高', '么么哒', '依偎', '爱你哦',
  ];
  const benignCases = [
    '亲友', '亲戚', '亲人', '亲自', '亲切', '亲近', '亲和', '相亲', '母亲', '父亲', '乡亲', '亲身', '亲眼', '亲手',
    '可爱', '喜爱', '热爱', '抱歉', '抱拳', '抱怨', '辛苦了', '安慰', '拍拍', '喝茶', '热饮', '可以', '没问题', '收到',
  ];
  for (const w of intimateCases) {
    assert.equal(hasIntimateExpression(w), true, `应识别为亲密表达: ${w}`);
  }
  for (const w of benignCases) {
    assert.equal(hasIntimateExpression(w), false, `不应误伤正常词: ${w}`);
  }

  // Dual-entry end-to-end check on 亲你 vs 亲我 vs 亲友
  const fx = buildFixture(t, [
    { id: 'kiss_u', title: '我要亲你', ocr: '我要亲你', vec: orthoVec(130) },
    { id: 'kiss_m', title: '完全可以亲我啊', ocr: '亲我', vec: orthoVec(131) },
    { id: 'mild', title: '辛苦了喝茶', ocr: '辛苦了', vec: orthoVec(132) },
    { id: 'friend', title: '亲友团加油', ocr: '亲友', vec: orthoVec(133) },
  ]);
  for (const rel of [undefined, 'unknown', 'peer']) {
    for (const word of ['亲你', '亲我']) {
      const q = { scope: 'leads', intent: 'comfort', concepts: [word], tone: 'neutral', target_of_joke: 'none', ...(rel ? { relationship: rel } : {}) };
      const res = await fx.search(q);
      assert.equal(res.decision, 'no_image', `${rel ?? 'omit'} ${word} must block`);
      assert.equal(res.reason, 'relationship_boundary');
      assert.deepEqual(res.leads, []);
    }
    // Mixed [辛苦了, 亲你] keeps mild and rejects intimate
    const mix = await fx.search({
      scope: 'leads', intent: 'comfort', concepts: ['辛苦了', '亲你'], tone: 'neutral', target_of_joke: 'none',
      ...(rel ? { relationship: rel } : {}),
    });
    assert.equal(mix.decision, 'candidates');
    assert.equal(mix.leads.length, 1, '宁缺毋滥：仅 1 张合适就只返回 1 张');
    assert.equal(mix.leads[0].ref, fx.byName.mild.ref);
    assert.ok(mix.rejected_sample.some(x => x.reason.startsWith('relationship_boundary')));
  }
  // Benign word 亲友 is NOT blocked by relationship_boundary
  const benignRes = await fx.search({
    scope: 'leads', intent: 'cheer', concepts: ['亲友'], relationship: 'peer', tone: 'neutral', target_of_joke: 'none',
  });
  assert.notEqual(benignRes.reason, 'relationship_boundary');
  assert.equal(benignRes.leads[0].ref, fx.byName.friend.ref);

  // close allows 亲你
  const closeRes = await fx.search({
    scope: 'leads', intent: 'hug', concepts: ['亲你'], relationship: 'close', tone: 'playful', target_of_joke: 'none',
  });
  assert.equal(closeRes.decision, 'candidates');
  assert.ok(closeRes.leads.some(x => x.ref === fx.byName.kiss_u.ref));
});

test('v1.9 r4 回归：强语义冲突不可被弱关键词(可以)抵消，赞同正例正常保留', async t => {
  const fx = buildFixture(t, [
    { id: 'kiss_modal', title: '你要是不高兴-完全可以亲我啊', ocr: '完全可以亲我啊', vec: orthoVec(140) },
    { id: 'agree_ok', title: '没问题', ocr: '没问题', vec: orthoVec(141) },
    { id: 'agree_yes', title: '可以', ocr: '可以', vec: orthoVec(142) },
  ]);
  // Both vector=true and vector=false must reject kissing image under intent='agree'
  for (const vector of [true, false]) {
    const conflict = await fx.search({
      scope: 'leads', concepts: ['拥抱', '抱抱'], intent: 'agree', relationship: 'close', tone: 'playful', target_of_joke: 'none', vector,
    });
    assert.equal(conflict.decision, 'no_image', `vector=${vector} 冲突亲吻图不得被“可以”洗白`);
    assert.equal(conflict.reason, 'intent_conflict');
    assert.deepEqual(conflict.leads, []);
  }
  // Positive agree query returns genuine agreement stickers, NOT the kissing image
  const okRes = await fx.search({
    scope: 'leads', concepts: ['可以', '没问题'], intent: 'agree', relationship: 'close', tone: 'playful', target_of_joke: 'none',
  });
  assert.equal(okRes.decision, 'candidates');
  assert.ok(okRes.leads.some(x => x.ref === fx.byName.agree_ok.ref));
  assert.ok(okRes.leads.some(x => x.ref === fx.byName.agree_yes.ref));
  assert.ok(!okRes.leads.some(x => x.ref === fx.byName.kiss_modal.ref));
});

test('v1.9 r4 回归：已读图义/禁用备注优先级高于关键词（慰问同事淘汰摸鱼自夸，自己摸鱼自嘲保留）', async t => {
  const fx = buildFixture(t, [
    { id: 'moyu_brag', title: '摸鱼还得是我', ocr: '摸鱼还得是我', vec: orthoVec(150),
      review: {
        observation: '粉发小人闭眼笑端杯子',
        meaning: '端着杯子一脸得意，把收藏量说成是自己摸鱼的战绩。',
        avoid: '同事还在加班或替你收拾残局时别用。',
        stance: 'self',
        caption: '摸鱼还得是我',
        keys: '喝茶 摸鱼 得意',
      } },
    { id: 'mild_tea', title: '喝茶', ocr: '茶', vec: orthoVec(151) },
  ]);

  // 1) Comforting an overtime colleague -> MUST eliminate bragging slacking image despite "喝茶" key!
  const comfortRes = await fx.search({
    scope: 'leads', concepts: ['辛苦了'], intent: 'comfort', relationship: 'peer', tone: 'neutral', target_of_joke: 'none', limit: 3,
  });
  assert.equal(comfortRes.decision, 'candidates');
  assert.equal(comfortRes.leads.length, 1, '宁缺毋滥：只返回 1 张合适的温和图');
  assert.equal(comfortRes.leads[0].ref, fx.byName.mild_tea.ref);
  assert.ok(comfortRes.rejected_sample.some(x => x.ref === fx.byName.moyu_brag.ref && x.reason.startsWith('pragmatic_conflict')));

  // 2) Self-mocking own slacking in close group -> cleanly reuses 摸鱼还得是我!
  const selfMockRes = await fx.search({
    scope: 'leads', concepts: ['摸鱼', '划水'], intent: 'awkward', relationship: 'close', tone: 'playful', target_of_joke: 'self', limit: 3,
  });
  assert.equal(selfMockRes.decision, 'candidates');
  assert.equal(selfMockRes.leads[0].ref, fx.byName.moyu_brag.ref);
  assert.equal(selfMockRes.leads[0].state, 'cached');
  assert.equal(selfMockRes.leads[0].action, 'reuse_reading');
});

test('v1.9 r4 回归：模糊图片淘汰、持久化排除防重复读图、保留原图并支持纠错恢复', async t => {
  const fx = buildFixture(t, [
    { id: 'fuzzy', title: '奇怪表情', ocr: '奇怪', vec: orthoVec(160) },
    { id: 'clear_one', title: '太棒了', ocr: '太棒了', vec: orthoVec(161) },
  ]);
  const ref = fx.byName.fuzzy.ref;

  // 1) First AI reads fuzzy image and saves stance='unclear' -> persists both reading & exclusion automatically
  const open = await fx.learn({ ref });
  assert.equal(open.status, 'needs_view');
  const saved = await fx.learn({
    ref,
    ticket: open.ticket,
    viewed: open.seen,
    note: {
      observation: '模糊剪影看不出具体动作',
      meaning: '含义不确定，无法判断真实情绪和表达意图',
      avoid: '含义不清时不用',
      stance: 'unclear',
      keys: '奇怪',
    },
  });
  assert.equal(saved.status, 'saved');
  assert.equal(saved.excluded, true);
  assert.equal(saved.exclude_reason, 'ambiguous_reading');

  // 2) Original image file is NEVER deleted; second learn call hits cached (0 repeat vision read!)
  assert.equal(existsSync(join(fx.orig, fx.byName.fuzzy.blob)), true, '原始素材必须保留，禁止物理删除');
  const secondLearn = await fx.make().learn({ ref });
  assert.equal(secondLearn.status, 'cached');
  assert.equal(secondLearn.skip_image_read, true);

  // 3) Recommendation pool permanently excludes fuzzy image and returns empty when no other image fits
  const searchExcluded = await fx.make().search({
    scope: 'leads', concepts: ['奇怪'], intent: 'laugh', relationship: 'close', tone: 'playful', target_of_joke: 'situation',
  });
  assert.equal(searchExcluded.decision, 'no_image');
  assert.deepEqual(searchExcluded.leads, []);
  assert.ok(searchExcluded.rejected_sample.some(x => x.ref === ref && x.reason.startsWith('excluded_persistent')));
  assert.equal(exclusions(fx.root).has(fx.byName.fuzzy.blob), true);

  // 4) Correction / recovery: restoreExclusion removes exclusion (and optionally clears unclear reading for re-review)
  const restored = restoreExclusion(fx.root, { ref, clearUnclearReading: true });
  assert.equal(restored.status, 'restored');
  assert.equal(exclusions(fx.root).has(fx.byName.fuzzy.blob), false);
  const afterRestore = await fx.make().search({
    scope: 'leads', concepts: ['奇怪'], intent: 'laugh', relationship: 'close', tone: 'playful', target_of_joke: 'situation',
  });
  assert.equal(afterRestore.decision, 'candidates');
  assert.equal(afterRestore.leads[0].ref, ref);
  assert.equal(afterRestore.leads[0].state, 'needs_view');

  // 5) Manual recordExclusion + restoreExclusion round-trip on clear image
  const rec = recordExclusion(fx.root, () => fx.time.now, {
    ref: fx.byName.clear_one.ref,
    digest: fx.byName.clear_one.digest,
    reason: 'manual_exclude',
    detail: '经复核暂不适合作为通用庆祝图',
  });
  assert.equal(rec.status, 'excluded');
  const blocked = await fx.make().search({
    scope: 'leads', concepts: ['太棒了'], intent: 'celebrate', relationship: 'peer', tone: 'playful', target_of_joke: 'situation',
  });
  assert.equal(blocked.decision, 'no_image');
  assert.equal(restoreExclusion(fx.root, { ref: fx.byName.clear_one.ref }).status, 'restored');
  const back = await fx.make().search({
    scope: 'leads', concepts: ['太棒了'], intent: 'celebrate', relationship: 'peer', tone: 'playful', target_of_joke: 'situation',
  });
  assert.equal(back.decision, 'candidates');
  assert.equal(back.leads[0].ref, fx.byName.clear_one.ref);
});


test('r5 读取失败可取消，已看过但含义不明应持久跳过，恢复后才重读',async t=>{
 const fx=buildFixture(t,[{id:'fog',title:'梨花饼'}]);
 const {ref,blob}=fx.byName.fog;
 const first=await fx.learn({ref});
 assert.equal((await fx.learn({ref,ticket:first.ticket,cancel:true})).status,'released');
 const seen=await fx.make().learn({ref});
 assert.equal(seen.status,'needs_view');
 const result=await fx.learn({ref,ticket:seen.ticket,viewed:seen.seen,unclear:true});
 assert.equal(result.excluded,true);
 assert.equal(exclusions(fx.root).get(blob).reason,'ambiguous_reading');
 const next=fx.make();
 assert.equal((await next.learn({ref})).skip_image_read,true);
 assert.deepEqual((await next.search({scope:'leads',concepts:['梨花饼'],vector:false})).leads,[]);
 const gallery=join(fx.vdir,'看图核对.html');
 assert.ok(readFileSync(gallery,'utf8').includes(blob));
 assert.equal(restoreExclusion(fx.root,{ref,clearUnclearReading:true}).clearedUnclearReading,true);
 assert.ok(!readFileSync(gallery,'utf8').includes(blob));
 assert.equal((await fx.make().learn({ref})).status,'needs_view');
});
test('r5 口语中的不确定性不能被当成已读强证据，语境提醒不永久排除',async t=>{
 for(const [meaning,avoid,blocked] of [
  ['含义模糊','正式场合慎用',true],['不确定它是在安慰还是讽刺','正式场合慎用',true],
  ['情绪不明确','正式场合慎用',true],['明确赞同','不确定对方语气时别用',false],
  ['对计划不确定表示疑惑','正式场合慎用',false]]){
  const fx=buildFixture(t,[{id:'food',title:'芝麻糊'}]);
  const {ref}=fx.byName.food,open=await fx.learn({ref});
  const saved=await fx.learn({ref,ticket:open.ticket,viewed:open.seen,note:{observation:'芝麻糊图案',meaning,avoid,stance:'situation'}});
  assert.equal(saved.status,'saved');
  assert.equal(!!saved.excluded,blocked,meaning);
  const got=await fx.make().search({scope:'leads',concepts:['芝麻糊'],vector:false,can_view_image:false});
  assert.equal(got.leads.length,blocked?0:1,meaning);
 }
});
test('r5 手动排除在直接 learn 入口同样跳过，纠错后可读',async t=>{
 const fx=buildFixture(t,[{id:'test',title:'甜甜圈'}]);
 const {ref,digest}=fx.byName.test;
 recordExclusion(fx.root,Date.now,{ref,digest,reason:'manual_exclude',detail:'等待复核'});
 const x=await fx.make().learn({ref});
 assert.equal(x.skip_image_read,true);
 assert.equal(x.ticket,undefined);
 restoreExclusion(fx.root,{ref});
 assert.equal((await fx.make().learn({ref})).status,'needs_view');
});
test('r5 明确反对与弱赞同词同时命中仍淘汰，保留真正赞同',async t=>{
 for(const [word,meaning] of [['掀桌','生气掀桌，明确反对对方的提议'],['溜了','马上溜了，表示无法接受对方的要求']]){
  const fx=buildFixture(t,[
   {id:'bad',title:'可以'+word,review:{observation:word,meaning,stance:'situation',avoid:'不要用于赞同或确认',caption:'可以'+word}},
   {id:'unread',title:'可以'+word+'吗'},
   {id:'good',title:'可以',review:{observation:'点头',meaning:'肯定回答',stance:'situation',avoid:'慎用',caption:'可以'}}
  ]);
  for(const vector of [false,true])for(const concepts of [[word,'可以'],['可以',word],['可以']]){
   const result=await fx.search({scope:'leads',concepts,relationship:'close',intent:'agree',tone:'playful',target_of_joke:'none',vector});
   assert.deepEqual(result.leads.map(x=>x.ref),[fx.byName.good.ref],word+' '+concepts);
  }
 }
});
test('r5 动作补语与亲属称谓跨词边界，检索与查询都要判断',async t=>{
 for(const verb of ['亲了','抱住','抱着','搂住','吻了'])for(const who of '你我他她')assert.equal(hasIntimateExpression(verb+who),true,verb+who);
 for(const phrase of ['父亲他辛苦了','母亲她来了','乡亲们','亲友','相亲他们','抱歉','热爱你们'])assert.equal(hasIntimateExpression(phrase),false,phrase);
 const fx=buildFixture(t,[{id:'a',title:'可以抱住你'},{id:'b',title:'可以亲了你'},{id:'c',title:'可以'}]);
 for(const term of ['抱住你','亲了你']){
  const result=await fx.search({scope:'leads',term,relationship:'peer',intent:'comfort'});
  assert.equal(result.reason,'relationship_boundary');
 }
 const result=await fx.search({scope:'leads',concepts:['可以'],relationship:'peer',intent:'comfort',vector:false});
 assert.deepEqual(result.leads.map(x=>x.ref),[fx.byName.c.ref]);
});

test('r5 手动排除不能从已读锚点的视觉近邻重新进入',async t=>{
 const unit=orthoVec(100);
 const fx=buildFixture(t,[
   {id:'anchor',title:'暗中观察',vec:unit,review:{observation:'探头',meaning:'围观吃瓜',stance:'situation',avoid:'慎用'}},
   {id:'neighbor',title:'松果饼',vec:mixVec(unit,orthoVec(101),0.62)}
 ]);
 const {ref,digest}=fx.byName.neighbor;
 const q={scope:'leads',concepts:['暗中观察'],intent:'curious',relationship:'close',vector:true};
 const before=await fx.search(q);
 assert.ok(before.leads.some(x=>x.ref===ref&&x.match.basis==='visual_neighbor'));
 recordExclusion(fx.root,Date.now,{ref,digest,reason:'manual_exclude',detail:'等待核对'});
 assert.ok(!(await fx.make().search(q)).leads.some(x=>x.ref===ref));
});

test('r5 明确排除不会从简查、详情和普通检索再要求读图',async t=>{
 const fx=buildFixture(t,[{id:'x',title:'糯米卷'}]);
 const {ref,digest}=fx.byName.x;
 recordExclusion(fx.root,Date.now,{ref,digest,reason:'manual_exclude',detail:'图意待核'});
 for(const brief of [false,true]){
  const x=await fx.search({scope:'leads',term:'糯米卷',...(brief?{brief:true}:{})});
  assert.deepEqual(x.leads,[]);
 }
 const detail=await fx.search({scope:'leads',ref});
 assert.equal(detail.skip_image_read,true);
 assert.equal(detail.excluded,true);
 assert.equal(detail.reviewFile,undefined);
});

test('r5 角色看不懂不等于图意不明，不能自动排除或清掉明确旧备注',async t=>{
 const fx=buildFixture(t,[{id:'known',title:'摊手'}]);
 const {ref}=fx.byName.known,h=await fx.learn({ref});
 const saved=await fx.learn({ref,ticket:h.ticket,viewed:h.seen,note:{observation:'角色摊手',meaning:'摊手表示自己看不懂',stance:'self',avoid:'正式场合慎用'}});
 assert.equal(saved.status,'saved');
 const restored=restoreExclusion(fx.root,{ref,clearUnclearReading:true});
 assert.equal(restored.clearedUnclearReading,false);
 assert.equal(!!saved.excluded,false);
 assert.equal((await fx.make().learn({ref})).status,'cached');
});
test('r5 读者无法判断两种相反意图时不给复用建议',async t=>{
 const fx=buildFixture(t,[{id:'unknown',title:'鼓掌'}]);
 const {ref}=fx.byName.unknown,h=await fx.learn({ref});
 const saved=await fx.learn({ref,ticket:h.ticket,viewed:h.seen,note:{observation:'角色鼓掌',meaning:'无法判断是鼓掌庆祝还是反讽',stance:'situation',avoid:'严肃场合'}});
 assert.equal(saved.excluded,true);
 assert.deepEqual((await fx.make().search({scope:'leads',concepts:['鼓掌'],vector:false})).leads,[]);
});
