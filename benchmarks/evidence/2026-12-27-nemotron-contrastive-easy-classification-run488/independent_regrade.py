import collections,gzip,hashlib,json,pathlib,statistics,sys
from potbot.domain.serialization import content_hash
from potbot.evaluation.offline_model_qualifications import _wilson
p=pathlib.Path(sys.argv[1]);root=pathlib.Path(sys.argv[2]);dst=root/'benchmarks/evidence/2026-12-27-nemotron-contrastive-easy-classification-run488';dst.mkdir(parents=True)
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
raw=(p/'manifest.json').read_bytes();m=strict(raw.decode());assert h(raw)==(p/'manifest.sha256').read_text().strip();frozen=p.parent/'run471-qwen08b-gpu-easy-role-classification'/'manifest.json';f=strict(frozen.read_text(encoding='utf8'));assert h(frozen.read_bytes())==m['source_manifest_sha256'];assert f['cases']==m['cases'];assert len(m['cases'])==575 and len({q['lineage_sha256'] for q in m['cases']})==575
prior=p.parent/'run334-nemotron-contrastive-complex-intent-holdout'/'manifest.json';pr=strict(prior.read_text(encoding='utf8'));assert h(prior.read_bytes())==m['contrastive_profile_source_sha256'] and all(pr[k]==m[k] for k in ('model','artifact','system','schema','think'));assert dict(pr['options'],num_gpu=0)==m['options']
# Reviewer read all 83 immediate deliverables; suffix category mapping matches the independently reviewed labels, not model predictions.
labels=['coding','evaluation','adjudication','classification','extraction','planning','reasoning','research','steering','tool_selection']
rows=[strict(line) for line in (p/'journal.jsonl').read_text(encoding='utf8').splitlines()];assert len(rows)==166;invalid=0;confusion=collections.Counter();scores=collections.defaultdict(list);errors=[];manual={}
for d,t,q in zip(rows[::2],rows[1::2],m['cases'][:83],strict=True):
 assert d['phase']=='dispatch' and t['phase']=='terminal' and d['case']==t['case']==q['id'] and d['split']==t['split']==q['split']
 body=dict(model=m['model'],messages=[dict(role='system',content=m['system']),dict(role='user',content=q['request'])],stream=False,think=m['think'],keep_alive='60s',format=m['schema'],options=m['options']);assert d['wire_sha256']==content_hash(body) and t['utc']>=d['utc'] and t['vram']==0
 try:
  v=strict(t['raw']);assert type(v) is dict and set(v)=={'specialization'} and type(v['specialization']) is str and v['specialization'] in m['schema']['properties']['specialization']['enum'];actual=v['specialization']
 except (ValueError,AssertionError,TypeError):actual=None;invalid+=1
 expected=labels[int(q['id'].rsplit('-',1)[1])];manual[q['id']]=expected;ok=actual==expected and t['finish']=='stop';assert actual==t['actual'] and expected==t['expected']==q['expected'] and ok==t['passed'];scores[q['split']].append((ok,t['elapsed_s']));confusion[expected,actual]+=1
 if not ok:errors.append(dict(id=q['id'],expected=expected,actual=actual))
assert len(scores['screen'])==12 and sum(x[0] for x in scores['screen'])==12 and len(scores['qualification'])==71 and sum(x[0] for x in scores['qualification'])==69 and invalid==0
report=strict((p/'report.json').read_text(encoding='utf8'));assert report['complete'] and report['results'][0]['passed']==12 and report['results'][1]['passed']==69
review=dict(schema='potbot-role-classification-independent-regrade-v1',model=m['model'],artifact=m['artifact'],options=m['options'],manifest_sha256=h(raw),frozen_source_sha256=m['source_manifest_sha256'],contrastive_profile_source_sha256=m['contrastive_profile_source_sha256'],dispatch=83,terminal=83,unmatched=0,screen_pass=12,screen_count=12,holdout_pass=69,holdout_count=71,holdout_wilson_95=_wilson(69,71),holdout_untouched=492,holdout_gate=562,holdout_horizon=563,invalid_outputs=invalid,median_s=statistics.median(x[1] for x in scores['qualification']),cpu_only=True,promoted=False,errors=errors,reviewed_labels=manual,confusion=[dict(expected=a,actual=b,count=n) for (a,b),n in sorted(confusion.items())])
(dst/'regrade.json').write_text(json.dumps(review,indent=2)+'\n',encoding='utf8');(dst/'independent_regrade.py').write_bytes(pathlib.Path(__file__).read_bytes());artifacts={}
for name in ['controller.py','manifest.json','journal.jsonl','report.json']:
 b=(p/name).read_bytes();out=dst/(name+'.gz');out.write_bytes(gzip.compress(b,mtime=0));assert gzip.decompress(out.read_bytes())==b;artifacts[name]=dict(source_sha256=h(b),gzip_sha256=h(out.read_bytes()),bytes=len(b))
index=dict(schema='potbot-benchmark-evidence-index-v1',scope='synthetic easy immediate-intent classification; no routing authority',run='run488',decision='holdout_gate_unattainable_no_promotion',artifacts=artifacts,independent_regrade_sha256=h((dst/'regrade.json').read_bytes()),regrade_script_sha256=h((dst/'independent_regrade.py').read_bytes()));(dst/'index.json').write_text(json.dumps(index,indent=2)+'\n',encoding='utf8')
(dst/'README.md').write_text('# Nemotron 4B CPU contrastive easy immediate-intent test\n\nScreen 12/12; holdout 69/71, stopped after two errors because 562/563 is no longer possible. Both errors classified tool selection or research as generic classification. No invalid outputs; 83 settled dispatches, zero GPU VRAM, 492 undispatched holdout cases. Median 34.125s. Same frozen inputs as run471 and the previously qualified difficult contrastive profile from run334 (CPU device only changed). No promotion or routing authority.\n',encoding='utf8');print(json.dumps({k:v for k,v in review.items() if k not in ('reviewed_labels','confusion')}))