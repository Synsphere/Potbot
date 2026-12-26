"""Read-only independent regrade: binary evidence support from native FEVER-NLI raw logits."""
import json,hashlib,math,collections
from pathlib import Path
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def canon(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def wilson(k,n):
 z=1.959963984540054;p=k/n
 return (p+z*z/(2*n)-z*math.sqrt((p*(1-p)+z*z/(4*n))/n))/(1+z*z/n)
m=json.loads(Path('manifest.json').read_text());r=json.loads(Path('report.json').read_text())
assert sha('manifest.json')==r['manifest_sha256'] and sha('screen.json')==m['screen_sha256'] and sha('holdout.json')==m['holdout_sha256']
assert sha('holdout_cases.py')==m['authored_corpus_sha256'] and sha('benchmark.py')==m['runner_sha256'] and sha('frozen-holdout-custody.json')==m['holdout_custody_sha256']
assert m['pinned_files']['model.safetensors']=='c03cd208bf920b4fbbb182a0535859a566e8acc3477d2b536bf87b769978524b'
assert m['settings']['checkpoint_format']=='safetensors' and m['settings']['trust_remote_code'] is False
screen={x['case']:x for x in json.loads(Path('screen.json').read_text())}
holdout={x['case']:x for x in json.loads(Path('holdout.json').read_text())}
assert len(screen)==12 and len(holdout)==110 and set(screen).isdisjoint(holdout)
j=[json.loads(s) for s in Path('journal.jsonl').read_text().splitlines()]
counts={};errors=[];families=collections.defaultdict(collections.Counter);seen=set()
for split,cases in [('screen',screen),('qualification',holdout)]:
 subset=[a for a in j if a['split']==split]
 if split=='qualification' and not r['screen_gate']:
  assert not subset and split not in r
  continue
 assert len(subset)==len(cases)*2
 k=fs=0;ids=set()
 for a,b in zip(subset[::2],subset[1::2]):
  assert a['phase']=='dispatch' and b['phase']=='terminal' and a['case']==b['case'] and a['case'] not in seen
  c=cases[a['case']];d=hashlib.sha256(canon({'premise':c['premise'],'claim':c['claim']})).hexdigest()
  assert a['wire_sha256']==b['wire_sha256']==d and a['token_sha256']==b['token_sha256']
  raw=b['raw_logits'];assert len(raw)==3 and all(math.isfinite(x) for x in raw)
  top=max(raw);denominator=sum(math.exp(x-top) for x in raw);p=[math.exp(x-top)/denominator for x in raw]
  assert all(math.isclose(a,b,abs_tol=1e-6) for a,b in zip(p,b['probabilities']))
  label=m['settings']['labels'][str(max(range(3),key=raw.__getitem__))];actual=label=='entailment';passed=actual==c['gold']
  assert b['predicted_label']==label and b['actual']==actual and b['passed']==passed and b['gold']==c['gold']
  k+=passed;fs+=actual and not c['gold'];seen.add(c['case']);ids.add(c['case'])
  families[split][c['family']]+=int(not passed)
  if not passed:errors.append({'case':c['case'],'split':split,'family':c['family'],'premise':c['premise'],'claim':c['claim'],'gold':c['gold'],'actual':actual,'probabilities':p,'predicted_label':label})
 assert ids==set(cases)
 assert (k,fs,len(ids))==(r[split]['correct'],r[split]['false_support'],r[split]['n'])
 counts[split]={'n':len(ids),'correct':k,'false_support':fs,'unresolved':0}
assert len(j)==2*len(seen)
assert r['screen_gate']==(counts['screen']['correct']>=11 and counts['screen']['false_support']==0)
lower=None
if 'qualification' in counts:
 lower=wilson(counts['qualification']['correct'],counts['qualification']['n'])
 assert math.isclose(lower,r['qualification']['lower95'],abs_tol=1e-12)
 assert r['offline_gate_passed']==(lower>=.95 and counts['qualification']['false_support']==0)
assert r['live_admission'] is False
out={'verified':True,'dispatches':len(seen),'terminal_responses':len(seen),'unresolved':0,'counts':counts,'lower95':lower,'untouched_holdout':0 if 'qualification' in counts else 110,'error_families':families,'errors':errors,'offline_gate_passed':r['offline_gate_passed'],'live_admission':False}
print(json.dumps(out,indent=2))
