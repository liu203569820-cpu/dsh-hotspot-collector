// Only explicit refresh can reach public endpoints. No account, agent, search term or chat data.
import {join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {mkdir,readdir,readFile,realpath,stat,rename,open,unlink} from 'node:fs/promises';
import {day,stamp,clean,publicUrl,DAY} from './public.js';
export const cultureRoot=fileURLToPath(new URL('../../../../../outputs/hotspot-culture',import.meta.url));
const MINUTE=60000, SLOT=120*MINUTE, MIN_REFRESH_GAP=15*MINUTE, REVISIT_AFTER=3*SLOT;
const slot=ms=>Math.floor(ms/SLOT);
const slotFile=(dir,n)=>resolve(dir,String(n)+'.json');
const iso=ms=>new Date(ms).toISOString();
const feeds={
  bilibili:'https://api.bilibili.com/x/web-interface/popular?pn=1&ps=20',
  baidu:'https://top.baidu.com/board?tab=realtime',
  v2ex:'https://www.v2ex.com/api/topics/hot.json'
};
async function request(url){
  const res=await fetch(url,{redirect:'error',credentials:'omit',signal:AbortSignal.timeout(5500)});
  if(!res.ok)throw Error('unavailable');
  const chunks=[];let size=0;
  for await(const block of res.body){
    size+=block.length;
    if(size>2_000_000)throw Error('large');
    chunks.push(block);
  }
  const text=Buffer.concat(chunks).toString('utf8');
  return JSON.parse(url===feeds.baidu?text.match(/<!--s-data:([\s\S]*?)-->/)?.[1]??'':text);
}
function comment(row,parent) {
  const text=clean(row?.content?.message), ms=row?.ctime*1000;
  return text&&ms>0&&ms<=8.64e15?{text,published_at:iso(ms),...(parent?{parent}: {})}:null;
}
function conversation(data) {
  const comments=[];
  for(const row of data.slice(0,8)){
    const c=comment(row);
    if(!c)continue;
    comments.push(c);
    for(const reply of (Array.isArray(row.replies)?row.replies:[]).slice(0,3)){
      const child=comment(reply,c.text);
      if(child)comments.push(child);
    }
  }
  return comments;
}
const commentKey=c=>JSON.stringify([c?.published_at,c?.text,c?.parent]);
const nonnegative=value=>Number.isSafeInteger(value)&&value>=0;
const incrementCounts=()=>({newVideos:0,revisitedVideos:0,commentReads:0,newComments:0,repeatedComments:0});

function previousVideos(batches){
  const videos=new Map();
  for(const batch of batches){
    const at=stamp(batch.finished_at);
    for(const item of batch.items){
      if(item?.platform!=='bilibili')continue;
      const url=publicUrl('bilibili',item.url);
      if(!url)continue;
      if(!videos.has(url))videos.set(url,{comments:new Set()});
      const seen=videos.get(url);
      const comments=Array.isArray(item.comments)?item.comments.slice(0,32):[];
      for(const c of comments)seen.comments.add(commentKey(c));
      const sample=typeof item.comment_sample?.ok==='boolean'?item.comment_sample:undefined;
      if(sample||comments.length){
        seen.lastAttempt??={at,count:sample?.count};
        if(!sample||sample.ok)seen.lastRead??=at;
      }
    }
  }
  return videos;
}

async function sampleComments(candidates,get,batches,clock,start,increment){
  const videos=previousVideos(batches);
  increment.newVideos=candidates.filter(({item})=>!videos.has(item.url)).length;
  const ranked=[];
  for(const candidate of candidates){
    if(!Number.isSafeInteger(candidate.aid)||candidate.aid<1||stamp(candidate.item.published_at)>start)continue;
    const seen=videos.get(candidate.item.url),last=seen?.lastAttempt;
    const changed=nonnegative(last?.count)&&nonnegative(candidate.count)&&candidate.count>last.count;
    if(last&&!changed&&start-last.at<REVISIT_AFTER)continue;
    ranked.push({...candidate,seen,priority:!last?0:changed?1:2});
  }
  ranked.sort((a,b)=>a.priority-b.priority||stamp(b.item.published_at)-stamp(a.item.published_at)||a.item.position-b.item.position);
  const tags=new Set(),aids=new Set();
  let reads=0,failures=0;
  for(const {item,aid,tag,count,seen} of ranked){
    if(tags.has(tag)||aids.has(aid))continue;
    tags.add(tag);
    aids.add(aid);
    reads++;
    if(seen?.lastAttempt)increment.revisitedVideos++;
    item.comment_sample={count:nonnegative(count)?count:null,ok:false};
    try{
      const doc=await get('https://api.bilibili.com/x/v2/reply?type=1&oid='+aid+'&pn=1&ps=10&sort=2');
      if(doc?.code!==0||!Array.isArray(doc?.data?.replies))throw Error('comments');
      const known=seen?.comments??new Set();
      const cutoff=seen?.lastRead??(batches.length?stamp(batches[0].finished_at):slot(start)*SLOT-1);
      const observed=clock(),published=stamp(item.published_at);
      for(const c of conversation(doc.data.replies)){
        const time=stamp(c.published_at),key=commentKey(c);
        if(time<published||time>observed)continue;
        if(known.has(key)){
          increment.repeatedComments++;
          continue;
        }
        known.add(key);
        item.comments.push(c);
        if(time>cutoff)increment.newComments++;
      }
      item.comment_sample.ok=true;
    }catch{
      failures++;
      break;
    }
    if(reads===2)break;
  }
  increment.commentReads=reads;
  return {reads,failures};
}

async function scan(platform,get,batches,clock,start,increment){
  const data=await get(feeds[platform]);
  const bili=platform==='bilibili';
  const rows=bili?data?.data?.list:platform==='baidu'?data?.data?.cards?.[0]?.content:data;
  if(!Array.isArray(rows)||!rows.length)throw Error('empty');
  const items=[],candidates=[],urls=new Set();
  for(const [i,row] of rows.slice(0,30).entries()){
    const title=clean(platform==='baidu'?row?.word:row?.title);
    if(!title)continue;
    if(platform==='baidu'){
      if(!row.isTop)items.push({platform,title,position:i+1});
      continue;
    }
    const url=publicUrl(platform,bili?'https://www.bilibili.com/video/'+row.bvid:row.url);
    const seconds=bili?row.pubdate:row.created;
    if(!url||!Number.isSafeInteger(seconds)||seconds<1||seconds>9e10)continue;
    const item={platform,url,title,position:i+1,published_at:iso(seconds*1000),comments:[]};
    if(bili&&!urls.has(url)){
      urls.add(url);
      candidates.push({item,aid:row.aid,tag:nonnegative(row.tid)?row.tid:null,count:row.stat?.reply});
    }
    items.push(item);
  }
  if(!items.length)throw Error('empty');
  const {reads,failures}=bili?await sampleComments(candidates,get,batches,clock,start,increment):{reads:0,failures:0};
  return {items,health:{platform,status:failures?'partial':'ok',count:items.length,reads,failures}};
}

async function snapshot(dir,n,now) {
  const file=slotFile(dir,n);
  try{
    if(await realpath(file)!==file||(await stat(file)).size>512000)throw Error();
    const record=JSON.parse(await readFile(file,'utf8'));
    const t=stamp(record.finished_at);
    if(record.v!==1||slot(stamp(record.started_at))!==n||!(t>=stamp(record.started_at)&&t<=now)||
      !Array.isArray(record.items)||record.items.length>90||!Array.isArray(record.sources))throw Error();
    return record;
  }catch(e){return e.code==='ENOENT'?undefined:null}
}
export async function history(dir,days,now){
  const results=[],rejected=[];
  const begin=slot(Date.parse(day(now-(days-1)*DAY)+'T00:00:00+08:00'));
  // One listing replaces up to 85 serial checks for absent files. Validate each present file as before.
  let present;
  try {present=new Set(await readdir(dir))}
  catch(e){if(e.code==='ENOENT')return {results,rejected}}
  for(let n=slot(now);n>=begin-1;n--){
    if(present&&!present.has(n+'.json'))continue;
    const batch=await snapshot(dir,n,now);
    if(batch===null&&n>=begin)rejected.push('culture/'+n);
    if(batch&&slot(stamp(batch.finished_at))>=begin)results.push(batch);
  }
  results.sort((a,b)=>stamp(b.finished_at)-stamp(a.finished_at));
  return {results,rejected};
}
function summary(record,cached){
  const increment=incrementCounts();
  for(const key of Object.keys(increment))if(nonnegative(record.increment?.[key]))increment[key]=record.increment[key];
  return {cached,finished_at:record.finished_at,sources:record.sources.map(s=>({
    platform:Object.hasOwn(feeds,s?.platform)?s.platform:'unknown',
    status:['ok','partial'].includes(s?.status)?s.status:'unavailable',
    count:Number.isSafeInteger(s?.count)?s.count:0
  })),comments:record.items.reduce((n,x)=>n+(Array.isArray(x?.comments)?x.comments.length:0),0),
    ...(record.increment?{increment}:{})};
}
export async function refreshCulture({dir=cultureRoot,get=request,clock=Date.now}={}){
  const start=clock(),n=slot(start),file=slotFile(dir,n);
  await mkdir(dir,{recursive:true});
  if(await realpath(dir)!==resolve(dir))throw Error('invalid archive');
  const lockFile=resolve(dir,'.refresh.lock');
  const lock=await open(lockFile,'wx').catch(e=>{throw Error(e.code==='EEXIST'?'in_progress':'unavailable')});
  try{
    const now=clock();
    const prev=await snapshot(dir,n,now);
    if(prev===null)throw Error('invalid snapshot');
    if(prev)return summary(prev,true);
    const {results:batches}=await history(dir,7,now);
    if(batches[0]&&now-stamp(batches[0].finished_at)<MIN_REFRESH_GAP)return summary(batches[0],true);
    // Reserve the slot before requesting feeds. A failed archive write must not trigger another set of reads.
    const temporary=file+'.tmp';
    const items=[],sources=[];
    const increment=incrementCounts();
    const reservation=await open(temporary,'wx').catch(()=>{throw Error('unavailable')});
    let record;
    try{
      for(const platform of Object.keys(feeds)){
        try{
          const list=await scan(platform,get,batches,clock,start,increment);
          items.push(...list.items);sources.push(list.health);
        }catch{sources.push({platform,status:'unavailable',count:0})}
      }
      record={v:1,started_at:iso(start),finished_at:iso(Math.max(now,clock())),sources,items,increment};
      await reservation.writeFile(JSON.stringify(record));
    }finally{
      await reservation.close();
    }
    await rename(temporary,file);
    return summary(record,false);
  }finally{await lock.close();await unlink(lockFile)}
}
