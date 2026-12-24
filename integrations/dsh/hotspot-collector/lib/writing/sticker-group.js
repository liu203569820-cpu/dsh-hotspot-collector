import { contextRelationshipVeto, contextToneTargetVeto } from './sticker-relation.js';
export {
  CLOSE_ONLY_AVOID_RE,
  INTIMATE_CONCEPT_RE,
  PLAYFUL_ONLY_AVOID_RE,
  contextRelationVeto,
  contextRelationshipVeto,
  contextToneTargetVeto,
  effectiveRelationship,
  hasIntimateExpression,
  isAllIntimateRequest,
} from './sticker-relation.js';

const choices = (values, description) => ({ type: 'string', enum: values, description });

export const stickerGroupFields = {
  relationship: choices(['close', 'peer', 'unknown'], '当前调用者确认自己与接话对象的关系。close 指日常已有互相开玩笑的基础，peer 指普通同伴，缺证据用 unknown。'),
  tone: choices(['playful', 'neutral', 'serious', 'sarcastic'], '判断所接这一轮的实际语气。正式、求助或郑重用 serious，反讽用 sarcastic。'),
  target_of_joke: choices(['self', 'situation', 'other', 'none'], '本次拟选图的笑点指向自身、情境、他人或无笑点。'),
  inside_joke: { type: 'boolean', description: '拟接依赖熟人共同经历或已有默契的梗时填 true。没有能匹配的公开素材词就直接用文字。' },
  avoid_tags: { type: 'array', items: { type: 'string' },
    description: '当前对象明确反感的核准库标签，最多 16 个，每个 1–16 字。只填标签，不传对话、人名或群名。' },
};

export const normalizeStickerTag = tag => tag.normalize('NFKC').trim().toLowerCase();
export const validAvoidTags = tags => Array.isArray(tags) && tags.length <= 16 &&
  Array.from(tags).every(tag => typeof tag === 'string' && tag.length <= 16 &&
    !/[\p{C}<>]/u.test(tag) && !!normalizeStickerTag(tag));

export function validGroupFields(sticker) {
  const { relationship, tone, target_of_joke, inside_joke, avoid_tags } = sticker;
  return (!Object.hasOwn(sticker, 'relationship') || stickerGroupFields.relationship.enum.includes(relationship)) &&
    (!Object.hasOwn(sticker, 'tone') || stickerGroupFields.tone.enum.includes(tone)) &&
    (!Object.hasOwn(sticker, 'target_of_joke') || stickerGroupFields.target_of_joke.enum.includes(target_of_joke)) &&
    (!Object.hasOwn(sticker, 'inside_joke') || typeof inside_joke === 'boolean') &&
    (!Object.hasOwn(sticker, 'avoid_tags') || validAvoidTags(avoid_tags));
}

// Transcript checks cover explicit turns. Subtle tone and shared history come from the caller.
const FORMAL_REQUEST = /(?:烦请|恳请|劳烦|麻烦您|请您)(?:.{0,20})(?:确认|核对|审核|签字|签收|签批|批准|查收|回复|处理|提供|提交|安排|协助|补交|过目|移交|发我|发送|转交|查看|验收|指示|帮忙)|(?:^|[，,。\s])请(?:于.{1,22})?(?:提交|签字|签批|查收|审核|签收|确认)(?:.{0,20})(?:文件|附件|审批|收据|合同|报表|材料|报告|款项|申请|截止|收件|收到)/u;
const NO_JOKE = /(?:先|现在|这会儿)?(?:别|不要|不用|不许)(?:再|继续)?(?:玩这(?:个|种)梗|玩梗|接梗|玩笑|逗我|皮了)|(?:笑点|梗|玩笑)(?:就|也)?(?:到这(?:里|儿)|先放一放)|(?:这(?:件事|事|话题)|本次讨论)(?:就|先)?(?:到这(?:里|儿)|告一段落|不展开了)/u;
const SARCASM = /(?:我|这句|那句|这是|那是|前面)(?:刚才|就是|其实|是在|在|是说|说的是|说的|的是|只是){0,4}[，,\s]*(?:反讽|反话|讥讽)|(?:我|你)(?:还)?真是谢谢你(?:了|啊)[。!！…]*$/u;
const PERSONAL_JAB = /(?:笑死(?:我了)?[，,。！!\s]*|哈{2,}[，,。！!\s]*)你(?:这都|居然连|连这都)|(?:拿|把)(?:他|她|当事人|对方|新人|别人)(?:的.{0,14})?(?:开涮|当笑话|取笑|当梗)/u;
const CHANGE_TOPIC = /^(?:顺便|另外|另一个事|插个话|换(?:个)?话题|说个别的|题外话|接下来(?:说|聊))(?:[，,：:\s]|$)|^(?:现在说别的|刚刚那个先放一放|回到正事|回到主题)/u;
const QUOTES = /"[^"\n]*"|'[^'\n]*'|《[^》]*》|〈[^〉]*〉|https?:\/\/\S+/gu;

export function groupVeto(sticker, chain, focus) {
  const toneTarget = contextToneTargetVeto(sticker);
  if (toneTarget) return toneTarget;
  if (chain.some(row => {
    const statement = row.message.replace(QUOTES, ' ').trim();
    return FORMAL_REQUEST.test(statement) || NO_JOKE.test(statement) ||
      SARCASM.test(statement) || PERSONAL_JAB.test(statement);
  })) return 'context_risk';
  if (chain.some(row => row.line > focus && CHANGE_TOPIC.test(row.message))) return 'topic_changed';
  return contextRelationshipVeto(sticker, { defaultUnknown: false });
}
