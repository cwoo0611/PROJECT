"""Paste real clear-cut patches (myfirst/jl1 train labels) into no-change forest pairs (skyset train).

Only the post image (B) is modified; the pasted region becomes the tree_removal label.
Usage: python synth_logging.py --n 10 --out ../synth_samples
"""
import argparse,csv,json,random
from pathlib import Path
import cv2
import numpy as np
from PIL import Image

V3=Path(__file__).resolve().parents[1]
DATA=V3/'dataset'
SKY=Path('data/korean_sample')  # 한국 무변화 원본 영상 폴더

def rgb(p):return np.array(Image.open(p).convert('RGB'))
def exg(im):
    z=im.astype(np.float32);return 2*z[...,1]-z[...,0]-z[...,2]

def donor_patches(rng,limit=400):
    """Connected clear-cut regions whose pre image was vegetated and post image is not."""
    rows=[r for r in csv.DictReader(open(DATA/'manifest.csv',encoding='utf-8-sig'))
          if r['split']=='train' and r['source'] in('myfirst','jl1') and int(r['tree_pixels'])>=1500]
    rng.shuffle(rows);out=[]
    for r in rows:
        a,b=rgb(DATA/'A'/f"{r['id']}.png"),rgb(DATA/'B'/f"{r['id']}.png")
        lab=(np.array(Image.open(DATA/'label_tree_removal'/f"{r['id']}.png"))>0).astype(np.uint8)
        n,cc,stats,_=cv2.connectedComponentsWithStats(lab,8)
        for k in range(1,n):
            x,y,w,h,area=stats[k]
            if not 1500<=area<=0.3*lab.size:continue
            m=cc==k
            (_,_),(rw,rh),_=cv2.minAreaRect(np.argwhere(m)[:,::-1].astype(np.float32))
            if max(rw,rh)/max(min(rw,rh),1)>3:continue       # thin strips look like roads/fields
            if area/max(rw*rh,1)>.88:continue                # near-perfect rectangles look like farmland
            if exg(a)[m].mean()-exg(b)[m].mean()<25:continue  # pre must look clearly greener than post
            pad=16;y0,y1,x0,x1=max(y-pad,0),min(y+h+pad,512),max(x-pad,0),min(x+w+pad,512)
            out.append({'id':r['id'],'gsd':float(r['gsd']),'a':a[y0:y1,x0:x1],'b':b[y0:y1,x0:x1],'m':m[y0:y1,x0:x1].astype(np.uint8)})
        if len(out)>=limit:break
    return out

def ring(m,width):
    k=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*width+1,)*2)
    return (cv2.dilate(m,k)>0)&(m==0)

def rough(m,rng):
    """Irregular boundary: smooth mask + low-frequency noise, kept near the real clear-cut shape."""
    noise=cv2.GaussianBlur(rng.standard_normal(m.shape).astype(np.float32),(0,0),4)
    noise/=noise.std()+1e-6
    r=(cv2.GaussianBlur(m.astype(np.float32),(0,0),3)+.18*noise)>.5
    near=cv2.dilate(m,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(9,9)))>0
    return (r&near).astype(np.uint8)

def paste(host_a,host_b,valid,donor,rng):
    """Host is already resampled to the donor GSD, so the patch is never upscaled."""
    patch,m=donor['b'],donor['m']
    k=rng.integers(4);patch,m=np.rot90(patch,k).copy(),np.rot90(m,k).copy()
    if rng.random()<.5:patch,m=patch[:,::-1].copy(),m[:,::-1].copy()
    m=rough(m,rng)
    if m.sum()<1000:return None
    h,w=m.shape;H,W=valid.shape
    if h>=H or w>=W:return None
    ga,gb=exg(host_a),exg(host_b)
    for _ in range(80):
        y,x=rng.integers(0,H-h),rng.integers(0,W-w);sel=m>0
        if not valid[y:y+h,x:x+w][sel].all():continue
        # Only where both dates are still green forest, so the patch is a real forest->bare change.
        if ga[y:y+h,x:x+w][sel].mean()>18 and gb[y:y+h,x:x+w][sel].mean()>18:break
    else:return None
    region=host_b[y:y+h,x:x+w].astype(np.float32);p=patch.astype(np.float32)
    # Match illumination: donor surroundings -> host surroundings (per channel mean/std).
    rg=ring(m,12)
    if rg.sum()>50:
        md,sd=p[rg].mean(0),p[rg].std(0)+1e-3;mh,sh=region[rg].mean(0),region[rg].std(0)+1e-3
        p=(p-md)*np.clip(sh/sd,.7,1.4)+mh
    alpha=np.clip(cv2.GaussianBlur(m.astype(np.float32),(0,0),2.5)*1.15,0,1)[...,None]
    out=host_b.copy()
    out[y:y+h,x:x+w]=np.clip(region*(1-alpha)+p*alpha,0,255).astype(np.uint8)
    label=np.zeros((H,W),np.uint8);label[y:y+h,x:x+w]=m*255
    return out,label,(int(x),int(y),int(w),int(h))

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--n',type=int,default=10)
    ap.add_argument('--out',default=str(V3/'synth_samples'));ap.add_argument('--seed',type=int,default=0)
    a=ap.parse_args();rng=np.random.default_rng(a.seed);prng=random.Random(a.seed)
    out=Path(a.out)
    for sub in('A','B','label_tree_removal'):(out/sub).mkdir(parents=True,exist_ok=True)
    donors=donor_patches(prng);print('donor patches',len(donors))
    hosts=[r for r in csv.DictReader(open(SKY/'meta.csv',encoding='utf-8-sig')) if r['split']=='train']
    prng.shuffle(hosts);records=[];tiles=[]
    for r in hosts:
        if len(records)>=a.n:break
        d=donors[prng.randrange(len(donors))];s=float(r['gsd'])/d['gsd']  # 0.5m -> 0.6m
        A,B=[cv2.resize(rgb(SKY/sub/f"{r['id']}.png"),None,fx=s,fy=s,interpolation=cv2.INTER_AREA) for sub in('A','B')]
        valid=cv2.resize(np.array(Image.open(SKY/'label'/f"{r['id']}.png")),None,fx=s,fy=s,
                         interpolation=cv2.INTER_NEAREST)==0
        res=paste(A,B,valid,d,rng)
        if res is None:continue
        Bs,lab,(x,y,w,h)=res;sid=f"synlog_{r['id']}"
        Image.fromarray(A).save(out/'A'/f'{sid}.png');Image.fromarray(Bs).save(out/'B'/f'{sid}.png')
        Image.fromarray(lab).save(out/'label_tree_removal'/f'{sid}.png')
        records.append({'id':sid,'host':r['id'],'donor':d['id'],'gsd':d['gsd'],'box':[x,y,w,h],
                        'gap_days':r['gap_days'],'label_px':int((lab>0).sum())})
        # Preview crop around the patch: A | B original | B synthetic | outline
        H,W=lab.shape;c=min(max(w,h)+120,H,W);cx,cy=x+w//2,y+h//2
        y0,x0=int(np.clip(cy-c//2,0,H-c)),int(np.clip(cx-c//2,0,W-c))
        crop=lambda im:cv2.resize(im[y0:y0+c,x0:x0+c],(256,256),interpolation=cv2.INTER_AREA)
        ov=Bs.copy();cnt,_=cv2.findContours((lab>0).astype(np.uint8),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_NONE)
        cv2.drawContours(ov,cnt,-1,(255,0,0),3)
        tiles.append(np.hstack([crop(A),crop(B),crop(Bs),crop(ov)]))
    (out/'records.json').write_text(json.dumps(records,indent=1),encoding='utf-8')
    sheet=np.vstack(tiles);Image.fromarray(sheet).save(out/'preview.jpg',quality=88)
    print('saved',len(records),'->',out)

if __name__=='__main__':main()
