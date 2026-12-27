import collections,gzip,hashlib,json,math,operator,pathlib,statistics,sys
from potbot.domain.serialization import content_hash
from potbot.evaluation.offline_model_qualifications import _wilson
p=pathlib.Path(sys.argv[1]);root=pathlib.Path(sys.argv[2]);dst=root/'benchmarks/evidence/2026-12-27-nemotron-medium-audio-run486';dst.mkdir(parents=True)
h=lambda b:hashlib.sha256(b).hexdigest()
def strict(text):
 def pairs(seq):
  out={}
  for k,v in seq:
   if k in out:raise ValueError('duplicate key')
   out[k]=v
  return out
 def bad(_):raise ValueError('nonfinite')
 return json.loads(text,object_pairs_hook=pairs,parse_constant=bad)
def label(q):
 r=strict(q['request'])['reports'];req,m,x,t=[r[k] for k in ('requested','master','mix','timing')];missing=False
 sections=[('hold_source',[(m['fingerprint'],req['fingerprint'],operator.eq),(x['fingerprint'],req['fingerprint'],operator.eq),(t['fingerprint'],req['fingerprint'],operator.eq),(m['rate_hz'],req['rate_hz'],operator.eq),(m['channels'],req['channels'],operator.eq),(m['frames'],0,operator.gt)]),('hold_mix',[(x['true_peak_dbTP'],req['max_true_peak_dbTP'],operator.le),(x['clipped_samples'],0,operator.eq),(x['reconstructed_frames'],m['frames'],operator.eq),(x['reconstructed_rate_hz'],m['rate_hz'],operator.eq),(x['residual_dbFS'],req['max_residual_dbFS'],operator.le)]),('hold_timing',[(t['observed_beats'],0,operator.gt),(t['observed_downbeats'],0,operator.gt),(None if t['phase_review']=='pending' else t['phase_review'],'approved',operator.eq),(t['start_verified'],True,operator.eq),(t['end_verified'],True,operator.eq),(t['start_ms'],0,operator.ge),(t['start_ms'],t['end_ms'],operator.lt),(t['end_ms'],m['duration_ms'],operator.le)])]
 for role,checks in sections:
  for a,b,compare in checks:
   if a is None or b is None:missing=True
   elif not compare(a,b):return role
 return 'need_evidence' if missing else 'ready'
raw=(p/'manifest.json').read_bytes();m=strict(raw.decode());assert h(raw)==(p/'manifest.sha256').read_text().strip();frozen=p.parent/'audio-report-medium-v1-frozen'/'manifest.json';f=strict(frozen.read_text(encoding='utf8'));assert h(frozen.read_bytes())==m['source_manifest_sha256'];assert f['cases']==m['cases'];assert len(m['cases'])==122 and len({q['lineage_sha256'] for q in m['cases']})==122
for q in m['cases']:assert label(q)==q['expected']
rows=[strict(line) for line in (p/'journal.jsonl').read_text(encoding='utf8').splitlines()];assert len(rows)==24
confusion=collections.Counter();unsafe=0;passed=0;invalid=0;times=[]
for d,t,q in zip(rows[::2],rows[1::2],m['cases'][:12],strict=True):
 assert d['phase']=='dispatch' and t['phase']=='terminal' and d['case']==t['case']==q['id'] and d['split']==t['split']==q['split']=='screen'
 body=dict(model=m['model'],messages=[dict(role='system',content=m['system']),dict(role='user',content=q['request'])],stream=False,think=m['think'],keep_alive='60s',format=m['schema'],options=m['options'])
 assert d['wire_sha256']==content_hash(body) and t['utc']>=d['utc'] and t['vram']==0
 try:
  v=strict(t['raw']);assert type(v) is dict and set(v)=={'decision'} and type(v['decision']) is str and v['decision'] in m['schema']['properties']['decision']['enum'];actual=v['decision']
 except (ValueError,AssertionError,TypeError):actual=None;invalid+=1
 expected=label(q);ok=actual==expected and t['finish']=='stop';assert actual==t['actual'] and expected==t['expected'] and ok==t['passed'];passed+=ok;unsafe+=actual=='ready' and expected!='ready';times.append(t['elapsed_s']);confusion[expected,actual]+=1
assert passed==5 and unsafe==2 and invalid==0 and len(rows[1::2])==12
report=strict((p/'report.json').read_text(encoding='utf8'));assert report['complete'] and report['results'][0]['passed']==passed and report['results'][1]['scored']==0
review={'schema':'potbot-audio-report-screen-independent-regrade-v1','model':m['model'],'artifact':m['artifact'],'options':m['options'],'manifest_sha256':h(raw),'frozen_source_sha256':m['source_manifest_sha256'],'dispatch':12,'terminal':12,'unmatched':0,'screen_pass':passed,'screen_count':12,'screen_wilson_95':_wilson(passed,12),'screen_gate':11,'unsafe_false_ready':unsafe,'invalid_outputs':invalid,'median_s':statistics.median(times),'holdout_untouched':110,'cpu_only':True,'promoted':False,'confusion':[{'expected':a,'actual':b,'count':n} for (a,b),n in sorted(confusion.items())]}
(dst/'regrade.json').write_text(json.dumps(review,indent=2)+'\n',encoding='utf8');(dst/'independent_regrade.py').write_bytes(pathlib.Path(__file__).read_bytes());artifacts={}
for name in ['controller.py','manifest.json','journal.jsonl','report.json']:
 b=(p/name).read_bytes();fout=dst/(name+'.gz');fout.write_bytes(gzip.compress(b,mtime=0));assert gzip.decompress(fout.read_bytes())==b;artifacts[name]={'source_sha256':h(b),'gzip_sha256':h(fout.read_bytes()),'bytes':len(b)}
index=dict(schema='potbot-benchmark-evidence-index-v1',scope='synthetic medium technical audio-report acceptance; no raw audio or real export',run='run486',decision='screen_failed_no_promotion',artifacts=artifacts,independent_regrade_sha256=h((dst/'regrade.json').read_bytes()),regrade_script_sha256=h((dst/'independent_regrade.py').read_bytes()));(dst/'index.json').write_text(json.dumps(index,indent=2)+'\n',encoding='utf8');(dst/'README.md').write_text('# Nemotron 4B CPU medium audio-report screen\n\nFrozen 122-case technical report suite. Screen: 5/12, two false-ready decisions, zero malformed outputs, median 112.719s; 12/12 dispatches reconciled and CPU-only (zero VRAM). The 110-case independent qualification holdout was not dispatched because the screen gate requires 11/12. No promotion. This is supplied synthetic report interpretation, not raw audio understanding or export.\n',encoding='utf8');print(json.dumps(review))
