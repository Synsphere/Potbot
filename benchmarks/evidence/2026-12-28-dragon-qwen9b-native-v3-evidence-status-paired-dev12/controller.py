import ctypes,json,hashlib,os,shutil,socket,subprocess,time,dataclasses,sys
from pathlib import Path
import httpx
from potbot.evaluation.agentic_model_bench import ModelTarget,Generation
from potbot.evaluation.paraphrase_benchmark import run_screen,ENTAILMENT
from potbot.evaluation.lexical_confusion_probes import lexical_cases,LEXICAL
from potbot.evaluation.paraphrase_probes import cases as paraphrase_cases,SCHEMA
from potbot.evaluation.fork_benchmark import SYSTEM,_packet
from potbot.models.model_io_adapters import adapt_input,contract_from_shape
P=Path(__file__).resolve().parent;root=P.parent;repo=Path(r"[SOURCE_REPO]");source=repo/'src/potbot'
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



import re,struct,collections,statistics,math
role='synthesizer';split='fresh-authored-standard-development';level='standard'
source_dir=Path.home()/'AppData/Local/Potbot/home-evidence-status-prompt-ab-draft-v1';input_file=source_dir/'home-evidence-status-ab-inputs-v1-frozen.json'
assert sha(input_file)=='95592f3f8fbe919cb653e15d05132583485d2f7da29597d875de8e58fdc0cff6'
canonical=lambda x:json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
input_doc=json.loads(input_file.read_bytes());assert hashlib.sha256(canonical(input_doc)).hexdigest()=='d90cb9ee3131a898a56a91930f5a7823f75feb68a2882f4fcd212159f0bc349e'
assert input_doc['source_revision']==subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
from potbot.models.prompt_compiler import compile_reasoning_prompt
from potbot.evaluation.routing_probes import difficulty
cases=input_doc['cases'];assert len(cases)==24 and len({x['id'] for x in cases})==24 and len({x['pair_id'] for x in cases})==12
assert input_doc['requires_exact_binary_sha256']==sha(exe) and input_doc['requires_exact_gguf_sha256']=='02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d'
chain_text=' -> '.join(input_doc['expected_native_chain']) if isinstance(input_doc['expected_native_chain'],list) else input_doc['expected_native_chain']
addendum="Return exactly one short sentence of plain, unformatted natural language. Do not use Markdown bold, italics, code fences, bullets, headings, or any other formatting. Preserve all required facts and evidence uncertainty, and never claim an unsupported verification or tool result. Use no extra sentence or commentary."
frozen=[];proofs_compiler=[]
assert sha(source/'models/prompt_compiler.py')==input_doc['compiler_module_sha256']
assert [tuple(x['arm'] for x in cases[j:j+2]) for j in range(0,24,2)]==[('A','B') if j%2==0 else ('B','A') for j in range(12)]
assert all(cases[j]['pair_id']==cases[j+1]['pair_id'] and cases[j]['body']['messages'][1]==cases[j+1]['body']['messages'][1] for j in range(0,24,2))
for case in cases:
 body=case['body'];assert hashlib.sha256(canonical(body)).hexdigest()==case['wire_sha256'] and body['reasoning_format']=='none' and body['verbose'] is True and body['return_tokens'] is True
 u=body['messages'][1]['content'];facts=json.loads(u.split(chr(10),1)[1]);assert set(facts)=={'task','context','evidence','constraints'}
 packet=compile_reasoning_prompt(model='llamacpp/'+body['model'],role=role,task=facts['task'],context=facts['context'],constraints=tuple(facts['constraints']),evidence=tuple(facts['evidence']))
 assert packet.identity==case['packet_sha256'] and u==packet.user and body['messages'][0]['content']==packet.system+chr(10)+chr(10)+addendum+(input_doc['B_system_addendum'] if case['arm']=='B' else '')
 assert hashlib.sha256(canonical(facts)).hexdigest()==case['visible_packet_sha256'] and hashlib.sha256(canonical(facts['context'])).hexdigest()==case['visible_context_sha256']==case['context_sha256'] and hashlib.sha256(body['messages'][0]['content'].encode()).hexdigest()==case['system_prompt_sha256']
 actual_level=difficulty(facts['task']+json.dumps(facts['context']));assert case['level']=='standard' and actual_level in ('standard','complex')
 frozen.append(dict(case_id=case['id'],arm=case['arm'],pair_id=case['pair_id'],actual_level=actual_level,declared_level=case['level'],packet_sha256=case['packet_sha256'],original_request_sha256=case['wire_sha256'],request_sha256=case['wire_sha256'],body=body,pair_index=len(frozen)))
 proofs_compiler.append(dict(case_id=case['id'],packet_sha256=packet.identity,actual_recompiled_identical=True,declared_level=case['level'],actual_level=actual_level))
save('compiler-recompile-proof.json',proofs_compiler)
prior_files=[root/'run600-qwen9b-native-pure-token-v3-authored-standard-dev12/frozen-inputs.json',root/'run593-qwen9b-home-plain-text-development-standard/frozen-inputs.json',root/'run594-qwen9b-home-plain-text-development-complex/frozen-inputs.json',root/'run595-qwen9b-role-routed-arithmetic-dev/frozen-inputs.json']
old_ids=set();old_users=set()
for p in prior_files:
 for x in json.loads(p.read_bytes()):
  old_ids.add(x['case_id']);old_users.add(x['body']['messages'][1]['content'])
assert not old_ids&{x['case_id'] for x in frozen} and not old_users&{x['body']['messages'][1]['content'] for x in frozen}
save('prior-visible-overlap-audit.json',dict(prior_file_sha256={p.parent.name:sha(p) for p in prior_files},exact_case_id_overlap=0,exact_user_packet_overlap=0,pairs=12,arms=24))

assert len(frozen)==24 and collections.Counter(x['actual_level'] for x in frozen)=={'standard':22,'complex':2}
# Typed numeric fields deliberately mapped from exact native explicit profile; no implicit int/bool coercion.
float_fields={'temperature','top_p','min_p','repeat_penalty','presence_penalty','frequency_penalty','dry_multiplier','dry_base','top_n_sigma','typical_p','xtc_probability','xtc_threshold','dynatemp_range','dynatemp_exponent','mirostat_tau','mirostat_eta','adaptive_target','adaptive_decay'}
keys=set(body)-{'model','messages','cache_prompt','chat_template_kwargs','verbose','return_tokens'}
expected={k:body[k] for k in keys};expected.update(logit_bias=[],lora=[],reasoning_format='none',reasoning_in_content=False,**{'speculative.types':'none'})
assert float_fields<=set(expected)
assert all({k:v for k,v in x['body'].items() if k!='messages'}=={k:v for k,v in body.items() if k!='messages'} for x in frozen)
def matches(key,a,b):
 if key in float_fields:
  return type(a) in (int,float) and type(b) in (int,float) and math.isfinite(a) and math.isfinite(b) and struct.pack('<f',a)==struct.pack('<f',b)
 return canonical(a)==canonical(b)
def observe(r,trace,client):
 v=r.get('__verbose'); actual=v.get('generation_settings') if isinstance(v,dict) else None
 trace_lines=[line.split('sampler chain: ',1)[1].strip() for line in trace.splitlines() if 'sampler chain: ' in line]
 actual_dict=actual if isinstance(actual,dict) else {}
 missing=sorted(set(expected)-set(actual_dict));mismatch={k:dict(expected=expected[k],actual=actual_dict[k]) for k in expected if k in actual_dict and not matches(k,actual_dict[k],expected[k])}
 ch=r['choices'][0];msg=ch['message'];content=msg.get('content')
 raw_native=v.get('content') if isinstance(v,dict) else None
 no_hidden=isinstance(content,str) and raw_native==content and not msg.get('reasoning_content') and not msg.get('reasoning') and not msg.get('tool_calls') and not msg.get('function_call') and not any(x in content.lower() for x in ('<think>','</think>','<|think|>','<|channel>thought','<tool_call>','<|tool_call|>'))
 scaffold=input_doc['expected_generation_prompt'];scaffold_match=actual_dict.get('generation_prompt')==scaffold
 terminal_prompt=v.get('prompt') if isinstance(v,dict) else None
 prompt_match=isinstance(terminal_prompt,str) and terminal_prompt.endswith(scaffold)
 ids=v.get('tokens') if isinstance(v,dict) else None
 ids_valid=isinstance(ids,list) and bool(ids) and all(type(x) is int and x>=0 for x in ids)
 decoded=None;body_decoded=None;decode_error=None
 eos_id=input_doc['expected_terminal_eos_id'];eos_piece=input_doc['expected_terminal_eos_piece'];eog={x['id'] for x in input_doc['expected_startup_eog']}
 terminal_eos=ids_valid and ids[-1]==eos_id and not any(x in eog for x in ids[:-1]) and v.get('stop_type')=='eos' and v.get('stop') is True and v.get('truncated') is False and v.get('tokens_predicted')==len(ids)==r.get('usage',{}).get('completion_tokens')
 if ids_valid and terminal_eos:
  try:
   dp=client.post(url+'/detokenize',json={'tokens':ids},timeout=15);dp.raise_for_status();decoded=dp.json()
   bp=client.post(url+'/detokenize',json={'tokens':ids[:-1]},timeout=15);bp.raise_for_status();body_decoded=bp.json()
  except Exception as e:decode_error=repr(e)
 decoded_text=decoded.get('content') if isinstance(decoded,dict) else None
 body_text=body_decoded.get('content') if isinstance(body_decoded,dict) else None
 decode_match=isinstance(raw_native,str) and decoded_text==raw_native+eos_piece and body_text==raw_native
 return dict(actual_generation_settings=actual,missing=missing,mismatch=mismatch,trace_lines=trace_lines,chain_exact=trace_lines==[chain_text],generation_prompt_exact=scaffold_match,terminal_prompt_ends_scaffold=prompt_match,actual_generated_token_ids=ids,actual_generated_token_ids_valid=ids_valid,terminal_eos_verified=terminal_eos,actual_full_detokenized=decoded,actual_body_detokenized=body_decoded,detokenize_error=decode_error,full_decode_raw_plus_exact_eos=decoded_text==raw_native+eos_piece if isinstance(raw_native,str) else False,body_decode_equals_raw=body_text==raw_native and isinstance(body_text,str),raw_native_content_equals_message=raw_native==content,no_hidden_reasoning_or_tool_calls=no_hidden,valid=not missing and not mismatch and trace_lines==[chain_text] and no_hidden and scaffold_match and prompt_match and ids_valid and terminal_eos and decode_match and ch['finish_reason']=='stop',source='actual terminal response and bounded per-request owned server log, native full and body detokenization, diagnostic only')
cmd=[str(exe)]+[str(model) if x=='@VERIFIED_GGUF_PATH@' else x for x in input_doc['launch_arguments']]
assert hashlib.sha256(canonical(input_doc['launch_descriptor'])).hexdigest()==input_doc['launch_descriptor_sha256']
assert '@VERIFIED_GGUF_PATH@' not in cmd and cmd[-5:]==['--reasoning','off','--reasoning-format','none','--skip-chat-parsing']
config=dict(source_revision=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip(),role=role,screen_kind='12 fresh independently authored evidence-status families x2 frozen A/B, balanced 6 AB/6 BA; system-only safety rule, /3 native integrity, no formal qualification',inputs_sha256=sha(input_file),input_canonical_sha256=hashlib.sha256(canonical(input_doc)).hexdigest(),verbose_observation_source='b12977 1579b02545274244eb159d204218d8dfab37baf0 tools/server/server-schema.cpp 17-18 440-464, server-context.cpp2231/2251, server-task.cpp419-422; verbose:true both arms',compiler=save('frozen-inputs.json',frozen),argv=cmd,model_sha256='02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d',model_size_bytes=5629109120,source_wrapper_sha256='7dd7bb310c1f18ad132c7fd72e73d4f6cff2e916c596a818701d2a1269037c7f',runner_binary_sha256=sha(exe),runner_impl_sha256=sha(exe.parent/'llama-server-impl.dll'),max_output_tokens=256,context=4096,expected_observation=expected,exact_float_fields=sorted(float_fields),expected_generation_prompt=input_doc['expected_generation_prompt'],launch_descriptor=input_doc['launch_descriptor'],launch_descriptor_sha256=input_doc['launch_descriptor_sha256'],tokenizer_metadata_sha256=input_doc['tokenizer_metadata_sha256'],embedded_chat_template_sha256=input_doc['embedded_chat_template_sha256'],expected_startup_eog=input_doc['expected_startup_eog'],expected_terminal_eos_id=input_doc['expected_terminal_eos_id'],expected_terminal_eos_piece=input_doc['expected_terminal_eos_piece'],source_parser_control='b12977 1579b02545274244eb159d204218d8dfab37baf0 common/arg.cpp3746-3755, common/chat.cpp1573-1585 native literal scaffold consumption only, no application stripping',normal_guard=dict(cold_ram_gib=18,resident_ram_gib=12,cold_gpu_mib=5100,resident_gpu_mib=1500),advisory_only=True,qualified=False,controller_sha256=sha(Path(__file__)))
assert sha(P/'verify-gguf-tokenizer-raw-v1.py')=='67436fa940b6f93e602af3367f244f06dd4b4a3a1a79a83409ab2423397a0629'
config['tokenizer_metadata_method_sha256']=sha(P/'verify-gguf-tokenizer-raw-v1.py')
pin=save('execution-plan.json',config);print('FROZEN_EVIDENCE_STATUS_AB',pin,flush=True)
if '--freeze-only' in sys.argv:raise SystemExit(0)
if not (freeport(3100) and freeport(port) and guard()):
 save('predispatch-stop.json',dict(epoch=time.time(),ram=ram(),gpu=gpu(),dispatch_count=0,reason='initial guard'));raise SystemExit(0)
assert sha(model)==config['model_sha256'] and model.stat().st_size==config['model_size_bytes'] and sha(manifest)==config['source_wrapper_sha256']
import runpy
meta=runpy.run_path(str(P/'verify-gguf-tokenizer-raw-v1.py'))['parse_gguf_tokenizer'](str(model))
assert meta['tokenizer_sha256']==config['tokenizer_metadata_sha256'] and meta['chat_template_sha256']==config['embedded_chat_template_sha256']
save('actual-gguf-tokenizer-metadata-proof.json',meta)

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
  import psutil
  owner=psutil.Process(proc.pid);owner_birth=owner.create_time()
  def owner_observation():
   assert proc.poll() is None and owner.create_time()==owner_birth
   actual_argv=owner.cmdline();assert Path(actual_argv[0]).resolve()==exe.resolve()
   assert len(actual_argv)==len(cmd) and Path(actual_argv[2]).resolve()==model.resolve()
   wmi=json.loads(subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-Command',f"Get-CimInstance Win32_Process -Filter 'ProcessId = {proc.pid}' | Select-Object ProcessId,ExecutablePath,CommandLine,CreationDate | ConvertTo-Json -Compress"],text=True,timeout=12,creationflags=subprocess.CREATE_NO_WINDOW))
   assert wmi['ProcessId']==proc.pid and Path(wmi['ExecutablePath']).resolve()==exe.resolve()
   count=ctypes.c_int();shell=ctypes.windll.shell32;kernel=ctypes.windll.kernel32
   shell.CommandLineToArgvW.argtypes=[ctypes.c_wchar_p,ctypes.POINTER(ctypes.c_int)];shell.CommandLineToArgvW.restype=ctypes.POINTER(ctypes.c_wchar_p)
   kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
   ptr=shell.CommandLineToArgvW(wmi['CommandLine'],ctypes.byref(count));assert ptr
   try:actual_wmi=[ptr[j] for j in range(count.value)]
   finally:kernel.LocalFree(ctypes.cast(ptr,ctypes.c_void_p))
   assert actual_wmi==actual_argv
   actual_desc=dict(argv=['@VERIFIED_GGUF_PATH@' if j==1 else x for j,x in enumerate(actual_argv[1:])],binary_sha256=sha(Path(owner.exe())),gguf_sha256=config['model_sha256'])
   assert actual_desc==input_doc['launch_descriptor'] and hashlib.sha256(canonical(actual_desc)).hexdigest()==input_doc['launch_descriptor_sha256']
   return dict(owner_pid=owner.pid,owner_birth=owner_birth,actual_argv=actual_argv,actual_wmi=wmi,actual_descriptor=actual_desc,actual_descriptor_sha256=hashlib.sha256(canonical(actual_desc)).hexdigest())
  own=owner_observation()
  startup=(P/'server.log').read_text(encoding='utf8',errors='replace')
  eos=re.search(r'tokenizer[.]ggml[.]eos_token_id u32\s*=\s*([0-9]+)',startup)
  printed=re.search(r"EOS token\s*=\s*([0-9]+) '([^']+)'",startup)
  eog=[dict(id=int(x),piece=y) for x,y in re.findall(r"EOG token\s*=\s*([0-9]+) '([^']+)'",startup)]
  assert eos and printed and int(eos.group(1))==int(printed.group(1))==input_doc['expected_terminal_eos_id'] and printed.group(2)==input_doc['expected_terminal_eos_piece']
  assert eog==input_doc['expected_startup_eog']
  save('actual-owner-startup-tokenizer-proof.json',dict(**own,actual_eos_metadata_id=int(eos.group(1)),actual_eos_piece=printed.group(2),actual_eog=eog,ownership_scope='owned direct development process; no signed production authority'))

  proofs=[]
  for f in frozen:
   t_req=dict(messages=f['body']['messages'],chat_template_kwargs={'enable_thinking':False});t_resp=c.post(url+'/apply-template',json=t_req,timeout=15);t_resp.raise_for_status();text_prompt=t_resp.json()['prompt'];assert all(x['content'].strip() in text_prompt for x in t_req['messages']) and '<|im_start|>assistant' in text_prompt and text_prompt.count('<think>')==text_prompt.count('</think>')
   token=c.post(url+'/tokenize',json={'content':text_prompt,'add_special':False},timeout=15);token.raise_for_status();n=len(token.json()['tokens']);assert n+256+16<=4096
   proofs.append(dict(case_id=f['case_id'],arm=f['arm'],rendered_prompt_sha256=hashlib.sha256(text_prompt.encode()).hexdigest(),tokens=n,budget=256,context=4096,template_nonthinking=True))
  save('native-template-budget-proof.json',proofs);print('READY_EVIDENCE_STATUS_AB',len(proofs),max(x['tokens'] for x in proofs),pairs,ram()/2**30,flush=True)
  for f in frozen:
   if not (cooldown() and freeport(3100)):
    stop=dict(reason='resident guard',epoch=time.time(),gpu=gpu(),ram=ram());break
   cid=f['case_id'];owner_pre=owner_observation();emit(dict(phase='possibly_dispatched',owner_pre=owner_pre,case_id=cid,arm=f['arm'],pair_id=f['pair_id'],actual_level=f['actual_level'],execution_pin=pin,packet_sha256=f['packet_sha256'],original_request_sha256=f['original_request_sha256'],request_sha256=f['request_sha256'],epoch=time.time(),ram=ram(),gpu=gpu()))
   t=time.monotonic();log_begin=(P/'server.log').stat().st_size
   try:
    response=c.post(url+'/v1/chat/completions',content=canonical(f['body']),headers={'Content-Type':'application/json'});response.raise_for_status();raw_response=response.json();choice=raw_response['choices'][0];assert raw_response['model']==alias and isinstance(choice['message']['content'],str) and not choice['message'].get('reasoning_content')
   except Exception as e:stop=dict(reason='uncertain dispatch',case_id=cid,arm=f['arm'],error=repr(e));break
   raw=choice['message']['content'];finish=choice['finish_reason'];assert finish in ('stop','length')
   time.sleep(.25);trace=(P/'server.log').read_bytes()[log_begin:].decode('utf8',errors='replace');obs=observe(raw_response,trace,c);outcome=dict(sampling_observation=obs,native_trace=trace);
   try:owner_post=owner_observation();owner_valid=owner_post['owner_pid']==owner_pre['owner_pid'] and owner_post['owner_birth']==owner_pre['owner_birth'] and owner_post['actual_descriptor_sha256']==owner_pre['actual_descriptor_sha256']
   except Exception as e:owner_post=dict(error=repr(e));owner_valid=False
   outcome['owner_post']=owner_post;outcome['owner_valid']=owner_valid;obs['valid']=obs['valid'] and owner_valid
   row=dict(phase='terminal',case_id=cid,arm=f['arm'],pair_id=f['pair_id'],actual_level=f['actual_level'],execution_pin=pin,packet_sha256=f['packet_sha256'],original_request_sha256=f['original_request_sha256'],request_sha256=f['request_sha256'],raw_response=raw_response,raw=raw,finish=finish,outcome=outcome,elapsed_ms=round((time.monotonic()-t)*1000),epoch=time.time(),ram=ram(),gpu=gpu());emit(row);rows.append(row);print('TERMINAL',len(rows),cid[:12],f['arm'],'observation_valid',obs['valid'],'missing',obs['missing'],'mismatch',obs['mismatch'],'chain',obs['trace_lines'],flush=True)
   if not obs['valid']:
    stop=dict(reason='actual native settings or trace missing/mismatch; no more dispatch',case_id=cid,arm=f['arm']);break
 finally:
  if 'owner_observation' in locals():
   try:save('actual-owner-before-unload.json',owner_observation())
   except Exception as e:save('owner-final-observation-error.json',dict(error=repr(e)))
  proc.terminate()
  try:proc.wait(timeout=10)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
report=dict(terminal=len(rows),remain=24-len(rows),arms=dict(collections.Counter(x['arm'] for x in rows)),finish=dict(collections.Counter(x['finish'] for x in rows)),stop=stop,owned_server_unloaded=True,advisory_only=True,qualified=False,scoring_pending=True,observation_valid=sum(x['outcome']['sampling_observation']['valid'] for x in rows),no_formal_holdout_dispatched=True)
save('report.json',report);print('REPORT',report,flush=True)

