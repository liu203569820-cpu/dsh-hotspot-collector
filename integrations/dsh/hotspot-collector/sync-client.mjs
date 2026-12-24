import {readFileSync,writeFileSync} from 'node:fs';
const read=name=>readFileSync(new URL('./lib/'+name,import.meta.url),'utf8').replace(/\r\n/g,'\n');
export function compile(v,usage,context){
const u=JSON.stringify(JSON.parse(usage));
return v.replace(/  const list=.*\n/,()=> '  const list='+u+';\n')
  .replace(/  \/\/ BEGIN GROUP LOCAL[\s\S]*?  \/\/ END GROUP LOCAL/,()=> '  // BEGIN GROUP LOCAL\n'+context.replace(/^export /gm,'').trim()+'\n  // END GROUP LOCAL');
}
const client=read('client.js');
const rendered=compile(client,read('writing/usage.json'),read('writing/context.js'));
if(process.argv.includes('--check')){
  if(rendered!==client)throw Error('Run node sync-client.mjs');
}else writeFileSync(new URL('./lib/client.js',import.meta.url),rendered);
