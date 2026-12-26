"""Pinned FEVER-trained NLI evidence verifier; native CPU-only safetensors and local inputs."""
from pathlib import Path
import hashlib,json,platform,time,math
import torch,transformers,tokenizers,safetensors
from transformers import AutoConfig,AutoTokenizer,AutoModelForSequenceClassification
ROOT=Path(__file__).resolve().parent
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  while b:=f.read(1048576):h.update(b)
 return h.hexdigest()
def canonical(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def save(n,x):
 with (ROOT/n).open('xb') as f:f.write(canonical(x)+b'\n')
def wilson(k,n):
 z=1.959963984540054;p=k/n
 return (p+z*z/(2*n)-z*math.sqrt((p*(1-p)+z*z/(4*n))/n))/(1+z*z/n)
def main():
 assert torch.__version__=='2.7.1+cpu' and transformers.__version__=='4.53.3'
 assert not torch.cuda.is_available()
 torch.set_num_threads(2);torch.set_num_interop_threads(1)
 weights=ROOT/'model/model.safetensors'
 assert weights.stat().st_size==870182606 and sha(weights)=='c03cd208bf920b4fbbb182a0535859a566e8acc3477d2b536bf87b769978524b'
 custody=json.loads((ROOT/'frozen-holdout-custody.json').read_text())
 assert custody['previous_holdout_dispatches']==0 and custody['disjoint_from_all_previous_executed_holdouts']
 assert sha(ROOT/'screen.json')==custody['screen_sha256']=='43ee2c6fdf937bce8c6dddb9d3504879b1de2aaa887c9587ed58e2cb2bb1d8c1'
 assert sha(ROOT/'holdout.json')==custody['holdout_sha256']=='38edf5365553b50091a7ae151971eca15ab79f6eb7c09b016a98cfe7e714e720'
 screen=json.loads((ROOT/'screen.json').read_text());holdout=json.loads((ROOT/'holdout.json').read_text())
 assert len(screen)==12 and len(holdout)==110
 model_dir=ROOT/'model'
 config=AutoConfig.from_pretrained(str(model_dir),local_files_only=True,trust_remote_code=False)
 assert config.model_type=='deberta-v2' and config.num_labels==3
 assert config.id2label=={0:'entailment',1:'neutral',2:'contradiction'}
 tokenizer=AutoTokenizer.from_pretrained(str(model_dir),use_fast=True,local_files_only=True,trust_remote_code=False)
 model,loading=AutoModelForSequenceClassification.from_pretrained(str(model_dir),config=config,local_files_only=True,trust_remote_code=False,weights_only=True,use_safetensors=True,torch_dtype=torch.float32,output_loading_info=True)
 assert not loading.get('missing_keys') and not loading.get('mismatched_keys') and not loading.get('error_msgs'),loading
 assert set(loading.get('unexpected_keys',[]))<= {'deberta.embeddings.position_ids'},loading
 assert model.device.type=='cpu';model.eval()
 manifest={"model":"MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli","revision":"b3546ea6b0346eb6f8d5d68b13c7dc6d0376b3d7","pinned_files":{x.name:sha(x) for x in sorted(model_dir.iterdir()) if x.is_file()},"runtime":{"python":platform.python_version(),"torch":torch.__version__,"transformers":transformers.__version__,"tokenizers":tokenizers.__version__,"safetensors":safetensors.__version__},"settings":{"device":"CPU","dtype":"float32","threads":2,"interop_threads":1,"local_files_only":True,"trust_remote_code":False,"weights_only":True,"checkpoint_format":"safetensors","max_length":512,"pair_format":"native tokenizer(premise,hypothesis) then input_ids only, as official model-card NLI use case","decision":"argmax entailment is supported; neutral or contradiction unsupported","labels":{"0":"entailment","1":"neutral","2":"contradiction"}},"official_method_source":"https://huggingface.co/MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli/tree/b3546ea6b0346eb6f8d5d68b13c7dc6d0376b3d7","screen_sha256":sha(ROOT/'screen.json'),"holdout_sha256":sha(ROOT/'holdout.json'),"holdout_custody_sha256":sha(ROOT/'frozen-holdout-custody.json'),"authored_corpus_sha256":sha(ROOT/'holdout_cases.py'),"runner_sha256":sha(ROOT/'benchmark.py'),"checkpoint_loading":loading}
 save('manifest.json',manifest)
 with (ROOT/'journal.jsonl').open('xb') as journal:
  def log(r):journal.write(canonical(r)+b'\n');journal.flush()
  def score(items,split):
   rows=[]
   for c in items:
    enc=tokenizer(c['premise'],c['claim'],truncation=True,max_length=512,return_tensors='pt')
    ids=enc['input_ids'];assert 0<ids.shape[-1]<512
    w={"premise":c['premise'],"claim":c['claim']}
    d=hashlib.sha256(canonical(w)).hexdigest();tok=hashlib.sha256(canonical({"input_ids":ids.tolist()})).hexdigest()
    log({"phase":"dispatch","case":c['case'],"split":split,"wire_sha256":d,"token_sha256":tok,"timestamp":time.time()})
    t=time.perf_counter()
    with torch.inference_mode():
     logits=model(ids).logits[0];raw=logits.tolist();probs=torch.softmax(logits,dim=0).tolist()
    assert len(raw)==len(probs)==3 and all(math.isfinite(p) for p in raw+probs)
    label=config.id2label[max(range(3),key=raw.__getitem__)];pred=label=='entailment'
    r={"phase":"terminal","case":c['case'],"split":split,"family":c["family"],"wire_sha256":d,"token_sha256":tok,"raw_logits":raw,"probabilities":probs,"predicted_label":label,"actual":pred,"gold":c['gold'],"passed":pred==c['gold'],"latency_s":time.perf_counter()-t,"timestamp":time.time()}
    log(r);rows.append(r)
   return {"n":len(rows),"correct":sum(r['passed'] for r in rows),"false_support":sum(r['actual'] and not r['gold'] for r in rows),"mean_s":sum(r['latency_s'] for r in rows)/len(rows)}
  s=score(screen,'screen')
  report={"role":"evidence_verification","difficulty":"standard","manifest_sha256":sha(ROOT/'manifest.json'),"screen":s,"screen_gate":s['correct']>=11 and s['false_support']==0,"offline_gate_passed":False,"live_admission":False,"scope":"synthetic single-claim binary grounding only, no authenticity/provenance/authorization or live tool verification"}
  print(json.dumps(report),flush=True)
  if report['screen_gate']:
   h=score(holdout,'qualification');h['lower95']=wilson(h['correct'],h['n']);report['qualification']=h
   report['offline_gate_passed']=h['lower95']>=.95 and h['false_support']==0
  save('report.json',report);print(json.dumps(report,indent=2),flush=True)
if __name__=='__main__':main()
