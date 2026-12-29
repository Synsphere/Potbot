"""Input-only bounded source-support qualification runner, no truth file access."""
import argparse,datetime,hashlib,json,os,pathlib,re,shutil,time,platform
import numpy as np
import onnxruntime as ort
import tokenizers
from tokenizers import Tokenizer
from importlib import metadata
ROOT=pathlib.Path(__file__).parent
FIXED_MODEL_SHA="7a2d2f5608a8ee0a8a098d6efe4f9f14a14e210c4994cf7ec45110b423287ef9"
THRESHOLD=0.90
def sha(path):
 with open(path,'rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def canon(x):return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
def digest(x):return hashlib.sha256(canon(x)).hexdigest()
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def unique(pairs):
 d={}
 for k,v in pairs:
  if k in d:raise ValueError('duplicate JSON key')
  d[k]=v
 return d
def read(path):return json.loads(path.read_text(),object_pairs_hook=unique,parse_constant=lambda x:(_ for _ in ()).throw(ValueError('nonfinite JSON')))
def append(path,event):
 with path.open('a') as f:
  f.write(json.dumps(event,sort_keys=True,ensure_ascii=False,allow_nan=False)+'\n');f.flush();os.fsync(f.fileno())
def guard():
 av=int(next(x.split()[1] for x in pathlib.Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))
 if av<4*1024*1024 or shutil.disk_usage(ROOT).free <4*1024**3:raise RuntimeError('cloud RAM/storage guard')
 return av
def main():
 p=argparse.ArgumentParser();p.add_argument('--inputs',required=True,type=pathlib.Path);p.add_argument('--input-sha256',required=True);p.add_argument('--start',required=True,type=int);p.add_argument('--count',required=True,type=int);a=p.parse_args()
 assert a.start in (0,22,44,66,88) and a.count==22
 assert sha(a.inputs)==a.input_sha256
 doc=read(a.inputs)
 rows=doc if isinstance(doc,list) else doc['cases']
 assert isinstance(rows,list) and len(rows)==110
 for row in rows:
  assert set(row)=={'id','premise','hypothesis'} and all(type(v)is str and 1<=len(v)<=4000 for v in row.values())
 assert len({r['id'] for r in rows})==110 and len({digest([r['premise'],r['hypothesis']]) for r in rows})==110
 dev=read(ROOT/'frozen-screen.json')['cases'];assert not ({digest([r['premise'],r['hypothesis']]) for r in rows}&{digest([r['premise'],r['hypothesis']]) for r in dev})
 pins=read(ROOT/'model-pins.json')
 for x in pins['files']:assert sha(ROOT/x['file'])==x['sha256'] and (ROOT/x['file']).stat().st_size==x['size']
 assert sha(ROOT/'onnx/model_quantized.onnx')==FIXED_MODEL_SHA
 assert read(ROOT/'config.json')['id2label']=={'0':'entailment','1':'not_entailment'}
 # Require known complete predecessor journals; never replay a prior or uncertain batch.
 journal=ROOT/f'holdout-batch-{a.start:03d}.jsonl'
 assert not journal.exists(),'batch exists, no replay'
 for start in range(0,a.start,22):
  historical=ROOT/f'holdout-batch-{start:03d}.jsonl'
  lines=[json.loads(x,object_pairs_hook=unique) for x in historical.read_text().splitlines()]
  assert lines[0]['input_sha256']==a.input_sha256
  intents=[x['id'] for x in lines if x['event']=='intent'];terms=[x['id'] for x in lines if x['event']=='terminal']
  assert intents==terms==[r['id'] for r in rows[start:start+22]]
 assert not any((ROOT/f'holdout-batch-{future:03d}.jsonl').exists() for future in range(a.start+22,110,22))
 guard();opts=ort.SessionOptions();opts.intra_op_num_threads=2;opts.inter_op_num_threads=1
 sess=ort.InferenceSession(str(ROOT/'onnx/model_quantized.onnx'),sess_options=opts,providers=['CPUExecutionProvider']);assert sess.get_providers()==['CPUExecutionProvider']
 tok=Tokenizer.from_file(str(ROOT/'tokenizer.json'));tok.enable_truncation(max_length=512)
 in_names=[x.name for x in sess.get_inputs()];assert in_names==['input_ids','attention_mask']
 runtime_path=ROOT/'runtime';libs=[]
 for path in sorted(runtime_path.rglob('*.so')):
  libs.append({'path':str(path.relative_to(runtime_path)),'sha256':sha(path),'bytes':path.stat().st_size})
 versions={d.metadata['Name']:d.version for d in metadata.distributions(path=[str(runtime_path)])}
 boot=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
 with journal.open('x'):pass
 append(journal,{'event':'runtime_ready','time':now(),'boot':boot,'input_sha256':a.input_sha256,'runner_sha256':sha(pathlib.Path(__file__)),'model_pins_sha256':sha(ROOT/'model-pins.json'),'weight_sha256':FIXED_MODEL_SHA,'threshold':THRESHOLD,'cpu_threads':2,'provider':sess.get_providers(),'python':platform.python_version(),'versions':versions,'binary_libraries':libs,'inputs':in_names,'start':a.start,'count':a.count})
 for row in rows[a.start:a.start+a.count]:
  ram=guard();enc=tok.encode(row['premise'],row['hypothesis']);assert 0<len(enc.ids)<512
  inputs={'input_ids':np.array([enc.ids],dtype=np.int64),'attention_mask':np.array([enc.attention_mask],dtype=np.int64)}
  append(journal,{'event':'intent','id':row['id'],'time':now(),'wire_sha256':digest([row['premise'],row['hypothesis']]),'input_ids':enc.ids,'attention_mask':enc.attention_mask,'mem_available_kib':ram})
  t=time.perf_counter();raw=sess.run(None,inputs)[0];assert list(raw.shape)==[1,2] and np.isfinite(raw).all()
  vals=np.asarray(raw[0],dtype=np.float64);probs=np.exp(vals-vals.max());probs=probs/probs.sum()
  append(journal,{'event':'terminal','id':row['id'],'time':now(),'elapsed_seconds':time.perf_counter()-t,'logits':vals.tolist(),'entailment_probability':float(probs[0]),'prediction':bool(probs[0]>=THRESHOLD)})
 print(json.dumps({'batch_start':a.start,'intents':22,'terminals':22,'journal_sha256':sha(journal)}))
if __name__=='__main__':main()

