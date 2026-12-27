import collections,hashlib,itertools,json,gzip,pathlib
R=pathlib.Path(__file__).parent
def load(n):return json.loads((R/n).read_text())
def h(s):return hashlib.sha256(s.encode()).hexdigest()
raw=gzip.decompress((R/'checkpoint.json.gz').read_bytes());spec=json.loads(raw);identity=load('checkpoint-identity.json')
assert hashlib.sha256(raw).hexdigest()==identity['raw_sha256'] and hashlib.sha256((R/'checkpoint.json.gz').read_bytes()).hexdigest()==identity['gzip_sha256']
pairs=list(itertools.combinations(spec['labels'],2));assert len(pairs)==45 and [list(p) for p in pairs]==spec['pair_order']
report={}
for split in ('dev','screen'):
    cases=load(split+'.json');journal=load(split+'-journal.json');assert len(cases)==len(journal)
    errors=[]
    for c,r in zip(cases,journal):
        assert r['id']==c['id'] and r['input_sha256']==h(c['text']) and r['expected']==c['expected']
        assert len(r['pair_margins'])==45
        votes=collections.Counter({k:0 for k in spec['labels']})
        for pair,margin in zip(pairs,r['pair_margins']):votes[pair[0] if margin>0 else pair[1]]+=1
        best=max(votes.values());winners=[x for x,v in votes.items() if v==best];prediction=winners[0] if len(winners)==1 else 'abstain'
        assert dict(votes)==r['votes'] and r['output']=={'specialization':prediction} and r['passed']==(prediction==c['expected'])
        if not r['passed']:errors.append({'id':c['id'],'expected':c['expected'],'predicted':prediction,'input_sha256':r['input_sha256'],'votes':r['votes']})
    report[split]={'settled':len(cases),'passed':len(cases)-len(errors),'errors':errors}
assert report['dev']['passed']==90 and report['screen']['passed']==11 and not (R/'holdout-journal.json').exists()
report['untouched_holdout']=len(load('holdout.json'));assert report['untouched_holdout']==563
report['no_promotion']=True;report['checkpoint_identity']=identity
(R/'negative-audit.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2))
