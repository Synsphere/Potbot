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
 v=gpu();floor=1500 if resident else 4800
 if v['free_mib']<floor or v['temp']>=78 or v['util']>=85:print('GPU_GUARD',time.time(),v,'resident',resident,flush=True);return False

 if ram()<(10 if resident else 15.0)*2**30 or shutil.disk_usage('C:/').free<=10*2**30 or shutil.disk_usage('Z:/').free<=.30*2**30: print('RESOURCE_GUARD',time.time(),ram(),shutil.disk_usage('C:/').free,shutil.disk_usage('Z:/').free,flush=True);return False
 with httpx.Client(trust_env=False,timeout=3) as c:
  for x in (11438,11439,11441,11453,11455):
   if freeport(x):continue
   try:r=c.get(f'http://127.0.0.1:{x}/api/ps');r.raise_for_status();models=r.json()['models']
   except Exception:print('ENDPOINT_GUARD_ERROR',time.time(),x,flush=True);return False
   if models:print('ENDPOINT_BUSY_GUARD',time.time(),x,flush=True);return False
 return True
assert not (P/'screen').exists() and freeport(port) and guard()
assert sha(model)=='02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d' and model.stat().st_size==5629109120 and sha(manifest)=='7dd7bb310c1f18ad132c7fd72e73d4f6cff2e916c596a818701d2a1269037c7f'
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
assert all([x['reference'] for x in json.loads((P/(k+'-frozen.json')).read_text())]==[x['reference'] for x in json.loads((root/'run516-nemotron4b-gpu-semantic-lexical-standard'/(k+'-frozen.json')).read_text())] for k in ('screen','extended')), 'frozen cohort changed'
assert len(cases['screen'])==10 and len(cases['extended'])==10 and not {x['reference']['source'] for x in cases['screen']}&{x['reference']['source'] for x in cases['extended']}
paths=['evaluation/semantic_probes.py','evaluation/paraphrase_benchmark.py','evaluation/paraphrase_probes.py','evaluation/lexical_confusion_probes.py','evaluation/fork_benchmark.py','evaluation/benchmark_journal.py','models/model_io_adapters.py','evaluation/agentic_model_bench.py'];commit=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip();assert {p:sha(source/p) for p in paths}==json.loads((root/'run516-nemotron4b-gpu-semantic-lexical-standard'/'plan.json').read_text())['sources']
cmd=[str(exe),'-m',str(model),'--alias',alias,'--host','127.0.0.1','--port',str(port),'--device','CUDA0','-ngl','16','--fit','off','-lv','4','--offline','--no-webui','-t','2','-tb','2','-c','2048','-np','1','--jinja','--reasoning','off']
plan=dict(unit=unit,bank_sha256=sha(bankpath) if bank else None,registry_manifest_sha256='56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90',scope='direct pinned explicit 16-layer partial CUDA llama.cpp lexical advisory, not native Ollama profile',suite=selected_suite,advisory_only=True,target=dataclasses.asdict(target),source_commit=commit,sources={p:sha(source/p) for p in paths},split=split,artifact_sha256_verified_preflight='02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',manifest_sha256=sha(manifest),runtime_receipt=sha(exe.parent.parent/'runtime-receipt.json'),runner_binary=sha(exe),runner_impl=sha(exe.parent/'llama-server-impl.dll'),argv=cmd,temperature=0,seed=839,max_tokens=96,context=2048,threads=2,gpu_layers=16,device="CUDA0",fit=False,cold_vram_mib=4800,measured_prior20_layer_vram_bytes=3513610402,gguf_last20_layer_mib=2506.723876953125,gguf_last16_layer_mib=2008.2666015625,conservative_16_estimate_mib=3153,temporary_cold_vram_authorized=False,resident_vram_mib=1500,cold_guard_gib=15.0,resident_guard_gib=10,temporary_guard=True,prior_normal_cold_ram_gib=15.3,prior_normal_resident_ram_gib=12,authorization_scope='single user-requested bounded partial GPU trial; temporary cold RAM15, resident RAM10; explicit 16 GPU layers cold VRAM4800 and resident1500; reset afterward',disk_guard_c_gib=10,disk_guard_z_gib=.30,screen_only=True)
pin=save('plan.json',plan);print('FROZEN',split,pin,flush=True)
wire=[];byhash={f['packet']['identity']:f for f in cases['screen']}
with (P/'server.log').open('w',encoding='utf8') as log,httpx.Client(trust_env=False,timeout=90) as c:
 assert guard() and freeport(port);baseline=gpu();save('gpu-baseline.json',baseline)
 save('cold-preflight.json',dict(ram=ram(),C_free=shutil.disk_usage('C:/').free,Z_free=shutil.disk_usage('Z:/').free,temporary_cold_ram=15.0,resident_floor=10,epoch=time.time(),gpu=baseline))
 proc=subprocess.Popen(cmd,stdout=log,stderr=log,cwd=exe.parent,creationflags=subprocess.CREATE_NO_WINDOW)
 try:
  start=time.monotonic();save('server.json',{'pid':proc.pid,'ram':ram()})
  while time.monotonic()-start<180:
   if proc.poll() is not None:raise RuntimeError('server exited')
   try:
    if c.get(url+'/health',timeout=1).json().get('status')=='ok':break
   except Exception:pass
   time.sleep(.5)
  else:raise TimeoutError('cold load')
  save('cold-start.json',{'seconds':time.monotonic()-start,'ram':ram()});log.flush()
  import re
  txt=(P/'server.log').read_text(encoding='utf8',errors='replace')
  pairs=re.findall(r'offloaded\s+(\d+)\s*/\s*(\d+)\s+layers',txt,re.I)
  v=gpu();assert pairs and all(int(a)==16 and int(b)>16 for a,b in pairs), 'no proof exact partial layer offload'
  assert 'CUDA0' in txt and v['used_mib']-baseline['used_mib']>=1800 and v['free_mib']>=1500, 'no proof VRAM resident'
  resident=True;save('gpu-residency.json',{'baseline':baseline,'resident':v,'offloaded_layers':pairs,'all_layers_cuda':False,'explicit_partial_layers':16,'gpu_log_lines':[l for l in txt.splitlines() if 'buffer size' in l or 'offloaded ' in l or 'CUDA0' in l][:120]});assert guard();print('READY_GPU',pairs,v,ram()/2**30,flush=True)
  def generate(target,prompt):
   f=byhash[prompt.identity];cid=f['reference']['case_id'];assert f['packet']['system']==prompt.system and f['packet']['user']==prompt.user
   req=dict(model=alias,messages=[dict(role='system',content=prompt.system),dict(role='user',content=prompt.user)],temperature=0,seed=839,max_tokens=96,stream=False,cache_prompt=True,chat_template_kwargs={'enable_thinking':False})
   req['response_format']={'type':'json_schema','json_schema':{'name':'public_semantic_answer','schema':f['schema'],'strict':True}}
   digest=hashlib.sha256(json.dumps(req,sort_keys=True).encode()).hexdigest();t=time.monotonic()
   try:
    res=c.post(url+'/v1/chat/completions',json=req);res.raise_for_status();r=res.json();choice=r['choices'][0];msg=choice['message'];usage=r['usage'];assert r['model']==alias and isinstance(msg['content'],str) and not msg.get('reasoning_content')
   except Exception as exc:
    wire.append(dict(case_id=cid,wire_request_sha256=digest,error=repr(exc),elapsed_s=time.monotonic()-t));save('wire.json',wire);raise
   wire.append(dict(case_id=cid,wire_request_sha256=digest,packet_sha256=prompt.identity,raw_response=r,elapsed_s=time.monotonic()-t,gpu_after=gpu(),ram_after=ram()));save('wire.json',wire)
   gold=next(k for k in chosen(tier,'screen') if k.case_id==cid);print('TERMINAL',len(wire),cid,gold.outcome(msg['content'] if choice['finish_reason']=='stop' else None),round(wire[-1]['elapsed_s'],2),flush=True)
   return Generation(text=msg['content'],elapsed_ms=round(wire[-1]['elapsed_s']*1000),input_tokens=usage['prompt_tokens'],output_tokens=usage['completion_tokens'],returned_model=alias,finish_reason=choice['finish_reason'])
  report=run_screen(target,tier,'screen','raw-v1',P/'screen',generate,execution_pin=pin,can_start=guard,suite=selected_suite,bank=bank,unit=unit)
  print('REPORT',report['scored'],report['modes'],flush=True)
 finally:
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()




