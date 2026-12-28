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
model=root/'run274-promising-small-gpu-models/ollama-models/blobs/sha256-a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50'
manifest=root/'run274-promising-small-gpu-models/ollama-models/manifests/registry.ollama.ai/library/qwen3.5/4b-q4_K_M'
exe=root/'llamacpp-b12977-cuda124-portable/runtime/llama-server.exe'
alias='qwen3.5:4b-q4_K_M';port=11457;url=f'http://127.0.0.1:{port}';tier='standard';target=ModelTarget('dragon-qwen35-4b-cpu-lexical-standard',alias,'loopback_openai',('synthesis',),'sha256:a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50',base_url=url+'/v1',max_output_tokens=96,tier='small')
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  while chunk:=f.read(4*1024*1024):h.update(chunk)
 return h.hexdigest()
def save(n,x):
 p=P/n;q=p.with_suffix('.tmp');q.write_text(json.dumps(x,sort_keys=True,indent=2)+'\n',encoding='utf8');os.replace(q,p);return sha(p)
def ram():
 x=(ctypes.c_ulonglong*8)();x[0]=64;assert ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(x));return x[2]
def freeport(p):
 with socket.socket() as s:s.settimeout(.25);return s.connect_ex(('127.0.0.1',p))!=0
def guard():
 if ram()<10*2**30 or shutil.disk_usage('C:/').free<=10*2**30 or shutil.disk_usage('Z:/').free<=.30*2**30: print('RESOURCE_GUARD',time.time(),ram(),shutil.disk_usage('C:/').free,shutil.disk_usage('Z:/').free,flush=True);return False
 with httpx.Client(trust_env=False,timeout=3) as c:
  for x in (11438,11439,11441,11453,11455):
   if freeport(x):continue
   try:r=c.get(f'http://127.0.0.1:{x}/api/ps');r.raise_for_status();models=r.json()['models']
   except Exception:print('ENDPOINT_GUARD_ERROR',time.time(),x,flush=True);return False
   if models:print('ENDPOINT_BUSY_GUARD',time.time(),x,flush=True);return False
 return True
assert not (P/'screen').exists() and freeport(port) and guard() and ram()>=15.0*2**30
assert sha(model)=='a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50' and model.stat().st_size==2648593216 and sha(manifest)=='0bfd9b30a103a15f8293afaf1846a5073890afad5248553f3ea978626372c586'
selected_suite=LEXICAL
unit='clause'
bank=None
def chosen(tier,phase):return lexical_cases(tier,phase)
split={};cases={}
for s in ('screen','extended'):
 items=[]
 for c in chosen(tier,s):
  con=contract_from_shape({c.answer_key:''});a=adapt_input('raw-v1',alias,SYSTEM,c.prompt,con);p=_packet(target,a.user,a.system)
  items.append(dict(reference=dataclasses.asdict(c),packet=dict(identity=p.identity,system=p.system,user=p.user),schema=con.schema))
 cases[s]=items;split[s]=dict(count=len(items),sha256=save(s+'-frozen.json',items))
assert all((P/(k+'-frozen.json')).read_bytes()==(root/'run520-qwen35-4b-cpu-lexical-standard-temporary-guard'/(k+'-frozen.json')).read_bytes() for k in ('screen','extended')), 'frozen cohort changed'
assert len(cases['screen'])==10 and len(cases['extended'])==10 and not {x['reference']['source'] for x in cases['screen']}&{x['reference']['source'] for x in cases['extended']}
paths=['evaluation/semantic_probes.py', 'evaluation/paraphrase_benchmark.py', 'evaluation/paraphrase_probes.py', 'evaluation/lexical_confusion_probes.py', 'evaluation/fork_benchmark.py', 'evaluation/benchmark_journal.py', 'models/model_io_adapters.py', 'evaluation/agentic_model_bench.py'];commit=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip();assert {p:sha(source/p) for p in paths}=={'evaluation/semantic_probes.py': '9dffc38cba3b2bbf44e7a79e94f8f516a682c1e0dc4a0239c5fa517b4c25ce47', 'evaluation/paraphrase_benchmark.py': '9c37a056e7de0593e3f418719509b0ab09fc6d7cc72ada4b47398abca60878df', 'evaluation/paraphrase_probes.py': '713390c615eaa94d73f4aea39539e380f0c8a39fe1647086011055cc166fe121', 'evaluation/lexical_confusion_probes.py': 'b338c2eb99d14feb76e209ba8eb9d0bf36bc69a4dd76659c0b78e12da8f2c4ac', 'evaluation/fork_benchmark.py': '772f01c28178dd840c553e2c249246493803bee17531bbd0e0c9acc64b136476', 'evaluation/benchmark_journal.py': 'b57c2be8a3a48ba87d5e363cad9ba3f1f9c94d40a41303f813e608239bccc013', 'models/model_io_adapters.py': 'a811fdecff862df4f95906ff91c551091e89b7b7150c97f9948958ef0e105daa', 'evaluation/agentic_model_bench.py': 'e92081743ef0510ef3064fea5158fc797420de0a29da81bb7f97137424c70403'}
cmd=[str(exe),'-m',str(model),'--alias',alias,'--host','127.0.0.1','--port',str(port),'--device','none','-ngl','0','--no-op-offload','--offline','--no-webui','-t','2','-tb','2','-c','1536','-np','1','--jinja','--reasoning','off']
plan=dict(provenance='official Ollama library Qwen3.5 4B Q4_K_M verified existing C blob; direct text GGUF CPU-only distinct profile',unit=unit,bank_sha256=sha(bankpath) if bank else None,registry_manifest_sha256='d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04',temporary_user_authorized_cold_guard=True,temporary_user_authorized_resident_guard=True,prior_conservative_cold_ram_gib=17,prior_resident_ram_gib=12,authorization_scope='one bounded CPU trial only; reset guard immediately afterward; user explicitly requested run despite prior resource headroom',suite=selected_suite,advisory_only=True,target=dataclasses.asdict(target),source_commit=commit,sources={p:sha(source/p) for p in paths},split=split,artifact_sha256_verified_preflight='a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50',manifest_sha256=sha(manifest),runtime_receipt=sha(exe.parent.parent/'runtime-receipt.json'),runner_binary=sha(exe),runner_impl=sha(exe.parent/'llama-server-impl.dll'),argv=cmd,temperature=0,seed=839,max_tokens=96,context=1536,threads=2,gpu_layers=0,cold_guard_gib=15.0,resident_guard_gib=10,disk_guard_c_gib=10,disk_guard_z_gib=.30,screen_only=True)
pin=save('plan.json',plan);print('FROZEN',split,pin,flush=True)
wire=[];byhash={f['packet']['identity']:f for f in cases['screen']}
with (P/'server.log').open('w',encoding='utf8') as log,httpx.Client(trust_env=False,timeout=90) as c:
 assert guard() and freeport(port) and ram()>=15.0*2**30
 save('cold-preflight.json',dict(ram=ram(),C_free=shutil.disk_usage('C:/').free,Z_free=shutil.disk_usage('Z:/').free,temporary_cold_ram=15.0,resident_floor=10,epoch=time.time()))
 proc=subprocess.Popen(cmd,stdout=log,stderr=log,cwd=exe.parent,creationflags=subprocess.CREATE_NO_WINDOW)
 try:
  start=time.monotonic();save('server.json',{'pid':proc.pid,'ram':ram()})
  while time.monotonic()-start<90:
   if proc.poll() is not None:raise RuntimeError('server exited')
   try:
    if c.get(url+'/health',timeout=1).json().get('status')=='ok':break
   except Exception:pass
   time.sleep(.5)
  else:raise TimeoutError('cold load')
  save('cold-start.json',{'seconds':time.monotonic()-start,'ram':ram()});log.flush(); txt=(P/'server.log').read_text(encoding='utf8',errors='replace'); import re; offload=re.findall(r'offloaded\s+(\d+)\s*/\s*(\d+)\s+layers',txt,re.I); assert not any(int(a)>0 for a,b in offload), 'unexpected GPU residency'; save('cpu-residency.json',dict(explicit_device='none',ngl=0,offloads=offload,log_lines=[l for l in txt.splitlines() if 'buffer size' in l or 'offloaded' in l][:80])); assert guard(), 'resident resource guard'; print('READY',ram()/2**30,flush=True)
  def generate(target,prompt):
   f=byhash[prompt.identity];cid=f['reference']['case_id'];assert f['packet']['system']==prompt.system and f['packet']['user']==prompt.user
   req=dict(model=alias,messages=[dict(role='system',content=prompt.system),dict(role='user',content=prompt.user)],temperature=0,seed=839,max_tokens=96,stream=False,cache_prompt=True,chat_template_kwargs={'enable_thinking':False})
   req['response_format']={'type':'json_schema','json_schema':{'name':'public_semantic_answer','schema':f['schema'],'strict':True}}
   digest=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest();t=time.monotonic()
   try:
    res=c.post(url+'/v1/chat/completions',json=req);res.raise_for_status();r=res.json();choice=r['choices'][0];msg=choice['message'];usage=r['usage'];assert r['model']==alias and isinstance(msg['content'],str) and not msg.get('reasoning_content')
   except Exception as exc:
    wire.append(dict(case_id=cid,wire_request_sha256=digest,error=repr(exc),elapsed_s=time.monotonic()-t));save('wire.json',wire);raise
   wire.append(dict(case_id=cid,wire_request_sha256=digest,packet_sha256=prompt.identity,raw_response=r,elapsed_s=time.monotonic()-t));save('wire.json',wire)
   gold=next(k for k in chosen(tier,'screen') if k.case_id==cid);print('TERMINAL',len(wire),cid,gold.outcome(msg['content'] if choice['finish_reason']=='stop' else None),round(wire[-1]['elapsed_s'],2),flush=True)
   return Generation(text=msg['content'],elapsed_ms=round(wire[-1]['elapsed_s']*1000),input_tokens=usage['prompt_tokens'],output_tokens=usage['completion_tokens'],returned_model=alias,finish_reason=choice['finish_reason'])
  report=run_screen(target,tier,'screen','raw-v1',P/'screen',generate,execution_pin=pin,can_start=guard,suite=selected_suite,bank=bank,unit=unit)
  print('REPORT',report['scored'],report['modes'],flush=True)
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()


