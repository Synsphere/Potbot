import pathlib,json,hashlib,datetime,time,os,sys
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer
R=pathlib.Path(__file__).parent
def sha(p):return hashlib.file_digest(p.open('rb'),'sha256').hexdigest()
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def unique(pairs):
 d={}
 for k,v in pairs:
  if k in d:raise ValueError('duplicate JSON key')
  d[k]=v
 return d
def read(p):return json.loads(p.read_text(),object_pairs_hook=unique)
def append(event):
 with (R/'journal.jsonl').open('a') as f:
  f.write(json.dumps(event,sort_keys=True,allow_nan=False)+'\n'); f.flush();os.fsync(f.fileno())
assert not (R/'journal.jsonl').exists(),'ambiguous or prior dispatch; no replay'
assert sha(R/'frozen-screen.json')=='24cd2e4239afd2893af04fbbd1081c213520d2a5d2f38d3fe42b4857153b7b25'
pins=read(R/'model-pins.json')
for x in pins['files']:assert sha(R/x['file'])==x['sha256'] and (R/x['file']).stat().st_size==x['size']
cfg=read(R/'config.json');assert cfg['id2label']=={'0':'entailment','1':'not_entailment'}
screen=read(R/'frozen-screen.json')
settings=ort.SessionOptions();settings.intra_op_num_threads=2;settings.inter_op_num_threads=1
sess=ort.InferenceSession(str(R/'onnx/model_quantized.onnx'),sess_options=settings,providers=['CPUExecutionProvider'])
assert sess.get_providers()==['CPUExecutionProvider']
tok=Tokenizer.from_file(str(R/'tokenizer.json'));tok.enable_truncation(max_length=512)
inputs=[x.name for x in sess.get_inputs()];assert set(inputs)<={'input_ids','attention_mask','token_type_ids'} and 'input_ids' in inputs
boot=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
append(dict(event='runtime_ready',time=now(),boot=boot,ort=ort.__version__,numpy=np.__version__,provider=sess.get_providers(),inputs=inputs,output=[x.name for x in sess.get_outputs()]))
for case in screen['cases']:
 enc=tok.encode(case['premise'],case['hypothesis'])
 raw={'input_ids':np.array([enc.ids],dtype=np.int64),'attention_mask':np.array([enc.attention_mask],dtype=np.int64),'token_type_ids':np.array([enc.type_ids],dtype=np.int64)}
 sent={k:raw[k] for k in inputs};append(dict(event='intent',id=case['id'],time=now(),input_ids=enc.ids,input_token_count=len(enc.ids)))
 start=time.monotonic();logits=sess.run(None,sent)[0]
 assert list(logits.shape)==[1,2] and np.isfinite(logits).all()
 z=np.asarray(logits[0],dtype=np.float64);p=np.exp(z-z.max());p=p/p.sum()
 support=bool(p[0]>=screen['support_threshold'])
 append(dict(event='terminal',id=case['id'],time=now(),elapsed_seconds=time.monotonic()-start,logits=z.tolist(),entailment_probability=float(p[0]),prediction=support))
 print(case['id'],support,float(p[0]),flush=True)
