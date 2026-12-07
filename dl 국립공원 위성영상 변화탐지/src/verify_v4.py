import argparse,zipfile,json,collections
import torch
import numpy as np
from data_v4 import Korean,Mixed,masked_loss,korean_paths

def main(a):
    korean=','.join(p for p in (a.korean,a.korean_trap) if p)
    fractions=tuple(map(float,a.fractions.split(',')))
    rows=[]
    for path in korean_paths(korean):
        with zipfile.ZipFile(path) as z:rows+=json.loads(z.read('manifest.json'))
    regions=collections.defaultdict(set);parents=collections.defaultdict(set)
    for r in rows:regions[r['region']].add(r['split']);parents[r['parent']].add(r['split'])
    assert all(len(v)==1 for v in regions.values());assert all(len(v)==1 for v in parents.values())
    assert {r['split'] for r in rows}=={'train','val','calibration','test'}
    ds=Mixed(a.base,korean,fractions=fractions,epoch_samples=32)
    masses=collections.defaultdict(float)
    for e,w in zip(ds.entries,ds.weights):masses[e[2]]+=w
    assert all(abs(masses[k]-v)<1e-8 for k,v in zip(ds.kinds,fractions)),dict(masses)
    kr=Korean(korean,'train')
    x,y,w,_=kr[0];assert x.shape==(6,256,256) and w[0].sum()==0
    logits=torch.zeros((1,2,256,256),requires_grad=True)
    w[1,0,0]=0
    loss=masked_loss(logits,y[None],w[None]);loss.backward()
    assert logits.grad[0,0].abs().sum()==0 and logits.grad[0,1,0,0]==0
    assert logits.grad[0,1].abs().sum()>0 and torch.isfinite(loss)
    for split in ['train','val','calibration','test']:
        d=Korean(korean,split)
        for i in [0,len(d)//2,len(d)-1]:
            x,y,w,_=d[i];assert torch.isfinite(x).all() and set(w.unique().tolist())<={0.,.25,1.}
    print(json.dumps(dict(status='PASS',tiles=len(rows),regions={k:list(v) for k,v in regions.items()},sampling=dict(masses),ignored_channel_gradient_zero=True,ignored_pixel_gradient_zero=True),indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--base',required=True);p.add_argument('--korean',required=True)
    p.add_argument('--korean-trap',default='');p.add_argument('--fractions',default='.45,.25,.25,.05');main(p.parse_args())
