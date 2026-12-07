import io,json,zipfile,os
from pathlib import Path
import numpy as np
import torch
from torch.utils.data import Dataset,WeightedRandomSampler
from core import normalize_pair
from data import Pairs

def korean_paths(path):
    """'a.zip' / 'a.zip,b.zip' / [a,b] -> list of zip paths (trap zip is optional)"""
    if isinstance(path,(list,tuple)):return [str(p) for p in path if str(p)]
    return [p for p in str(path).split(',') if p]

class Korean(Dataset):
    def __init__(self,path,split,train=False,limit=0):
        self.paths=korean_paths(path);self.train=train;self._zips=None;self._pid=None;self.rows=[]
        for k,zp in enumerate(self.paths):
            with zipfile.ZipFile(zp) as z:
                rows=[dict(r,_zip=k) for r in json.loads(z.read('manifest.json')) if r['split']==split]
            self.rows+=rows[:limit*3] if limit else rows
        if not self.rows:raise ValueError('Empty Korean split '+split)
    def __len__(self):return len(self.rows)
    def __getitem__(self,i):
        if self._zips is None or self._pid!=os.getpid():self._zips=[zipfile.ZipFile(p) for p in self.paths];self._pid=os.getpid()
        r=self.rows[i]
        with np.load(io.BytesIO(self._zips[r['_zip']].read('tiles/'+r['id']+'.npz'))) as d:a,b,raw=d['a'],d['b'],d['label']
        if self.train:
            k=np.random.randint(4);a,b,raw=[np.rot90(v,k) for v in (a,b,raw)]
            if np.random.rand()<.5:a,b,raw=[v[:,::-1] for v in (a,b,raw)]
            a,b=[np.clip(v.astype(float)*np.random.uniform(.94,1.06)+np.random.uniform(-5,5),0,255).astype(np.uint8) for v in (a,b)]
        y=np.zeros((2,256,256),np.float32);y[1]=(raw==2)
        weight=np.zeros_like(y)
        # Missing building labels never become building negatives.
        # Original seasonal background is weakly labelled, not certified negative.
        # 3 = trap soil (bare soil that is certainly not logging): full-weight negative.
        weight[1]=np.where(raw==255,0,np.where((raw==2)|(raw==3),1,.25))
        return normalize_pair(a,b),torch.from_numpy(y),torch.from_numpy(weight),i

class Mixed(Dataset):
    def __init__(self,base,korean,limit=0,fractions=(.45,.25,.25,.05),epoch_samples=4096):
        # fractions order: kr_synth, kr_seasonal, primary, foreign[, kr_trap]
        self.base=Pairs(base,'train',True,limit);self.kr=Korean(korean,'train',True,limit)
        self.entries=[('kr',i,r['kind']) for i,r in enumerate(self.kr.rows)]
        self.entries += [('base',i,'foreign' if self.base.source(i).startswith('logging') else 'primary') for i in range(len(self.base))]
        kinds=['kr_synth','kr_seasonal','primary','foreign','kr_trap'][:len(fractions)];mass=dict(zip(kinds,fractions))
        if len(fractions)==4 and any(e[2]=='kr_trap' for e in self.entries):raise ValueError('Trap zip given: use 5 fractions')
        counts={k:sum(e[2]==k for e in self.entries) for k in kinds}
        if not limit and any(not counts[k] for k in kinds):raise ValueError(counts)
        self.weights=[mass[k]/counts[k] for _,_,k in self.entries];self.epoch_samples=epoch_samples;self.kinds=kinds
    def __len__(self):return len(self.entries)
    def sampler(self):return WeightedRandomSampler(self.weights,self.epoch_samples,replacement=True)
    def __getitem__(self,i):
        src,j,_=self.entries[i]
        if src=='kr':x,y,w,_=self.kr[j]
        else:x,y,_=self.base[j];w=torch.ones_like(y)
        return x,y,w,i

def masked_loss(logits,y,w):
    logits=logits.float();y=y.float();w=w.float()
    bce=torch.nn.functional.binary_cross_entropy_with_logits(logits,y,reduction='none')
    bce=(bce*w).sum()/w.sum().clamp_min(1)
    p=logits.sigmoid();dims=(0,2,3)
    active=w.sum(dims)>0
    dice=1-(2*(p*y*w).sum(dims)+1)/((p*w).sum(dims)+(y*w).sum(dims)+1)
    return bce+(dice*active).sum()/active.sum().clamp_min(1)
