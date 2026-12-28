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



import re,zipfile,collections,stat,statistics
from potbot.evaluation.home_free_text_bench import stage_cases,grade_batch
from potbot.evaluation.home_free_text_dev_v21 import audit as audit21,manifest as manifest21
from potbot.models.synthesis_projection import project_verified_synthesis
role='synthesizer';split='development';level='complex'
cases=stage_cases(split=split,level=level);refs={x.id:x for x in cases};assert len(refs)==12
# Official development namespace 10000; no locked holdout generation, prompt or reference data touched.
paths=list(root.glob('run*/frozen-inputs.json'))+list(root.glob('run*/separate-scoring-references.json'))+list(root.glob('run*/execution-plan.json'))+list(root.glob('*home*evidence.zip'))+list((repo/'benchmarks/evidence').rglob('*.zip'))
tokens={x.id.encode() for x in cases}
def canonical(x):return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
facts_sha={x.id:hashlib.sha256(canonical(dict(task=x.task,context=project_verified_synthesis(x.context)))).hexdigest() for x in cases}
tokens|={x.encode() for x in facts_sha.values()}
tasks={x.task.encode() for x in cases}
seen=[]
for f in paths:
 if P in f.parents:continue
 if f.suffix=='.zip':
  with zipfile.ZipFile(f) as z:
   for item in z.infolist():
    if item.filename.endswith(('.json','.jsonl')) and item.file_size<20000000 and any(k in item.filename.lower() for k in ('frozen','screen','holdout','dev','train','plan','reference')):
     raw=z.read(item.filename);assert not any(k in raw for k in tokens|tasks),(str(f),item.filename);seen.append([str(f),item.filename,hashlib.sha256(raw).hexdigest()])
 else:
  raw=f.read_bytes();assert not any(k in raw for k in tokens|tasks),str(f);seen.append([str(f),None,hashlib.sha256(raw).hexdigest()])
save('historical-overlap-audit.json',dict(prior_members=seen,case_ids=sorted(refs),facts_sha256=facts_sha,exact_id_facts_hash_task_overlap=0,namespace='official complex development12000, distinct from complex screen22000 and holdout32000; holdout not generated'))
addendum="Return exactly one short sentence of plain, unformatted natural language. Do not use Markdown bold, italics, code fences, bullets, headings, or any other formatting. Preserve all required facts and evidence uncertainty, and never claim an unsupported verification or tool result. Use no extra sentence or commentary."
frozen=[]
for case in cases:
 packet=case.packet('ollama/'+alias);system=packet.system+chr(10)+chr(10)+addendum
 req=dict(model=alias,messages=[dict(role='system',content=system),dict(role='user',content=packet.user)],temperature=0,seed=839,max_tokens=256,stream=False,cache_prompt=False,chat_template_kwargs={'enable_thinking':False})
 frozen.append(dict(case_id=case.id,packet_sha256=packet.identity,adapted_prompt_sha256=hashlib.sha256(canonical([system,packet.user])).hexdigest(),request_sha256=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest(),body=req))
save('separate-scoring-references.json',[dict(id=x.id,family=x.family,mode=x.mode,task=x.task,reference=x.reference,accepted=x.accepted) for x in cases])
cmd=[str(exe),'-m',str(model),'--alias',alias,'--host','127.0.0.1','--port',str(port),'--device','CUDA0','-ngl','16','--fit','off','-lv','4','--offline','--no-webui','-t','2','-tb','2','-c','4096','-np','1','--jinja','--reasoning','off']
config=dict(source_revision=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip(),sources={k:sha(source/k) for k in ['evaluation/home_free_text_bench.py','evaluation/home_free_text_dev_v21.py','evaluation/home_free_text_dev.py','models/synthesis_projection.py','models/prompt_compiler.py']},role=role,split=split,level=level,screen_kind='official fresh complex development12 only, no formal holdout',addendum=addendum,compiler=save('frozen-inputs.json',frozen),reference_sha=sha(P/'separate-scoring-references.json'),argv=cmd,model_sha256='02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',model_size_bytes=5629109120,source_wrapper_sha256='7dd7bb310c1f18ad132c7fd72e73d4f6cff2e916c596a818701d2a1269037c7f',runner_binary_sha256=sha(exe),runner_impl_sha256=sha(exe.parent/'llama-server-impl.dll'),max_output_tokens=256,context=4096,v21_manifest=manifest21(split,level),normal_guard=dict(cold_ram_gib=18,resident_ram_gib=12,cold_gpu_mib=5100,resident_gpu_mib=1500),advisory_only=True,qualified=False,controller_sha256=sha(Path(__file__)))
pin=save('execution-plan.json',config);print('FROZEN_PLAIN_HOME',pin,flush=True)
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
   proofs.append(dict(case_id=f['case_id'],rendered_prompt_sha256=hashlib.sha256(text_prompt.encode()).hexdigest(),tokens=n,budget=256,context=4096,template_nonthinking=True))
  save('native-template-budget-proof.json',proofs);print('READY_PLAIN_HOME',len(proofs),max(x['tokens'] for x in proofs),pairs,ram()/2**30,flush=True)
  for f in frozen:
   if not (cooldown() and freeport(3100)):
    stop=dict(reason='resident guard',epoch=time.time(),gpu=gpu(),ram=ram());break
   cid=f['case_id'];emit(dict(phase='possibly_dispatched',case_id=cid,execution_pin=pin,packet_sha256=f['packet_sha256'],adapted_prompt_sha256=f['adapted_prompt_sha256'],request_sha256=f['request_sha256'],epoch=time.time(),ram=ram(),gpu=gpu()))
   t=time.monotonic()
   try:
    response=c.post(url+'/v1/chat/completions',json=f['body']);response.raise_for_status();raw_response=response.json();choice=raw_response['choices'][0];assert raw_response['model']==alias and isinstance(choice['message']['content'],str) and not choice['message'].get('reasoning_content')
   except Exception as e:stop=dict(reason='uncertain dispatch',case_id=cid,error=repr(e));break
   raw=choice['message']['content'];finish=choice['finish_reason'];assert finish in ('stop','length')
   outcome=dict(v1_pass=refs[cid].accepts(raw,finish),v21_advisory=audit21(split,level,cid,raw,finish))
   row=dict(phase='terminal',case_id=cid,execution_pin=pin,packet_sha256=f['packet_sha256'],adapted_prompt_sha256=f['adapted_prompt_sha256'],request_sha256=f['request_sha256'],raw_response=raw_response,raw=raw,finish=finish,outcome=outcome,elapsed_ms=round((time.monotonic()-t)*1000),epoch=time.time(),ram=ram(),gpu=gpu());emit(row);rows.append(row);print('TERMINAL',len(rows),cid[:12],outcome,finish,row['elapsed_ms'],flush=True)
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report=dict(terminal=len(rows),remain=12-len(rows),v1=grade_batch(split=split,level=level,responses={x['case_id']:(x['raw'],x['finish']) for x in rows}),v21_advisory=dict(collections.Counter(x['outcome']['v21_advisory']['advisory_status'] for x in rows)),stop=stop,owned_server_unloaded=True,advisory_only=True,qualified=False,no_formal_holdout_dispatched=True)
save('report.json',report);print('REPORT',report,flush=True)


