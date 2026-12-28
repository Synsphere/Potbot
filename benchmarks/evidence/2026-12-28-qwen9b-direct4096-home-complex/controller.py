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
alias='qwen3.5:9b-q4_K_M';port=11457;url=f'http://127.0.0.1:{port}';tier='complex';target=ModelTarget('dragon-qwen35-9b-partial-cuda16-lexical-standard',alias,'loopback_openai',('synthesis',),'sha256:02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',base_url=url+'/v1',max_output_tokens=96,tier='small')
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

import re,statistics,collections
from potbot.evaluation.home_free_text_bench import stage_cases,grade_batch
from potbot.evaluation.home_free_text_dev_v21 import audit as audit21,manifest as manifest21
planroot=root/'run530-home-free-text-qwen9b-direct4096-plan-only'
prior=json.loads((planroot/'plan-receipt.json').read_text()); assert sha(planroot/'plan-receipt.json')=='96a7ee9ba1488ce3f5a39df08660bec90dc4b067ad82a61fe531fc2da0abd067'
meta=prior['plan']['complex-screen']; inputfile=planroot/'complex-screen-direct-requests.json'; referencefile=planroot/'complex-screen-separate-references.json'
assert sha(inputfile)==meta['input_sha256'] and sha(referencefile)==meta['reference_sha256']
frozen=json.loads(inputfile.read_text()); refs={x.id:x for x in stage_cases(split='screen',level='complex')};assert len(frozen)==len(refs)==12 and {x['case_id'] for x in frozen}==set(refs); assert not set(refs)&{x['case_id'] for x in json.loads((root/'run532-qwen9b-direct4096-Home-standard-screen-proof-parser-corrected/frozen-inputs.json').read_text())}
assert all([x['id'],x['family'],x['mode'],x['reference'],tuple(x['accepted'])]==[refs[x['id']].id,refs[x['id']].family,refs[x['id']].mode,refs[x['id']].reference,refs[x['id']].accepted] for x in json.loads(referencefile.read_text()))
budget=json.loads((planroot/'complex-screen-native-budget-check-only.json').read_text());assert sha(planroot/'complex-screen-native-budget-check-only.json')==meta['budget_manifest_sha256']
assert {k:sha(source/k) for k in budget['source_sha256']}==budget['source_sha256']
for f in frozen:
 c=refs[f['case_id']]; packet=c.packet('ollama/'+alias);assert packet.identity==f['packet_sha256'] and f['body']['messages']==[dict(role='system',content=packet.system),dict(role='user',content=packet.user)]
 assert f['request_sha256']==hashlib.sha256(json.dumps(f['body'],sort_keys=True).encode()).hexdigest() and f['body']['max_tokens']==256 and 'response_format' not in f['body']
cmd=prior['argv'];assert str(exe).casefold()==cmd[0].casefold() and str(model).casefold()==cmd[2].casefold()
assert sha(exe)==prior['runner_binary_sha256'] and sha(exe.parent/'llama-server-impl.dll')==prior['runner_impl_sha256']
config=dict(parent_plan_sha256=sha(planroot/'plan-receipt.json'),source_revision=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip(),input_sha256=save('frozen-inputs.json',frozen),reference_sha256=save('separate-scoring-references.json',json.loads(referencefile.read_text())),budget=budget,argv=cmd,normal_guard=prior['normal_guard'],v21_manifest=manifest21('screen','complex'),role='synthesizer',suite='home-free-text-bounded-synthesis-v1',advisory_only=True,qualified=False,controller_sha256=sha(Path(__file__)))
pin=save('execution-plan.json',config);print('FROZEN_HOME',pin,flush=True)
if not (freeport(3100) and freeport(port) and guard()):
 save('predispatch-stop.json',dict(epoch=time.time(),ram=ram(),gpu=gpu(),dispatch_count=0,reason='initial guard'));raise SystemExit(0)
assert sha(model)==prior['model_layer_sha256'] and model.stat().st_size==prior['model_size_bytes'] and sha(manifest)==prior['local_source_wrapper_sha256']
def emit(obj):
 with (P/'journal.jsonl').open('a',encoding='utf8') as f:f.write(json.dumps(obj,sort_keys=True,allow_nan=False)+'\n');f.flush();os.fsync(f.fileno())
rows=[];stop=None
with (P/'server.log').open('w',encoding='utf8') as log,httpx.Client(trust_env=False,timeout=180) as c:
 if not (guard() and freeport(3100) and freeport(port)):
  save('predispatch-stop.json',dict(epoch=time.time(),ram=ram(),gpu=gpu(),dispatch_count=0,reason='final pre-load guard'));raise SystemExit(0)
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
  txt=(P/'server.log').read_text(encoding='utf8',errors='replace');pairs=re.findall(r'offloaded ([0-9]+)/([0-9]+) layers',txt,re.I);v=gpu()
  save('cold-start.json',dict(seconds=time.monotonic()-start,ram=ram(),gpu=v,offloaded_layers=pairs))
  assert pairs and all(int(a)==16 and int(b)>16 for a,b in pairs) and v['used_mib']-baseline['used_mib']>=1800 and v['free_mib']>=1500
  resident=True;assert guard();print('READY_HOME',pairs,v,ram()/2**30,flush=True)
  for f in frozen:
   if not (guard() and freeport(3100)):
    stop=dict(reason='resident guard',epoch=time.time(),gpu=gpu(),ram=ram());break
   cid=f['case_id'];emit(dict(phase='possibly_dispatched',case_id=cid,execution_pin=pin,request_sha256=f['request_sha256'],packet_sha256=f['packet_sha256'],epoch=time.time(),ram=ram(),gpu=gpu()))
   t=time.monotonic()
   try:
    response=c.post(url+'/v1/chat/completions',json=f['body']);response.raise_for_status();raw_response=response.json();choice=raw_response['choices'][0];assert raw_response['model']==alias and isinstance(choice['message']['content'],str) and not choice['message'].get('reasoning_content')
   except Exception as e:
    stop=dict(reason='uncertain dispatch',case_id=cid,error=repr(e));break
   raw=choice['message']['content'];finish=choice['finish_reason']; assert finish in ('stop','length')
   v1=refs[cid].accepts(raw,finish);v21=audit21('screen','complex',cid,raw,finish)
   row=dict(phase='terminal',case_id=cid,execution_pin=pin,request_sha256=f['request_sha256'],packet_sha256=f['packet_sha256'],raw_response=raw_response,raw=raw,finish=finish,v1_pass=v1,v21_advisory=v21,elapsed_ms=round((time.monotonic()-t)*1000),epoch=time.time(),ram=ram(),gpu=gpu())
   emit(row);rows.append(row);print('TERMINAL',len(rows),cid[:12],v1,v21['advisory_status'],finish,row['elapsed_ms'],flush=True)
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report=dict(v1=grade_batch(split='screen',level='complex',responses={x['case_id']:(x['raw'],x['finish']) for x in rows}),v21_advisory=dict(collections.Counter(x['v21_advisory']['advisory_status'] for x in rows)),terminal=len(rows),remain=12-len(rows),stop=stop,owned_server_unloaded=True,advisory_only=True,qualified=False,holdout_untouched=53)
save('report.json',report);print('REPORT',report,flush=True)
