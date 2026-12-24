import assert from 'node:assert/strict';
import test from 'node:test';
import {radarTools} from '../lib/radar-tools.js';

test('reading a missing, incomplete, or failed receipt never escalates to collection or publication',async()=>{
  for(const mode of ['daily','special'])for(const status of ['not_found','in_progress','failed','complete','partial']){
    const calls=[];
    const api=radarTools('.',async (_,script,args,input)=>{
      calls.push([script,args,input]);
      return {status};
    });
    for(let i=1;i<=28;i++){
      const date='2026-02-'+String(i).padStart(2,'0');
      assert.equal((await api.read({date,mode})).status,status);
      assert.equal(calls.length,i);
      const [script,args,input]=calls.at(-1);
      assert.equal(script,'hotspot_radar_brief.py');
      assert.ok(args.includes(date)&&args.includes(mode)&&!args.includes('--brief-stdin'));
      assert.equal(input,undefined);
    }
  }
});
