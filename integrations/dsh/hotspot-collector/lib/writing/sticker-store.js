// Shared, reviewed reactions only. No chat, user, room or private-collection storage.
import {DatabaseSync} from 'node:sqlite';
import {existsSync,lstatSync,mkdirSync,readFileSync,realpathSync,writeFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {dirname,join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {crc32} from 'node:zlib';
import {stickerIntents} from './sticker-fit.js';
import {normalizeStickerTag,validAvoidTags} from './sticker-group.js';
import {memories,readingMark} from './sticker-memory.js';
import {validConcepts} from './sticker-context-rank.js';
import {resolveConcepts} from './sticker-vectors.js';
function loadVisuals(file){
  try{
    const doc=JSON.parse(readFileSync(file,'utf8'));
    return Object.fromEntries(Object.entries(doc).filter(([id,v])=>/^s_[a-f0-9]{64}$/.test(id)&&
      typeof v?.observation==='string'&&typeof v.avoid==='string'&&['viewed','preview_frame'].includes(v.evidence))
      .map(([id,{observation,avoid,evidence,boundary}])=>[id,{observation,avoid,evidence,...(boundary?{boundary}:{})}]));
  }catch{return null}
}

export const stickerRoot=resolve(dirname(fileURLToPath(import.meta.url)),'../../../../../outputs/表情包库');
export const validId=id=>typeof id==='string' && /^s_[a-f0-9]{64}$/.test(id);
const digest=b=>createHash('sha256').update(b).digest('hex');
const maxBytes=2*1024*1024;
const clean=(s,n)=>typeof s==='string'&&s.trim()===s&&s.length>0&&s.length<=n&&!/[\p{C}<>]/u.test(s);
export const strict=(obj,keys)=>!!obj&&typeof obj==='object'&&!Array.isArray(obj)&&Object.keys(obj).every(k=>keys.includes(k));
export const outcomes=['welcomed','forced','unwanted','no_reply','unknown'];
export const licenses=['Apache-2.0','MIT','CC0-1.0','original','authorized'];
function check(ok){if(!ok)throw Error('sticker_invalid')}
function safe(path,dir=false){
  const st=lstatSync(path);
  check(!st.isSymbolicLink() && realpathSync.native(path)===resolve(path));
  check(dir?st.isDirectory():st.isFile()&&st.nlink===1);
  return st;
}
function bytes(path){
  const st=safe(path);
  check(st.size>0&&st.size<=maxBytes);
  const b=readFileSync(path);
  check(b.length===st.size);
  return b;
}
// Bound image dimensions, frame count and total decoded pixels. Never interpret SVG, HTML or URLs.
function inspect(b,format){
  const size=(w,h)=>check(w>0&&h>0&&w<=1024&&h<=1024);
  if(format==='png'){
    check(b.subarray(0,8).toString('hex')==='89504e470d0a1a0a');
    let data=false;
    for(let i=8;i<b.length;){
      const n=b.readUInt32BE(i),type=b.toString('latin1',i+4,i+8),end=i+12+n;
      check(end<=b.length&&crc32(b.subarray(i+4,end-4))===b.readUInt32BE(end-4));
      if(i===8){check(type==='IHDR'&&n===13);size(b.readUInt32BE(i+8),b.readUInt32BE(i+12))}
      check(!['acTL','fcTL','fdAT'].includes(type));
      if(type==='IDAT'&&n)data=true;
      if(type==='IEND'){check(n===0&&end===b.length&&data);return}
      i=end;
    }
  }else if(format==='gif'){
    check(/^GIF8[79]a$/.test(b.toString('latin1',0,6)));
    const w=b.readUInt16LE(6),h=b.readUInt16LE(8);
    size(w,h);
    const colors=n=>(n&128)?6<<(n&7):0;
    let i=13+colors(b[10]),frames=0;
    while(i<b.length){
      const tag=b[i++];
      if(tag===59){check(frames>0&&i===b.length);return}
      if(tag===33)i++;
      else {
        check(tag===44 && ++frames<=240 && w*h*frames<=24000000);
        const fw=b.readUInt16LE(i+4),fh=b.readUInt16LE(i+6);
        size(fw,fh);
        check(b.readUInt16LE(i)+fw<=w&&b.readUInt16LE(i+2)+fh<=h);
        i+=10+colors(b[i+8]);
      }
      while(i<b.length&&b[i])i+=1+b[i];
      i++;
    }
  }
  check(false);
}
export function library(root=stickerRoot,visualFile=new URL('./approved-visual.json',import.meta.url)){
  const visuals=loadVisuals(visualFile);
  const dbfile=join(root,'stickers.sqlite3'),images=join(root,'originals'),inbox=join(root,'inbox');
  function using(write,fn){
    safe(root,true);safe(images,true);
    if(existsSync(dbfile))safe(dbfile);
    const db=new DatabaseSync(dbfile,{readOnly:!write});
    try{
      db.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=500;');
      if(write)db.exec('BEGIN IMMEDIATE');
      const result=fn(db);
      if(write)db.exec('COMMIT');
      return result;
    }finally{db.close()}
  }
  function initialize(){
    mkdirSync(root,{recursive:true});
    safe(root,true);
    for(const dir of [images,inbox]){mkdirSync(dir,{recursive:true});safe(dir,true)}
    using(true,db=>db.exec(
      'CREATE TABLE IF NOT EXISTS stickers (id TEXT PRIMARY KEY, intent TEXT NOT NULL, format TEXT NOT NULL, meta TEXT NOT NULL, added INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1);'+
      'CREATE INDEX IF NOT EXISTS sticker_intent ON stickers(intent,active);'+
      'CREATE TABLE IF NOT EXISTS feedback (event TEXT PRIMARY KEY, sticker TEXT NOT NULL REFERENCES stickers(id), outcome TEXT NOT NULL, added INTEGER NOT NULL);'
    ));
  }
  function original(id,format){
    check(validId(id)&&['gif','png'].includes(format));
    const path=join(images,id+'.'+format);
    const b=bytes(path);
    check('s_'+digest(b)===id);
    return {path,b,format};
  }
  function image(id){
    check(validId(id));
    return using(false,db=>{
      const row=db.prepare('SELECT format FROM stickers WHERE id=? AND active=1').get(id);
      check(row);
      return original(id,row.format);
    });
  }
  function put(b,meta){
    const {format,intent,title,description,tags,source,license}=meta;
    check(stickerIntents.includes(intent)&&licenses.includes(license)&&clean(title,26)&&clean(description,120)&&clean(source,240));
    check(Array.isArray(tags)&&tags.length>=1&&tags.length<=8&&tags.every(t=>clean(t,16)));
    check(b.length<=maxBytes);
    inspect(b,format);
    const id='s_'+digest(b);
    return using(true,db=>{
      const path=join(images,id+'.'+format);
      if(!existsSync(path))writeFileSync(path,b,{flag:'wx'});
      original(id,format);
      const saved=db.prepare('INSERT INTO stickers (id,intent,format,meta,added) VALUES (?,?,?,?,?) ON CONFLICT(id) DO NOTHING')
        .run(id,intent,format,JSON.stringify({title,description,tags,source,license}),Date.now());
      return {id,status:saved.changes?'imported':'duplicate'};
    });
  }
  function ingest(input){
    check(strict(input,['file','approved','sha256','intent','title','description','tags','source','license']));
    const {file,approved,sha256}=input;
    check(typeof file==='string'&&/^[\p{L}\p{N}_-]{1,64}\.(png|gif)$/u.test(file));
    check(!/^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])\./i.test(file));
    safe(root,true);safe(inbox,true);
    const b=bytes(join(inbox,file)),format=file.split('.').pop();
    if(approved!==true){
      inspect(b,format);
      return {status:'confirmation_required',sha256:digest(b),format,bytes:b.length};
    }
    check(sha256===digest(b));
    // A clean checkout contains no database. Inspection and search stay read-only.
    if(!existsSync(dbfile))initialize();
    return put(b,{...input,format});
  }
  function search({intent,format,term,concepts,exclude=[],avoid_tags=[],limit=3,context}={},catalog=false){
    check(intent===undefined||stickerIntents.includes(intent));
    check(format===undefined||['png','gif'].includes(format));
    check(term===undefined||clean(term,24));
    check(concepts===undefined||validConcepts(concepts));
    check(Array.isArray(exclude)&&exclude.length<=32&&exclude.every(validId));
    check(validAvoidTags(avoid_tags));
    check(Number.isInteger(limit)&&limit>=1&&limit<=(catalog?1000:12));
    const key=term?.normalize('NFKC').toLowerCase();
    const avoided=new Set(avoid_tags.map(normalizeStickerTag));
    if(!existsSync(dbfile))return [];
    const conceptPlan=concepts?.length?resolveConcepts(concepts,intent||''):null;
    return using(false,db=>{
      const filters=['active=1'],bindings=[];
      for(const [field,value] of [['intent',intent],['format',format]]){
        if(value){filters.push(field+'=?');bindings.push(value)}
      }
      const out=[];
      let learned;
      const rows=db.prepare('SELECT id,intent,format,meta FROM stickers WHERE '+filters.join(' AND ')+' ORDER BY added DESC,id');
      for(const row of rows.iterate(...bindings)){
        if(exclude.includes(row.id)||!validId(row.id))continue;
        const {title,description,source,license,tags}=JSON.parse(row.meta);
        if(avoided.size&&tags.some(tag=>avoided.has(normalizeStickerTag(tag))))continue;
        if(!visuals&&!catalog)continue;
        let visual=visuals?.[row.id];
        // Reuse only *after* a separate, authorized import of these exact bytes.
        // No links, lookup failures or review records can create a sticker.
        if(!visual){
          learned??=new Map(Array.from(memories(dirname(root)).values(),x=>[x.digest,x]));
          const saved=learned.get(row.id.slice(2));
          if(saved){
            const {observation,meaning,avoid,stance}=saved.review;
            visual={observation,meaning,avoid,stance,evidence:saved.seen==='still'?'ai_viewed':'ai_keyframes'};
          }
        }
        if(visual){
          // Per-sticker 'close' boundary always holds in recommendation search unless caller explicitly proves close.
          if(!catalog&&visual.boundary==='close'&&context?.relationship!=='close')continue;
          if(context){
            if(visual.boundary==='playful'&&context.tone&&context.tone!=='playful')continue;
            if(visual.boundary==='self'&&context.target_of_joke==='situation')continue;
          }
        }
        const fields=context?.inside_joke?[title,...tags]:[title,description,...tags,visual?.observation??'',visual?.meaning??''];
        const normFields=fields.map(t=>t.normalize('NFKC').toLowerCase());
        if(key&&!normFields.some(t=>t.includes(key)))continue;
        let conceptScore=0;
        if(conceptPlan){
          const joined=normFields.join(' ');
          for(const syn of conceptPlan.synonyms){
            if(syn.norm&&joined.includes(syn.norm))conceptScore+=syn.exact?3:1;
          }
          // When caller explicitly supplies concepts, never silently fall back to unrelated generic stickers.
          if(conceptScore===0)continue;
        }
        const item={id:row.id,intent:row.intent,format:row.format,title,description,tags,source,license,
          ...(visual?{visual,...readingMark(visual.evidence)}:{})};
        if(!catalog){
          try{item.path=original(row.id,row.format).path}catch{continue}
        }
        out.push({item,conceptScore});
        if(!conceptPlan&&out.length===limit)break;
      }
      if(conceptPlan){
        out.sort((a,b)=>b.conceptScore-a.conceptScore);
        return out.slice(0,limit).map(x=>x.item);
      }
      return out.map(x=>x.item);
    });
  }
  function feedback(input){
    check(strict(input,['id','event_id','outcome','confirmed'])&&validId(input.id)&&outcomes.includes(input.outcome));
    if(input.confirmed!==true)return {status:'confirmation_required'};
    check(typeof input.event_id==='string'&&/^[a-f0-9]{32}$/.test(input.event_id));
    const event=digest(input.event_id);
    return using(true,db=>{
      check(db.prepare('SELECT id FROM stickers WHERE id=? AND active=1').get(input.id));
      const row=db.prepare('SELECT sticker,outcome FROM feedback WHERE event=?').get(event);
      if(row)return {status:row.sticker===input.id&&row.outcome===input.outcome?'duplicate':'conflict'};
      db.prepare('INSERT INTO feedback VALUES(?,?,?,?)').run(event,input.id,input.outcome,Date.now());
      return {status:'recorded'};
    });
  }
  function observed(id){
    check(validId(id));
    return using(false,db=>db.prepare('SELECT outcome,count(*) AS n FROM feedback WHERE sticker=? AND added>=? GROUP BY outcome')
      .all(id,Date.now()-7*86400000).map(row=>({...row})));
  }
  return {initialize,image,put,ingest,search,feedback,observed};
}
