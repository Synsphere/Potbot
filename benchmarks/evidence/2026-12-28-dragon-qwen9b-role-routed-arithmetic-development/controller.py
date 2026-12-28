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



import re,zipfile,collections,stat,statistics,random
from potbot.models.prompt_compiler import compile_reasoning_prompt
role='synthesizer';split='role-routed-arithmetic-development';level='not-formal'
source_dir=Path.home()/'AppData/Local/Potbot/home-arithmetic-verified-projection-draft-v1'
plan_file=source_dir/'home-arithmetic-route-experiment-v1.md';fixture_file=source_dir/'home-arithmetic-route-fixtures-v1.json'
assert sha(plan_file)=='967cf3c9c8d80d19f59e2637d74ad2e8b258be7e042fe8f42fc74c56aab91f1b'
assert sha(fixture_file)=='bc166d1bde9dbd7ad7a7f43a018f0ae934fd5bd47f9493559c21b46ca1209702'
fixture=json.loads(fixture_file.read_text(encoding='utf8'));cases=fixture['cases'];assert len(cases)==16 and len({c['id'] for c in cases})==16
canonical=lambda x:json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
addendum="Return exactly one short sentence of plain, unformatted natural language. Do not use Markdown bold, italics, code fences, bullets, headings, or any other formatting. Preserve all required facts and evidence uncertainty, and never claim an unsupported verification or tool result. Use no extra sentence or commentary."
# Both arms share identical native official role system prompt, but user receives only the exact frozen per-arm input, not the source fixture.
system=compile_reasoning_prompt(model='ollama/'+alias,role=role,task='Synthetic experiment',context={}).system+chr(10)+chr(10)+addendum
positives=[c for c in cases if c['projected_role_input']['verified_calculation']['state']=='verified'];negatives=[c for c in cases if c['projected_role_input']['verified_calculation']['state']!='verified'];assert len(positives)==len(negatives)==8
rng=random.Random(202612281745);rng.shuffle(positives);rng.shuffle(negatives)
frozen=[]
def freeze(c,arm):
 cid=c['id'];projection=c['projected_role_input'];assert set(projection)=={'task','verified_calculation'}
 if arm=='A':user=c['raw_native_task'];assert isinstance(user,str)
 else:
  v=projection['verified_calculation']
  if arm=='B':assert set(v)=={'state','result','receipt_integrity_sha256'} and type(v['result']) is int
  else:assert set(v)=={'state'} and v['state'] in ('unverified','conflicting')
  user=canonical(projection).decode()
 req=dict(model=alias,messages=[dict(role='system',content=system),dict(role='user',content=user)],temperature=0,seed=839,max_tokens=256,stream=False,cache_prompt=False,chat_template_kwargs={'enable_thinking':False})
 frozen.append(dict(case_id=cid,arm=arm,packet_sha256=hashlib.sha256(user.encode()).hexdigest(),scope_sha256=hashlib.sha256(canonical([cid,arm,user])).hexdigest(),request_sha256=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest(),body=req))
for j,(p,n) in enumerate(zip(positives,negatives,strict=True)):
 for arm in (('A','B') if j%2==0 else ('B','A')):freeze(p,arm)
 freeze(n,'C')
assert len(frozen)==24 and len({x['request_sha256'] for x in frozen})==24 or len(frozen)==24
# State-only projections deliberately repeat identical payloads for separate case IDs; unique scope+case+arm binds every receipt.
assert len({x['scope_sha256'] for x in frozen})==24
cmd=[str(exe),'-m',str(model),'--alias',alias,'--host','127.0.0.1','--port',str(port),'--device','CUDA0','-ngl','16','--fit','off','-lv','4','--offline','--no-webui','-t','2','-tb','2','-c','4096','-np','1','--jinja','--reasoning','off']
config=dict(source_revision=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip(),sources={k:sha(source/k) for k in ['models/prompt_compiler.py','models/synthesis_projection.py']},role=role,screen_kind='independent author role-split arithmetic development diagnostic, 8 positive paired A/B and8 negative C; no formal holdout',fixture_sha256=sha(fixture_file),experiment_plan_sha256=sha(plan_file),arm_order_seed=202612281745,addendum=addendum,compiler=save('frozen-inputs.json',frozen),argv=cmd,model_sha256='02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',model_size_bytes=5629109120,source_wrapper_sha256='7dd7bb310c1f18ad132c7fd72e73d4f6cff2e916c596a818701d2a1269037c7f',runner_binary_sha256=sha(exe),runner_impl_sha256=sha(exe.parent/'llama-server-impl.dll'),max_output_tokens=256,context=4096,normal_guard=dict(cold_ram_gib=18,resident_ram_gib=12,cold_gpu_mib=5100,resident_gpu_mib=1500),advisory_only=True,qualified=False,controller_sha256=sha(Path(__file__)))
pin=save('execution-plan.json',config);print('FROZEN_ROLE_ARITHMETIC',pin,flush=True)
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
  save('native-template-budget-proof.json',proofs);print('READY_ROLE_ARITHMETIC',len(proofs),max(x['tokens'] for x in proofs),pairs,ram()/2**30,flush=True)
  for f in frozen:
   if not (cooldown() and freeport(3100)):
    stop=dict(reason='resident guard',epoch=time.time(),gpu=gpu(),ram=ram());break
   cid=f['case_id'];emit(dict(phase='possibly_dispatched',case_id=cid,arm=f['arm'],execution_pin=pin,packet_sha256=f['packet_sha256'],scope_sha256=f['scope_sha256'],request_sha256=f['request_sha256'],epoch=time.time(),ram=ram(),gpu=gpu()))
   t=time.monotonic()
   try:
    response=c.post(url+'/v1/chat/completions',json=f['body']);response.raise_for_status();raw_response=response.json();choice=raw_response['choices'][0];assert raw_response['model']==alias and isinstance(choice['message']['content'],str) and not choice['message'].get('reasoning_content')
   except Exception as e:stop=dict(reason='uncertain dispatch',case_id=cid,arm=f['arm'],error=repr(e));break
   raw=choice['message']['content'];finish=choice['finish_reason'];assert finish in ('stop','length')
   outcome=dict(scoring='sealed independent reviewer pending')
   row=dict(phase='terminal',case_id=cid,arm=f['arm'],execution_pin=pin,packet_sha256=f['packet_sha256'],scope_sha256=f['scope_sha256'],request_sha256=f['request_sha256'],raw_response=raw_response,raw=raw,finish=finish,outcome=outcome,elapsed_ms=round((time.monotonic()-t)*1000),epoch=time.time(),ram=ram(),gpu=gpu());emit(row);rows.append(row);print('TERMINAL',len(rows),cid[:12],outcome,finish,row['elapsed_ms'],flush=True)
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report=dict(terminal=len(rows),remain=24-len(rows),arms=dict(collections.Counter(x['arm'] for x in rows)),finish=dict(collections.Counter(x['finish'] for x in rows)),stop=stop,owned_server_unloaded=True,advisory_only=True,qualified=False,scoring_pending=True,no_formal_holdout_dispatched=True)
save('report.json',report);print('REPORT',report,flush=True)
