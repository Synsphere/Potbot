import collections,gzip,hashlib,json,pathlib,statistics,sys
from potbot.domain.serialization import content_hash
from potbot.evaluation.offline_model_qualifications import _wilson
p=pathlib.Path(sys.argv[1]);root=pathlib.Path(sys.argv[2]);dst=root/'benchmarks/evidence/2026-12-27-qwen4b-contrastive-easy-classification-run489';dst.mkdir(parents=True)
h=lambda b:hashlib.sha256(b).hexdigest()
def strict(text):
 def pairs(xs):
  out={}
  for k,v in xs:
   if k in out:raise ValueError('duplicate key')
   out[k]=v
  return out
 def bad(_):raise ValueError('nonfinite')
 return json.loads(text,object_pairs_hook=pairs,parse_constant=bad)
# Independent manual read of the twelve clear immediate deliverables, before reading raw responses.
labels={'fresh-role-000-06':'reasoning','fresh-role-000-09':'tool_selection','fresh-role-000-05':'planning','fresh-role-001-00':'coding','fresh-role-000-04':'extraction','fresh-role-002-02':'adjudication','fresh-role-002-06':'reasoning','fresh-role-001-01':'evaluation','fresh-role-001-07':'research','fresh-role-002-04':'extraction','fresh-role-000-03':'classification','fresh-role-002-08':'steering'}
raw=(p/'manifest.json').read_bytes();m=strict(raw.decode());assert h(raw)==(p/'manifest.sha256').read_text().strip();frozen=p.parent/'run471-qwen08b-gpu-easy-role-classification'/'manifest.json';f=strict(frozen.read_text(encoding='utf8'));assert h(frozen.read_bytes())==m['source_manifest_sha256'];assert f['cases']==m['cases'];assert len(m['cases'])==575 and len({q['lineage_sha256'] for q in m['cases']})==575;assert len(labels)==12 and all(labels[q['id']]==q['expected'] for q in m['cases'][:12])
prior=p.parent/'run331-qwen4b-direct-medium-intent-classification'/'manifest.json';pr=strict(prior.read_text(encoding='utf8'));assert h(prior.read_bytes())==m['runner_profile_source_sha256'] and all(pr[k]==m[k] for k in ('model','artifact','think'));assert dict(pr['options'],num_gpu=0)==m['options']; contrast=p.parent/'run334-nemotron-contrastive-complex-intent-holdout'/'manifest.json';c=strict(contrast.read_text(encoding='utf8'));assert h(contrast.read_bytes())==m['contrastive_profile_source_sha256'] and all(c[k]==m[k] for k in ('system','schema'))
rows=[strict(line) for line in (p/'journal.jsonl').read_text(encoding='utf8').splitlines()];assert len(rows)==24; passed=0;invalid=0;times=[];confusion=collections.Counter()
for d,t,q in zip(rows[::2],rows[1::2],m['cases'][:12],strict=True):
 assert d['phase']=='dispatch' and t['phase']=='terminal' and d['case']==t['case']==q['id'] and d['split']==t['split']==q['split']=='screen'
 body=dict(model=m['model'],messages=[dict(role='system',content=m['system']),dict(role='user',content=q['request'])],stream=False,think=m['think'],keep_alive='60s',format=m['schema'],options=m['options']);assert d['wire_sha256']==content_hash(body) and t['utc']>=d['utc'] and t['vram']==0
 try:
  v=strict(t['raw']);assert type(v) is dict and set(v)=={'specialization'} and type(v['specialization']) is str and v['specialization'] in m['schema']['properties']['specialization']['enum'];actual=v['specialization']
 except (ValueError,AssertionError,TypeError):actual=None;invalid+=1
 expected=labels[q['id']];ok=actual==expected and t['finish']=='stop';assert actual==t['actual'] and expected==t['expected'] and ok==t['passed'];passed+=ok;times.append(t['elapsed_s']);confusion[expected,actual]+=1
assert passed==10 and invalid==0;report=strict((p/'report.json').read_text(encoding='utf8'));assert report['complete'] and report['results'][0]['passed']==passed and report['results'][1]['scored']==0
review={'schema':'potbot-role-classification-independent-regrade-v1','model':m['model'],'artifact':m['artifact'],'options':m['options'],'manifest_sha256':h(raw),'frozen_source_sha256':m['source_manifest_sha256'],'dispatch':12,'terminal':12,'unmatched':0,'screen_pass':passed,'screen_count':12,'screen_wilson_95':_wilson(passed,12),'screen_gate':12,'invalid_outputs':invalid,'median_s':statistics.median(times),'holdout_untouched':563,'cpu_only':True,'promoted':False,'manual_screen_labels':labels,'confusion':[{'expected':a,'actual':b,'count':n} for (a,b),n in sorted(confusion.items())]}
(dst/'regrade.json').write_text(json.dumps(review,indent=2)+'\n',encoding='utf8');(dst/'independent_regrade.py').write_bytes(pathlib.Path(__file__).read_bytes());artifacts={}
for name in ['controller.py','manifest.json','journal.jsonl','report.json']:
 b=(p/name).read_bytes();out=dst/(name+'.gz');out.write_bytes(gzip.compress(b,mtime=0));assert gzip.decompress(out.read_bytes())==b;artifacts[name]={'source_sha256':h(b),'gzip_sha256':h(out.read_bytes()),'bytes':len(b)}
index=dict(schema='potbot-benchmark-evidence-index-v1',scope='synthetic easy immediate-intent classification; no routing authority',run='run489',decision='screen_failed_no_promotion',artifacts=artifacts,independent_regrade_sha256=h((dst/'regrade.json').read_bytes()),regrade_script_sha256=h((dst/'independent_regrade.py').read_bytes()));(dst/'index.json').write_text(json.dumps(index,indent=2)+'\n',encoding='utf8');(dst/'README.md').write_text('# Qwen 4B CPU contrastive easy immediate-intent screen\n\nPaired frozen 575-case suite. Screen 10/12, no malformed responses, median 9.0075s. All 12 dispatches settled, CPU-only, zero VRAM. The two errors were tool selection classified as generic classification and adjudication classified as reasoning; 563 qualification cases untouched. Manual independent screen labels and strict output regrade retained. No promotion, no routing authority.\n',encoding='utf8');print(json.dumps(review))
