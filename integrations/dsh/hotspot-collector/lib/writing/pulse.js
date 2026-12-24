// A directional signal within the sampled feed. Count posts with dated comments, not mentions.
import {DAY,day,normalize} from './public.js';
const WIDTH=2*DAY, MIN=6;
const names={unknown:'证据不足',fresh:'样本内新起',rising:'使用增多',steady:'持续使用',fading:'使用减少',mixed:'信号分歧'};
const reject=/别(?:再)?(?:刷|玩|用|发|提|叫)|不要(?:再)?(?:刷|玩|用|发|提|叫)|能不能别|过气|玩烂|烂梗|尴尬|刷屏|看腻|听腻|玩腻|烦死|早就不流行|不好笑|没意思|别发|适可而止/;
const explain=/什么梗|啥梗|什么意思|啥意思|求解释|出处|意思是|指的是|来源于|怎么来的|谁能解释|科普一下|这个梗是|梗的由来|梗是怎么|是什么[？?]?$|怎么又火|为什么火/;
const quotes=/「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"|《[^》]*》|‘[^’]*’/gu;
const isRepost=/^(?:转载|转发|转自|原帖来源|搬运|复读|复制粘贴|转述)/;
export function stance(text){
  if(/(?:并不|没觉得|并没有|不是|一点也不|哪里)(?:讨厌|尴尬|过气|烦|看腻|不好笑)/.test(text))return '含义待核对';
  if(reject.test(text))return '反感线索';
  return explain.test(text)?'询问或解释':'待看语境';
}
function contains(text,term){
  if(/^[a-z0-9]+$/.test(term))return text.normalize('NFKC').toLowerCase().split(/[^a-z0-9]+/).includes(term);
  return normalize(text).includes(term);
}
export function classify(text,term){
  if(!term||!contains(text,term))return 'other';
  const outside=text.replace(quotes,' ');
  const label=stance(outside);
  if(label==='反感线索')return 'negative';
  if(label==='询问或解释')return 'explanation';
  if(label==='含义待核对'||normalize(outside).includes(term.repeat(2))||isRepost.test(text)||!contains(outside,term)||
     /(?:有人说|都在说|大家都在刷|热搜|上榜|梗盘点|梗合集)/.test(text))return 'quoted';
  return 'use';
}
function windowRow(){
  return {posts:new Set(),uses:new Set(),useRounds:new Set(),negative:new Set(),explanation:new Set(),halves:new Set(),rounds:new Set()};
}
function count(row){
  const {posts,uses,negative,explanation,halves,rounds}=row;
  return {posts:posts.size,uses:uses.size,negative:negative.size,explanation:explanation.size,
    rounds:rounds.size,useRounds:row.useRounds.size,covered:posts.size>=MIN&&halves.size===2&&rounds.size>=2};
}
function direction(periods){
  const sizes=periods.map(p=>p.posts);
  if(!periods.every(p=>p.covered)||Math.max(...sizes)>Math.min(...sizes)*2.5)return 'unknown';
  const [old,prev,last]=periods.map(p=>p.uses/p.posts);
  const [a,b,c]=periods.map(p=>p.uses);
  if(c>=3&&periods[2].useRounds>=2&&last-prev>=.2-1e-9&&last>=prev*1.6&&last>old){
    if(a===0&&b===0)return 'fresh';
    return 'rising';
  }
  if(a>=3&&periods[0].useRounds>=2&&b>=2&&old>prev&&prev>last&&old-last>=.25&&old>=last*2)return 'fading';
  if(Math.min(a,b,c)>=2&&Math.max(old,prev,last)-Math.min(old,prev,last)<=.15)return 'steady';
  if([a,b,c].filter(n=>n>=2).length>=2&&Math.max(a,b,c)>=3)return 'mixed';
  return 'unknown';
}
function merge(directions,earlier){
  const values=new Set(directions.filter(v=>v!=='unknown'));
  if(!values.size)return 'unknown';
  if(values.has('fresh')&&(earlier||values.has('rising'))){values.delete('fresh');values.add('rising')}
  return values.size===1?[...values][0]:'mixed';
}
// Inputs have passed archive, URL, observation and publication checks in trends.js.
export function assessPulse(groups,term,now,{days=7,invalid=0}={}){
  const index=t=>Math.floor((now-t)/WIDTH);
  const feeds=new Map(),events=[],seen=new Set(),recent=windowRow(),oldTerms=new Set();
  const ignored={undated:0,late:0,duplicate:0,quoted:0};
  for(const [id,group] of groups){
    const titles=group.map(r=>normalize(r.lines[0].text.replace(/^(?:搬运|转发|转载|转自|原帖)[：:丨· -]*/u,''))).filter(Boolean);
    const key=titles.sort()[0]||id;
    for(const row of group){
      const feed=(row.board?'board':row.mode||'daily')+'/'+row.platform;
      if(!feeds.has(feed))feeds.set(feed,[windowRow(),windowRow(),windowRow()]);
      if(isRepost.test(row.lines[0].text))continue;
      for(const line of row.lines.slice(1)){
        const {text,time}=line;
        if(time>row.observed||row.observed>now)continue;
        const kind=classify(text,term);
        if(!Number.isFinite(time)){if(kind!=='other')ignored.undated++;continue}
        if(kind==='use'&&index(time)>0)oldTerms.add(key);
        if(index(time)>=3||index(time)!==index(row.observed)){
          if(kind!=='other')ignored.late++;
          continue;
        }
        events.push({feed,key,kind,row,line});
      }
    }
  }
  // Attribute an identical comment to its earliest supported occurrence, even across feeds.
  events.sort((a,b)=>a.line.time-b.line.time||a.row.observed-b.row.observed||a.row.url.localeCompare(b.row.url)||a.feed.localeCompare(b.feed));
  const evidence=[],evidenceKeys=new Set();
  for(const {feed,key,kind,row,line} of events){
    const normalized=normalize(line.text);
    if(!normalized||seen.has(normalized)){if(kind!=='other')ignored.duplicate++;continue}
    seen.add(normalized);
    const i=index(line.time);
    const bucket=feeds.get(feed)[2-i];
    for(const w of i===0?[bucket,recent]:[bucket]){
      w.posts.add(key);
      w.rounds.add(row.round??row.observed);
      w.halves.add(Math.floor((now-row.observed)/DAY)%2);
      if(kind==='use'){w.uses.add(key);w.useRounds.add(row.round??row.observed)}
      if(kind==='negative'||kind==='explanation')w[kind].add(key);
    }
    if(kind==='quoted')ignored.quoted++;
    if(!['use','negative','explanation'].includes(kind)||evidenceKeys.has(kind+':'+key+':'+i))continue;
    evidenceKeys.add(kind+':'+key+':'+i);
    evidence.push({platform:row.platform,url:row.url,kind,period:2-i,date:day(line.time),
      text:line.text,...(line.parent?{parent:line.parent}:{})});
  }
  const sources=[];
  for(const [feed,bins] of feeds){
    const periods=bins.map(count);
    if(!periods.some(p=>p.posts))continue;
    const history=direction(periods);
    sources.push({feed,periods,history});
  }
  const ready=days===7&&invalid===0;
  const history=ready?merge(sources.map(s=>s.history),oldTerms.size>0):'unknown';
  const tone=recent.negative.size>=2?'fatigue':recent.uses.size?'neutral':'unknown';
  const maxCovered=Math.max(0,...sources.map(s=>s.periods.filter(p=>p.covered).length));
  const note=!ready?(invalid?'存在无法核实的归档，暂停方向判断。':'核对升降需要选择近 7 天。'):
    history==='unknown'?(maxCovered<3?'同一来源有 '+maxCovered+'/3 个时段达到采样要求。无法判断刚火或过气。':'样本量差异太大或独立用例太少，暂时看不出升降。'):
    history==='mixed'?'不同来源或时间段不一致，先看原帖。':
    history==='fresh'?'前两段未见同样用法，最近一段出现。不能推断全网首发。':
    history==='fading'?'同源样本的使用占比连续降低。群里是否还在用要单独看。':
    '仅反映本机可比样本，未验证语义、反讽或独立作者。';
  const caution=tone==='fatigue'?'近期多帖有反感线索，先不用。':recent.negative.size?'近期有反感线索，先看对象。':
    recent.explanation.size?'问出处或解释不算自然使用。':'标题和榜位不参与使用率。';
  // Show recent counterexamples ahead of popular examples. Do not return author metadata.
  evidence.reverse();
  const picks=[];
  for(const kind of ['negative','use','explanation']){
    const hit=evidence.find(e=>e.period===2&&e.kind===kind);
    if(hit)picks.push(hit);
  }
  for(const e of evidence)if(picks.length<4&&!picks.includes(e))picks.push(e);
  return {history,tone,label:names[history],note,caution,asOf:new Date(now).toISOString(),hours:48,
    recent:count(recent),ignored,sources:sources.sort((a,b)=>a.feed.localeCompare(b.feed)),evidence:picks};
}
