import {labels} from './search.js';

// Used by both the proxy and the panel. The header is an interaction guard, not an identity check.
export function paidPath(path) {
  return /^(?:runs|topic-search|fast-review|problems\/sources\/(?:xiaohongshu|twitter|reddit)\/(?:search|read))$/.test(path);
}
async function costGate(path,options) {
  if(options?.method!=='POST'||!paidPath(path))return;
  if(document.getElementById('cost-dialog'))throw Error('请先处理当前费用确认。');
  const dialog=document.createElement('dialog');
  dialog.id='cost-dialog';
  dialog.setAttribute('aria-labelledby','cost-heading');
  dialog.style.cssText='width:min(420px,90vw);box-sizing:border-box;padding:22px;background:var(--card,#fff);color:inherit;border:1px solid var(--line,#ddd);border-radius:16px;margin:auto;box-shadow:0 12px 48px #0003';
  const put=(tag,text)=>{
    const node=document.createElement(tag); node.textContent=text;dialog.append(node);return node;
  };
  const topic=path==='topic-search',fast=path==='fast-review';
  const {keyword,query,post_id,run_id,topic_id}=JSON.parse(options.body);
  const source=({xiaohongshu:'小红书',reddit:'Reddit',twitter:'X'})[path.split('/')[2]]||'抖音';
  const task=fast?'Fast 深读':topic?'联网发现与自动读评':source+(path.endsWith('search')?'搜索':'采集评论');
  put('h3','确认付费操作').id='cost-heading';
  const line=put('p',task+' · '+String(keyword||query||post_id||run_id||topic_id||'热门内容').slice(0,90));
  line.style.cssText='overflow-wrap:anywhere;margin:10px 0';
  put('p',fast?'将使用额外模型额度，计入研判等共用的 ¥0.50 日预算。':
    (topic?'预计每次检索 ¥0.02，最多两次，计入联网发现等共用的 ¥0.50 日预算。后续还可能自动获取详情和评论。':'')+
    'TikHub 按实际请求计费，抖音、小红书、X 和 Reddit 共用 ¥0.50 日预算。').style.cssText='font-size:14px;line-height:1.7';
  const cancel=put('button','取消'),yes=put('button','确认本次操作');
  cancel.autofocus=true; cancel.className='button secondary';yes.className='button primary';
  for(const b of [cancel,yes]){b.type='button';b.style.cssText='margin:18px 10px 0 0;padding:8px 12px'}
  document.body.append(dialog);
  try {
    const closed=new Promise(resolve=>dialog.onclose=resolve);
    cancel.onclick=()=>dialog.close();yes.onclick=()=>dialog.close('confirmed');
    dialog.showModal();cancel.focus();await closed;
    if(dialog.returnValue!=='confirmed')throw Error('已取消，未提交本次请求。');
    options.headers={...options.headers,'x-hotspot-cost':'confirmed'};
  } finally { dialog.remove() }
}
function initSearch(labels) {
  const form=byId('collector'),input=byId('keyword'),button=byId('local-search');
  if(!form||!button)return;
  const panel=byId('search-results');
  // Keep search and its results together above the existing, full-size needs map.
  const map=document.querySelector('.needs-preview');
  if(map&&map.parentNode===form.parentNode)map.before(form,byId('notice'),panel);
  let generation=0,busy='';
  function put(target,tag,text,style){
    const n=document.createElement(tag);
    n.textContent=text;
    if(style)n.style.cssText=style;
    target.append(n);
    return n;
  }
  const status={ok:'已查',partial:'部分',unavailable:'不可用',unknown:'无记录',limited:'限流',cached:'缓存',skipped:'已省略'};
  const small='color:var(--muted);font-size:12px;line-height:1.7';
  function draw(data,word) {
    panel.replaceChildren();
    put(panel,'h2','“'+word+'” · '+data.counts.posts+' 篇候选 · '+data.counts.recentPosts+' 篇近七日原帖','font-size:16px');
    put(panel,'p',data.note+' '+data.next,'margin:5px 0 8px;font-size:14px');
    put(panel,'p',data.coverage.map(c=>(labels[c.source]||c.source)+' '+(status[c.status]||'未知')+
      (c.added!=null?' 净增 '+c.added:c.n!=null?' 命中 '+c.n:'')+(c.missingRadarDays?'（雷达缺 '+c.missingRadarDays+' 天）':'')).join('　'),small);
    const controls=put(panel,'div','','display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 4px');
    const action=(text,fn)=>{
      const b=put(controls,'button',text,'min-height:34px;font-size:13px');
      b.className='secondary';b.type='button';b.onclick=fn;
    };
    if(data.state!=='review'){
      if(data.scope==='local')action('补查公开源',()=>run('public'));
      if(data.scope==='public')action('再查免费额度',()=>run('quota'));
    }
    for(const term of data.related)action('换词 · '+term,()=>{input.value=term;input.dispatchEvent(new Event('input'));run('local')});
    if(data.state!=='review'&&data.scope!=='quota')put(panel,'p',data.scope==='local'?
      '补查会用当前关键词搜 B 站，筛选 V2EX 热榜和 DCloud 近期问题。请只填公开词。':
      '继续会复查公开结果，必要时使用微博体验和知乎免费次数。不会调用付费源。',small);
    const list=put(panel,'div','','max-height:340px;overflow:auto');
    for(const item of [...data.items,...data.board]){
      const block=put(list,'article','','border-top:1px solid var(--line);padding:10px 0;margin-top:5px');
      const label=(labels[item.platform]||item.platform)+(item.repost?' · 转载':'')+' · '+(item.position?'榜单线索 #'+item.position:
        item.published?'发布于 '+item.published:'原发日未知'+(item.observed?' · '+item.observed+' 采样':''));
      put(block,'p',label,small);
      const a=put(block,'a',(item.title||'回看原帖')+' ↗','font-size:14px;font-weight:600;color:var(--accent)');
      a.href=item.url; a.rel='noopener noreferrer';a.target='_blank';
      if(!item.position&&window.frameElement){
        const pick=put(block,'button','带到写作','margin-left:12px;font-size:13px;color:var(--accent);background:var(--soft);border-radius:6px;padding:4px 10px');
        pick.type='button';
        pick.onclick=()=>{
          const detail={platform:item.platform,url:item.url,cue:item.title||item.excerpt,
            publishedDay:item.published,observedDay:item.observed,recency:item.repost?'转载线索':'待核实',
            ...(item.excerpt?{context:{kind:item.kind,text:item.excerpt,parent:item.parent,date:item.commentDay}}:{})};
          window.frameElement.dispatchEvent(new CustomEvent('hotspot:pick',{detail}));
        };
      }
      if(item.parent)put(block,'p','上文 · '+item.parent,small);
      if(item.excerpt)put(block,'p',(item.kind==='comment'?'评论'+(item.commentDay?' '+item.commentDay:''):'摘要')+' · '+item.excerpt,'font-size:13px;margin-top:4px');
    }
    if(data.items.length)put(panel,'p','显示 '+data.items.length+' 篇，合并 '+data.counts.duplicates+' 条重复命中。相关性和群内用法仍需看原文。',small);
  }
  async function run(scope) {
    const keyword=input.value.trim();
    if(!keyword)return input.focus();
    if(directWork(keyword)){notice('链接不会自动采集。请点「读最新评论」并确认费用。');return}
    const key=keyword+'\n'+scope;
    if(busy===key)return;
    const id=++generation;busy=key;
    panel.hidden=false;panel.setAttribute('aria-busy','true');
    notice('');byId('discover').hidden=true;
    panel.querySelector('[data-progress]')?.remove();
    const info=put(panel,'p',scope==='local'?'正在合并本机记录…':'正在逐个核对来源…',small);
    info.dataset.progress='1';
    try {
      const data=await api('search',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({keyword,scope}),signal:AbortSignal.timeout(scope==='local'?20000:125000)});
      if(id===generation&&input.value.trim()===keyword)draw(data,keyword);
    } catch(error) {
      if(id===generation)info.textContent='本次查询未完成 · '+error.message;
    } finally {
      if(id===generation){busy='';panel.removeAttribute('aria-busy')}
    }
  }
  input.addEventListener('input',()=>{
    ++generation;busy='';panel.hidden=true;panel.replaceChildren();panel.removeAttribute('aria-busy');
  });
  input.addEventListener('keydown',e=>{
    if(e.key==='Enter'&&!e.isComposing&&e.keyCode!==229){e.preventDefault();if(!e.repeat)run('local')}
  });
  form.addEventListener('submit',e=>{
    if(!e.submitter||e.submitter===button){e.preventDefault();e.stopImmediatePropagation();run('local')}
  },true);
}
export function panelSearch(route,text) {
  if(route==='/')return text.replace('抖音查询 · 关键词或作品链接','综合搜索 · 公开关键词或抖音链接')
    .replace('<div class="collect-actions">','<div class="collect-actions"><button type="submit" class="primary" id="local-search">综合搜索</button>')
    .replace('id="find-topic" class="primary">发现新作品','id="find-topic" class="secondary">发现新作品 · 付费')
    .replace('<p id="notice"', '<section class="panel" id="search-results" aria-label="综合搜索结果" aria-live="polite" hidden style="margin-bottom:18px;padding:18px;overflow-wrap:anywhere"></section><p id="notice"')
    .replace('</head>','<style>@media(max-width:760px){.pagehead{flex-direction:column;align-items:stretch;margin-bottom:16px}.pagehead nav{justify-content:flex-start!important}.pagehead nav .secondary{font-size:13px;min-height:35px;padding:0 9px}.pagehead .brand p{margin-top:2px}}#collector .collect-actions{flex-wrap:wrap}#collector button{font-size:13px;padding:6px 10px}#collector button[hidden]{display:none}@media(max-width:980px){#collector{grid-template-columns:1fr 1fr}#collector .keyword,#collector .collect-actions{grid-column:1/-1}#collector .collect-actions button{flex:1 1 auto}}</style></head>');
  if(route==='/problems')return text.replace('<option value="local">查已有样本','<option value="local" selected>查已有样本');
  if(!['/static/app.js','/static/problems.js'].includes(route))return text;
  const extra='\n;'+paidPath.toString()+'\n'+costGate.toString()+'\n';
  if(route==='/static/problems.js')return text
    .replace('  const response = await fetch("./api/" + path, options);','  await costGate(path,options);\n  const response = await fetch("./api/" + path, options);')
    .replace('在 DSH 工作台按选题联网发现抖音原帖，再用抖音官方 CLI 抽样读取评论。','联网发现可能收费，并可能经 TikHub 自动读评，需另行确认。')
    .replace('在工作台选择采样深度，可读指定视频或图文的一级评论和楼中楼。','工作台经 TikHub 付费读取评论和楼中楼，需另行确认。')+extra;
  return text.replace('  const result = await fetch("./api/" + path,','  await costGate(path,options);\n  const result = await fetch("./api/" + path,')
    .replace('byId("keyword").value = canonical.url; syncInput();','byId("keyword").value = canonical.url; byId("keyword").dispatchEvent(new Event("input")); syncInput();')
    .replace('  online.hidden = direct;', '  byId("local-search").hidden = direct;\n  online.hidden = direct;')
    .replace('online.className = inDsh || liveKeywordSearch ? "primary" : "secondary";','online.className = "secondary";')
    .replace('联网发现未确认（" + err.message + "）。可用同一选题重试。','联网发现未提交或未确认（" + err.message + "）')
    .replace('inDsh ? "发现新作品"','inDsh ? "发现新作品 · 付费"')
    .replace(' : "读最新评论")',' : "读最新评论 · 付费")')
    .replace('原作品直读 · 直接读取此作品的评论和回复，时间筛选仅适用于本地关键词检索。','回车不会采集。点击读评后需确认 TikHub 费用。')
    .replace('联网发现优先深读两部有评论的作品，文本不足时最多尝试五部。查已有样本只读本机记录。','回车只查本机七日归档和抖音历史。时间筛选只用于「查已有样本」。联网发现可能自动读评。')
    +extra+';('+initSearch.toString()+')('+JSON.stringify(labels)+');\n';
}
