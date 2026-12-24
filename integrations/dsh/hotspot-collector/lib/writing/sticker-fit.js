import { parseContext, assessFit } from './context.js';
import { groupVeto, validGroupFields } from './sticker-group.js';

export const stickerIntents = Object.freeze([
  'celebrate', 'laugh', 'curious', 'surprise', 'comfort', 'cheer',
  'thanks', 'agree', 'awkward', 'tired', 'hug', 'wave',
]);

const GROUP_STYLES = new Set(['common', 'rare', 'unknown']);
const RISK_FLAGS = ['sensitive', 'conflict', 'recent_image'];
const IMAGE_MARKER = /^(?:\[(?:图片|照片|贴纸|表情包|动画表情|自定义表情)\]\s*)+$/u;
const OTHER_TOPIC = /^(?:顺便|另外|另一个事|插个话|换个话题|说个别的|题外话)/u;
const NO_IMAGE = /(?:动图|照片|贴纸|表情包?|图)(?:片)?(?:就|先|都|也|能不能)?(?:别|不用|不要|少|不想)(?:再)?(?:发|贴|刷|看|传|用)|(?:别|不要|不用|不准|禁止|请勿|不想)(?:再|继续|给我|在群里|乱)*\s*(?:发|贴|用|看|刷|传|回(?:复)?)(?:任何|这[些种])?\s*(?:图|照片|贴纸|表情)|(?:只|仅)(?:要|回|发|用)?文字/u;
const BOUNDARY = /(?:停止|结束)(?:聊天|讨论)|先(?:别|不)聊|先说正事|认真(?:说|点|回答)|我很认真|严肃(?:一点|点|处理)|求助|求救|救急|帮忙|投诉|举报|隐私|病历|诊断|身份证号|验证码|密码|自伤|自杀|威胁|吵架|冲突|争执|攻击|羞辱|调侃|嘲笑|嘲讽|讽刺|反话|阴阳怪气|难受|不好受|压力大|烦死|有点烦|很烦|心情不好|过世|去世|住院|出事|不适|不舒服|不好笑|冒犯|别闹|别(?:拿|把).{0,32}(?:开玩笑|当梗)|(?:你|他|她)(?:真是|可真|也配)|活该|丢人|蠢货|废物|呵呵|就这[?!]/u;
const RECENT_WINDOW = 4;

function decision(allowed, reason) {
  return { allowed, reason };
}

export function stickerGate(input, plan) {
  if (!input || input.redacted !== true || !['group', 'reply'].includes(input.scene) ||
      plan?.scene !== input.scene || plan.ok !== true || plan.next !== 'draft') {
    return decision(false, 'not_draft');
  }
  const { scene, self, target, text, word, sticker } = input;
  if (!sticker || typeof sticker !== 'object' || Array.isArray(sticker) ||
      !stickerIntents.includes(sticker.intent) || !GROUP_STYLES.has(sticker.group_style) ||
      RISK_FLAGS.some(flag => Object.hasOwn(sticker, flag) && typeof sticker[flag] !== 'boolean') ||
      !validGroupFields(sticker)) {
    return decision(false, 'invalid_sticker');
  }
  if (sticker.group_style === 'rare') return decision(false, 'rare');
  if (sticker.recent_image === true) return decision(false, 'recent_image');
  if (sticker.sensitive === true || sticker.conflict === true) return decision(false, 'context_risk');
  if (typeof word === 'string' && word.trim() && plan.meme === 'avoid') return decision(false, 'meme_avoid');

  const context = { self, target, text };
  const base = plan;
  // Without a candidate word, assessFit returns this ordinary-language result only after its context checks.
  const fit = assessFit(context);
  if (!fit.ordinary) return decision(false, 'context_risk');

  const rows = parseContext(context).rows.map(row=>{
    const message=row.message.trim().normalize('NFKC');
    return {...row,message,image:IMAGE_MARKER.test(message)};
  });
  if (rows.slice(-RECENT_WINDOW).some(row => row.speaker === self && row.image)) {
    return decision(false, 'recent_image');
  }
  const chain = rows.filter(row => base.lines.includes(row.line));
  const addressedHere = row => [...row.addressees].every(name => name === self || name === target);
  const sameTopic = row => addressedHere(row) && !OTHER_TOPIC.test(row.message);
  if (rows.some(row => addressedHere(row) && (
    (row.speaker === target && NO_IMAGE.test(row.message)) ||
    (base.lines.includes(row.line) || (row.speaker === target && row.line > base.focus)) &&
      (NO_IMAGE.test(row.message) || BOUNDARY.test(row.message))
  ))) {
    return decision(false, 'context_risk');
  }
  const veto = groupVeto(sticker, chain.filter(row => addressedHere(row) && !row.unresolvedReference), base.focus);
  if (veto) return decision(false, veto);
  if (sticker.group_style === 'common') return decision(true, 'common');
  if (scene === 'group' && chain.every(sameTopic)) {
    const imageSenders = new Set(chain.filter(row => row.image && row.parent===base.focus && /表情包|贴纸|动画表情|自定义表情/u.test(row.message) && row.speaker !== self).map(row => row.speaker));
    if (imageSenders.size >= 2) return decision(true, 'thread_images');
  }
  return decision(false, 'insufficient_evidence');
}
