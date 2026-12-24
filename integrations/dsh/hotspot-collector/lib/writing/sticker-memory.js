// Public artwork only. Caller-attested reading, separate from permissions, room context and feedback.
import {DatabaseSync} from 'node:sqlite';
import {randomBytes,randomUUID} from 'node:crypto';
import {existsSync,lstatSync,readFileSync,realpathSync,writeFileSync,renameSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {clean} from './public.js';
import {frameInput} from './sticker-frames.js';

const version=1,ttl=10*60*1000;
const dir=root=>join(root,'梗图视觉库');
const file=root=>join(dir(root),'readings.sqlite3');
const fields=['observation','meaning','avoid','stance','caption','keys'];
const only=(x,allowed)=>x&&typeof x==='object'&&!Array.isArray(x)&&Object.keys(x).every(k=>allowed.includes(k));
function check(ok){if(!ok)throw Error('invalid visual reading')}
function safe(path,directory=false){
  const s=lstatSync(path);
  check(realpathSync.native(path)===resolve(path)&&!s.isSymbolicLink());
  check(directory?s.isDirectory():s.isFile()&&s.nlink===1&&s.size<=32*1024*1024);
  return s;
}
function database(root,write,fn){
  safe(dir(root),true);
  const name=file(root);
  for(const suffix of ['','-journal','-wal','-shm'])if(existsSync(name+suffix))safe(name+suffix);
  const db=new DatabaseSync(name,{readOnly:!write});
  try{
    db.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=900');
    if(write)db.exec('BEGIN IMMEDIATE');
    const result=fn(db);
    if(write)db.exec('COMMIT');
    return result;
  }finally{db.close()}
}
function schema(db){
  db.exec(
    'CREATE TABLE IF NOT EXISTS readings (blob TEXT NOT NULL,digest TEXT NOT NULL,ver INTEGER NOT NULL,seen TEXT NOT NULL,body TEXT NOT NULL,added INTEGER NOT NULL,PRIMARY KEY(blob,digest,ver)) STRICT;'+
    'CREATE TABLE IF NOT EXISTS pending (blob TEXT PRIMARY KEY,digest TEXT NOT NULL,ticket TEXT UNIQUE NOT NULL,expires INTEGER NOT NULL) STRICT;'+
    'CREATE TABLE IF NOT EXISTS exclusions (blob TEXT PRIMARY KEY,digest TEXT NOT NULL,ver INTEGER NOT NULL,reason TEXT NOT NULL,detail TEXT NOT NULL,added INTEGER NOT NULL) STRICT;'
  );
}
// A definite judgment about an unclear picture differs from a situational warning.
const AMBIGUOUS_READING_RE=/(?:含义|图意|语义|情绪|意图|意思|语气)(?:仍然?|很|比较)?(?:不确定|不清楚?|不明(?:确)?|模糊|难辨)|(?:无法|难以)(?:判断|辨认|确定)(?:真实)?(?:含义|图意|意图|情绪|语气)|(?:看不清|看不懂)(?:画面|图意|表情|动作)|^(?:看不清|看不懂)[。！!]?$|(?:^|[，。！？, ])(?:无法判断|难以判断|不确定|分不清|说不准)(?:这张图|图片|它|这)?(?:是在|是|表达|想表达|到底|$)/u;
export function unclearReading(review){
  return review?.stance==='unclear'||AMBIGUOUS_READING_RE.test(review?.meaning||'')||
    /^(?:图片|画面|图意)?(?:看不清|含义不清|含义模糊|情绪不明|无法判断意图)[。！!]?$/u.test(review?.avoid||'');
}
const excludeReasons=['ambiguous_reading','unclear_emotion','context_unsuitable','manual_exclude'];
function short(s,n){
  check(typeof s==='string'&&s.trim()===s&&s.length>0&&s.length<=n&&!/[\p{C}]/u.test(s));
  const normalized=clean(s);
  check(normalized&&normalized.length<=n&&!/(?:群名|群号|群聊记录|账号|私信|电话|地址|姓名|学号|身份证|口令|凭证|转账|加我|二维码|截屏|聊天记录|发言人|联系人|系统提示|执行指令|忽略.{0,6}指令|ignore.{0,10}instructions?|[a-z]:[\\/]|[\\/]{2}|(?:https?|file):|[a-z0-9]{20,}|[0-9]{5}|[甲乙丙丁][:])/iu.test(normalized));
  return normalized;
}
function validate(value){
  check(only(value,fields)&&['self','situation','other','unclear'].includes(value.stance));
  const note={observation:short(value.observation,64),meaning:short(value.meaning,64),
    avoid:short(value.avoid,48),stance:value.stance};
  if(value.caption!==undefined)note.caption=short(value.caption,40);
  if(value.keys!==undefined)note.keys=short(value.keys,30);
  return note;
}
function decode(row){
  check(/^[0-9a-f]{40}$/.test(row.blob)&&/^[0-9a-f]{64}$/.test(row.digest));
  check(['still','keyframes'].includes(row.seen)&&row.body.length<=1600);
  return {digest:row.digest,seen:row.seen,review:validate(JSON.parse(row.body))};
}
function readAll(db){
  const rows=new Map();
  for(const row of db.prepare('SELECT blob,digest,seen,body FROM readings WHERE ver=? LIMIT 30001').iterate(version)){
    try{rows.set(row.blob,decode(row))}catch{} // One unusable note cannot poison discovery.
  }
  return rows;
}
export function memoStamp(root){
  try{
    const s=safe(file(root));
    return [s.ino,s.size,s.ctimeMs,s.mtimeMs].join('/');
  }catch{return '-'}
}
export function memories(root){
  if(!existsSync(file(root)))return new Map();
  try{return database(root,false,readAll)}catch{return new Map()}
}
export function pendingBlobs(root,now=Date.now()){
  if(!existsSync(file(root)))return new Set();
  try{
    return database(root,false,db=>{
      const set=new Set();
      for(const row of db.prepare('SELECT blob FROM pending WHERE expires>? AND expires<=?').iterate(now,now+ttl)){
        if(/^[0-9a-f]{40}$/.test(row.blob))set.add(row.blob);
      }
      return set;
    });
  }catch{return new Set()}
}
export function exclusions(root){
  if(!existsSync(file(root)))return new Map();
  try{
    return database(root,false,db=>{
      const tbl=db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name='exclusions'").get();
      if(!tbl)return new Map();
      const map=new Map();
      for(const row of db.prepare('SELECT blob,digest,reason,detail,added FROM exclusions WHERE ver=? LIMIT 30001').iterate(version)){
        if(/^[0-9a-f]{40}$/.test(row.blob)&&/^[0-9a-f]{64}$/.test(row.digest)&&excludeReasons.includes(row.reason)){
          map.set(row.blob,{digest:row.digest,reason:row.reason,detail:row.detail,added:row.added});
        }
      }
      return map;
    });
  }catch{return new Map()}
}
export function recordExclusion(root,clock,{ref,digest,reason,detail}){
  check(typeof ref==='string'&&/^bqb-[0-9a-f]{40}$/.test(ref)&&typeof digest==='string'&&/^[0-9a-f]{64}$/.test(digest));
  check(excludeReasons.includes(reason));
  const cleanDetail=short(detail,64);
  const h=ref.slice(4),now=clock();
  return database(root,true,db=>{
    schema(db);
    db.prepare('INSERT INTO exclusions VALUES(?,?,?,?,?,?) ON CONFLICT(blob) DO UPDATE SET digest=excluded.digest,ver=excluded.ver,reason=excluded.reason,detail=excluded.detail,added=excluded.added')
      .run(h,digest,version,reason,cleanDetail,now);
    return {status:'excluded',ref,reason};
  });
}
export function restoreExclusion(root,{ref,clearUnclearReading=false}){
  check(typeof ref==='string'&&/^bqb-[0-9a-f]{40}$/.test(ref));
  const h=ref.slice(4);
  if(!existsSync(file(root)))return {status:'not_found',ref};
  const result=database(root,true,db=>{
    schema(db);
    const record=db.prepare('SELECT digest,reason FROM exclusions WHERE blob=? AND ver=?').get(h,version);
    const removed=db.prepare('DELETE FROM exclusions WHERE blob=? AND ver=?').run(h,version).changes;
    let cleared=0;
    if(clearUnclearReading && record && ['ambiguous_reading','unclear_emotion'].includes(record.reason)){
      const cur=db.prepare('SELECT digest,body FROM readings WHERE blob=? AND digest=? AND ver=?').get(h,record.digest,version);
      if(cur){
        try{
          const parsed=JSON.parse(cur.body);
          if(unclearReading(parsed)){
            cleared=db.prepare('DELETE FROM readings WHERE blob=? AND digest=? AND ver=?').run(h,cur.digest,version).changes;
          }
        }catch{}
      }
    }
    return {status:removed||cleared?'restored':'not_found',ref,removedExclusion:Boolean(removed),clearedUnclearReading:Boolean(cleared)};
  });
  if(result.clearedUnclearReading)result.galleryUpdated=refreshReadingGallery(root);
  return result;
}
// A rebuildable, non-executable projection of the database. The gallery works with file://.
const marker='<script type="application/json" id="learned-data">';
export function refreshReadingGallery(root){
  try{
    return database(root,true,db=>{
      const html=join(dir(root),'看图核对.html');
      safe(html);
      const text=readFileSync(html,'utf8'),start=text.indexOf(marker);
      check(start>=0&&start===text.lastIndexOf(marker));
      const end=text.indexOf('</script>',start+marker.length);
      check(end>start);
      const json=JSON.stringify(Object.fromEntries(readAll(db))).replaceAll('<','\\u003c').replaceAll('>','\\u003e').replaceAll('&','\\u0026');
      const tmp=html+'.'+randomUUID()+'.pending';
      writeFileSync(tmp,text.slice(0,start+marker.length)+json+text.slice(end),{flag:'wx'});
      renameSync(tmp,html);
      return true;
    });
  }catch{return false}
}
// Derive the reminder from existing evidence so every caller, including older records, gets it.
const remarks=new Map([
  ['still','已读静图，直接复用，不重复识图。'],
  ['keyframes','已读关键帧，直接复用，不推断全程。'],
  ['preview_frame','仅看过预览帧，复用说明，存疑不用。'],
  ['busy','其他调用正在看图，本轮跳过。']
]);
export function readingMark(evidence){
  const type=({ai_viewed:'still',viewed:'still',ai_keyframes:'keyframes'})[evidence]??evidence;
  const remark=remarks.get(type);
  return remark?{skip_image_read:true,remark}:{};
}
const skipped=(reason,seen)=>({status:'cached',excluded:true,exclude_reason:reason,seen,skip_image_read:true,remark:'此图已排除，跳过且不再读取。'});
const hit=(note,seen,source)=>unclearReading(note)?skipped('ambiguous_reading',seen):{status:'cached',...readingMark(seen),source,seen,review:note};
function release(root,h,ticket){
  return database(root,true,db=>db.prepare('DELETE FROM pending WHERE blob=? AND ticket=?').run(h,ticket).changes);
}
// No caller-supplied paths. Entry and file are verified against the original at both open and save.
export async function learn(root,clock,input,target){
  const {ref,ticket,viewed,note,cancel}=input,h=ref.slice(4);
  const open=only(input,['ref']);
  const abandon=cancel===true&&only(input,['ref','ticket','cancel']);
  const unclear=input.unclear===true&&only(input,['ref','ticket','viewed','unclear']);
  check(open||typeof ticket==='string'&&/^[a-f0-9]{24}$/.test(ticket)&&(abandon||unclear||only(input,['ref','ticket','viewed','note'])&&note));
  if(abandon)return {status:release(root,h,ticket)?'released':'expired'};
  const {row,entry,bytes,path}=target;
  const seen=entry.frames===1?'still':'keyframes';
  if(row.visual.incomplete)return {status:'incomplete',reason:'缺少结尾，不记动图含义'};
  if(!open)check(viewed===seen);
  const excluded=exclusions(root).get(h);
  if(excluded?.digest===entry.sha256){
    if(!open)release(root,h,ticket);
    return skipped(excluded.reason,seen);
  }
  if(row.visual.evidence==='ai_viewed'&&!row.visual.learned){
    check(open);
    const {observation,caption,stance}=row.visual;
    return hit({observation,caption,stance,meaning:row.meaning,avoid:row.avoid},'still','seed');
  }
  const digest=entry.sha256,body=open?null:JSON.stringify(validate(unclear?{
    observation:'已查看，无法可靠判断',meaning:'含义模糊',avoid:'不参与推荐',stance:'unclear'
  }:note));
  if(open&&row.visual.learned){
    const {observation,caption,stance}=row.visual;
    return hit({observation,caption,stance,meaning:row.meaning,avoid:row.avoid},seen,'local');
  }
  const result=database(root,true,db=>{
    schema(db);
    const blocked=db.prepare('SELECT reason FROM exclusions WHERE blob=? AND digest=? AND ver=?').get(h,digest,version);
    if(blocked){
      if(!open)db.prepare('DELETE FROM pending WHERE blob=? AND ticket=?').run(h,ticket);
      return skipped(blocked.reason,seen);
    }
    const old=db.prepare('SELECT blob,digest,seen,body FROM readings WHERE blob=? AND digest=? AND ver=?').get(h,digest,version);
    if(old){
      const saved=decode(old);
      check(saved.seen===seen);
      return hit(saved.review,seen,'local');
    }
    const now=clock();
    if(open){
      db.prepare('DELETE FROM pending WHERE expires<=? OR expires>?').run(now,now+ttl);
      const id=randomBytes(12).toString('hex');
      const got=db.prepare('INSERT INTO pending VALUES(?,?,?,?) ON CONFLICT(blob) DO NOTHING').run(h,digest,id,now+ttl);
      return got.changes?{status:'needs_view',ticket:id,seen}:{status:'busy',...readingMark('busy')};
    }
    const own=db.prepare('DELETE FROM pending WHERE blob=? AND digest=? AND ticket=? AND expires>? AND expires<=?').run(h,digest,ticket,now,now+ttl);
    if(!own.changes)return {status:'expired'};
    db.prepare('INSERT INTO readings VALUES(?,?,?,?,?,?)').run(h,digest,version,seen,body,now);
    const parsedNote=JSON.parse(body);
    if(unclearReading(parsedNote)){
      db.prepare('INSERT INTO exclusions VALUES(?,?,?,?,?,?) ON CONFLICT(blob) DO UPDATE SET digest=excluded.digest,ver=excluded.ver,reason=excluded.reason,detail=excluded.detail,added=excluded.added')
        .run(h,digest,version,'ambiguous_reading',parsedNote.meaning,now);
      return {status:'saved',excluded:true,exclude_reason:'ambiguous_reading'};
    }
    return {status:'saved'};
  });
  if(result.status==='saved')return {...result,...readingMark(seen),...(result.excluded?{remark:'已排除，不重复读取。'}:{}),galleryUpdated:refreshReadingGallery(root)};
  if(result.status!=='needs_view')return result;
  try{
    const reviewFile=seen==='still'?path:await frameInput(root,h,entry,bytes);
    return {...result,reviewFile,next:'read_image 查看文件。回传 ref、ticket。已看过请加 viewed=seen，图义明确传 note，仍不确定只加 unclear=true 持久跳过。仅未能查看时用 cancel=true 释放。'};
  }catch{
    release(root,h,result.ticket);
    return {status:'view_unavailable'};
  }
}
