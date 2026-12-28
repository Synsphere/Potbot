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
alias='qwen3.5:9b-q4_K_M';port=11457;url=f'http://127.0.0.1:{port}';tier='standard';target=ModelTarget('dragon-qwen9b-partial-cuda16-paraphrase-recognition-simple',alias,'loopback_openai',('synthesis',),'sha256:02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',base_url=url+'/v1',max_output_tokens=256,tier='small')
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


import re,collections,statistics
from potbot.evaluation.semantic_probes import ENTAILMENT,entailment_cases
from potbot.evaluation.paraphrase_benchmark import run_screen
from potbot.evaluation.paraphrase_benchmark import _run
SUBSET='potbot-paraphrase-recognition-subset-advisory-v1'
tiers=('simple',); frozen=[]; references=[]; chosen={}
for tier in tiers:
 for split in ('screen','extended'):
  all_rows=paraphrase_cases(tier,split);assert len(all_rows)==(12 if split=="screen" else 72);rows=tuple(x for x in all_rows if x.mode=="recognition");assert len(rows)==(6 if split=="screen" else 36); selected=[]
  for case in rows:
   refs=dataclasses.asdict(case); contract=contract_from_shape({case.answer_key:''});a=adapt_input('raw-v1',alias,SYSTEM,case.prompt,contract);packet=_packet(target,a.user,a.system)
   selected.append(dict(reference=refs,packet=dict(identity=packet.identity,system=packet.system,user=packet.user),schema=contract.schema))
   if split=='extended':chosen[packet.identity]=(case,contract.schema,packet);frozen.append(dict(tier=tier,case_id=case.case_id,packet=dict(identity=packet.identity,system=packet.system,user=packet.user),schema=contract.schema));references.append(refs)
  save(tier+'-'+split+'-frozen.json',selected)
assert not {x['case_id'] for x in frozen}&{x['case_id'] for x in json.loads((root/'run553-qwen9b-direct4096-paraphrase-simple-screen/screen-inputs.json').read_text())}
prior=json.loads((root/'run553-qwen9b-direct4096-paraphrase-simple-screen/simple-extended-frozen.json').read_text());prior={x['reference']['case_id']:x for x in prior if x['reference']['mode']=='recognition'}
current=json.loads((P/'simple-extended-frozen.json').read_text());assert len(prior)==len(current)==36 and all(x['reference']==prior[x['reference']['case_id']]['reference'] and x['packet']['system']==prior[x['reference']['case_id']]['packet']['system'] and x['packet']['user']==prior[x['reference']['case_id']]['packet']['user'] and x['schema']==prior[x['reference']['case_id']]['schema'] for x in current)
assert len(frozen)==36 and len(chosen)==36 and len({x['case_id'] for x in frozen})==36
for tier in tiers:
 assert not {c.case_id for c in paraphrase_cases(tier,'screen')}&{c.case_id for c in paraphrase_cases(tier,'extended')}
cmd=[str(exe),'-m',str(model),'--alias',alias,'--host','127.0.0.1','--port',str(port),'--device','CUDA0','-ngl','16','--fit','off','-lv','4','--offline','--no-webui','-t','2','-tb','2','-c','4096','-np','1','--jinja','--reasoning','off']
paths=['evaluation/semantic_probes.py','evaluation/paraphrase_benchmark.py','evaluation/paraphrase_probes.py','evaluation/advanced_semantic_probes.py','evaluation/fork_benchmark.py','evaluation/benchmark_journal.py','models/model_io_adapters.py','evaluation/agentic_model_bench.py']
old=root/'run581-qwen9b-direct4096-paraphrase-recognition-simple-extended-first12'
prior_run=root/'run583-qwen9b-direct4096-paraphrase-recognition-simple-extended-next12'
plan=json.loads((old/'execution-plan.json').read_text());pin=sha(old/'execution-plan.json')
assert plan['argv']==cmd and plan['source_revision']==subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
assert all(sha(source/k)==v for k,v in plan['sources'].items()) and sha(exe)==plan['runner_binary_sha256'] and sha(exe.parent/'llama-server-impl.dll')==plan['runner_impl_sha256']
assert json.loads(json.dumps(frozen))==json.loads((old/'extended-inputs.json').read_text()) and json.loads(json.dumps(references))==json.loads((old/'separate-extended-references.json').read_text())
done=set();next_ids=[]
for t in tiers:
 prev=[json.loads(x) for x in (P/t/'journal.jsonl').read_text().splitlines()];assert len(prev)==48
 settled={x['case_id'] for x in prev if x['phase']=='terminal'};assert len(settled)==24 and {x['case_id'] for x in prev if x['phase']=='possibly_dispatched'}==settled
 assert sha(P/t/'journal.jsonl')==sha(prior_run/t/'journal.jsonl') and sha(P/t/'manifest.json')==sha(prior_run/t/'manifest.json')
 done.update(settled);remaining=[x['case_id'] for x in frozen if x['tier']==t and x['case_id'] not in settled];assert len(remaining)==12
 next_ids.extend(remaining[:12])
assert len(next_ids)==12 and not set(next_ids)&done
save('resume-supervision-plan.json',dict(execution_pin=pin,prior_journals={t:sha(prior_run/t/'journal.jsonl') for t in tiers},prior_manifests={t:sha(prior_run/t/'manifest.json') for t in tiers},supervision_controller_sha256=sha(Path(__file__)),next_ids=next_ids,normal_guard=plan['normal_guard']))
print('FROZEN_NEXT12',next_ids,flush=True)
if not (freeport(3100) and freeport(port) and guard()):
 save('predispatch-stop.json',dict(epoch=time.time(),ram=ram(),gpu=gpu(),dispatch_count=0,reason='initial guard'));raise SystemExit(0)
assert sha(model)==plan['model_sha256'] and model.stat().st_size==plan['model_size_bytes'] and sha(manifest)==plan['source_wrapper_sha256']
wire=[];reports={}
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
  txt=(P/'server.log').read_text(encoding='utf8',errors='replace');pairs=re.findall(r'offloaded ([0-9]+)/([0-9]+) layers',txt,re.I);v=gpu()
  save('cold-start.json',dict(seconds=time.monotonic()-start,ram=ram(),gpu=v,offloaded_layers=pairs))
  assert pairs and all(int(a)==16 and int(b)>16 for a,b in pairs) and v['used_mib']-baseline['used_mib'] >=1800 and v['free_mib']>=1500
  resident=True;assert cooldown()
  first=frozen[0]['packet']; t_req=dict(messages=[dict(role='system',content=first['system']),dict(role='user',content=first['user'])],chat_template_kwargs={'enable_thinking':False})
  t_resp=c.post(url+'/apply-template',json=t_req,timeout=15);t_resp.raise_for_status();rendered=t_resp.json();text_prompt=rendered.get('prompt');assert isinstance(text_prompt,str)
  assert all(x['content'].strip() in text_prompt for x in t_req['messages']) and '<|im_start|>assistant' in text_prompt and text_prompt.count('<think>')==text_prompt.count('</think>')
  save('native-template-proof.json',dict(rendered_prompt=text_prompt,response=rendered,request=t_req,nonthinking_control_verified=True,prompt_sha256=hashlib.sha256(text_prompt.encode()).hexdigest()));print('READY_PARAPHRASE',pairs,v,ram()/2**30,flush=True)
  def generate(target,prompt):
   case,schema,packet=chosen[prompt.identity];assert case.case_id in next_ids and case.case_id not in done;assert prompt.system==packet.system and prompt.user==packet.user
   req=dict(model=alias,messages=[dict(role='system',content=prompt.system),dict(role='user',content=prompt.user)],temperature=0,seed=839,max_tokens=256,stream=False,cache_prompt=False,chat_template_kwargs={'enable_thinking':False},response_format={'type':'json_schema','json_schema':{'name':'public_paraphrase_answer','schema':schema,'strict':True}})
   digest=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest();t=time.monotonic()
   try:
    res=c.post(url+'/v1/chat/completions',json=req);res.raise_for_status();raw=res.json();choice=raw['choices'][0];msg=choice['message'];usage=raw['usage'];assert raw['model']==alias and isinstance(msg['content'],str) and not msg.get('reasoning_content')
   except Exception as e:
    wire.append(dict(case_id=case.case_id,request_sha256=digest,error=repr(e)));save('wire.json',wire);raise
   wire.append(dict(case_id=case.case_id,request_sha256=digest,packet_sha256=prompt.identity,request_body=req,raw_response=raw,elapsed_s=time.monotonic()-t,ram_after=ram(),gpu_after=gpu()));save('wire.json',wire)
   print('TERMINAL',len(wire),case.case_id,case.outcome(msg['content'] if choice['finish_reason']=='stop' else None),round(wire[-1]['elapsed_s'],2),flush=True)
   return Generation(text=msg['content'],elapsed_ms=round(wire[-1]['elapsed_s']*1000),input_tokens=usage['prompt_tokens'],output_tokens=usage['completion_tokens'],returned_model=alias,finish_reason=choice['finish_reason'])
  for tier in tiers:
   if not (cooldown() and freeport(3100)):break
   directory=P/tier;assert directory.is_dir();lock=directory/'active.lock';fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
   try:report=_run(target,tier,'extended','raw-v1',directory,generate,{x.case_id:x for x in paraphrase_cases(tier,'extended') if x.mode=='recognition'},12,pin,lambda:cooldown() and freeport(3100),suite=SUBSET)
   finally:lock.unlink()
   reports[tier]=report
   if report['scored']!=36:break
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
save('summary.json',dict(reports=reports,terminal=len([x for x in wire if 'raw_response' in x]),recognition_extended_untouched=12-len([x for x in wire if 'raw_response' in x]),generation_screen_not_replayed=6,generation_extended_untouched=36,owned_server_unloaded=True,advisory_only=True,qualified=False));print('REPORT',[(k,v['scored'],v['modes']) for k,v in reports.items()],flush=True)
