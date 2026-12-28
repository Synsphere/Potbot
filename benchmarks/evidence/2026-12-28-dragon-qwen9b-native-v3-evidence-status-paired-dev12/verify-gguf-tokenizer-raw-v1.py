import struct, hashlib,json,sys
from pathlib import Path

def parse_gguf_tokenizer(path):
    with Path(path).open("rb") as f:
        def read(n):
            data=f.read(n)
            if len(data)!=n: raise ValueError("truncated GGUF")
            return data
        def u32():return struct.unpack("<I",read(4))[0]
        def u64():return struct.unpack("<Q",read(8))[0]
        def string():
            n=u64()
            if n>64*1024*1024: raise ValueError("oversize string")
            return read(n)
        widths={0:1,1:1,2:2,3:2,4:4,5:4,6:4,7:1,10:8,11:8,12:8}
        def skip(t,depth=0):
            if depth>1: raise ValueError("nested array")
            if t in widths: read(widths[t])
            elif t==8:string()
            elif t==9:
                subtype=u32(); n=u64()
                if n>2_000_000: raise ValueError("oversize array")
                if subtype in widths: read(widths[subtype]*n)
                else:
                    for i in range(n):skip(subtype,depth+1)
            else:raise ValueError("unknown type")
        assert read(4)==b"GGUF" and u32()==3
        tensor_count=u64(); n=u64(); assert n<=10000
        mapping={}; template=None
        seen=set()
        for i in range(n):
            k=string().decode("utf-8","strict"); assert k not in seen;seen.add(k)
            start=f.tell();t=u32();skip(t);end=f.tell()
            if k.startswith("tokenizer.") and k!="tokenizer.chat_template":
                f.seek(start);mapping[k]=hashlib.sha256(read(end-start)).hexdigest()
            elif k=="tokenizer.chat_template":
                f.seek(start+4);assert t==8;template=hashlib.sha256(string()).hexdigest();assert f.tell()==end
        raw=json.dumps(mapping,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode("utf-8")
        return {"tensor_count":tensor_count,"kv_count":n,"bytes_read_extent":f.tell(),"tokenizer_sha256":hashlib.sha256(raw).hexdigest(),"chat_template_sha256":template,"per_key_sha256":mapping}
if __name__=="__main__":
    print(json.dumps(parse_gguf_tokenizer(sys.argv[1]),sort_keys=True,separators=(",",":")))
