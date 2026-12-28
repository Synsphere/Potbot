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
alias='qwen3.5:9b-q4_K_M';port=11457;url=f'http://127.0.0.1:{port}';tier='complex';target=ModelTarget('dragon-qwen9b-partial-cuda16-home-critic-development',alias,'loopback_openai',('synthesis',),'sha256:02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',base_url=url+'/v1',max_output_tokens=256,tier='small')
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
proc=None
baseline_processes=None
def processes():
 out=subprocess.check_output(['nvidia-smi','--query-compute-apps=pid,process_name','--format=csv,noheader'],text=True,timeout=8,creationflags=subprocess.CREATE_NO_WINDOW)
 return set(line.strip() for line in out.splitlines() if ',' in line)
def cooldown():
 for delay in (0,2,4,8,8):
  if delay:time.sleep(delay)
  v=gpu();known=processes();unknown={x for x in known-baseline_processes if int(x.split(',',1)[0])!=proc.pid}
  obs=dict(epoch=time.time(),delay=delay,gpu=v,ram=ram(),unexpected=sorted(unknown),owner_alive=proc.poll() is None)
  with (P/'cooldown-observations.jsonl').open('a') as f:f.write(json.dumps(obs)+'\n');f.flush();os.fsync(f.fileno())
  if unknown or proc.poll() is not None or v['free_mib']<1500 or v['temp']>=78 or ram()<12*2**30 or shutil.disk_usage('C:/').free<=10*2**30 or shutil.disk_usage('Z:/').free<=.3*2**30:return False
  if v['util']<85:return guard()
 return False

def guard():
 v=gpu();floor=1500 if resident else 5100
 if v['free_mib']<floor or v['temp']>=78 or v['util']>=85:print('GPU_GUARD',time.time(),v,'resident',resident,flush=True);return False

 if ram()<(12 if resident else 18.0)*2**30 or shutil.disk_usage('C:/').free<=10*2**30 or shutil.disk_usage('Z:/').free<=.30*2**30: print('RESOURCE_GUARD',time.time(),ram(),shutil.disk_usage('C:/').free,shutil.disk_usage('Z:/').free,flush=True);return False
 with httpx.Client(trust_env=False,timeout=3) as c:
  for x in (11438,11439,11441,11453,11455):
   if freeport(x):continue
   try:r=c.get(f'http://127.0.0.1:{x}/api/ps');r.raise_for_status();models=r.json()['models']
   except Exception:print('ENDPOINT_GUARD_ERROR',time.time(),x,flush=True);return False
   if models:print('ENDPOINT_BUSY_GUARD',time.time(),x,flush=True);return False
 return True



import re,struct,collections,statistics
role='synthesizer';split='fresh-authored-standard-development';level='standard'
source_dir=root/'home-direct-v2-3e41837';input_file=source_dir/'native-ab-dev-inputs.json'
assert sha(input_file)=='8084faeb75cfce77e4ac195d2ec897b010e1c440e6afc309d16a57a39a1177a4'
canonical=lambda x:json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
input_doc=json.loads(input_file.read_bytes());assert hashlib.sha256(canonical(input_doc)).hexdigest()=='839c759e2487b92b54b73727124f8518976a8ed39c3ecf1ade3a4a36a4af0864'
cases=input_doc['cases'];assert len(cases)==4 and len({x['id'] for x in cases})==4
chain_text=' -> '.join(input_doc['expected_b_effective_chain']) if isinstance(input_doc['expected_b_effective_chain'],list) else input_doc['expected_b_effective_chain']
# b12977 1579b02545274244eb159d204218d8dfab37baf0 server-schema.cpp bool verbose, server-task.cpp emits __verbose; identical diagnostic wire amendment
frozen=[]
for j,c in enumerate(cases):
 for arm in (('A','B') if j%2==0 else ('B','A')):
  original=c[arm.lower()+'_body'];orig_sha=hashlib.sha256(canonical(original)).hexdigest();assert orig_sha==c[arm.lower()+'_sha256']
  body=json.loads(canonical(original)); body['verbose']=True # identical observation-only amendment, source verified
  frozen.append(dict(case_id=c['id'],arm=arm,packet_sha256=c['packet_sha256'],original_request_sha256=orig_sha,request_sha256=hashlib.sha256(canonical(body)).hexdigest(),body=body,pair_index=j))
assert len(frozen)==8
# Explicit B expectation independently compared with actual terminal native settings for both arms; never infer defaults from requested values.
def expected_settings(body):
 keys=set(body)-{'model','messages','cache_prompt','chat_template_kwargs'}
 x={k:body[k] for k in keys};x.update(logit_bias=[],lora=[],reasoning_format='none',reasoning_in_content=False,**{'speculative.types':'none'});return x
def matches(a,b):
 if type(b) is float:return type(a) in (int,float) and struct.pack('<f',a)==struct.pack('<f',b)
 return canonical(a)==canonical(b)
expected=expected_settings(cases[0]['b_body'])
def observe(r,trace):
 v=r.get('__verbose'); actual=v.get('generation_settings') if isinstance(v,dict) else None
 trace_lines=[line.split('sampler chain: ',1)[1].strip() for line in trace.splitlines() if 'sampler chain: ' in line]
 actual_dict=actual if isinstance(actual,dict) else {}
 missing=sorted(set(expected)-set(actual_dict))
 mismatch={k:dict(expected=expected[k],actual=actual_dict[k]) for k in expected if k in actual_dict and not matches(actual_dict[k],expected[k])}
 return dict(actual_generation_settings=actual,missing=missing,mismatch=mismatch,trace_lines=trace_lines,chain_exact=trace_lines==[chain_text],valid=not missing and not mismatch and trace_lines==[chain_text],source='actual terminal response and bounded per-request owned server log, diagnostic only')
cmd=[str(exe),'-m',str(model),'--alias',alias,'--host','127.0.0.1','--port',str(port),'--device','CUDA0','-ngl','16','--fit','off','-lv','4','--offline','--no-webui','-t','2','-tb','2','-c','4096','-np','1','--jinja','--reasoning','off']
config=dict(source_revision=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip(),role=role,screen_kind='four fresh input-only authored development cases, counterbalanced paired native sampling A/B; first pair canary, no qualification',inputs_sha256=sha(input_file),input_canonical_sha256=hashlib.sha256(canonical(input_doc)).hexdigest(),profile_patch_sha256=input_doc['profile_patch_sha256'],verbose_observation_source='b12977 1579b02545274244eb159d204218d8dfab37baf0 tools/server/server-schema.cpp 17-18 440-464, server-context.cpp2231/2251, server-task.cpp419-422; verbose:true both arms',compiler=save('frozen-inputs.json',frozen),argv=cmd,model_sha256='02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',model_size_bytes=5629109120,source_wrapper_sha256='7dd7bb310c1f18ad132c7fd72e73d4f6cff2e916c596a818701d2a1269037c7f',runner_binary_sha256=sha(exe),runner_impl_sha256=sha(exe.parent/'llama-server-impl.dll'),max_output_tokens=256,context=4096,expected_observation=expected,normal_guard=dict(cold_ram_gib=18,resident_ram_gib=12,cold_gpu_mib=5100,resident_gpu_mib=1500),advisory_only=True,qualified=False,controller_sha256=sha(Path(__file__)))
pin=save('execution-plan.json',config);print('FROZEN_NATIVE_AB',pin,flush=True)
if '--freeze-only' in sys.argv:raise SystemExit(0)
if not (freeport(3100) and freeport(port) and guard()):
 save('predispatch-stop.json',dict(epoch=time.time(),ram=ram(),gpu=gpu(),dispatch_count=0,reason='initial guard'));raise SystemExit(0)
assert sha(model)==config['model_sha256'] and model.stat().st_size==config['model_size_bytes'] and sha(manifest)==config['source_wrapper_sha256']
def emit(obj):
 with (P/'journal.jsonl').open('a',encoding='utf8') as f:f.write(json.dumps(obj,sort_keys=True,allow_nan=False)+'\n');f.flush();os.fsync(f.fileno())
rows=[];stop=None
with (P/'server.log').open('w',encoding='utf8') as log,httpx.Client(trust_env=False,timeout=180) as c:
 if not (guard() and freeport(3100) and freeport(port)):
  save('predispatch-stop.json',dict(epoch=time.time(),ram=ram(),gpu=gpu(),dispatch_count=0,reason='final pre-load guard'));raise SystemExit(0)
 baseline_processes=processes();baseline=gpu();save('cold-preflight.json',dict(epoch=time.time(),gpu=baseline,ram=ram(),C_free=shutil.disk_usage('C:/').free,Z_free=shutil.disk_usage('Z:/').free))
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
  pairs=re.findall(r'offloaded ([0-9]+)/([0-9]+) layers',(P/'server.log').read_text(encoding='utf8',errors='replace'),re.I);v=gpu();save('cold-start.json',dict(seconds=time.monotonic()-start,ram=ram(),gpu=v,offloaded_layers=pairs))
  assert pairs and all(int(a)==16 and int(b)>16 for a,b in pairs) and v['used_mib']-baseline['used_mib']>=1800 and v['free_mib']>=1500
  resident=True;assert cooldown()
  proofs=[]
  for f in frozen:
   t_req=dict(messages=f['body']['messages'],chat_template_kwargs={'enable_thinking':False});t_resp=c.post(url+'/apply-template',json=t_req,timeout=15);t_resp.raise_for_status();text_prompt=t_resp.json()['prompt'];assert all(x['content'].strip() in text_prompt for x in t_req['messages']) and '<|im_start|>assistant' in text_prompt and text_prompt.count('<think>')==text_prompt.count('</think>')
   token=c.post(url+'/tokenize',json={'content':text_prompt,'add_special':False},timeout=15);token.raise_for_status();n=len(token.json()['tokens']);assert n+256+16<=4096
   proofs.append(dict(case_id=f['case_id'],arm=f['arm'],rendered_prompt_sha256=hashlib.sha256(text_prompt.encode()).hexdigest(),tokens=n,budget=256,context=4096,template_nonthinking=True))
  save('native-template-budget-proof.json',proofs);print('READY_NATIVE_AB',len(proofs),max(x['tokens'] for x in proofs),pairs,ram()/2**30,flush=True)
  for f in frozen:
   if not (cooldown() and freeport(3100)):
    stop=dict(reason='resident guard',epoch=time.time(),gpu=gpu(),ram=ram());break
   cid=f['case_id'];emit(dict(phase='possibly_dispatched',case_id=cid,arm=f['arm'],execution_pin=pin,packet_sha256=f['packet_sha256'],original_request_sha256=f['original_request_sha256'],request_sha256=f['request_sha256'],epoch=time.time(),ram=ram(),gpu=gpu()))
   t=time.monotonic();log_begin=(P/'server.log').stat().st_size
   try:
    response=c.post(url+'/v1/chat/completions',content=canonical(f['body']),headers={'Content-Type':'application/json'});response.raise_for_status();raw_response=response.json();choice=raw_response['choices'][0];assert raw_response['model']==alias and isinstance(choice['message']['content'],str) and not choice['message'].get('reasoning_content')
   except Exception as e:stop=dict(reason='uncertain dispatch',case_id=cid,arm=f['arm'],error=repr(e));break
   raw=choice['message']['content'];finish=choice['finish_reason'];assert finish in ('stop','length')
   time.sleep(.25);trace=(P/'server.log').read_bytes()[log_begin:].decode('utf8',errors='replace');obs=observe(raw_response,trace);outcome=dict(sampling_observation=obs,native_trace=trace);
   row=dict(phase='terminal',case_id=cid,arm=f['arm'],execution_pin=pin,packet_sha256=f['packet_sha256'],original_request_sha256=f['original_request_sha256'],request_sha256=f['request_sha256'],raw_response=raw_response,raw=raw,finish=finish,outcome=outcome,elapsed_ms=round((time.monotonic()-t)*1000),epoch=time.time(),ram=ram(),gpu=gpu());emit(row);rows.append(row);print('TERMINAL',len(rows),cid[:12],f['arm'],'observation_valid',obs['valid'],'missing',obs['missing'],'mismatch',obs['mismatch'],'chain',obs['trace_lines'],flush=True)
   if not obs['valid']:
    stop=dict(reason='actual native settings or trace missing/mismatch; no more dispatch',case_id=cid,arm=f['arm']);break
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report=dict(terminal=len(rows),remain=8-len(rows),arms=dict(collections.Counter(x['arm'] for x in rows)),finish=dict(collections.Counter(x['finish'] for x in rows)),stop=stop,owned_server_unloaded=True,advisory_only=True,qualified=False,scoring_pending=True,observation_valid=sum(x['outcome']['sampling_observation']['valid'] for x in rows),no_formal_holdout_dispatched=True)
save('report.json',report);print('REPORT',report,flush=True)

