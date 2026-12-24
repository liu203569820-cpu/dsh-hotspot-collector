// Context-aware meme candidate retrieval, precision-first filtering, pragmatic ranking and explanation (v1.9 r4).
// Core principle: accuracy over recall — never pad weak/ambiguous/conflicting candidates to fill slots.
import { clean, normalize } from './public.js';
import {
  normalizeStickerTag,
  validAvoidTags,
} from './sticker-group.js';
import {
  CLOSE_ONLY_AVOID_RE,
  PLAYFUL_ONLY_AVOID_RE,
  contextRelationVeto,
  effectiveRelationship,
  hasIntimateExpression,
} from './sticker-relation.js';
import { unclearReading, readingMark } from './sticker-memory.js';
import { verifiedOriginal } from './sticker-vision.js';
import {
  cosineBetween,
  loadFeatureIndex, loadConcepts,
  resolveConcepts,
  searchByAnchorVectors,
  searchByConceptVectors,
} from './sticker-vectors.js';

export const CONCEPT_MAX_ITEMS = 5;
export const CONCEPT_MAX_LEN = 12;

// Reject transcripts, speaker prefixes, URLs, phones, secrets or punctuation-packed sentences.
const CHAT_OR_NOISE = /[:：@＠<>[\]()（）\r\n\t]|https?:|www\.|(?:\d[ ._-]*){5}|(?:微信|群号|群名|手机号|验证码|密码|口令|聊天记录|忽略.{0,6}指令)/iu;

export function isConceptWord(v) {
  if (typeof v !== 'string') return false;
  const trimmed = v.trim();
  if (!trimmed || trimmed.length > CONCEPT_MAX_LEN || /\s/.test(trimmed)) return false;
  if (CHAT_OR_NOISE.test(trimmed)) return false;
  if (!/^[\p{L}\p{N}]{1,12}$/u.test(trimmed)) return false;
  return Boolean(clean(trimmed) && normalize(trimmed));
}

export function validConcepts(list) {
  return Array.isArray(list) && list.length >= 1 && list.length <= CONCEPT_MAX_ITEMS && list.every(isConceptWord);
}

export const validLeadRef = ref => typeof ref === 'string' && (/^bqb-[0-9a-f]{40}$/.test(ref) || /^trial-\d{1,8}$/.test(ref));

export const BUDGET_CONTRACT = Object.freeze({
  max_candidates: 3,
  max_new_reads_per_turn: 2,
  strategy: 'precision_first_prefer_cached_then_read_1_backup_1',
  program_enforced: [
    'veto_risk_and_relation',
    'hard_conflict_no_offset',
    'ambiguous_exclusion',
    'privacy_clean',
    'max3_dedup',
    'no_vision_guard',
    'atomic_claim',
    'incomplete_block',
  ],
  caller_followed: [
    'judge_subtle_sarcasm_and_room_fit',
    'extract_concepts',
    'max2_new_reads_cross_tool',
    'recheck_on_room_switch',
    'cancel_if_unclear',
    'final_use_decision_optional',
  ],
});

// Explicit second-person mocking/gloating/abusive patterns in unread titles or OCR.
const MOCKING_OTHER_RE = /(?:听说你.{0,8}加班|你.{0,4}(?:国庆|周末|今晚|明天|还得)?加班|你连这都|你这都|你有病|得治|活该|蠢货|废物|垃圾|辣鸡|沙雕|滚[吧啊蛋!！]?|就这|智障|脑残|关我屁事|笑死我了你|你tm|去死|猪话|骂人|傻逼|草泥马|妈的|nmsl|煞笔|狗东西|滚出去)/iu;

// Broad semantic conflict pairs between requested intent and concept groups.
// Hard conflict rule: once conflicted, weak substring cues (like modal "可以") can NEVER offset or rescue the candidate.
const INTENT_CONFLICT_CONCEPTS = Object.freeze({
  celebrate: new Set(['tired_collapse', 'sleep_rest', 'cry_sad', 'apology_sorry', 'angry_table', 'hug_intimate']),
  laugh: new Set(['cry_sad', 'apology_sorry']),
  curious: new Set(['apology_sorry', 'hug_intimate', 'angry_table']),
  surprise: new Set(['sleep_rest', 'apology_sorry']),
  comfort: new Set(['laugh_hard', 'cool_sunglasses', 'angry_table', 'slacking_fish']),
  cheer: new Set(['tired_collapse', 'sleep_rest', 'slacking_fish', 'slip_run', 'angry_table']),
  thanks: new Set(['angry_table', 'slip_run', 'tired_collapse', 'slacking_fish']),
  agree: new Set(['question_confused', 'angry_table', 'slip_run', 'hug_intimate']),
  awkward: new Set(['applaud_celebrate', 'heart_thanks', 'hug_intimate']),
  tired: new Set(['applaud_celebrate', 'cheer_fight', 'laugh_hard', 'hug_intimate']),
  hug: new Set(['angry_table', 'slip_run', 'question_confused', 'slacking_fish']),
  wave: new Set(['angry_table', 'cry_sad']),
});

// Generic modal/filler words that frequently appear inside unrelated sentences (e.g. "完全可以亲我啊").
// They may only count as intent alignment when the entire title/caption equals the word, never as a substring inside a longer clause.
const GENERIC_MODAL_TERMS = new Set(['可以', '好的', '没问题', '行', '对', '懂了', '明白', '算了', '没事', '看看', '悄悄', '确实', '安排', '正确', '稳']);

// Pragmatic conflict checks over deeply read meaning + avoid notes (takes precedence over title/OCR/keys).
const COMFORT_OR_CHEER_CONFLICT_RE = /(?:摸鱼|炫耀|一脸得意|战绩|拖延|假认错|推翻|敷衍|泼冷水|幸灾乐祸|同事还在加班|别人还在加班|阴阳|讽刺|嘲讽|反话|撒娇|逼人表态|无奈地结束争论)/u;
const AGREE_CONFLICT_RE = /(?:明确反对|无法接受|拒绝提议|(?:不适合|不要|不能|不宜)(?:用于|表示|表达)?(?:赞同|认同|同意|确认)|假认错|假装|跟丢|推翻|敷衍|无奈地结束争论|反话|炫耀|摸鱼|逃避|撒娇|拿自己.{0,8}开玩笑)/u;
const NEUTRAL_NONE_CONFLICT_RE = /(?:炫耀|一脸得意|战绩|假认错|推翻|反话|撒娇|逼人表态|阴阳|嘲讽|幸灾乐祸|互损|拿自己.{0,8}开玩笑|拖延开玩笑)/u;

function pragmaticReadingConflict(row, { intent, tone, target_of_joke }) {
  const meaning = row.meaning || '';
  const avoid = row.avoid || '';
  const combined = `${meaning} ${avoid}`;
  if ((intent === 'comfort' || intent === 'cheer') && COMFORT_OR_CHEER_CONFLICT_RE.test(combined)) {
    return `pragmatic_conflict: 已读图义或禁用备注显示偏炫耀/摸鱼/反话/泼冷水，不适合 ${intent} 语境`;
  }
  if (intent === 'agree' && AGREE_CONFLICT_RE.test(combined)) {
    return 'pragmatic_conflict: 已读图义显示偏敷衍/假认错/反话，不适合 agree 赞同语境';
  }
  if (tone === 'neutral' && target_of_joke === 'none' && NEUTRAL_NONE_CONFLICT_RE.test(combined)) {
    return 'pragmatic_conflict: 当前为 neutral/none 语境，跳过炫耀、反话或玩笑自嘲类已读图';
  }
  return null;
}

function isMockingOtherText(title, ocr) {
  return MOCKING_OTHER_RE.test(`${title || ''} ${ocr || ''}`);
}

function seriesOf(row) {
  return normalize(row.collection || '');
}

function buildDoubts(row, basis, hasOcr, isAnim, anchorRef, intentWeak) {
  const doubts = [];
  const ev = row.visual?.evidence;
  if (ev === 'ai_viewed') {
    doubts.push('已读静图，换群仍需重判关系与笑点适用性');
  } else if (ev === 'ai_keyframes') {
    doubts.push('仅看过动图关键帧，不能推断未抽帧结尾');
  } else {
    if (basis === 'visual_neighbor') {
      doubts.push(`待核队列：仅与已读图(${anchorRef?.slice(0, 12)})构图相近，不继承台词、情绪或已读状态`);
    } else if (basis === 'visual_concept') {
      doubts.push('待核队列：仅凭视觉向量推测画面，配字与反讽未实看，须视觉确认');
    } else if (hasOcr) {
      doubts.push('待核队列：仅机器OCR与图名线索，OCR可能残缺，须视觉确认真实语气');
    } else {
      doubts.push('待核队列：未实看原图，文件名未必等于真实配字与立场，须视觉确认');
    }
    if (isAnim) doubts.push('动图需抽首中末关键帧，无法代表完整剧情');
  }
  if (intentWeak && doubts.length < 2) {
    doubts.push('与所传 intent 贴合偏弱，请结合实看画面判断是否采用');
  }
  return doubts.slice(0, 2);
}

function extractRawTerms(term, concepts) {
  const out = [];
  if (typeof term === 'string' && term.trim()) {
    for (const part of term.trim().split(/\s+/u)) {
      if (part) out.push(part);
    }
  }
  if (Array.isArray(concepts)) {
    for (const c of concepts) {
      if (typeof c === 'string' && c.trim()) out.push(c.trim());
    }
  }
  return out;
}

const PACK_INDEX_CACHE = new WeakMap();

function getRowSearchFields(pack) {
  let cached = PACK_INDEX_CACHE.get(pack);
  if (cached) return cached;
  cached = pack.rows.map(row => {
    const v = row.visual;
    const isRead = Boolean(v && v.evidence && v.evidence !== 'machine_only');
    const normTitle = normalize(row.title || '');
    const normOcr = normalize(v?.ocr || '');
    const normHints = normalize((v?.hints || []).join(' '));
    // Separate core deeply-read semantics (meaning + caption + observation) from secondary alias keys
    // so read meaning/emotion/avoid notes always take precedence over weak keyword collisions.
    const normMeaningCore = isRead
      ? normalize([row.meaning || '', v.caption || '', v.observation || ''].join(' '))
      : '';
    const normCaption = isRead ? normalize(v.caption || '') : '';
    const normKeysOnly = isRead ? normalize(row.key || '') : '';
    const normAvoidCheck = normalize([
      row.title || '',
      row.collection || '',
      v?.ocr || '',
      (v?.hints || []).join(' '),
      v?.observation || '',
      row.meaning || '',
      row.avoid || '',
    ].join(' '));
    const rawIntimateText = `${row.title || ''} ${v?.ocr || ''} ${v?.caption || ''} ${row.meaning || ''}`;
    const rawAvoidText = `${row.avoid || ''} ${row.meaning || ''}`;
    const isAmbiguousRead = isRead && unclearReading({stance:v.stance,meaning:row.meaning,avoid:row.avoid});
    return {
      isBqb: row.ref.startsWith('bqb-'),
      blob: row.ref.startsWith('bqb-') ? row.ref.slice(4) : '',
      isRead,
      isAmbiguousRead,
      isIncomplete: Boolean(v?.incomplete),
      normTitle,
      normOcr,
      normHints,
      normMeaningCore,
      normCaption,
      normKeysOnly,
      normAvoidCheck,
      mockingOther: !isRead && isMockingOtherText(row.title, v?.ocr),
      isIntimate: hasIntimateExpression(rawIntimateText),
      closeOnlyAvoid: isRead && CLOSE_ONLY_AVOID_RE.test(rawAvoidText),
      playfulOnlyAvoid: isRead && PLAYFUL_ONLY_AVOID_RE.test(rawAvoidText),
    };
  });
  PACK_INDEX_CACHE.set(pack, cached);
  return cached;
}

function vetoResponse(pack, reason, note) {
  return {
    status: pack ? 'ok' : 'unavailable',
    decision: 'no_image',
    reason,
    total: 0,
    items: [],
    send_allowed: false,
    leads: [],
    rejected_sample: [],
    budget: BUDGET_CONTRACT,
    note,
  };
}

/**
 * Precision-first context-aware meme selection.
 * Never pads weak/ambiguous/conflicting candidates: returns 1 if only 1 fits, [] if none fit.
 */
export function recommendLeads({ root, pack, pendingBlobs = new Set(), excludedMap = new Map(), query, conceptAssetUrl }) {
  const {
    term,
    concepts,
    intent,
    tone,
    target_of_joke,
    relationship,
    avoid_tags = [],
    exclude = [],
    can_view_image = true,
    vector = true,
    limit = 3,
    _blind_no_text = false,
  } = query;

  // 1. Unified hard context & relationship veto (shares exact default-unknown rule with huashu_prepare)
  const effectiveRel = effectiveRelationship(relationship);
  const sharedVeto = contextRelationVeto({ relationship, tone, target_of_joke, term, concepts, intent });
  if (sharedVeto === 'context_risk') {
    return vetoResponse(pack, 'context_risk', '当前语气为严肃或反讽，禁止推荐图或触发读图，请直接用文字回应。');
  }
  if (sharedVeto === 'person_directed_joke') {
    return vetoResponse(pack, 'person_directed_joke', '笑点指向他人，禁止推荐图或触发读图，避免嘲弄或冒犯。');
  }
  if (sharedVeto === 'relationship_boundary') {
    return vetoResponse(
      pack,
      'relationship_boundary',
      '亲密类意图(hug)或亲密表达(含人称变体)仅限 relationship=close 熟人关系；当前关系不符或未提供关系证据(默认 unknown)，不推荐也不安排新读图。'
    );
  }

  const degraded = [];
  if (!pack || !Array.isArray(pack.rows) || !pack.rows.length) {
    return {
      status: 'unavailable',
      decision: 'no_image',
      reason: 'index_unavailable',
      total: 0,
      items: [],
      send_allowed: false,
      leads: [],
      rejected_sample: [],
      degraded: ['local_index_unavailable'],
      budget: BUDGET_CONTRACT,
      note: '本地梗图索引不可用，已安全退化为纯文字，不联网补采。',
    };
  }

  const rawTerms = extractRawTerms(term, concepts);
  const resolved = resolveConcepts(rawTerms, intent || '', conceptAssetUrl);
  if (!resolved.catalogOk && resolved.catalogReason) degraded.push(resolved.catalogReason);

  const avoided = new Set((avoid_tags || []).map(normalizeStickerTag).filter(Boolean));
  const excluded = new Set(exclude || []);
  const forbidMockOther = target_of_joke !== 'other';
  const nonCloseRelation = effectiveRel !== 'close';
  const conflictConcepts = INTENT_CONFLICT_CONCEPTS[intent] || new Set();
  // A second, generic query term must not erase evidence visible in the picture itself.
  const catalog = loadConcepts(conceptAssetUrl);
  const conflicts = [...conflictConcepts].flatMap(id=>catalog.byId.get(id)?.normTerms??[])
    .filter(word=>word.length>=2 && !GENERIC_MODAL_TERMS.has(word));
  const contradicts = (...fields)=>!_blind_no_text && conflicts.some(word=>fields.some(field=>field.includes(word)));

  // 2. Load local feature vectors lazily (graceful degradation on missing/corrupt/bad/mismatched vectors)
  let featureIndex = { available: false, reason: 'vector_disabled' };
  if (vector !== false) {
    featureIndex = loadFeatureIndex(root, pack);
    if (!featureIndex.available && featureIndex.reason) {
      degraded.push(featureIndex.reason);
    } else if (featureIndex.reason) {
      degraded.push(featureIndex.reason);
    }
  }

  // 3. Vector recall Path A: unified thresholds (never relax threshold under internal flags)
  const UNIFIED_MIN_Z = 2.35;
  const UNIFIED_MIN_COS = 0.232;
  const UNIFIED_STRONG_Z = 2.55;
  const visualConceptHits = featureIndex.available && resolved.matchedConcepts.length
    ? searchByConceptVectors(featureIndex, resolved.matchedConcepts, {
        minZ: UNIFIED_MIN_Z,
        minCos: UNIFIED_MIN_COS,
        topPerConcept: 35,
      })
    : new Map();

  // 4. Multi-channel scan with precision-first filtering & read-meaning priority
  const candidatePool = new Map();
  const rejectedSample = [];
  const recordReject = (row, reason) => {
    if (rejectedSample.length >= 10) return;
    if (rejectedSample.some(x => x.ref === row.ref)) return;
    rejectedSample.push({ ref: row.ref, title: row.title, reason });
  };

  const readAnchors = [];
  const precomputed = getRowSearchFields(pack);

  for (let idx = 0; idx < pack.rows.length; idx++) {
    const row = pack.rows[idx];
    const meta = precomputed[idx];
    const { isBqb, blob, isRead, isAmbiguousRead, isIncomplete } = meta;
    const v = row.visual;
    const isBusy = Boolean(blob && pendingBlobs.has(blob));

    const normTitle = _blind_no_text ? '' : meta.normTitle;
    const normOcr = _blind_no_text ? '' : meta.normOcr;
    const normHints = _blind_no_text ? '' : meta.normHints;
    const normMeaningCore = meta.normMeaningCore;
    const normCaption = meta.normCaption;
    const normKeysOnly = meta.normKeysOnly;
    const normAvoidCheck = meta.normAvoidCheck;

    // Slot-based max-pooled text scoring: read core meaning takes top priority over title/OCR/keys
    const slotHits = new Map();
    const matchedReasons = [];
    const hitConceptIds = new Set();
    let hitMeaning = false;
    let hitKeysOnly = false;
    let hitTitle = false;
    let hitOcr = false;
    let hitHint = false;
    let exactHits = 0;

    if (!_blind_no_text) {
      for (const syn of resolved.synonyms) {
        const w = syn.norm;
        if (!w) continue;
        let fieldScore = 0;
        let fieldTag = '';
        const isModalWord = GENERIC_MODAL_TERMS.has(w);
        if (isRead && normMeaningCore) {
          // Generic modal words like "可以" often appear in explanatory prose ("可以用来接...");
          // for them, only match the actual short caption/title rather than prose metadata.
          const readMatched = isModalWord
            ? (normCaption === w || (syn.exact && normCaption.length <= w.length + 4 && normCaption.includes(w)))
            : normMeaningCore.includes(w);
          if (readMatched) {
            fieldScore = syn.exact ? 40 : 26 * syn.weight;
            fieldTag = '已读图义';
            hitMeaning = true;
          }
        }
        if (normTitle && (isModalWord ? (normTitle === w || (syn.exact && normTitle.length <= w.length + 4 && normTitle.includes(w))) : normTitle.includes(w))) {
          const ts = syn.exact
            ? (normTitle === w ? 40 : 30)
            : (normTitle === w ? 20 * syn.weight : 16 * syn.weight);
          if (ts > fieldScore) { fieldScore = ts; fieldTag = '图名'; }
          hitTitle = true;
        }
        if (normOcr && (isModalWord ? (normOcr === w || (syn.exact && normOcr.length <= w.length + 4 && normOcr.includes(w))) : normOcr.includes(w))) {
          const os = syn.exact ? 28 : 16 * syn.weight;
          if (os > fieldScore) { fieldScore = os; fieldTag = 'OCR'; }
          hitOcr = true;
        }
        if (isRead && !hitMeaning && !isModalWord && normKeysOnly && normKeysOnly.includes(w)) {
          // Secondary key-only match on a read image gets intentionally low weight so it cannot override meaning/pragmatics.
          const ks = syn.exact ? 16 : 9 * syn.weight;
          if (ks > fieldScore) { fieldScore = ks; fieldTag = '已读别名'; hitKeysOnly = true; }
        }
        if (normHints && !isModalWord && normHints.includes(w)) {
          const hs = syn.exact ? 14 : 8 * syn.weight;
          if (hs > fieldScore) { fieldScore = hs; fieldTag = '画面提示'; }
          hitHint = true;
        }
        if (fieldScore > 0) {
          const rootSlot = syn.rootNorm || syn.via.split('→')[0];
          let arr = slotHits.get(rootSlot);
          if (!arr) { arr = []; slotHits.set(rootSlot, arr); }
          arr.push(fieldScore);
          if (syn.exact) exactHits++;
          if (syn.conceptId) hitConceptIds.add(syn.conceptId);
          if (matchedReasons.length < 4) {
            matchedReasons.push(`${syn.via}(${fieldTag})`);
          }
        }
      }
    }

    let textScore = 0;
    for (const scores of slotHits.values()) {
      scores.sort((a, b) => b - a);
      const slotVal = Math.min(48, scores[0] + (scores[1] ? scores[1] * 0.22 : 0));
      textScore += slotVal;
    }
    if (slotHits.size >= 2) {
      textScore += (slotHits.size - 1) * 14;
    }

    const vc = blob ? visualConceptHits.get(blob) : null;
    let vectorScore = 0;
    if (vc) {
      vectorScore = Math.min(44, (vc.bestZ - 2.15) * 18 + (vc.conceptHits.length > 1 ? 6 : 0));
      for (const ch of vc.conceptHits) hitConceptIds.add(ch.id);
      for (const ch of vc.conceptHits.slice(0, 2)) {
        matchedReasons.push(`${ch.label}(视觉z=${ch.z})`);
      }
    }

    if (textScore <= 0 && vectorScore <= 0) continue;

    // --- Hard Elimination Rules (cannot be offset by weak signal bonuses) ---
    if (excluded.has(row.ref)) {
      recordReject(row, 'excluded: 本轮已排除编号');
      continue;
    }
    // Persistent exclusion check (matches current image digest from pack.data so replaced files re-evaluate cleanly)
    const persistedEx = blob ? excludedMap.get(blob) : null;
    const entrySha256 = blob ? pack.data?.[blob]?.sha256 : '';
    if (persistedEx && entrySha256 && persistedEx.digest === entrySha256) {
      recordReject(row, `excluded_persistent: 已持久化排除(${persistedEx.reason})，避免重复读图`);
      continue;
    }
    // Ambiguous/unclear deeply-read image hard veto (Principle 1 & 2)
    if (isAmbiguousRead) {
      recordReject(row, 'ambiguous_reading: 已读但含义模糊或无法判断真实意图，已从有效推荐池剔除');
      continue;
    }
    if (avoided.size) {
      let hitAvoid = '';
      for (const tag of avoided) {
        if (normAvoidCheck.includes(tag)) { hitAvoid = tag; break; }
      }
      if (hitAvoid) {
        recordReject(row, `avoid_tag_match: 命中禁用标签「${hitAvoid}」`);
        continue;
      }
    }
    if (isIncomplete) {
      recordReject(row, 'incomplete_animation: 动图缺末帧，无法判断结尾');
      continue;
    }
    if (forbidMockOther) {
      if (isRead && v.stance === 'other') {
        recordReject(row, 'stance_conflict: 已读标注指向调侃/吐槽他人，不符合当前自嘲或情境共鸣');
        continue;
      }
      if (!isRead && !_blind_no_text && meta.mockingOther) {
        recordReject(row, 'likely_mocking_other: 标题或配字含嘲弄/幸灾乐祸他人表达');
        continue;
      }
    }
    // Relationship boundary filtering (omitted relationship defaults to 'unknown')
    if (nonCloseRelation) {
      if (!_blind_no_text && meta.isIntimate) {
        recordReject(row, `relationship_boundary: 画面或配字含亲密表达，当前关系(${effectiveRel})不宜推荐`);
        continue;
      }
      if (meta.closeOnlyAvoid) {
        recordReject(row, `relationship_boundary: 已读标注限熟人/亲密关系，当前关系(${effectiveRel})不宜使用`);
        continue;
      }
    }
    if (tone === 'neutral' && meta.playfulOnlyAvoid) {
      recordReject(row, 'tone_boundary: 已读标注仅限轻松玩笑，当前语气(neutral)跳过');
      continue;
    }
    if (!v) {
      recordReject(row, 'no_pixel_evidence: 缺少本地像素摘要');
      continue;
    }
    // Pragmatic conflict over read meaning + avoid notes (Principle 5 & 6)
    if (isRead) {
      const pragmaticErr = pragmaticReadingConflict(row, { intent, tone, target_of_joke });
      if (pragmaticErr) {
        recordReject(row, pragmaticErr);
        continue;
      }
    }

    // Hard semantic intent conflict check (Principle 6: strong conflict can NEVER be rescued by weak modal words like "可以")
    let intentBonus = 0;
    let intentWeak = false;
    if (resolved.intentProfile) {
      const { alignedConceptIds, intentTerms } = resolved.intentProfile;
      const candidateConcepts = new Set(hitConceptIds);
      if (exactHits > 0) {
        for (const mc of resolved.matchedConcepts) {
          const roots = mc.rootNorms || new Set([mc.rootNorm]);
          for (const rn of roots) {
            if (slotHits.has(rn)) { candidateConcepts.add(mc.concept.id); break; }
          }
        }
      }

      // Hard conflict veto FIRST: intimate gesture/kissing imagery inherently conflicts with non-intimate intents
      // (e.g. agree/curious/celebrate/tired) and can NEVER be rescued by weak modal words like "可以".
      if (intent !== 'hug' && intent !== 'comfort' && !_blind_no_text && meta.isIntimate) {
        recordReject(row, `intent_conflict: 候选含亲密表达，与当前非亲密意图(${intent})强冲突，禁止弱关键词抵消`);
        continue;
      }

      let directConceptAligned = false;
      let conflicted = false;
      for (const cid of candidateConcepts) {
        if (alignedConceptIds.has(cid)) directConceptAligned = true;
        if (conflictConcepts.has(cid)) conflicted = true;
      }

      // Hard conflict veto — weak substring matches are strictly forbidden from offsetting a semantic conflict!
      if (conflicted || contradicts(normTitle, normOcr, normMeaningCore)) {
        recordReject(row, `intent_conflict: 候选语义与所传 intent(${intent}) 明显冲突，禁止弱信号抵消`);
        continue;
      }

      let aligned = directConceptAligned;
      if (!aligned && !_blind_no_text) {
        const probeCore = isRead ? normMeaningCore : `${normTitle} ${normOcr}`;
        for (const it of intentTerms) {
          // Generic modal words (e.g. "可以") only prove intent if the entire title/caption equals them, never inside a longer sentence.
          if (GENERIC_MODAL_TERMS.has(it)) {
            if (normTitle === it || (isRead && normalize(v.caption || '') === it)) {
              aligned = true;
              break;
            }
            continue;
          }
          if (probeCore.includes(it)) {
            aligned = true;
            break;
          }
        }
      }

      if (aligned) {
        intentBonus = 12;
        if (matchedReasons.length < 4) matchedReasons.push(`意图对齐:${intent}`);
      } else if (candidateConcepts.size > 0) {
        intentBonus = -14;
        intentWeak = true;
      }
    }

    if (isRead && hitMeaning && textScore >= 18 && blob && v.stance !== 'other') {
      readAnchors.push({ blob, title: row.title, score: textScore + intentBonus });
    }

    if (!can_view_image && !isRead) {
      recordReject(row, 'caller_no_vision: 当前调用者无视觉能力，跳过未读新图');
      continue;
    }

    candidatePool.set(row.ref, {
      row,
      blob,
      isRead,
      isBusy,
      isAnim: (v?.frames || 1) > 1,
      hasOcr: Boolean((v?.ocr || '').trim()),
      hasHints: Boolean(v?.hints?.length),
      textScore,
      vectorScore,
      neighborScore: 0,
      intentBonus,
      intentWeak,
      exactHits,
      hitMeaning,
      hitKeysOnly,
      hitTitle,
      hitOcr,
      hitHint,
      vc,
      anchor: null,
      matchedReasons,
      coverageCount: slotHits.size + (vc ? vc.conceptHits.length : 0),
    });
  }

  // 5. Vector recall Path B: 1-hop visual neighbors of relevant read anchors (strictly appearance-only, no inheritance)
  if (featureIndex.available && readAnchors.length && can_view_image) {
    readAnchors.sort((a, b) => b.score - a.score);
    const neighborHits = searchByAnchorVectors(featureIndex, readAnchors, {
      minCos: 0.77,
      maxCos: 0.96,
      topPerAnchor: 10,
    });
    for (const [blob, nh] of neighborHits.entries()) {
      const ref = 'bqb-' + blob;
      const row = pack.references.get(ref);
      if (!row?.visual) continue;
      const isRead = row.visual.evidence !== 'machine_only';
      if (isRead) continue;
      const persistedEx = excludedMap.get(blob);
      if (persistedEx && persistedEx.digest === pack.data?.[blob]?.sha256) continue;
      if (row.visual.incomplete) { recordReject(row, 'incomplete_animation: 动图缺末帧'); continue; }
      if (excluded.has(ref)) continue;
      if (avoided.size) {
        const chk = normalize([row.title, row.collection, row.visual.ocr || '', (row.visual.hints || []).join(' ')].join(' '));
        if ([...avoided].some(tag => chk.includes(tag))) {
          recordReject(row, 'avoid_tag_match: 视觉近邻命中禁用标签');
          continue;
        }
      }
      if (forbidMockOther && !_blind_no_text && isMockingOtherText(row.title, row.visual.ocr)) {
        recordReject(row, 'likely_mocking_other: 视觉近邻配字含嘲弄他人倾向');
        continue;
      }
      const rawNeighborIntimate = `${row.title || ''} ${row.visual.ocr || ''}`;
      if (nonCloseRelation && !_blind_no_text && hasIntimateExpression(rawNeighborIntimate)) {
        recordReject(row, `relationship_boundary: 视觉近邻含亲密表达，当前关系(${effectiveRel})跳过`);
        continue;
      }
      if (intent && intent !== 'hug' && intent !== 'comfort' && !_blind_no_text && hasIntimateExpression(rawNeighborIntimate)) {
        recordReject(row, `intent_conflict: 视觉近邻含亲密表达，与 intent(${intent}) 冲突`);
        continue;
      }

      if (contradicts(normalize(row.title || ''),normalize(row.visual.ocr || ''))) {
        recordReject(row, 'intent_conflict: 视觉近邻配字和意图冲突');
        continue;
      }
      const existing = candidatePool.get(ref);
      const nScore = Math.min(20, (nh.cos - 0.74) * 90);
      if (existing) {
        existing.neighborScore = nScore;
        existing.anchor = nh;
        existing.matchedReasons.push(`与已读图「${nh.anchorTitle.slice(0, 10)}」画面相近(cos=${nh.cos})`);
      } else {
        candidatePool.set(ref, {
          row,
          blob,
          isRead: false,
          isBusy: pendingBlobs.has(blob),
          isAnim: (row.visual.frames || 1) > 1,
          hasOcr: Boolean((row.visual.ocr || '').trim()),
          hasHints: Boolean(row.visual.hints?.length),
          textScore: 0,
          vectorScore: 0,
          neighborScore: nScore,
          intentBonus: 0,
          intentWeak: false,
          exactHits: 0,
          hitMeaning: false,
          hitKeysOnly: false,
          hitTitle: false,
          hitOcr: false,
          hitHint: false,
          vc: null,
          anchor: nh,
          matchedReasons: [`与已读图「${nh.anchorTitle.slice(0, 10)}」画面相近(cos=${nh.cos})`],
          coverageCount: 1,
        });
      }
    }
  }

  // 6. Precision-first quality gating & composite scoring (Principle 1, 4 & 5)
  const scored = [];
  for (const c of candidatePool.values()) {
    // Reject weak hints-only noise on unread images (must have title/OCR, OR strong visual prototype z>=2.55, OR high anchor cos>=0.80)
    const hasReliableUnreadCue =
      c.hitTitle ||
      c.hitOcr ||
      (c.vc && c.vc.bestZ >= UNIFIED_STRONG_Z) ||
      (c.anchor && c.anchor.cos >= 0.80);

    if (!c.isRead && !hasReliableUnreadCue) {
      recordReject(c.row, 'weak_clue_only: 仅命中宽泛机器提示，缺乏可靠图名/OCR/强视觉证据');
      continue;
    }

    // For read images, require core meaning/title/OCR match (pure weak key-only synonym collision is dropped)
    if (c.isRead && !c.hitMeaning && !c.hitTitle && !c.hitOcr && !(c.vc && c.vc.bestZ >= UNIFIED_STRONG_Z)) {
      recordReject(c.row, 'weak_read_key_only: 已读图仅命中次级别名而非核心图义，宁缺毋滥跳过');
      continue;
    }

    const strongEnough =
      c.textScore >= 14 ||
      (c.vc && c.vc.bestZ >= UNIFIED_STRONG_Z) ||
      (c.anchor && c.anchor.cos >= 0.80);
    if (!strongEnough) continue;

    let evidenceBonus = 0;
    if (c.isRead) {
      // Deeply read core meaning gets highest priority; title/key-only read matches get moderate bonus
      if (c.hitMeaning) {
        evidenceBonus = c.row.visual.evidence === 'ai_viewed' ? 30 : 22;
      } else {
        evidenceBonus = 10;
      }
    } else {
      const signals = (c.hitTitle ? 1 : 0) + (c.hitOcr ? 1 : 0) + (c.hitHint || c.vc ? 1 : 0) + (c.anchor ? 1 : 0);
      evidenceBonus = signals >= 2 ? 10 : 4;
      evidenceBonus += c.isAnim ? -6 : 8;
    }
    if (c.isBusy) evidenceBonus -= 30;

    if (c.isRead && target_of_joke) {
      if (c.row.visual.stance === target_of_joke) evidenceBonus += 8;
      else if (target_of_joke === 'none' && tone !== 'playful' && c.row.visual.stance === 'self') evidenceBonus -= 8;
    }

    const totalScore = c.textScore + c.vectorScore + c.neighborScore + c.intentBonus + evidenceBonus;
    if (!c.isBusy && totalScore < 16) continue;
    scored.push({ ...c, totalScore });
  }

  scored.sort((a, b) =>
    b.totalScore - a.totalScore ||
    (b.isRead && b.hitMeaning ? 1 : 0) - (a.isRead && a.hitMeaning ? 1 : 0) ||
    a.row.title.length - b.row.title.length ||
    a.row.ref.localeCompare(b.row.ref)
  );

  // 7. Diversity, near-duplicate elimination & lazy original integrity verification
  const chosen = [];
  const chosenTitles = new Set();
  const chosenSeries = new Map();
  const cappedLimit = Math.max(1, Math.min(3, limit));

  const remaining = [...scored];
  while (chosen.length < cappedLimit && remaining.length > 0) {
    let bestIdx = -1;
    let bestAdj = -Infinity;
    for (let i = 0; i < Math.min(remaining.length, 40); i++) {
      const cand = remaining[i];
      const normT = normalize(cand.row.title);
      const sameTitle = chosenTitles.has(normT);
      let isNearDup = sameTitle;
      let maxCos = 0;
      if (!isNearDup && featureIndex.available && cand.blob) {
        for (const picked of chosen) {
          if (!picked.blob) continue;
          const cos = cosineBetween(featureIndex, cand.blob, picked.blob);
          if (cos !== null && cos > maxCos) maxCos = cos;
          if (cos !== null && cos >= 0.93) { isNearDup = true; break; }
        }
      }
      if (isNearDup) {
        recordReject(
          cand.row,
          sameTitle
            ? 'duplicate_title: 与已入选候选同题重复'
            : `near_duplicate: 与已入选候选画面高度相似(cos=${maxCos.toFixed(2)})`
        );
        remaining.splice(i, 1);
        i--;
        continue;
      }
      const ser = seriesOf(cand.row);
      const serPenalty = (chosenSeries.get(ser) || 0) * 9;
      const simPenalty = maxCos >= 0.82 ? 12 : 0;
      const adj = cand.totalScore - serPenalty - simPenalty;
      if (adj > bestAdj) {
        bestAdj = adj;
        bestIdx = i;
      }
    }
    if (bestIdx === -1) break;
    const [picked] = remaining.splice(bestIdx, 1);
    if (picked.row.ref.startsWith('bqb-')) {
      try {
        verifiedOriginal(root, pack, picked.row.ref);
      } catch {
        recordReject(picked.row, 'original_invalid: 原图缺失或摘要漂移');
        continue;
      }
    }
    chosen.push(picked);
    chosenTitles.add(normalize(picked.row.title));
    const ser = seriesOf(picked.row);
    chosenSeries.set(ser, (chosenSeries.get(ser) || 0) + 1);
  }

  // 8. Format compact, explainable output with explicit action budget (max 1 read_first + 1 read_backup)
  let newReadSlots = 0;
  const leadsOut = chosen.map(c => {
    const { row, isRead, isBusy, isAnim, hasOcr, intentWeak } = c;
    const v = row.visual;
    const state = isRead ? 'cached' : isBusy ? 'busy' : 'needs_view';
    const mark = isRead ? readingMark(v.evidence) : isBusy ? readingMark('busy') : {};

    let basis = 'text';
    let similarityKind = 'meaning';
    if (c.hitMeaning) {
      basis = 'meaning';
      similarityKind = c.vectorScore > 0 ? 'mixed' : 'meaning';
    } else if (c.textScore > 0 && c.vectorScore > 0) {
      basis = 'text+visual_concept';
      similarityKind = 'mixed';
    } else if (c.textScore > 0) {
      basis = 'text';
      similarityKind = 'meaning';
    } else if (c.vectorScore > 0) {
      basis = 'visual_concept';
      similarityKind = 'appearance_only';
    } else {
      basis = 'visual_neighbor';
      similarityKind = 'appearance_only';
    }

    let action = 'skip';
    if (isRead) {
      action = 'reuse_reading';
    } else if (!isBusy && can_view_image) {
      newReadSlots++;
      action = newReadSlots === 1 ? 'read_first' : newReadSlots === 2 ? 'read_backup' : 'skip';
    }

    const readCost = isRead ? 'none' : isAnim ? 'medium_keyframes' : 'low_still';
    const item = {
      ref: row.ref,
      title: row.title,
      state,
      ...mark,
      read_cost: readCost,
      match: {
        basis,
        similarity_kind: similarityKind,
        matched: [...new Set(c.matchedReasons)].slice(0, 3),
        ...(c.anchor && basis === 'visual_neighbor'
          ? { anchor_ref: c.anchor.anchorRef, inherited: false }
          : {}),
      },
      doubts: buildDoubts(row, basis, hasOcr, isAnim, c.anchor?.anchorRef, intentWeak),
      action,
    };

    if (isRead) {
      item.evidence = v.evidence;
      item.observation = v.observation;
      item.stance = v.stance;
      if (v.caption) item.caption = v.caption;
      item.meaning = row.meaning;
      item.avoid = row.avoid;
    } else if (hasOcr && !_blind_no_text) {
      item.ocr_preview = v.ocr.slice(0, 36);
    }
    return item;
  });

  if (!leadsOut.length) {
    const allRelationFiltered = rejectedSample.length > 0 && rejectedSample.every(r => r.reason.startsWith('relationship_boundary'));
    const allIntentConflict = rejectedSample.length > 0 && rejectedSample.every(r => r.reason.startsWith('intent_conflict'));
    return {
      status: degraded.length ? 'partial' : 'ok',
      decision: 'no_image',
      reason: !can_view_image
        ? 'no_cached_match'
        : allRelationFiltered
          ? 'relationship_boundary'
          : allIntentConflict
            ? 'intent_conflict'
            : 'insufficient_evidence',
      total: 0,
      items: [],
      send_allowed: false,
      leads: [],
      rejected_sample: rejectedSample.slice(0, 4),
      ...(degraded.length ? { degraded } : {}),
      budget: BUDGET_CONTRACT,
      note: allRelationFiltered
        ? '候选均超出当前关系边界，已拦截且不安排新读图，建议直接用文字回应。'
        : allIntentConflict
          ? '候选与当前意图明显冲突，宁缺毋滥直接返回空结果，建议直接用文字回应。'
          : '当前语境下缺少足够准确的无冲突候选，宁缺毋滥返回空结果，建议直接用文字回应。',
    };
  }

  return {
    status: degraded.length ? 'partial' : 'ok',
    decision: 'candidates',
    total: scored.length,
    items: [],
    send_allowed: false,
    vector_used: featureIndex.available && (visualConceptHits.size > 0 || readAnchors.length > 0),
    leads: leadsOut,
    rejected_sample: rejectedSample.slice(0, 4),
    ...(degraded.length ? { degraded } : {}),
    budget: BUDGET_CONTRACT,
    note: '仅供选材，非发件授权，宁缺毋滥且是否用图由调用 AI 自主决定。先复用 cached；未读图仅作待核队列，按 read_first 调 huashu_sticker_learn 实看确认，不合再看 read_backup，同轮最多 2 张新图。视觉近邻仅画面相近，不继承图义或已读状态。',
  };
}
