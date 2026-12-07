import argparse,json,random,time,hashlib,zipfile
from pathlib import Path
import numpy as np
import torch
from torch.utils.data import DataLoader
from data import Pairs,seed_worker
from data_v4 import Mixed,Korean,masked_loss,korean_paths
from core import make_model
from train import evaluate,loader,DEFAULT_POST,atomic_save
import cv2

def signature(base,korean):
    h=hashlib.sha256((Path(base)/'manifest.csv').read_bytes())
    for path in korean_paths(korean):
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():h.update(f'{info.filename}:{info.CRC}:{info.file_size}'.encode())
    return h.hexdigest()

def korean_arg(a):
    """--korean + optional --korean-trap -> 'a.zip,b.zip'"""
    return ','.join(p for p in (a.korean,getattr(a,'korean_trap','')) if p)

def selection_score(real_score,kr):
    """Checkpoint/calibration objective. Real (non-synthetic) validation dominates so the model cannot win by
    memorising the synthetic soil; synthetic recall is only a small term, and false alarms on seasonal change and
    on trap soil (bare soil that is not logging) are penalised. Explicit heuristic, not a leaderboard estimate."""
    if kr.get('trap_total',0):
        return .70*real_score+.10*kr['synthetic_score']+.10*(1-kr['seasonal_flag_rate'])+.10*(1-kr['trap_flag_rate'])
    return .70*real_score+.15*kr['synthetic_score']+.15*(1-kr['seasonal_flag_rate'])

def binary_mask(prob,threshold,area):
    mask=(prob>=threshold).astype(np.uint8)
    n,cc,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=4)
    keep=np.zeros(n,bool);keep[1:]=stats[1:,cv2.CC_STAT_AREA]>=area
    return keep[cc]

@torch.inference_mode()
def korean_eval(model,dl,device,threshold=.5,area=20,return_cache=False,tta=False):
    from core import probabilities
    model.eval();cache=[]
    for x,y,w,indices in dl:
        p=probabilities(model,x.to(device),tta).cpu().numpy()[:,1]
        for prob,yy,ww,i in zip(p,y.numpy()[:,1],w.numpy()[:,1],indices.tolist()):
            cache.append((prob,yy,ww>0,dl.dataset.rows[i]['kind']))
    return (kr_metrics(cache,threshold,area),cache) if return_cache else kr_metrics(cache,threshold,area)

def kr_metrics(cache,threshold,area):
    dice=[];tp=fp=fn=tn=0;neg_fp=neg_n=0;trap_fp=trap_n=0
    for prob,y,valid,kind in cache:
        p=binary_mask(prob,threshold,area)&valid;g=(y>0)&valid
        detected=p.sum()>=20;truth=g.any()
        if kind=='kr_seasonal':neg_n+=1;neg_fp+=int(detected)
        elif kind=='kr_trap' and not truth:trap_n+=1;trap_fp+=int(detected)   # soil that is not logging
        else:
            tp+=int(detected and truth);fp+=int(detected and not truth);fn+=int(not detected and truth);tn+=int(not detected and not truth)
            if truth:dice.append(float(2*(p&g).sum()/max(p.sum()+g.sum(),1)))
    f1=2*tp/max(2*tp+fp+fn,1);shape=float(np.mean(dice)) if dice else 0.
    return dict(synthetic_logging_f1=f1,synthetic_logging_dice=shape,synthetic_score=(f1+shape)/2,seasonal_flag_rate=neg_fp/max(neg_n,1),seasonal_flagged=neg_fp,seasonal_total=neg_n,
                trap_flag_rate=trap_fp/max(trap_n,1),trap_flagged=trap_fp,trap_total=trap_n,synthetic_tp=tp,synthetic_fp=fp,synthetic_fn=fn,synthetic_tn=tn,note='Seasonal labels are weak; synthetic Dice is not competition geometry score.')

def main(a):
    torch.set_num_threads(4);random.seed(a.seed);np.random.seed(a.seed);torch.manual_seed(a.seed)
    out=Path(a.out);out.mkdir(parents=True,exist_ok=True)
    device=torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    fractions=tuple(map(float,a.fractions.split(',')))
    assert len(fractions) in (4,5) and abs(sum(fractions)-1)<1e-6 and min(fractions)>0
    assert (len(fractions)==5)==bool(a.korean_trap),'5 fractions (last = kr_trap) need --korean-trap, 4 fractions need none'
    korean=korean_arg(a)
    ds=Mixed(a.base,korean,a.limit,fractions,a.epoch_samples)
    dl=DataLoader(ds,batch_size=a.batch,sampler=ds.sampler(),num_workers=a.workers,worker_init_fn=seed_worker,pin_memory=device.type=='cuda',persistent_workers=a.workers>0)
    val=Pairs(a.base,'val',False,a.limit)
    kval=Korean(korean,'val',False,a.limit)
    kvdl=DataLoader(kval,batch_size=a.batch,num_workers=a.workers)
    config={'architecture':'siamese_unet','encoder':a.encoder}
    sig=signature(a.base,korean)
    model=make_model(config,not a.no_pretrained and not a.resume).to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=a.lr,weight_decay=1e-3)
    sched=torch.optim.lr_scheduler.CosineAnnealingLR(opt,a.epochs,eta_min=a.lr*.03)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    epoch0=0;best=-1;bad=0;history=[]
    if a.resume:
        ck=torch.load(out/'last.pt',map_location='cpu',weights_only=False)
        for key in ('epochs','epoch_samples','fractions','batch','accumulation','encoder','lr','limit','seed'):
            if ck['arguments'][key]!=getattr(a,key):raise ValueError('Resume config changed: '+key)
        assert ck['data_signature']==sig,'Resume data changed'
        model.load_state_dict(ck['state_dict']);opt.load_state_dict(ck['optimizer']);sched.load_state_dict(ck['scheduler']);scaler.load_state_dict(ck['scaler'])
        epoch0=ck['epoch']+1;best=ck['best'];bad=ck['bad'];history=ck['history']
        random.setstate(ck['python_rng']);np.random.set_state(ck['numpy_rng']);torch.set_rng_state(ck['torch_rng'])
        if device.type=='cuda' and ck['cuda_rng'] is not None:torch.cuda.set_rng_state_all(ck['cuda_rng'])
    elif (out/'last.pt').exists():raise FileExistsError('Use new experiment or --resume')
    (out/'config.json').write_text(json.dumps(vars(a),indent=2))
    print('Device:',device,'sampling:',fractions,'samples/epoch:',a.epoch_samples,flush=True)
    for epoch in range(epoch0,a.epochs):
        t=time.time();model.train();total=0;n=0;opt.zero_grad(set_to_none=True)
        for step,(x,y,w,_) in enumerate(dl):
            x,y,w=x.to(device),y.to(device),w.to(device)
            group_size=min(a.accumulation,len(dl)-(step//a.accumulation)*a.accumulation)
            with torch.autocast(device_type=device.type,enabled=device.type=='cuda'):loss=masked_loss(model(x),y,w)
            scaler.scale(loss/group_size).backward()
            if (step+1)%a.accumulation==0 or step+1==len(dl):
                scaler.unscale_(opt);torch.nn.utils.clip_grad_norm_(model.parameters(),1);scaler.step(opt);scaler.update();opt.zero_grad(set_to_none=True)
            total+=float(loss.detach())*len(x);n+=len(x)
            if step%25==0:print(f'epoch {epoch+1}/{a.epochs} step {step+1}/{len(dl)} loss={total/n:.4f}',flush=True)
        sched.step();print('Validating real-source polygons and held-out Korean region...',flush=True)
        real=evaluate(model,loader(val,a.batch,a.workers),device)
        kr=korean_eval(model,kvdl,device)
        score=selection_score(real['primary']['score'],kr)
        entry=dict(epoch=epoch+1,train_loss=total/n,seconds=time.time()-t,selection_score=score,real_validation=real,korean_validation=kr)
        history.append(entry)
        if score>best:
            best=score;bad=0
            atomic_save(dict(state_dict=model.state_dict(),config=config,epoch=epoch,data_signature=sig,validation=entry,post=DEFAULT_POST),out/'best.pt')
        else:bad+=1
        atomic_save(dict(state_dict=model.state_dict(),config=config,epoch=epoch,data_signature=sig,best=best,bad=bad,optimizer=opt.state_dict(),scheduler=sched.state_dict(),scaler=scaler.state_dict(),history=history,arguments=vars(a),python_rng=random.getstate(),numpy_rng=np.random.get_state(),torch_rng=torch.get_rng_state(),cuda_rng=torch.cuda.get_rng_state_all() if device.type=='cuda' else None),out/'last.pt')
        (out/'history.json').write_text(json.dumps(history,indent=2));print(json.dumps(entry),flush=True)
        if bad>=a.patience:break

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--base',required=True);p.add_argument('--korean',required=True);p.add_argument('--out',required=True)
    p.add_argument('--encoder',default='resnet34');p.add_argument('--epochs',type=int,default=30);p.add_argument('--epoch-samples',type=int,default=4096)
    p.add_argument('--korean-trap',default='',help='optional korean_trap_v4.zip (then give 5 fractions)')
    p.add_argument('--fractions',default='.45,.25,.25,.05',help='kr_synth,kr_seasonal,primary,foreign[,kr_trap]');p.add_argument('--batch',type=int,default=8);p.add_argument('--accumulation',type=int,default=2)
    p.add_argument('--workers',type=int,default=2);p.add_argument('--lr',type=float,default=1e-4);p.add_argument('--seed',type=int,default=42);p.add_argument('--patience',type=int,default=7)
    p.add_argument('--resume',action='store_true');p.add_argument('--no-pretrained',action='store_true');p.add_argument('--limit',type=int,default=0)
    main(p.parse_args())
