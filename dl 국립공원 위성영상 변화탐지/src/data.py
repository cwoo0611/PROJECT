import csv,json,random
from pathlib import Path
from collections import defaultdict
import cv2
import numpy as np
import torch
from torch.utils.data import Dataset,WeightedRandomSampler
from PIL import Image
from shapely.geometry import Polygon,box
from shapely.ops import unary_union
from shapely.affinity import translate,scale
from core import normalize_pair

def load_rgb(p):return np.array(Image.open(p).convert('RGB'))

class Pairs(Dataset):
    def __init__(self,root,split,train=False,limit=0):
        self.root=Path(root);self.train=train
        self.rows=[r for r in csv.DictReader(open(self.root/'manifest.csv',encoding='utf-8-sig')) if r['split']==split]
        if limit:self.rows=self.rows[:limit]
        if not self.rows:raise ValueError(f'Empty split: {split}')
        self.items=[]
        for i,r in enumerate(self.rows):
            self.items.extend([(i,0,0)] if train or r['source'].startswith('logging') else
                              [(i,y,x) for y in (0,256) for x in (0,256)])
        self.truth_cache={}
        if not train:
            coco=json.load(open(self.root/'annotations.coco.json',encoding='utf-8'))
            names={im['id']:Path(im['file_name']).stem for im in coco['images']}
            self.polys=defaultdict(lambda:[[],[]])
            for a in coco['annotations']:
                for seg in a['segmentation']:
                    p=Polygon(np.asarray(seg).reshape(-1,2))
                    if not p.is_valid:p=p.buffer(0)
                    if not p.is_empty:self.polys[names[a['image_id']]][a['category_id']-1].append(p)

    def __len__(self):return len(self.items)

    def __getitem__(self,index):
        i,y,x=self.items[index];r=self.rows[i];pid=r['id']
        a,b=[load_rgb(self.root/sub/f'{pid}.png') for sub in ('A','B')]
        masks=np.stack([np.array(Image.open(self.root/sub/f'{pid}.png'))>0
                        for sub in ('label_new_building','label_tree_removal')],axis=-1).astype(np.float32)
        if r['source']=='logging_mosaic':
            target=np.random.uniform(.55,.70) if self.train else .62
            s=int(round(a.shape[0]*float(r['gsd'])/target))
            a=cv2.resize(a,(s,s),interpolation=cv2.INTER_AREA)
            b=cv2.resize(b,(s,s),interpolation=cv2.INTER_AREA)
            masks=cv2.resize(masks,(s,s),interpolation=cv2.INTER_AREA)
            y,x=np.random.randint(0,s-255,size=2) if self.train else ((s-256)//2,)*2
            a,b,masks=[im[y:y+256,x:x+256] for im in (a,b,masks)]
        elif r['source']=='logging':
            # Full real image, no blank borders. Auxiliary domain: effective GSD .4, not .62.
            a=cv2.resize(a,(256,256),interpolation=cv2.INTER_AREA)
            b=cv2.resize(b,(256,256),interpolation=cv2.INTER_AREA)
            masks=cv2.resize(masks,(256,256),interpolation=cv2.INTER_AREA)
        elif self.train:
            side=int(np.random.uniform(230,310))
            y,x=np.random.randint(0,513-side,size=2)
            a,b=[cv2.resize(im[y:y+side,x:x+side],(256,256),interpolation=cv2.INTER_AREA) for im in (a,b)]
            masks=cv2.resize(masks[y:y+side,x:x+side],(256,256),interpolation=cv2.INTER_AREA)
        else:
            a,b,masks=[im[y:y+256,x:x+256] for im in (a,b,masks)]
        if self.train:
            # Small share of synthetic no-change pairs; never used in validation/test.
            if np.random.random()<.10:
                a=(a if np.random.random()<.5 else b).copy();b=a.copy();masks=np.zeros_like(masks)
            k=np.random.randint(4)
            a,b,masks=[np.rot90(im,k) for im in (a,b,masks)]
            if np.random.random()<.5:a,b,masks=[im[:,::-1] for im in (a,b,masks)]
            def color(im):
                z=im.astype(np.float32)/255
                z=np.clip(z*np.random.uniform(.9,1.1)+np.random.uniform(-.04,.04),0,1)
                z=z**np.random.uniform(.9,1.1)
                return (z*255).astype(np.uint8)
            a,b=color(a),color(b)
        return normalize_pair(a,b),torch.from_numpy(np.ascontiguousarray(masks.transpose(2,0,1))),index

    def truth(self,index):
        if index not in self.truth_cache:
            i,y,x=self.items[index];r=self.rows[i]
            gs=[unary_union(ps) for ps in self.polys[r['id']]]
            if r['source']=='logging_mosaic':
                s=int(round(1024*float(r['gsd'])/.62));offset=(s-256)//2
                gs=[translate(scale(g,s/1024,s/1024,origin=(0,0)),-offset,-offset).intersection(box(0,0,256,256)) for g in gs]
            elif r['source']=='logging':gs=[scale(g,.5,.5,origin=(0,0)).intersection(box(0,0,256,256)) for g in gs]
            else:gs=[translate(g.intersection(box(x,y,x+256,y+256)),-x,-y) for g in gs]
            self.truth_cache[index]=gs
        return self.truth_cache[index]

    def source(self,index):return self.rows[self.items[index][0]]['source']

    def sampler(self,logging_fraction=.15):
        weights=[]
        for r in self.rows:
            empty=int(r['building_pixels'])+int(r['tree_pixels'])==0
            weights.append((2. if empty else 1.)*(4. if r['source']=='logging_mosaic' else 1.))
        weights=np.asarray(weights)
        log=np.array([r['source'].startswith('logging') for r in self.rows])
        if log.any() and (~log).any():
            weights[log]*=logging_fraction/max(weights[log].sum(),1e-9)
            weights[~log]*=(1-logging_fraction)/max(weights[~log].sum(),1e-9)
        return WeightedRandomSampler(torch.as_tensor(weights,dtype=torch.double),len(weights),replacement=True)

def seed_worker(worker_id):
    seed=torch.initial_seed()%2**32;np.random.seed(seed);random.seed(seed)
