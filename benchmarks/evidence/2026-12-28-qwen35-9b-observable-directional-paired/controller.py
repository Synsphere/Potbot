import ctypes,json,hashlib,os,shutil,socket,subprocess,time,dataclasses,sys
from pathlib import Path
import httpx
from potbot.evaluation.agentic_model_bench import ModelTarget,Generation
from potbot.evaluation.paraphrase_benchmark import run_screen,ENTAILMENT
from potbot.evaluation.lexical_confusion_probes import lexical_cases,LEXICAL
from potbot.evaluation.paraphrase_probes import cases as paraphrase_cases,SCHEMA
from potbot.evaluation.fork_benchmark import SYSTEM,_packet
from potbot.models.model_io_adapters import adapt_input,contract_from_shape
P=Path(__file__).resolve().parent;root=P.parent;repo=Path(r"Z:\GitHub\Potbot");source=repo/'src/potbot'
model=repo/'models/ollama/blobs/sha256-02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d'
manifest=repo/'models/ollama/manifests/registry.ollama.ai/library/qwen3.5/9b-q4_K_M'
exe=root/'llamacpp-b12977-cuda124-portable/runtime/llama-server.exe'
alias='qwen3.5:9b-q4_K_M';port=11457;url=f'http://127.0.0.1:{port}';tier='standard';target=ModelTarget('dragon-qwen35-9b-partial-cuda16-lexical-standard',alias,'loopback_openai',('synthesis',),'sha256:02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',base_url=url+'/v1',max_output_tokens=96,tier='small')
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as stream:
  while chunk:=stream.read(4*1024*1024):h.update(chunk)
 return h.hexdigest()
def save(n,x):
 p=P/n;q=p.with_suffix('.tmp');q.write_text(json.dumps(x,sort_keys=True,indent=2)+'\n',encoding='utf8');os.replace(q,p);return sha(p)
def ram():
 x=(ctypes.c_ulonglong*8)();x[0]=64;assert ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(x));return x[2]
def freeport(p):
 with socket.socket() as s:s.settimeout(.25);return s.connect_ex(('127.0.0.1',p))!=0
def gpu():
 r=subprocess.check_output(['nvidia-smi','--query-gpu=memory.free,memory.used,utilization.gpu,temperature.gpu','--format=csv,noheader,nounits'],text=True,timeout=8,creationflags=subprocess.CREATE_NO_WINDOW).strip()
 f,u,util,temp=map(float,r.split(','));return dict(free_mib=f,used_mib=u,util=util,temp=temp)
resident=False
def guard():
 v=gpu();floor=1500 if resident else 4700
 if v['free_mib']<floor or v['temp']>=78 or v['util']>=85:print('GPU_GUARD',time.time(),v,'resident',resident,flush=True);return False

 if ram()<(10 if resident else 15.0)*2**30 or shutil.disk_usage('C:/').free<=10*2**30 or shutil.disk_usage('Z:/').free<=.30*2**30: print('RESOURCE_GUARD',time.time(),ram(),shutil.disk_usage('C:/').free,shutil.disk_usage('Z:/').free,flush=True);return False
 with httpx.Client(trust_env=False,timeout=3) as c:
  for x in (11438,11439,11441,11453,11455):
   if freeport(x):continue
   try:r=c.get(f'http://127.0.0.1:{x}/api/ps');r.raise_for_status();models=r.json()['models']
   except Exception:print('ENDPOINT_GUARD_ERROR',time.time(),x,flush=True);return False
   if models:print('ENDPOINT_BUSY_GUARD',time.time(),x,flush=True);return False
 return True

import random,collections,re,statistics
priorroot=root/'run526-qwen35-9b-partial-cuda16-lexical-standard'
prior=json.loads((priorroot/'plan.json').read_text()); assert sha(priorroot/'extended-frozen.json')==prior['split']['extended']['sha256']
frozen=json.loads((priorroot/'extended-frozen.json').read_text());oldsc=json.loads((priorroot/'screen-frozen.json').read_text())
assert len(frozen)==10 and not {x['reference']['case_id'] for x in frozen}&{x['reference']['case_id'] for x in oldsc}
refs={c.case_id:c for c in lexical_cases('standard','extended')};assert {x['reference']['case_id'] for x in frozen}==set(refs)
assert all(dataclasses.asdict(refs[x['reference']['case_id']])==x['reference'] for x in frozen)
adapter=('Before answering, evaluate whether A entails B and whether B entails A independently. Preserve who did what to whom, relation direction, narrower versus broader sense, quantities, negation and modality. A narrower sense may entail a broader sense without the inverse. Independently evaluate whether the two statements can both be true in the same situation. Use uncertain when a judgment cannot be made. Return only the requested JSON object, without prose.')
enum=['yes','no','uncertain']; wrapper=dict(type='object',properties={k:dict(type='string',enum=enum) for k in ('forward','reverse','compatible')},required=['forward','reverse','compatible'],additionalProperties=False)
map_spec={'forward=yes,reverse=yes,compatible=yes':'equivalent','forward=yes,reverse=no,compatible=yes':'forward_only','forward=no,reverse=yes,compatible=yes':'reverse_only','forward=no,reverse=no,compatible=yes':'neither','forward=no,reverse=no,compatible=no':'contradiction','uncertain_in_any_field':'uncertain','any_positive_entailment_and_incompatible':'invalid_format'}
shared=dict(model=alias,temperature=0,seed=839,max_tokens=96,stream=False,cache_prompt=False,chat_template_kwargs={'enable_thinking':False})
config={}
for arm in ('original','observable'):
 config[arm]=dict(arm=arm,shared=shared,adapter=adapter if arm=='observable' else None,output_schema=wrapper if arm=='observable' else frozen[0]['schema'],mapping=map_spec if arm=='observable' else None)
config_sha={a:save('config-'+a+'.json',v) for a,v in config.items()}
rng=random.Random(839);ids=[x['reference']['case_id'] for x in frozen];rng.shuffle(ids);orig_first=set(ids[:5]);order=[(cid,a) for cid in ids for a in (('original','observable') if cid in orig_first else ('observable','original'))]
requests={}
for f in frozen:
 ref=f['reference'];cid=ref['case_id'];u=f['packet']['user'];sys0=f['packet']['system'];assert u==ref['prompt'] and u.count('Return only JSON with string field relation.')==1
 for arm in ('original','observable'):
  sys=sys0 if arm=='original' else sys0+'\n'+adapter
  user=u if arm=='original' else u.replace('Return only JSON with string field relation.','Return only JSON with exactly three string fields forward, reverse, compatible; each must be yes, no, or uncertain.')
  packet=_packet(target,user,sys);schema=f['schema'] if arm=='original' else wrapper
  req=dict(shared,messages=[dict(role='system',content=packet.system),dict(role='user',content=packet.user)],response_format={'type':'json_schema','json_schema':{'name':'public_semantic_answer','schema':schema,'strict':True}})
  requests[(cid,arm)]=dict(case_id=cid,arm=arm,config_sha256=config_sha[arm],packet_sha256=packet.identity,request_sha256=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest(),body=req)
assert len(requests)==20
input_sha=save('frozen-requests.json',[requests[k] for k in order]);reference_sha=save('separate-scoring-references.json',[dataclasses.asdict(refs[c]) for c in ids])
paths=['evaluation/semantic_probes.py','evaluation/paraphrase_benchmark.py','evaluation/paraphrase_probes.py','evaluation/lexical_confusion_probes.py','evaluation/fork_benchmark.py','evaluation/benchmark_journal.py','models/model_io_adapters.py','evaluation/agentic_model_bench.py'];assert {p:sha(source/p) for p in paths}==prior['sources']
commit=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
cmd=[str(exe),'-m',str(model),'--alias',alias,'--host','127.0.0.1','--port',str(port),'--device','CUDA0','-ngl','16','--fit','off','-lv','4','--offline','--no-webui','-t','2','-tb','2','-c','2048','-np','1','--jinja','--reasoning','off']
plan=dict(advisory_only=True,qualified=False,source_commit=commit,sources=prior['sources'],model_sha256=prior['artifact_sha256_verified_preflight'],weight_size=5629109120,manifest_sha256=prior['manifest_sha256'],runner_binary=sha(exe),runner_impl=sha(exe.parent/'llama-server-impl.dll'),runtime_receipt=sha(exe.parent.parent/'runtime-receipt.json'),prior_extended_sha256=prior['split']['extended']['sha256'],prior_plan_sha256=sha(priorroot/'plan.json'),config_sha256=config_sha,inputs_sha256=input_sha,scoring_references_sha256=reference_sha,argv=cmd,order=order,first_arm_counts={'original':5,'observable':5},scope='new untouched extended cohort, same 10 refs in both arms, no replay old screen',authorization='user approved bounded paired experiment; temporary RAM cold15/resident10; cold GPU4700/resident1500; no persistent changes',cold_guard_gib=15,resident_guard_gib=10,cold_gpu_mib=4700,prior_normal_cold_gpu_mib=4800,prior_observed_same_profile_gpu_delta_mib=2965,resident_gpu_mib=1500,max_requests=20,cold_timeout_s=180,request_timeout_s=90,controller_sha256=sha(Path(__file__)))
pin=save('plan.json',plan);print('FROZEN_PAIRED',pin,config_sha,flush=True)
if not (freeport(port) and guard()):
 save('predispatch-stop.json',dict(epoch=time.time(),gpu=gpu(),ram=ram(),dispatch_count=0,screen_pairs_untouched=10,reason='fresh initial authoritative resource preflight'));raise SystemExit(0)
assert sha(model)==plan['model_sha256'] and model.stat().st_size==plan['weight_size'] and sha(manifest)==plan['manifest_sha256']
def unique(pairs):
 d={}
 for k,v in pairs:
  if k in d:raise ValueError('duplicate field')
  d[k]=v
 return d
def normalize(arm,raw):
 try:o=json.loads(raw,object_pairs_hook=unique)
 except (ValueError,TypeError):return None,'invalid_format'
 if not isinstance(o,dict):return None,'invalid_format'
 if arm=='original':
  if set(o)!={'relation'} or o['relation'] not in ('equivalent','forward_only','reverse_only','contradiction','neither','uncertain'):return None,'invalid_format'
  return o['relation'],'ok'
 if set(o)!={'forward','reverse','compatible'} or any(o[k] not in enum for k in o):return None,'invalid_format'
 a,b,c=o['forward'],o['reverse'],o['compatible']
 if c=='no' and 'yes' in (a,b):return None,'invalid_format'
 if 'uncertain' in (a,b,c):return 'uncertain','ok'
 return {('yes','yes','yes'):'equivalent',('yes','no','yes'):'forward_only',('no','yes','yes'):'reverse_only',('no','no','yes'):'neither',('no','no','no'):'contradiction'}.get((a,b,c)), 'ok'
def emit(obj):
 with (P/'journal.jsonl').open('a',encoding='utf8') as f:f.write(json.dumps(obj,sort_keys=True,allow_nan=False)+'\n');f.flush();os.fsync(f.fileno())
rows=[];stop=None
with (P/'server.log').open('w',encoding='utf8') as log,httpx.Client(trust_env=False,timeout=90) as c:
 if not (guard() and freeport(port)):
  save('predispatch-stop.json',dict(epoch=time.time(),gpu=gpu(),ram=ram(),dispatch_count=0,screen_pairs_untouched=10,reason='final pre-load resource guard'));raise SystemExit(0)
 baseline=gpu();save('cold-preflight.json',dict(epoch=time.time(),gpu=baseline,ram=ram(),C_free=shutil.disk_usage('C:/').free,Z_free=shutil.disk_usage('Z:/').free))
 proc=subprocess.Popen(cmd,stdout=log,stderr=log,cwd=exe.parent,creationflags=subprocess.CREATE_NO_WINDOW)
 try:
  save('server.json',dict(pid=proc.pid,ram=ram()));start=time.monotonic()
  while time.monotonic()-start<180:
   if proc.poll() is not None:raise RuntimeError('server exited')
   try:
    if c.get(url+'/health',timeout=1).json().get('status')=='ok':break
   except Exception:pass
   time.sleep(.5)
  else:raise TimeoutError('cold load')
  txt=(P/'server.log').read_text(encoding='utf8',errors='replace');pairs=re.findall(r'offloaded\s+(\d+)\s*/\s*(\d+)\s+layers',txt,re.I);v=gpu()
  save('cold-start.json',dict(seconds=time.monotonic()-start,ram=ram(),gpu=v,offloaded_layers=pairs))
  assert pairs and all(int(a)==16 and int(b)>16 for a,b in pairs) and v['used_mib']-baseline['used_mib']>=1800 and v['free_mib']>=1500
  resident=True;assert guard();print('READY_GPU',pairs,v,ram()/2**30,flush=True)
  for cid,arm in order:
   if not guard():
    stop=dict(reason='resident guard',epoch=time.time(),gpu=gpu(),ram=ram());break
   f=requests[(cid,arm)];emit(dict(phase='possibly_dispatched',case_id=cid,arm=arm,plan_sha256=pin,request_sha256=f['request_sha256'],config_sha256=f['config_sha256'],packet_sha256=f['packet_sha256'],epoch=time.time(),ram=ram(),gpu=gpu()))
   t=time.monotonic()
   try:
    response=c.post(url+'/v1/chat/completions',json=f['body']);response.raise_for_status();raw_response=response.json();choice=raw_response['choices'][0];assert raw_response['model']==alias and isinstance(choice['message']['content'],str) and not choice['message'].get('reasoning_content')
   except Exception as e:
    stop=dict(reason='uncertain dispatch',case_id=cid,arm=arm,error=repr(e));break
   raw=choice['message']['content']; norm,status=normalize(arm,raw) if choice['finish_reason']=='stop' else (None,'invalid_format')
   outcome=refs[cid].outcome(json.dumps({'relation':norm}) if norm is not None else None)
   row=dict(phase='terminal',case_id=cid,arm=arm,request_sha256=f['request_sha256'],plan_sha256=pin,config_sha256=f['config_sha256'],packet_sha256=f['packet_sha256'],raw_response=raw_response,raw=raw,normalized_relation=norm,normalization_status=status,expected_relation=refs[cid].relation,outcome=outcome,elapsed_ms=round((time.monotonic()-t)*1000),ram=ram(),gpu=gpu())
   emit(row);rows.append(row);print('TERMINAL',len(rows),cid,arm,outcome,row['elapsed_ms'],flush=True)
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
summary={a:dict(terminal=sum(x['arm']==a for x in rows),outcomes=dict(collections.Counter(x['outcome'] for x in rows if x['arm']==a)),median_ms=statistics.median([x['elapsed_ms'] for x in rows if x['arm']==a]) if any(x['arm']==a for x in rows) else None) for a in config}
paired=[(next(x for x in rows if x['case_id']==cid and x['arm']=='original'),next(x for x in rows if x['case_id']==cid and x['arm']=='observable')) for cid in ids if all(any(x['case_id']==cid and x['arm']==a for x in rows) for a in config)]
report=dict(summaries=summary,paired=len(paired),correct_to_wrong=sum(a['outcome']=='correct' and b['outcome']!='correct' for a,b in paired),wrong_to_correct=sum(a['outcome']!='correct' and b['outcome']=='correct' for a,b in paired),stop=stop,owned_server_unloaded=True,remaining=20-len(rows),advisory_only=True,qualified=False);save('report.json',report);print('REPORT',report,flush=True)
