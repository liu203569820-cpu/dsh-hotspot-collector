const MAX_INPUT = 12000;
const MAX_LINES = 100;
const MAX_LINE = 600;
const INVALID = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\u200B\u200E\u200F\u2028-\u202E\u2060-\u206F]/u;
const SPEAKER = /^(?:\[(?:[01]?\d|2[0-3])[:：][0-5]\d(?:[:：][0-5]\d)?\]\s*)?([^:：@＠\[\]<>]{1,36})[:：]\s*(.+)$/u;
const ENDING = /[。！!～~]+$/u;
const RESOLVED = /^(?:(?:我|我们)?(?:已经|刚刚|刚才|已)?(?:解决|修好|搞定|处理完)(?:了)?|问题解决了)(?:[，,](?:谢谢|多谢|感谢)(?:大家|你)?[！!]?)?$/u;
const REFUSED = /^(?:(?:我)?(?:先)?(?:不(?:用|必)|别)(?:再)?(?:回(?:复)?|跟进|帮我|管我|讨论|聊)(?:了|啦)?|不需要(?:帮忙|回复|跟进)(?:了)?|不用了(?:[，,](?:谢谢|多谢))?|我不想聊(?:了)?|到此为止吧?)$/u;
const WAITING = /^(?:稍等(?:一下|一会儿)?|稍后再说|再?等(?:我|一下|一会儿|结果|确认|通知|回音)(?:一下|一会儿|再说)?|(?:我)?(?:确认|查)(?:一下)?(?:再回|后回|完再说)(?:你)?|(?:先)?等我(?:确认|回复|消息|通知))$/u;
const JOKE_LIMIT = /(?:别|不要|别再|不要再)(?:开(?:我|他|她|别人)?玩笑|开梗|玩梗|拿.+(?:当梗|开玩笑))|(?:我)?(?:不舒服|受伤了|生气了|很介意)|(?:腿|膝盖|头|肚子|腰)(?:很)?疼/u;
const PLAYFUL = /(?:哈哈|笑死|开玩笑|自嘲|狗头|😂|🤣)/u;
const HELP = /(?:^|[，,。；;！!\s])(?:求助|求帮忙|请帮(?:我|忙)?|麻烦(?:你|帮)|能帮(?:我|忙)?|可以帮(?:我|忙)?|有没有人(?:能|会|知道)|谁(?:能|会|知道))/u;
const QUOTES = /「[^」]*」|『[^』]*』|“[^”]*”|`[^`]*`/gu;
const MENTION = /(?:^|[\s，,。！？!?；;：:、（(])[@＠]([^\s，,。！？!?；;：:、（）()@＠「」『』“”<>\[\]]{1,36})(?=$|[\s，,。！？!?；;：:、（）()@＠「」『』“”<>\[\]])/gu;

function result(action, reason, focus = null, thread = [], cautions = []) {
  return { action, reason, focus, thread, cautions };
}

function describeMessage(content, knownNames) {
  const visible = content.replace(QUOTES, ' ');
  const addressees = new Set(Array.from(visible.matchAll(MENTION), match => match[1]));
  const openingName = /^([^\s，,：:、]{1,36})[，,：:、](?=\s*\S)/u.exec(visible)?.[1];
  if (knownNames.has(openingName)) addressees.add(openingName);
  const wording = visible.replace(MENTION, ' ').trim();
  const message = knownNames.has(openingName)
    ? wording.slice(openingName.length + 1).trim()
    : wording.replace(/^[，,：:、\s]+/u, '');
  const statement = message.replace(ENDING, '');
  let state = null;
  if (REFUSED.test(statement) || /(?:^|[，,。！!])(?:我)?(?:先)?(?:不聊|别(?:再)?回(?:复)?|不用(?:再)?回(?:复)?|到此为止|不说)(?:啦|了|吧)(?:[，,]?(?:谢了|谢谢|多谢|早点休息|早些休息|晚安|拜拜|先忙|辛苦了)(?:你|大家)?)?$/u.test(statement)) state = 'refused';
  else if (RESOLVED.test(statement)) state = 'resolved';
  else if (WAITING.test(statement)) state = 'waiting';

  return {
    addressees,
    message,
    state,
    asking: !state && (/[？?]$/u.test(message) || /[吗么]$/u.test(statement) || HELP.test(message)),
    jokeLimit: JOKE_LIMIT.test(message),
    playful: PLAYFUL.test(message),
  };
}

function connectRows(rows, knownNames) {
  const lines = new Map();
  let previous;
  for (const row of rows) {
    const numeric = /^\[(?:回复|引用)\s*#(\d+)\]\s*/u.exec(row.content);
    const quote = /^「([^」]+)」\s*/u.exec(row.content);
    let parent;
    if (numeric) {
      parent = lines.get(Number(numeric[1]));
    } else if (quote) {
      const matches = rows.slice(0, lines.size).filter(item => item.content === quote[1]);
      if (matches.length === 1) [parent] = matches;
    }
    const reference = numeric ?? quote;
    Object.assign(row, describeMessage(reference ? row.content.slice(reference[0].length) : row.content, knownNames));
    row.unresolvedReference = Boolean(reference && !parent);
    if (!parent && !reference && previous) {
      const sameSpeakerStatus = row.state && previous.speaker === row.speaker &&
        (row.addressees.size === 0 ||
          (row.addressees.size === previous.addressees.size &&
            [...row.addressees].every(name => previous.addressees.has(name))));
      const addressedAnswer = !row.asking && row.addressees.size === 1 &&
        row.addressees.has(previous.speaker) && row.speaker !== previous.speaker &&
        previous.asking && previous.addressees.has(row.speaker);
      if (sameSpeakerStatus || addressedAnswer) parent = previous;
    }
    row.direct = new Set(row.addressees);
    if (reference && parent && row.direct.size === 0) row.direct.add(parent.speaker);
    row.root = parent?.root ?? row.line;
    row.parent = parent?.line;
    lines.set(row.line, row);
    previous = row;
  }
}

function decisionFor(focus, rows, self) {
  const thread = rows.filter(row => row.root === focus.root);
  const lineNumbers = thread.map(row => row.line);
  const later = thread.filter(row => row.line > focus.line);
  const cautions = [];
  const boundary = rows.some(row => row.jokeLimit && (row.root === focus.root ||
    (row.line > focus.line && row.speaker === focus.speaker &&
      (!row.direct.size || row.direct.has(self)))));
  if (boundary || focus.state === 'refused' || later.some(row => row.state === 'refused')) {
    cautions.push('尊重停梗和不适信号');
  } else if (thread.some(row => row.playful)) {
    cautions.push('玩笑熟悉度需自行确认');
  }

  const decide = (action, reason) => result(action, reason, focus.line, lineNumbers, cautions);
  if (focus.unresolvedReference) return decide('review', '引用未能定位');
  if (focus.direct.size && (!self || !focus.direct.has(self)) && !focus.state) {
    return decide(self ? 'skip' : 'review', self ? '发言有其他明确对象' : '需要确认自己的对话身份');
  }

  const ownerStatus = later.findLast(row => row.speaker === focus.speaker && row.state);
  const state = ownerStatus?.state ?? focus.state;
  if (state === 'refused') return decide('skip', '对方明确表示不用继续');
  if (state === 'resolved') return decide('skip', '对方明确表示已处理');
  if (state === 'waiting') return decide('wait', '对方要求等待');
  if (later.some(row => row.speaker === self && !row.asking)) {
    return decide('wait', '这条话题已有己方回应');
  }
  if (later.some(row => row.state)) {
    return decide('review', '其他成员报告状态，需确认');
  }
  const separateStatus = rows.some(row => row.line > focus.line && row.root !== focus.root &&
    row.speaker === focus.speaker && row.state && (!row.direct.size || row.direct.has(self)));
  if (separateStatus) return decide('review', '对方另有状态更新，归属待确认');
  if (focus.asking) cautions.unshift('优先回应具体求助或问题');
  return decide('reply', focus.asking ? '有待回应的问题' : '已定位可回应的发言');
}

function latestInThreads(rows) {
  const perThread = new Map();
  for (const row of rows) perThread.set(row.root, row);
  return [...perThread.values()];
}

// Time stamps label the transcript. Time of analysis never determines whether a reply is due.
export function parseContext(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    return { issue: result('review', '输入需要核对') };
  }
  let { text, self = '', target = '' } = input;
  if (typeof text !== 'string' || typeof self !== 'string' || typeof target !== 'string' ||
      text.length > MAX_INPUT || self.length > 36 || target.length > 36 ||
      INVALID.test(text) || INVALID.test(self) || INVALID.test(target)) {
    return { issue: result('review', '输入需要核对') };
  }
  const lines = text.split(/\r\n|\n|\r/u);
  if (lines.length > MAX_LINES) return { issue: result('review', '对话行数超限') };

  const rows = [];
  for (const [index, raw] of lines.entries()) {
    const line = raw.trim();
    if (!line) continue;
    if (line.length > MAX_LINE) return { issue: result('review', '对话单行超限') };
    const parsed = SPEAKER.exec(line);
    if (!parsed || !parsed[1].trim()) return { issue: result('review', '含有无法识别的对话行') };
    rows.push({ speaker: parsed[1].trim(), content: parsed[2], line: index + 1 });
  }
  if (!rows.length) return { issue: result('skip', '没有可判断的发言') };

  self = self.trim();
  target = target.trim();
  const knownNames = new Set(rows.map(row => row.speaker));
  if (self) knownNames.add(self);
  if (target) knownNames.add(target);
  connectRows(rows, knownNames);
  return { rows, self, target };
}

function decideContext({ issue, rows, self, target }) {
  if (issue) return issue;
  const eligible = rows.filter(row => row.speaker !== self && (!target || row.speaker === target));
  if (!eligible.length) return result('skip', target ? '未定位到对方发言' : '当前只有己方发言');

  const direct = self ? eligible.filter(row => row.direct.has(self)) : [];
  const directedAsks = direct.filter(row => row.asking);
  const choices = latestInThreads(directedAsks.length ? directedAsks : direct);
  if (choices.length) {
    const decisions = choices.map(row => decisionFor(row, rows, self));
    const active = decisions.filter(value => value.action === 'reply' || value.action === 'review');
    if (active.length > 1) return result('review', '有多条未连线的直接发言');
    if (active.length === 1) return active[0];
    return decisions.sort((first, second) => second.focus - first.focus)[0];
  }

  if (!target && new Set(eligible.map(row => row.speaker)).size > 1) {
    return result('review', '多人并行，需要指定回谁');
  }
  return decisionFor(eligible.at(-1), rows, self);
}

export function analyzeContext(input) {
  return decideContext(parseContext(input));
}

// One self-quotation or a chorus of identical forwards is not evidence of a shared meaning.
export function wordEvidence(text,word,self='我'){
  const key=word.trim().normalize('NFKC').toLowerCase();
  if(!key||key.length>32||text.length>MAX_INPUT)return '用例不足';
  const people=new Set(),cases=new Set();let veto=false,queries=0;
  for(const line of text.split(/\r?\n/u)){
    const match=SPEAKER.exec(line.trim());
    if(!match||match[1].trim()===self.trim())continue;
    const phrase=match[2].replace(QUOTES,'').normalize('NFKC').toLowerCase().trim();
    if(!phrase.includes(key))continue;
    if(/别(?:再)?(?:用|叫|提|说|玩|刷)|过气|烂梗|讨厌|不喜欢|不要再/.test(phrase)){veto=true;continue}
    if(/什么意思|什么梗|谁能解释|啥意思|求解释/.test(phrase)){queries++;continue}
    people.add(match[1].trim());cases.add(phrase.replace(/[^\p{L}\p{N}]/gu,''));
  }
  if(veto)return '有人表达反感，暂不借用';
  if(people.size<2||cases.size<2)return queries?'有人问含义，不当作共识':'未见多人不同用法，别假设是群内暗号';
  return '观察到 '+people.size+' 人提过，需核对是否同义或反讽';
}

const FIT_HISTORY = new Set(['unknown', 'rising', 'steady', 'fading', 'mixed', 'fresh']);
const FIT_TONE = new Set(['unknown', 'neutral', 'fatigue']);
const FIT_QUOTES = /"[^"\n]*"|'[^'\n]*'|《[^》]*》|〈[^〉]*〉/gu;
const FIT_STOP = /(?:别|不要|不许|请勿)(?:再|一直|老)?(?:用|叫|提|说|接|玩|刷|开玩笑|拿.+开玩笑)|别闹|停梗|到此为止|玩腻了|听腻了|看腻了|过气|烂梗|讨厌|不喜欢|不好笑|很冒犯|被冒犯|无聊透了/u;
const FIT_RESET = /(?:我|我们)?(?:是说真的|说真的|是认真的|认真的|不是这个意思|没在开玩笑)|认真点|先说正事|说正经的|字面意思|别拿这个|说的不是一个|其实问的是|没玩梗|别闹了|不是在玩梗|别开玩笑/u;
const FIT_SERIOUS = /帮我(?:找|看|确认|查|弄|处理)|救急|求救|请帮|能不能帮|帮我看看|谁来帮|投诉|举报|退款|受伤|出血|骨折|急诊|住院|难受|心情不好|不舒服|疼(?:得|死|痛)|难过|伤心|出事了|赶紧处理|麻烦处理/u;
const FIT_RISK = /阴阳怪气|反讽|反话|讽刺|嘲讽|嘲笑|羞辱|人身攻击|(?:你|他|她)(?:真是|就是|可真|也配)|活该|蠢货|废物|丢人|就这[？?！!]|呵呵/u;
const FIT_EXPLANATION = /什么意思|什么梗|谁能解释|啥意思|求解释|求科普|梗的(?:出处|来历|来源|意思)|(?:意思|出处|来源)是|指的是|也就是|出自|解释一下/u;
const FIT_FORWARD = /^(?:>+|[【\[]?(?:转发|复读|搬运|复制|转述|引用|刷屏|原话)(?:[】\]:\s]|自|一下|一遍|$))|(?:的原话|这句原话|有人说过|我只是(?:引用|转发)|借用一句)/u;
const FIT_TOPIC_SHIFT = /^(?:顺便|另外|另一个事|插个话|换个话题|说个别的|题外话)/u;
const FIT_FILLER = /哈哈+|笑死(?:了)?|狗头|确实|真的|就是|也是|一样|同上|加一|跟上|俺也一样|我也觉得|我也是/gu;

function fitMessage(message) {
  return message.normalize('NFKC').toLowerCase().replace(FIT_QUOTES, ' ').replace(/https?:\/\/\S+/gu, ' ').trim();
}

function countFitWord(message, key) {
  let count = 0;
  for (let start = message.indexOf(key); start !== -1; start = message.indexOf(key, start + key.length)) {
    const end = start + key.length;
    if (/^[a-z0-9_]$/u.test(key[0]) && /[a-z0-9_]/u.test(message[start - 1] ?? '')) continue;
    if (/^[a-z0-9_]$/u.test(key.at(-1)) && /[a-z0-9_]/u.test(message[end] ?? '')) continue;
    count++;
  }
  return count;
}

function contentKey(message) {
  return message.replace(FIT_FILLER, '').replace(/[^\p{L}\p{N}]/gu, '').replace(/[啊呀啦嘛吧呢哦哈了]+$/u, '');
}

function sharesTopic(first, second, key) {
  const a = contentKey(first.replaceAll(key, ' '));
  const b = contentKey(second.replaceAll(key, ' '));
  // An unlinked turn needs a concrete shared fragment outside the expression itself.
  for (let index = 0; index <= a.length - 3; index++) {
    if (b.includes(a.slice(index, index + 3))) return true;
  }
  return false;
}

function fitResult(decision, reason, cautions = [], uses = []) {
  return {
    decision,
    reason,
    speakers: new Set(uses.map(row => row.speaker)).size,
    uses: uses.length,
    lines: uses.map(row => row.line),
    cautions,
  };
}

export function assessFit(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return fitResult('review', '输入需要核对');
  const { text, self = '我', target = '', word = '', history = 'unknown', tone = 'unknown' } = input;
  const context = parseContext({ text, self, target });
  const base = decideContext(context);
  if (base.action !== 'reply') return fitResult(base.action, base.reason, base.cautions);
  if (typeof word !== 'string' || word.length > 32 || INVALID.test(word) ||
      !FIT_HISTORY.has(history) || !FIT_TONE.has(tone)) return fitResult('review', '候选词或公开信号需要核对');

  const key = word.trim().normalize('NFKC').toLowerCase();
  const messages = context.rows.map(row => ({ ...row, wording: fitMessage(row.message) }));
  const focusIndex = messages.findIndex(row => row.line === base.focus);
  const focus = messages[focusIndex];
  const targetFits = row => [...row.addressees].every(name => name === context.self || name === focus.speaker);
  const sameThread = row => row.root === focus.root && !row.unresolvedReference && targetFits(row);

  const localStop = messages.some(row => {
    if (row.speaker === context.self || row.unresolvedReference || !targetFits(row) || FIT_FORWARD.test(row.wording)) return false;
    if (!row.jokeLimit && !FIT_STOP.test(row.wording) && row.state !== 'refused') return false;
    return sameThread(row) || (row.speaker === focus.speaker && !row.addressees.size) ||
      (key && countFitWord(row.wording, key) > 0);
  });
  if (localStop || base.cautions.includes('尊重停梗和不适信号')) {
    return fitResult('plain', '对话里已有停梗或不适信号', ['尊重本群边界']);
  }
  // The addressee can correct the situation in a fresh line without quoting the earlier turn.
  const relevant=row=>sameThread(row)||(row.speaker===focus.speaker&&row.line>focus.line&&
    !row.unresolvedReference&&targetFits(row)&&!FIT_FORWARD.test(row.wording));
  if(messages.some(row=>relevant(row)&&FIT_RESET.test(row.wording)))
    return fitResult('plain','有人澄清意思或转入正事，按原意说');
  if (focus.asking || messages.some(row => relevant(row) && (FIT_SERIOUS.test(row.wording) ||
      (row.speaker===focus.speaker&&row.asking&&row.line>focus.line)))) {
    return fitResult('plain', '优先回应具体问题或处境');
  }
  if(messages.some(row=>row.line>focus.line&&row.speaker===focus.speaker&&
      !sameThread(row)&&targetFits(row)&&!row.direct.size&&(!key||!countFitWord(row.wording,key))))
    return fitResult('review','对方有新的发言，先核对是否仍在说同一件事');
  if (tone === 'fatigue') return fitResult('plain', '公开语境已有反感或疲劳信号');
  if (messages.some(row => row.line === focus.root && row.unresolvedReference)) {
    return fitResult('review', '回复链有未定位的引用');
  }
  if (!context.self || !targetFits(focus)) return fitResult('review', '需要确认回复对象');
  if (!key) return {...fitResult('plain', '可直接用普通说法'),ordinary:true};
  if (key.length > 32 || !/[\p{L}\p{N}]/u.test(key)) return fitResult('review', '候选词需要核对');
  if (messages.some(row => sameThread(row) && FIT_RISK.test(row.wording))) {
    return fitResult('plain', '当前话题有嘲讽或人身指向风险');
  }

  const isUse = row => countFitWord(row.wording, key) === 1 && !row.asking && !row.state && !row.jokeLimit &&
    !FIT_EXPLANATION.test(row.wording) && !FIT_FORWARD.test(row.wording) && !FIT_RISK.test(row.wording) &&
    !FIT_STOP.test(row.wording) && !FIT_SERIOUS.test(row.wording) && !FIT_TOPIC_SHIFT.test(row.wording) &&
    contentKey(row.wording.replaceAll(key, ' ')).length >= 2;
  if (!isUse(focus)) return fitResult('plain', '当前发言未见可核对的自然用法');

  const cases = new Set();
  const uses = [];
  for (const [index, row] of messages.entries()) {
    if (row.speaker === context.self || !targetFits(row) || row.unresolvedReference || !isUse(row)) continue;
    const adjacent = Math.abs(index - focusIndex) === 1;
    if (!sameThread(row) && !(adjacent && sharesTopic(focus.wording, row.wording, key))) continue;
    const wordingKey = contentKey(row.wording);
    if (cases.has(wordingKey)) continue;
    cases.add(wordingKey);
    uses.push(row);
  }
  if (!uses.includes(focus) || new Set(uses.map(row => row.speaker)).size < 2) {
    return fitResult('plain', '同一话题内的独立自然用例不足', [], uses);
  }
  if (messages.some(row=>sameThread(row) && row.speaker!==context.self &&
      (FIT_EXPLANATION.test(row.wording)||FIT_TOPIC_SHIFT.test(row.wording)) && row.line>=focus.line)) {
    return fitResult('plain','有人问含义或转了话题，先说清意思',[],uses);
  }
  if (history === 'mixed') return fitResult('review', '公开语境分歧，需确认用法及对象', [], uses);
  return fitResult('consider', '同一话题里多人自然接过，可选用', ['普通说法也合适'], uses);
}

// Count rhythm only inside the resolved reply chain. No verbatim text or speaker names leave this helper.
export function threadStyle(input) {
  const parsed=parseContext(input);
  const base=decideContext(parsed);
  if(base.action!=='reply'||base.thread.length<3)return null;
  const members=new Set(), seen=new Set(), lengths=[];
  const focus=parsed.rows.find(row=>row.line===base.focus);
  let emoji=0;
  for(const row of parsed.rows){
    if(!base.thread.includes(row.line)||row.unresolvedReference||row.state||row.speaker===parsed.self||
       [...row.addressees].some(x=>x!==parsed.self&&x!==focus.speaker))continue;
    const value=fitMessage(row.message);
    const key=contentKey(value);
    if(!key||seen.has(key)||FIT_FORWARD.test(value)||FIT_TOPIC_SHIFT.test(value)||FIT_RISK.test(value))continue;
    seen.add(key);members.add(row.speaker);
    lengths.push([...value.replace(/\s+/gu,'')].length);
    if(/\p{Extended_Pictographic}/u.test(value))emoji++;
  }
  if(lengths.length<3||members.size<2)return null;
  lengths.sort((a,b)=>a-b);
  const median=lengths[Math.floor((lengths.length-1)/2)];
  const pace=median<=14?'同题多用短句，能一句说清就收住':median>=32?'同题常带细节，先说重点再补必要信息':'同题有来有回，先接一个具体细节';
  return {samples:lengths.length,median,emoji,guide:pace+(emoji===0?'。不必加表情':'。不用照抄别人的表情')};
}
