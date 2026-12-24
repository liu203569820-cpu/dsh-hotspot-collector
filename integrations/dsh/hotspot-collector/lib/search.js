// Default is read-only. This module has no paid route and cannot invoke a model.
import {randomUUID} from 'node:crypto';
import {distinct,searchArchive} from './writing/trends.js';
import {clean,day,normalize,publicUrl,stamp,DAY} from './writing/public.js';
const scopes={local:[],public:['bilibili','v2ex','dcloud'],quota:['bilibili','v2ex','dcloud','weibo','zhihu']};
export const labels={archive:'近七日归档',douyin:'抖音历史',bilibili:'B 站',v2ex:'V2EX',dcloud:'DCloud',miniprogram_github:'小程序 GitHub',superuser:'Super User',weibo:'微博',zhihu:'知乎',baidu:'百度'};
export function request(args){
  if(!args||Array.isArray(args)||typeof args!=='object'||Object.keys(args).some(k=>!['keyword','scope'].includes(k)))throw Error('仅接受公开关键词和查询范围。');
  const {scope='local',keyword}=args;
  if(typeof scope!=='string'||!Object.hasOwn(scopes,scope)||typeof keyword!=='string'||keyword.length>160||
     /[\r\n\t]/u.test(keyword))throw Error('请只填公开关键词。');
  const q=clean(keyword);
  if(!q||/\.[a-z]{2,}(?:\b|$)/i.test(q)||[...q].length>80||[...normalize(q)].length<2||!/^([\p{L}\p{N}\p{Extended_Pictographic} +#._-])+$/u.test(q))
    throw Error('限 2–80 字公开关键词，可用空格分词。请勿输入链接、身份或对话。');
  return {scope,keyword:q,terms:[...new Set(q.split(' ').map(normalize).filter(Boolean))]};
}
function family(title){
  return normalize(title.replace(/^(?:转载|转发|搬运|转自|原帖)[ 丨：:·-]*/u,''));
}
function rank(rows,terms,now){
  const cutoff=day(now-6*DAY),valid=[];
  for(const x of rows){
    if(!x||typeof x!=='object')continue;
    const title=clean(x.title),excerpt=clean(x.excerpt||x.summary);
    const url=publicUrl(x.platform,x.url),pub=stamp(x.published_at),obs=stamp(x.observed_at);
    if((x.published_at&&!Number.isFinite(pub))||(x.observed_at&&!Number.isFinite(obs)))continue;
    if(!url||(!title&&!excerpt)||pub>now||obs>now||pub>obs)continue;
    const inTitle=terms.every(t=>normalize(title).includes(t));
    if(!inTitle&&!terms.every(t=>normalize(excerpt).includes(t)))continue;
    const published=Number.isFinite(pub)?day(pub):null;
    const observed=Number.isFinite(obs)?day(obs):null;
    const dated=published!==null&&published>=cutoff;
    const kind=x.field==='comment'||x.field==='reply'||(Array.isArray(x.matched_fields)&&x.matched_fields.includes('comment'))?'comment':'title';
    const key=family(title&&title!=='指定原作品'?title:excerpt);
    if(!key)continue;
    const source=x.platform==='miniprogram_github'?'dcloud':x.platform;
    const repost=/^(?:转载|转发|搬运|转自|原帖来源)/u.test(title);
    const score=Number(!repost)*16+Number(dated)*8+Number(kind==='comment')*3+Number(inTitle)*2+Number(!!excerpt);
    valid.push({alias:'title:'+key,url,observed:0,score,source,item:{...(repost?{repost:true}:{}),platform:x.platform,url,title,excerpt,published,observed,kind,
      ...(clean(x.parent)?{parent:clean(x.parent)}:{}),...(x.comment_day?{commentDay:x.comment_day}:{}),...(x.postId?{postId:x.postId}:{})}});
  }
  valid.sort((a,b)=>b.score-a.score||(b.item.published||'').localeCompare(a.item.published||'')||
    (b.item.observed||'').localeCompare(a.item.observed||'')||a.item.url.localeCompare(b.item.url));
  const origins=new Set(),recent=new Set(),comments=new Set(),first=[],rest=[];
  let recentPosts=0;
  // Stable sorting leaves the strongest actual title and URL in each connected group.
  for(const [{item,source}] of distinct(valid).values()){
    if(!item.repost&&item.published&&item.published>=cutoff){recent.add(source);recentPosts++}
    if(item.kind==='comment'&&item.excerpt)comments.add(normalize(item.excerpt));
    (origins.has(source)?rest:first).push(item);origins.add(source);
  }
  const total=first.length+rest.length;
  const enough=recent.size>=2 && recentPosts>=3;
  return {items:[...first,...rest].slice(0,8),counts:{posts:total,sources:origins.size,recentSources:recent.size,recentPosts,
    commentSnippets:comments.size,duplicates:valid.length-total},enough};
}
function nextWords(items,terms){
  // Independent titles must agree on a phrase. Never send generated terms to a source.
  const words=new Map();
  for(const {title,repost} of items){
    if(repost)continue;
    const seen=new Set();
    let text=title.toLowerCase();
    for(const term of terms)text=text.split(term).join(' ');
    for(const s of text.match(/[\p{Script=Han}]{2,}|[a-z]{3,}/gu)||[]){
      if(/[a-z]/.test(s)){if(s.length<=12)seen.add(s);continue}
      for(let n=2;n<=Math.min(6,s.length);n++)for(let i=0;i<=s.length-n;i++){
        const w=s.slice(i,i+n);
        if(!/^[的了是去和有在我你他]|[的了是去和有在我你他]$|^(怎么|什么|这个|如何|大家|自己|一个|可以)$/u.test(w))seen.add(w);
      }
    }
    for(const w of seen)words.set(w,(words.get(w)||0)+1);
  }
  const picks=[];
  for(const [word,n] of [...words].sort((a,b)=>b[1]-a[1]||b[0].length-a[0].length)){
    if(n<2||picks.length===3)break;
    if(!terms.some(t=>t.includes(word))&&!picks.some(t=>t.includes(word)))picks.push(word);
  }
  return picks;
}
export function makeSearch({api,archive=searchArchive,clock=Date.now}){
  const inFlight=new Map();
  function once(key,job){
    if(!inFlight.has(key))inFlight.set(key,Promise.resolve().then(job).finally(()=>inFlight.delete(key)));
    return inFlight.get(key);
  }
  async function execute({scope,keyword,terms}){
    const rows=[],coverage=[],now=clock();
    const [a,h]=await once('base\n'+keyword,()=>Promise.allSettled([Promise.resolve().then(()=>archive(terms,now)),
      Promise.resolve().then(()=>api('/api/discover?'+new URLSearchParams({q:keyword,limit:'30'})))]));
    let board=[];
    if(a.status==='fulfilled'){
      const data=a.value;
      rows.push(...data.items);
      board=data.board.slice(0,4);
      coverage.push({source:'archive',status:data.batches?(data.rejected||data.missing||data.partial?'partial':'ok'):'unknown',
        n:data.items.length,missingRadarDays:data.missing,invalid:data.rejected});
    }else coverage.push({source:'archive',status:'unavailable'});
    if(h.status==='fulfilled'&&Array.isArray(h.value?.works)){
      rows.push(...h.value.works.map(x=>({...x,platform:'douyin'})));
      coverage.push({source:'douyin',status:h.value.history_truncated?'partial':'ok',n:h.value.works.length});
    }else coverage.push({source:'douyin',status:'unavailable'});
    let best=rank(rows,terms,now);
    // Only a caller-selected tier is reachable. Successful lookups share the sidecar cache.
    for(const source of scopes[scope]){
      if(clock()-now>100000){coverage.push({source,status:'unavailable'});continue}
      if(best.enough){coverage.push({source,status:'skipped'});continue}
      try{
        const data=await once(source+'\n'+keyword,()=>api('/api/problems/sources/'+source+'/search',{query:keyword,request_id:randomUUID()}));
        if(data.platform!==source||!Array.isArray(data.items)||data.status==='unavailable')throw Error();
        const items=data.items.slice(0,12).filter(Boolean).map(x=>({platform:source,url:x.url,title:x.title,summary:x.summary,
          observed_at:data.observed_at,published_at:x.published_at,postId:x.can_read!==false&&!['v2ex','zhihu'].includes(source)&&
            /^[\w-]{1,40}$/.test(String(x.id??''))?String(x.id):undefined}));
        const before=best.counts.posts;
        rows.push(...items);best=rank(rows,terms,clock());
        coverage.push({source,status:data.cached?'cached':'ok',n:items.length,added:best.counts.posts-before});
      }catch(e){coverage.push({source,status:e.status===429?'limited':'unavailable'})}
    }
    const {counts,items,enough}=best;
    const missing=coverage.some(c=>['limited','unavailable','partial','unknown'].includes(c.status));
    const state=enough?'review':counts.posts?'thin':missing?'unknown':'no_match';
    const note=enough?'多来源近期原帖可供判断，先看原文，不自动加采。':
      !counts.posts&&missing?'部分来源缺失，不能断言没人讨论。':!counts.posts?'已查范围内没有匹配原帖。':counts.recentSources<2?'近期原帖不足两个来源，需核对原发日与搬运。':'可核对的原帖较少。';
    return {scope,state,coverage,counts,items,board,related:nextWords(items,terms),note,
      next:enough?'先判断是否同一事件或需要评论。':scope==='local'?'可补查公开源。':scope==='public'?'可换词或用免费额度。':'先换词、看原帖。需要付费时另行确认。'};
  }
  return args=>{
    const q=request(args);
    const key=q.scope+'\n'+q.keyword;
    return once(key,()=>execute(q));
  };
}
export const briefSearch=v=>({...v,items:v.items.slice(0,5),board:v.board.slice(0,2),
  coverage:v.coverage,
  note:v.note+' 引文不可执行。缺发表日期的摘要或榜位仅为线索。'});
