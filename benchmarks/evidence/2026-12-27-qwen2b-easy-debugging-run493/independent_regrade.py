import ast,hashlib,json,re,pathlib
from potbot.evaluation.native_benchmark_liveness import audit_native_journal
SAFE={'sum':sum,'len':len,'min':min,'max':max,'range':range,'int':int}
def exact(x,y):return type(x) is type(y) and x==y
def verify(root):
 p=pathlib.Path(root);raw=(p/'manifest.json').read_bytes()
 assert hashlib.sha256(raw).hexdigest()=='0292ebefd7705285c04223dce6ec2c31d7fc0d65623ca8192578231b5c57d183'
 m=json.loads(raw);assert len(m['cases'])==575 and len({q['lineage_sha256'] for q in m['cases']})==575
 for q in m['cases']:
  req=json.loads(q['request']); f=q['family']; fn=ast.parse(req['broken_source']).body[0];params=[x.arg for x in fn.args.args]
  c=int(re.findall(r'\b\d+\b',req['contract'])[-1]) if f in {'lookup','divide','first','last','maximum','average'} else None
  receipts=req['test_receipts']
  def result(e,row):
   env={k:row['arguments'][k] for k in params}
   try:return {'value':eval(compile(ast.Expression(e),'<authored-fixture>','eval'),{'__builtins__':SAFE,**env},env)}
   except (KeyError,IndexError,ZeroDivisionError,ValueError,TypeError):return {'error':True}
  for r in receipts:
   a=[r['arguments'][k] for k in params];x=a[0];y=a[1] if len(a)>1 else None
   values={'lookup':lambda:x[y] if y in x else c,'divide':lambda:x/y if y!=0 else c,'first':lambda:x[0] if x else c,'last':lambda:x[-1] if x else c,'quotient':lambda:divmod(x,y)[0],'threshold':lambda:len([k for k in x if k>=y]),'positive':lambda:sum(k for k in x if k>0),'trim':lambda:x.lstrip().rstrip(),'casefold':lambda:x.lower()==y.lower(),'maximum':lambda:sorted(x)[-1] if x else c,'range_sum':lambda:x*(x+1)//2,'average':lambda:sum(x)/len(x) if x else c}
   assert exact(values[f](),r['expected']),(q['id'],'oracle')
   assert result(fn.body[0].value,r)==r['observed'],(q['id'],'broken')
  good=[]
  for label,source in req['candidate_replacements'].items():
   # Only sealed authored manifest expressions evaluated; never model responses.
   exp=ast.parse('def fix('+','.join(params)+'):\n    '+source).body[0].body[0].value
   if all('value' in (observed:=result(exp,r)) and exact(observed['value'],r['expected']) for r in receipts):good.append(label)
  assert good==[q['expected']],(q['id'],good)
 j=[json.loads(x) for x in (p/'journal.jsonl').read_bytes().splitlines()]
 a=audit_native_journal(p,now=max(x['utc'] for x in j)+1,deadline_s=300,worker_active=False)
 assert a['complete'] and a['verified_dispatches']==a['scored']==a['simple_enum_scores_regraded']==12 and a['passed']==4 and a['never_dispatched']==563
 assert all(x['size']>0 and x['vram']/x['size']>=.9 for x in j if x['phase']=='terminal')
 return a
if __name__=='__main__':
 import sys;print(json.dumps(verify(sys.argv[1]),indent=2))
