import argparse,json,hashlib
from pathlib import Path
import numpy as np
import torch
from torch.utils.data import DataLoader
from core import make_model,Score,mask_geometry,CLASSES
from data import Pairs
from data_v4 import Korean
from train import evaluate,loader,DEFAULT_POST
from train_v4 import signature,korean_eval,kr_metrics,korean_arg,selection_score
from shapely.geometry import GeometryCollection

def main(a):
    torch.set_num_threads(4);out=Path(a.out);device=torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    ck=torch.load(out/'best.pt',map_location='cpu',weights_only=True)
    korean=korean_arg(a)
    assert ck['data_signature']==signature(a.base,korean),'Dataset differs from training'
    model=make_model(ck['config']).to(device);model.load_state_dict(ck['state_dict']);model.eval()
    ds=Pairs(a.base,'calibration',False,a.limit);cache=out/'calibration_probabilities'
    post={**DEFAULT_POST,'tta':a.tta};evaluate(model,loader(ds,a.batch,a.workers),device,post,cache)
    kd=Korean(korean,'calibration',False,a.limit)
    _,kc=korean_eval(model,DataLoader(kd,batch_size=a.batch,num_workers=a.workers),device,return_cache=True,tta=a.tta)
    options=[(t,area) for t in (.35,.5,.65) for area in (20,50,100)]
    scores=[[Score() for _ in options] for _ in range(2)];empty=GeometryCollection()
    for i in range(len(ds)):
        if ds.source(i).startswith('logging'):continue
        prob=np.load(cache/f'{i:06d}.npy');truth=ds.truth(i)
        for k in range(2):
            gt=[empty,empty];gt[k]=truth[k]
            for j,(t,area) in enumerate(options):
                pred=[empty,empty];pred[k]=mask_geometry(prob[k]>=t,area,.5);scores[k][j].update(pred,gt)
        if i%100==0:print('Calibration',i,'/',len(ds),flush=True)
    report=[];post['thresholds']=[];post['min_areas']=[]
    for k,name in enumerate(CLASSES):
        table=[]
        for (t,area),sc in zip(options,scores[k]):
            metric=sc.result()[name];kr=kr_metrics(kc,t,area) if k==1 else None
            objective=metric['score'] if k==0 else selection_score(metric['score'],kr)
            table.append(dict(threshold=t,min_area=area,real=metric,korean=kr,objective=objective))
        chosen=max(table,key=lambda r:(r['objective'],-abs(r['threshold']-.5),-r['min_area']))
        post['thresholds'].append(chosen['threshold']);post['min_areas'].append(chosen['min_area']);report.append(dict(name=name,chosen=chosen,grid=table))
    post['checkpoint_sha256']=hashlib.sha256((out/'best.pt').read_bytes()).hexdigest()
    (out/'postprocess.json').write_text(json.dumps(post,indent=2));(out/'calibration_report.json').write_text(json.dumps(report,indent=2))
    # Test is read only after choices have been frozen.
    real=evaluate(model,loader(Pairs(a.base,'test',False,a.limit),a.batch,a.workers),device,post)
    kr=korean_eval(model,DataLoader(Korean(korean,'test',False,a.limit),batch_size=a.batch,num_workers=a.workers),device,post['thresholds'][1],post['min_areas'][1],tta=a.tta)
    (out/'test_report.json').write_text(json.dumps(dict(post=post,real_test=real,korean_test=kr),indent=2));print('Calibration and held-out test complete',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--base',required=True);p.add_argument('--korean',required=True);p.add_argument('--out',required=True)
    p.add_argument('--korean-trap',default='')
    p.add_argument('--batch',type=int,default=8);p.add_argument('--workers',type=int,default=2);p.add_argument('--limit',type=int,default=0);p.add_argument('--tta',action='store_true');main(p.parse_args())
