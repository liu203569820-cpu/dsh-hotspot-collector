// Shared relation, tone, target and intimate-expression boundaries reused by huashu_prepare and huashu_sticker_search.
// Kept in a standalone additive module so legacy sticker-group.js exports remain 100% backward-compatible during partial rollback races.

// Structured intimate gesture & pronoun-variant matcher:
// Covers 亲(你/我/他/她/亲/吻/一口/一下/脸/嘴), 吻(你/我/他/她), 抱(抱/你/我/他/她/一下), 搂(你/我/他/她/抱),
// 摸(摸)头, 靠一会(儿), 贴贴, 蹭蹭, 举高高, 么么哒, 依偎, 老公/老婆/心都化了, non-(热/喜/可)爱你.
// Explicitly avoids false positives on normal words: 亲友, 亲戚, 亲人, 亲自, 亲切, 亲近, 相亲, 母亲, 父亲, 乡亲, 可爱, 喜爱, 热爱, 抱歉, 抱拳.
export const INTIMATE_CONCEPT_RE = /(?:(?<![父母双至远乡相近探定婚血])亲(?:亲|吻|一[口下]|[脸嘴]|(?:了|着|过|一下)?[你我他她])|(?:吻|抱|搂)(?:住|着|了|过|一下)?[你我他她]|么么哒|举高高|拥抱|抱(?:抱|一[下抱])|搂抱|贴贴|蹭蹭|摸摸?头|靠一会儿?|依偎|老公|老婆|心都化了|(?<![热喜可])爱你)/u;
export const hasIntimateExpression = text => typeof text === 'string' && INTIMATE_CONCEPT_RE.test(text);

export const CLOSE_ONLY_AVOID_RE = /(?:不熟|只(?:在|有|适合).{0,8}(?:熟人|亲密|亲近)|亲密默契|熟人小打小闹|亲近的表达|习惯互损的熟人|已在互相开玩笑的熟人)/u;
export const PLAYFUL_ONLY_AVOID_RE = /(?:熟人小打小闹|气氛(?:真的)?轻松再用|开玩笑时|习惯互损|已在互相开玩笑)/u;

export const effectiveRelationship = relationship => relationship ?? 'unknown';

export function contextToneTargetVeto({ tone, target_of_joke } = {}) {
  if (tone === 'serious' || tone === 'sarcastic') return 'context_risk';
  if (target_of_joke === 'other') return 'person_directed_joke';
  return null;
}

export function isAllIntimateRequest(term, concepts) {
  const parts = [];
  if (typeof term === 'string' && term.trim()) parts.push(...term.trim().split(/\s+/u));
  if (Array.isArray(concepts)) {
    for (const c of concepts) if (typeof c === 'string' && c.trim()) parts.push(c.trim());
  }
  return parts.length > 0 && parts.every(p => hasIntimateExpression(p));
}

export function contextRelationshipVeto({ relationship, tone, inside_joke, term, concepts, intent } = {}, { defaultUnknown = true } = {}) {
  const rel = defaultUnknown ? effectiveRelationship(relationship) : relationship;
  if (inside_joke && (rel !== 'close' || tone !== 'playful')) return 'relationship_boundary';
  if (inside_joke && !term) return 'inside_joke_requires_match';
  if (intent === 'hug' && rel && rel !== 'close') return 'relationship_boundary';
  if (rel && rel !== 'close' && isAllIntimateRequest(term, concepts)) return 'relationship_boundary';
  return null;
}

// Unified entry-point boundary check shared by huashu_prepare and huashu_sticker_search:
// omitted relationship ALWAYS defaults to 'unknown' (never inferred as 'close' from group_style='common').
export function contextRelationVeto(ctx = {}) {
  return contextToneTargetVeto(ctx) || contextRelationshipVeto(ctx, { defaultUnknown: true });
}
