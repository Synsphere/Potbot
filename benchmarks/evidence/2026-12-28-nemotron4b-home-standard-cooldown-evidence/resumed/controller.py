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
model=root/'run274-promising-small-gpu-models/ollama-models/blobs/sha256-527db2cf6c705d8fabb95693d038d9c06b4a2b0b8b0a4bbdbd01212d37242970'
manifest=root/'run274-promising-small-gpu-models/ollama-models/manifests/registry.ollama.ai/library/nemotron-3-nano/4b-q4_K_M'
exe=root/'llamacpp-b12977-cuda124-portable/runtime/llama-server.exe'
alias='nemotron-3-nano:4b-q4_K_M';port=11457;url=f'http://127.0.0.1:{port}';tier='standard';target=ModelTarget('dragon-nemotron4b-full-cuda-home-standard',alias,'loopback_openai',('synthesis',),'sha256:527db2cf6c705d8fabb95693d038d9c06b4a2b0b8b0a4bbdbd01212d37242970',base_url=url+'/v1',max_output_tokens=96,tier='small')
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
 v=gpu();floor=1500 if resident else 5000
 if v['free_mib']<floor or v['temp']>=78 or v['util']>=85:print('GPU_GUARD',time.time(),v,'resident',resident,flush=True);return False

 if ram()<(12 if resident else 16.0)*2**30 or shutil.disk_usage('C:/').free<=10*2**30 or shutil.disk_usage('Z:/').free<=.30*2**30: print('RESOURCE_GUARD',time.time(),ram(),shutil.disk_usage('C:/').free,shutil.disk_usage('Z:/').free,flush=True);return False
 with httpx.Client(trust_env=False,timeout=3) as c:
  for x in (11438,11439,11441,11453,11455):
   if freeport(x):continue
   try:r=c.get(f'http://127.0.0.1:{x}/api/ps');r.raise_for_status();models=r.json()['models']
   except Exception:print('ENDPOINT_GUARD_ERROR',time.time(),x,flush=True);return False
   if models:print('ENDPOINT_BUSY_GUARD',time.time(),x,flush=True);return False
 return True

import re,statistics,collections
from potbot.evaluation.home_free_text_bench import stage_cases,grade_batch
from potbot.evaluation.home_free_text_dev_v21 import audit as audit21,manifest as manifest21

from potbot.evaluation.home_free_text_bench import local_manifest
from potbot.models.ollama_generation_profile import LocalGenerationProfile
refs={x.id:x for x in stage_cases(split='screen',level='standard')};assert len(refs)==12
qwen=json.loads((root/'run532-qwen9b-direct4096-Home-standard-screen-proof-parser-corrected/separate-scoring-references.json').read_text());assert {x['id'] for x in qwen}==set(refs)
head=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
profile=LocalGenerationProfile(4096,2,99,False,839,256,180,'nemotron-native-chat-v1',.9)
budget=local_manifest(model=alias,manifest_sha256='6cc467f054393a55e98a74098abde0c762ffb6d1d8cd64becf30458f38886197',profile=profile,source_revision=head,split='screen',level='standard',requested_output_tokens=256,total_token_budget=8192)
assert budget['all_requests_fit'];by={x['case_id']:x for x in budget['plan']}
frozen=[];references=[]
for c in refs.values():
 packet=c.packet('ollama/'+alias);q=by[c.id];assert packet.identity==q['packet_sha256'] and q['max_output_tokens']==256
 req=dict(model=alias,messages=[dict(role='system',content=packet.system),dict(role='user',content=packet.user)],temperature=0,seed=839,max_tokens=256,stream=False,cache_prompt=False,chat_template_kwargs={'enable_thinking':False})
 frozen.append(dict(case_id=c.id,packet_sha256=packet.identity,body=req,request_sha256=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest()));references.append(dict(id=c.id,family=c.family,mode=c.mode,reference=c.reference,accepted=c.accepted))
cmd=[str(exe),'-m',str(model),'--alias',alias,'--host','127.0.0.1','--port',str(port),'--device','CUDA0','-ngl','999','--fit','off','-lv','4','--offline','--no-webui','-t','2','-tb','2','-c','4096','-np','1','--jinja','--chat-template-file',str(P/'official-chat-template.jinja'),'--reasoning','off']
old=root/'run550-nemotron4b-direct4096-Home-standard-screen'
config=json.loads((old/'execution-plan.json').read_text());pin=sha(old/'execution-plan.json')
assert head==config['source_revision']
assert json.loads(json.dumps(frozen))==json.loads((old/'frozen-inputs.json').read_text()) and json.loads(json.dumps(references))==json.loads((old/'separate-scoring-references.json').read_text())
prior=[json.loads(x) for x in (old/'journal.jsonl').read_text().splitlines()]
assert len(prior)==2 and prior[0]['phase']=='possibly_dispatched' and prior[1]['phase']=='terminal' and prior[0]['case_id']==prior[1]['case_id']
assert all(x['execution_pin']==pin for x in prior)
frozen=[x for x in frozen if x['case_id']!=prior[1]['case_id']];assert len(frozen)==11
cmd=config['argv']
assert sha(exe)==config['runner_binary_sha256'] and sha(exe.parent/'llama-server-impl.dll')==config['runner_impl_sha256']
assert sha(old/'official-chat-template.jinja')==config['official_chat_template_sha256']
resume_pin=save('resume-supervision-plan.json',dict(original_execution_pin=pin,original_journal_sha256=sha(old/'journal.jsonl'),original_stop_sha256=sha(old/'report.json'),never_dispatched_ids=[x['case_id'] for x in frozen],supervision_controller_sha256=sha(Path(__file__)),cooldown_delays_seconds=[0,2,4,8,8],normal_guard=config['normal_guard']))
print('FROZEN_RESUME',resume_pin,flush=True)
if not (freeport(3100) and freeport(port) and guard()):
 save('predispatch-stop.json',dict(epoch=time.time(),ram=ram(),gpu=gpu(),dispatch_count=0,reason='initial guard'));raise SystemExit(0)
assert sha(model)==config['model_sha256'] and model.stat().st_size==config['model_size_bytes'] and sha(manifest)==config['source_wrapper_sha256']
def emit(obj):
 with (P/'journal.jsonl').open('a',encoding='utf8') as f:f.write(json.dumps(obj,sort_keys=True,allow_nan=False)+'\n');f.flush();os.fsync(f.fileno())
rows=[prior[1]];stop=None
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
  assert pairs and all(int(a)==int(b)>0 for a,b in pairs) and v['used_mib']-baseline['used_mib']>=2000 and v['free_mib']>=1500
  resident=True;assert cooldown()
  # Non-inference template render; exact compiler system/user and no thinking control token.
  t_req=dict(messages=frozen[0]['body']['messages'],chat_template_kwargs={'enable_thinking':False})
  t_resp=c.post(url+'/apply-template',json=t_req,timeout=15);t_resp.raise_for_status();rendered=t_resp.json();text_prompt=rendered.get('prompt');assert isinstance(text_prompt,str)
  assert all(x['content'].strip() in text_prompt for x in t_req['messages']) and text_prompt.rstrip().endswith('<|im_start|>assistant'+chr(10)+'<think></think>')
  assert '<|im_start|>assistant' in text_prompt;save('native-template-proof.json',dict(rendered_prompt=text_prompt,response=rendered,request=t_req,nonthinking_control_verified=True,prompt_sha256=hashlib.sha256(text_prompt.encode()).hexdigest()))
  print('READY_HOME',pairs,v,ram()/2**30,flush=True)
  for f in frozen:
   if not (cooldown() and freeport(3100)):
    stop=dict(reason='resident guard',epoch=time.time(),gpu=gpu(),ram=ram());break
   cid=f['case_id'];emit(dict(phase='possibly_dispatched',case_id=cid,execution_pin=pin,resume_supervision_pin=resume_pin,request_sha256=f['request_sha256'],packet_sha256=f['packet_sha256'],epoch=time.time(),ram=ram(),gpu=gpu()))
   t=time.monotonic()
   try:
    response=c.post(url+'/v1/chat/completions',json=f['body']);response.raise_for_status();raw_response=response.json();choice=raw_response['choices'][0];assert raw_response['model']==alias and isinstance(choice['message']['content'],str) and not choice['message'].get('reasoning_content')
   except Exception as e:
    stop=dict(reason='uncertain dispatch',case_id=cid,error=repr(e));break
   raw=choice['message']['content'];finish=choice['finish_reason']; assert finish in ('stop','length')
   v1=refs[cid].accepts(raw,finish);v21=audit21('screen','standard',cid,raw,finish)
   row=dict(phase='terminal',case_id=cid,execution_pin=pin,resume_supervision_pin=resume_pin,request_sha256=f['request_sha256'],packet_sha256=f['packet_sha256'],raw_response=raw_response,raw=raw,finish=finish,v1_pass=v1,v21_advisory=v21,elapsed_ms=round((time.monotonic()-t)*1000),epoch=time.time(),ram=ram(),gpu=gpu())
   emit(row);rows.append(row);print('TERMINAL',len(rows),cid[:12],v1,v21['advisory_status'],finish,row['elapsed_ms'],flush=True)
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report=dict(v1=grade_batch(split='screen',level='standard',responses={x['case_id']:(x['raw'],x['finish']) for x in rows}),v21_advisory=dict(collections.Counter(x['v21_advisory']['advisory_status'] for x in rows)),terminal=len(rows),remain=12-len(rows),stop=stop,owned_server_unloaded=True,advisory_only=True,qualified=False,holdout_untouched=110)
save('report.json',report);print('REPORT',report,flush=True)
