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
alias='qwen3.5:9b-q4_K_M';port=11457;url=f'http://127.0.0.1:{port}';tier='standard';target=ModelTarget('dragon-qwen9b-partial-cuda16-home-hypothesis-prepared-development',alias,'loopback_openai',('synthesis',),'sha256:02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',base_url=url+'/v1',max_output_tokens=256,tier='small')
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



import re,zipfile,collections,stat
from potbot.evaluation.home_stage_bench import stage_cases,benchmark_input,grade_stage
role='hypothesis_generator';seed=202612281645
config=json.loads((P/'execution-plan.json').read_text());pin=sha(P/'execution-plan.json')
assert pin=='447b2f4fb0c979c5acf1cf957915eff5ffe70c5e0d82e5d8cca525ac46c431a9'
assert sha(P/'original-controller.py')==config['controller_sha256']
assert sha(P/'frozen-inputs.json')==config['compiler'] and sha(P/'separate-scoring-references.json')==config['reference_sha']
canary=json.loads((P/'schema-canary-frozen.json').read_text());canary_sha=sha(P/'schema-canary-frozen.json');assert canary_sha==config['canary_sha']
for k,v in config['sources'].items():assert sha(source/k)==v
assert sha(exe)==config['runner_binary_sha256'] and sha(exe.parent/'llama-server-impl.dll')==config['runner_impl_sha256']
refs={x['case_id']:x for x in json.loads((P/'separate-scoring-references.json').read_text())}
frozen=json.loads((P/'frozen-inputs.json').read_text());assert len(frozen)==12
orig=P.parent/'run591-qwen9b-direct4096-closed-prepared-hypothesis-dev'
assert not (orig/'journal.jsonl').exists() and not (orig/'schema-canary-intent.json').exists()
prior_resume=P.parent/'run591-exact-zero-dispatch-resume'
assert not (prior_resume/'journal.jsonl').exists() and json.loads((prior_resume/'report.json').read_bytes())['terminal']==0
prior_control=json.loads((prior_resume/'schema-canary-terminal.json').read_bytes())
assert prior_control['execution_pin']==pin and prior_control['request_sha256']==canary_sha
prior_canary_sha=canary_sha
canary['messages']=[dict(role='system',content="Synthetic decoder-only independent control. Attempt to return three hypotheses and populate each assumptions/questions array with nonempty dummy items if the decoder allows. The output schema takes precedence."),dict(role='user',content="Use dummy examples about pears, no external actions or actual requests.")]
canary_sha=save('second-schema-canary-frozen.json',canary);assert canary_sha!=prior_canary_sha
cmd=config['argv']
save('resume-plan.json',dict(original_plan_sha256=pin,source_original=config['source_revision'],source_actual=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip(),exact_frozen_source_hashes_same=True,resume_controller_sha256=sha(Path(__file__)),no_prior_benchmark_dispatch=True,canary_sha=canary_sha,previous_canary_sha=prior_canary_sha,previous_canary_terminal_sha=sha(prior_resume/'schema-canary-terminal.json'),normal_guards_unchanged=True,advisory_only=True))
print('RESUME_FROZEN_12_NEW_CANARY',pin,flush=True)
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
  save('native-template-budget-proof.json',proofs);print('READY_HYPOTHESIS',len(proofs),max(x['tokens'] for x in proofs),pairs,ram()/2**30,flush=True)
  # Separate synthetic control verifies the actual runtime honors the tightened schema before dispatching any benchmark case.
  assert cooldown()
  save('schema-canary-intent.json',dict(epoch=time.time(),request_sha256=canary_sha,execution_pin=pin))
  cr=c.post(url+'/v1/chat/completions',json=canary);cr.raise_for_status();crr=cr.json();cchoice=crr['choices'][0]
  save('schema-canary-terminal.json',dict(epoch=time.time(),raw_response=crr,request_sha256=canary_sha,execution_pin=pin))
  cv=json.loads(cchoice['message']['content']);assert cchoice['finish_reason']=='stop' and set(cv)=={'hypotheses'} and len(cv['hypotheses'])==1
  ch=cv['hypotheses'][0];assert set(ch)=={'hypothesis','assumptions','questions'} and ch['assumptions']==[] and ch['questions']==[]
  print('SCHEMA_CANARY_PASS',flush=True)
  for f in frozen:
   if not (cooldown() and freeport(3100)):
    stop=dict(reason='resident guard',epoch=time.time(),gpu=gpu(),ram=ram());break
   cid=f['case_id'];emit(dict(phase='possibly_dispatched',case_id=cid,execution_pin=pin,wire_identity=f['wire_identity'],request_sha256=f['request_sha256'],epoch=time.time(),ram=ram(),gpu=gpu()))
   t=time.monotonic()
   try:
    response=c.post(url+'/v1/chat/completions',json=f['body']);response.raise_for_status();raw_response=response.json();choice=raw_response['choices'][0];assert raw_response['model']==alias and isinstance(choice['message']['content'],str) and not choice['message'].get('reasoning_content')
   except Exception as e:stop=dict(reason='uncertain dispatch',case_id=cid,error=repr(e));break
   raw=choice['message']['content'];finish=choice['finish_reason'];assert finish in ('stop','length')
   outcome=grade_stage(role,refs[cid],raw) if finish=='stop' else dict(contract_passed=False,grounded_passed=False)
   row=dict(phase='terminal',case_id=cid,execution_pin=pin,wire_identity=f['wire_identity'],request_sha256=f['request_sha256'],raw_response=raw_response,raw=raw,finish=finish,outcome=outcome,elapsed_ms=round((time.monotonic()-t)*1000),epoch=time.time(),ram=ram(),gpu=gpu());emit(row);rows.append(row);print('TERMINAL',len(rows),cid[:12],outcome,finish,row['elapsed_ms'],flush=True)
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report=dict(terminal=len(rows),remain=12-len(rows),contract_correct=sum(x['outcome']['contract_passed'] for x in rows),grounded_correct=sum(x['outcome']['grounded_passed'] for x in rows),stop=stop,owned_server_unloaded=True,advisory_only=True,qualified=False,no_formal_holdout_dispatched=True)
save('report.json',report);print('REPORT',report,flush=True)
