import urllib.request,hashlib,json,pathlib,time
ROOT=pathlib.Path(__file__).parent
REV='b80e2b3219194b8685948dedfb73d594ed088732'
REPO='MoritzLaurer/DeBERTa-v3-xsmall-mnli-fever-anli-ling-binary'
FILES={
 'onnx/model_quantized.onnx':(87246195,'7a2d2f5608a8ee0a8a098d6efe4f9f14a14e210c4994cf7ec45110b423287ef9',None),
 'config.json':(1086,None,'bc3089101517683b51e0ca008bccf01daa043abb'),
 'tokenizer.json':(8656646,None,'f9bbf3fa0b51e2c1d9c2bf284e3de29c542720c7'),
 'tokenizer_config.json':(488,None,'5ae03d6894248152505eed9a32d9435019e32b62')}
records=[]
for name,(size,sha,blob) in FILES.items():
 target=ROOT/name;target.parent.mkdir(exist_ok=True)
 assert not target.exists()
 start=time.monotonic();raw=urllib.request.urlopen(f'https://huggingface.co/{REPO}/resolve/{REV}/{name}',timeout=35)
 with target.open('xb') as f:
  n=0
  while True:
   block=raw.read(1024*1024)
   if not block:break
   n+=len(block);assert n<=size;f.write(block)
   if time.monotonic()-start>75:raise TimeoutError('bounded file acquisition')
 data=target.read_bytes();assert len(data)==size
 actual=hashlib.sha256(data).hexdigest()
 if sha:assert actual==sha
 if blob:assert hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==blob
 records.append(dict(file=name,size=size,sha256=actual,git_blob=blob,seconds=time.monotonic()-start))
 print(name,size,actual,flush=True)
(ROOT/'model-pins.json').write_text(json.dumps({'model':REPO,'revision':REV,'license':'mit','files':records},sort_keys=True,indent=2)+'\n')
