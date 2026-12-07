"""Build fixed 256px Korean crops, preserving region splits and source provenance."""
from pathlib import Path
import csv,io,json,zipfile,hashlib,argparse,collections,time
import numpy as np
from PIL import Image
import cv2

def build(args):
    out=Path(args.out);out.mkdir(parents=True,exist_ok=True)
    dest=out/'korean_v4.zip'
    if dest.exists(): raise FileExistsError(dest)
    if Path(args.archive).is_dir():   # v3: read the synthesis folder directly (no 5 GB re-zip)
        root=Path(args.archive)
        rows=list(csv.DictReader(open(root/'meta.csv',encoding='utf-8-sig')))
        def im(member):return np.array(Image.open(root/member))
    else:
        archive=zipfile.ZipFile(args.archive)
        meta=next(n for n in archive.namelist() if n.endswith('/meta.csv') or n=='meta.csv')
        prefix=meta[:-len('meta.csv')]
        rows=list(csv.DictReader(io.StringIO(archive.read(meta).decode('utf-8-sig'))))
        def im(member):return np.array(Image.open(io.BytesIO(archive.read(prefix+member))))
    original=Path(args.original);records=[];hash_splits={};counts=collections.Counter();start=time.time()
    with zipfile.ZipFile(dest,'w',compression=zipfile.ZIP_STORED) as z:
        for i,r in enumerate(rows):
            sid=r['id'];region=r['a_key'][:4]
            split={'SS15':'val','SS14':'calibration','SS17':'test'}.get(region,'train')
            seed=int(hashlib.sha256(sid.encode()).hexdigest()[:8],16);rng=np.random.default_rng(seed)
            a=im('A/'+sid+'.png');b=im('B/'+sid+'.png');lab=im('label/'+sid+'.png')
            assert set(np.unique(lab)).issubset({0,2,255}),sid
            oid=sid.replace('skylog_','sky_',1)
            oa=np.array(Image.open(original/'A'/f'{oid}.png').convert('RGB'))
            ob=np.array(Image.open(original/'B'/f'{oid}.png').convert('RGB'))
            valid=np.array(Image.open(original/'label'/f'{oid}.png'))!=255
            if r.get('cloud_a','0')!='1':assert np.array_equal(a,oa),(sid,'PRE differs from original seasonal pair')   # v3: synthetic cloud may be added to PRE
            assert a.shape==b.shape==ob.shape and lab.shape==a.shape[:2]
            digest=hashlib.sha256(oa.tobytes()).hexdigest()
            assert digest not in hash_splits or hash_splits[digest]==split,'Duplicate PRE crosses region split'
            hash_splits[digest]=split
            yy,xx=np.where((lab==2)&valid)
            assert len(xx),sid
            for j in range(3):
                kind='kr_synth' if j<2 else 'kr_seasonal'
                gsd=float(rng.uniform(.55,.70)) if split=='train' else .62
                side=round(256*gsd/float(r['gsd']))
                if j<2:
                    at=int(rng.integers(len(xx)));cy,cx=int(yy[at]),int(xx[at])
                    x=int(np.clip(cx-side//2+rng.integers(-side//5,side//5+1),0,a.shape[1]-side))
                    y=int(np.clip(cy-side//2+rng.integers(-side//5,side//5+1),0,a.shape[0]-side))
                else:
                    y=int(rng.integers(a.shape[0]-side+1));x=int(rng.integers(a.shape[1]-side+1))
                crop=lambda arr,interp:cv2.resize(arr[y:y+side,x:x+side],(256,256),interpolation=interp)
                aa=crop(a,cv2.INTER_AREA);bb=crop(b if j<2 else ob,cv2.INTER_AREA)
                raw=lab.copy() if j<2 else np.where(valid,0,255).astype(np.uint8)
                raw[~valid]=255
                ll=crop(raw,cv2.INTER_NEAREST)
                if j<2:assert (ll==2).sum()>0
                key=f'{sid}_{j}';buf=io.BytesIO();np.savez_compressed(buf,a=aa,b=bb,label=ll)
                z.writestr('tiles/'+key+'.npz',buf.getvalue())
                records.append(dict(id=key,parent=sid,region=region,split=split,kind=kind,gsd=gsd,x=x,y=y,side=side,positive_pixels=int((ll==2).sum())))
                counts[split+'/'+kind]+=1
            if (i+1)%100==0:print(f'{i+1}/{len(rows)} pairs prepared ({time.time()-start:.0f}s)',flush=True)
        z.writestr('manifest.json',json.dumps(records))
        z.writestr('provenance.json',json.dumps(dict(archive=str(Path(args.archive)),original=str(original),label_values=[0,2,255],region_split={'val':['SS15'],'calibration':['SS14'],'test':['SS17'],'train':'all other region codes'},notes=['Seasonal zero labels are weak assumptions, not manually confirmed absence of logging.','Synthetic appearance validation is not independent evidence of real logging accuracy.','GSD .5 inherited from supplied metadata; .55-.70 output is resampling, not a guarantee of sensor equivalence.','Shared synthesis texture bank may occur across regions; synthetic validation is optimistic.']),ensure_ascii=False))
    report=dict(source_pairs=len(rows),tiles=len(records),counts=dict(counts),archive_bytes=dest.stat().st_size,seconds=time.time()-start,pre_matches_original=True,exact_pre_cross_split_duplicates=False)
    (out/'data_audit.json').write_text(json.dumps(report,indent=2),encoding='utf-8');print(report,flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--archive',required=True);p.add_argument('--original',required=True);p.add_argument('--out',required=True);build(p.parse_args())
