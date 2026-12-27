import gzip,hashlib,json,pathlib
R=pathlib.Path(__file__).parent
def h(x):return hashlib.sha256(x.encode()).hexdigest()
def load(p):return json.loads(p.read_text())
specs=[('v5-unchanged',R.parent/'cloud-intent-simple','v5-easy-fresh-negative.zip'),('v7-hybrid',R.parent/'cloud-intent-v7','intent-v7-negative.zip'),('v8-contrast',R,'intent-v8-negative.zip')]
out={};seen=set()
for key,src,archive in specs:
    labels=json.loads(gzip.decompress((src/'v5/checkpoint.json.gz').read_bytes()))['labels'] if key=='v5-unchanged' else load(src/'checkpoint.json')['labels']
    report={}
    for split in ('dev','screen','holdout'):
        path=src/(split+'-journal.json')
        if not path.exists():continue
        cases=load(src/(split+'.json'));rows=load(path);index={c['id']:c for c in cases};assert len(index)==len(cases) and len({x['id'] for x in rows})==len(rows)
        assert [x['id'] for x in rows]==[x['id'] for x in cases[:len(rows)]]
        fail=[]
        for r in rows:
            c=index[r['id']];assert h(c['text'])==r['input_sha256'];logits=r['logits'];pred=labels[max(range(len(logits)),key=lambda i:logits[i])]
            assert r['output']=={'specialization':pred} and r['expected']==c['expected'] and r['passed']==(pred==c['expected'])
            if not r['passed']:fail.append({'id':c['id'],'family':c['family'],'expected':c['expected'],'predicted':pred,'input_sha256':r['input_sha256']})
        report[split]={'settled':len(rows),'passed':len(rows)-len(fail),'untouched':len(cases)-len(rows),'failures':fail}
    assert report['screen']['passed']==12 and len(report['holdout']['failures'])==2 and report['holdout']['untouched']>0
    for split in ('dev','screen','holdout'):
        p=src/(split+'.json')
        if not p.exists():continue
        for c in load(p):
            text=c['text'];assert text not in seen;seen.add(text)
    out[key]={'result':report,'archive':archive,'archive_sha256':hashlib.sha256((src/archive).read_bytes()).hexdigest(),'no_promotion':True}
out['distinct_three_run_nontraining_texts']=len(seen)
(R/'negative-audit.json').write_text(json.dumps(out,indent=2)+'\n');print(json.dumps(out,indent=2))
