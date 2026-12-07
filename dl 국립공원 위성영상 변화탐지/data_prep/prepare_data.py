"""Read-only v2 input; self-contained v3 data and reproducible grouped splits."""
import argparse,csv,hashlib,json,re,shutil
from pathlib import Path
from collections import defaultdict,Counter
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from PIL import Image

def read(path): return np.array(Image.open(path).convert('RGB'))
def dhash(im):
    a=np.array(Image.fromarray(im).convert('L').resize((9,8)))
    return np.packbits((a[:,1:]>a[:,:-1]).ravel())

def main(source,dest):
    source,dest=Path(source),Path(dest)
    dest.mkdir(parents=True,exist_ok=True)
    rows=list(csv.DictReader(open(source/'meta.csv',encoding='utf-8-sig')))
    parent=list(range(len(rows)))
    def root(i):
        while parent[i]!=i: parent[i]=parent[parent[i]];i=parent[i]
        return i
    def union(i,j):
        i,j=root(i),root(j)
        if i!=j:parent[max(i,j)]=min(i,j)
    def scan(r):
        a,b=read(source/'A'/f"{r['id']}.png"),read(source/'B'/f"{r['id']}.png")
        if a.shape!=(512,512,3) or b.shape!=a.shape:raise ValueError(r['id'])
        masks=[np.array(Image.open(source/f'label_{c}'/f"{r['id']}.png"))>0
               for c in ('new_building','tree_removal')]
        h=hashlib.sha256(a.tobytes()+b.tobytes()).hexdigest()
        mh=hashlib.sha256(np.stack(masks).tobytes()).hexdigest()
        return h,mh,np.concatenate([dhash(a),dhash(b)]),[int(m.sum()) for m in masks]
    with ThreadPoolExecutor(max_workers=4) as ex:
        scanned=[]
        for i,res in enumerate(ex.map(scan,rows)):
            scanned.append(res)
            if (i+1)%500==0: print('Audited',i+1,flush=True)
    exact=defaultdict(list);scene={};quarantine=set();duplicates=set()
    for i,r in enumerate(rows):
        h,mh,ph,area=scanned[i];exact[h].append(i)
        r.update(pixel_hash=h,label_hash=mh,building_pixels=area[0],tree_pixels=area[1])
        if r['source']=='logging':
            m=re.match(r'dop20rgbi_(\d+_\d+_\d+)',r['original_name'])
            key=m[1] if m else r['id']
            if key in scene:union(i,scene[key])
            else:scene[key]=i
    for ids in exact.values():
        for j in ids[1:]:union(ids[0],j)
        if len({scanned[j][1] for j in ids})>1:quarantine.update(ids)
        else:duplicates.update(ids[1:])
    hashes=np.stack([x[2] for x in scanned]);bits=np.array([int(i).bit_count() for i in range(256)])
    near=0
    for i in range(len(rows)):
        d=bits[np.bitwise_xor(hashes[i+1:],hashes[i])]
        # Conservative pair-level visual similarity; groups only, never relabel/delete.
        js=np.flatnonzero((d[:,:8].sum(1)<=4)&(d[:,8:].sum(1)<=4))+i+1
        for j in js:
            union(i,int(j));near+=1
    active=[i for i in range(len(rows)) if i not in quarantine|duplicates]
    strata=defaultdict(list);groups=defaultdict(list)
    for i in active:groups[root(i)].append(i)
    for ids in groups.values():
        sources='+'.join(sorted({rows[i]['source'] for i in ids}))
        signature=tuple(any(scanned[i][3][k]>0 for i in ids) for k in (0,1))
        strata[(sources,signature)].append(ids)
    rng=np.random.default_rng(42);names=['train','val','calibration','test'];ratios=np.array([.7,.1,.1,.1])
    for key,gs in sorted(strata.items()):
        rng.shuffle(gs);gs.sort(key=len,reverse=True)
        total=sum(map(len,gs));counts=np.zeros(4)
        for ids in gs:
            deficit=ratios*total-counts
            s=int(np.argmax(deficit));counts[s]+=len(ids)
            for i in ids:rows[i].update(split=names[s],group=f'g{root(i):05d}')
    for sub in ['A','B','label_new_building','label_tree_removal']:(dest/sub).mkdir(exist_ok=True)
    for n,i in enumerate(active):
        r=rows[i]
        for sub in ['A','B','label_new_building','label_tree_removal']:
            src=source/sub/f"{r['id']}.png";dst=dest/sub/src.name
            if not dst.exists() or dst.stat().st_size!=src.stat().st_size:shutil.copy2(src,dst)
        if (n+1)%500==0:print('Copied',n+1,flush=True)
    fields=list(rows[active[0]])
    with open(dest/'manifest.csv','w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows[i] for i in active)
    coco=json.load(open(source/'annotations.coco.json',encoding='utf-8'))
    ids={rows[i]['id'] for i in active}
    ims=[im for im in coco['images'] if Path(im['file_name']).stem in ids];image_ids={im['id'] for im in ims}
    coco['images']=ims;coco['annotations']=[a for a in coco['annotations'] if a['image_id'] in image_ids]
    (dest/'annotations.coco.json').write_text(json.dumps(coco,ensure_ascii=False),encoding='utf-8')
    report={'input_pairs':len(rows),'retained_pairs':len(active),'exact_duplicates_removed':len(duplicates),
            'conflicting_labels_quarantined':len(quarantine),'near_duplicate_group_edges':near,
            'groups':len(groups),'split_counts':dict(Counter(rows[i]['split'] for i in active)),
            'by_split_source':dict(Counter(rows[i]['split']+'/'+rows[i]['source'] for i in active)),
            'quarantined_ids':[rows[i]['id'] for i in sorted(quarantine)],
            'limitations':['Non-logging scene/location IDs unavailable; visual hash grouping cannot guarantee geographical separation.',
                          'GSD values inherited from v2 metadata, not independently verified.',
                          'No new real negative imagery or new labels invented.']}
    (dest/'audit.json').write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps(report,indent=2),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',required=True);p.add_argument('--dest',required=True)
    a=p.parse_args();main(a.source,a.dest)
