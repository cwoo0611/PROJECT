import argparse,json,random,time,os,csv,hashlib
from pathlib import Path
from collections import defaultdict
import numpy as np
import torch
from torch.utils.data import DataLoader
from core import make_model,Score,probabilities,prediction_geometries
from data import Pairs,seed_worker

DEFAULT_POST={'thresholds':[.5,.5],'min_areas':[20,20],'simplify':.5,'tta':False}

def loss_fn(logits,y):
    bce=torch.nn.functional.binary_cross_entropy_with_logits(logits.float(),y)
    p=logits.float().sigmoid();dims=(0,2,3)
    dice=1-(2*(p*y).sum(dims)+1)/(p.sum(dims)+y.sum(dims)+1)
    return bce+dice.mean()

def loader(ds,batch,workers,train=False,logging_fraction=.15):
    return DataLoader(ds,batch_size=batch,num_workers=workers,pin_memory=True,
                      sampler=ds.sampler(logging_fraction) if train else None,
                      worker_init_fn=seed_worker,persistent_workers=workers>0)

@torch.inference_mode()
def evaluate(model,dl,device,post=DEFAULT_POST,cache=None):
    model.eval();scores=defaultdict(Score);losses=[]
    if cache:Path(cache).mkdir(parents=True,exist_ok=True)
    for x,y,indices in dl:
        x=x.to(device);y=y.to(device)
        logits=model(x);losses.append(float(loss_fn(logits,y)))
        prob=probabilities(model,x,True) if post['tta'] else logits.float().sigmoid()
        prob=prob.cpu().numpy()
        for pp,index in zip(prob,indices.tolist()):
            if cache:np.save(Path(cache)/f'{index:06d}.npy',pp.astype(np.float32))
            pred=prediction_geometries(pp,post);gt=dl.dataset.truth(index);src=dl.dataset.source(index)
            scores[src].update(pred,gt)
            if not src.startswith('logging'):scores['primary'].update(pred,gt)
        # Progress is visible even when polygon validation is expensive.
    return {'loss':float(np.mean(losses)),**{k:s.result() for k,s in scores.items()}}

def atomic_save(obj,path):
    temp=Path(str(path)+'.tmp');torch.save(obj,temp);os.replace(temp,path)

def fit(args):
    torch.set_num_threads(4)
    random.seed(args.seed);np.random.seed(args.seed);torch.manual_seed(args.seed)
    device=torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    out=Path(args.out);out.mkdir(parents=True,exist_ok=True)
    config={'architecture':args.architecture,'encoder':args.encoder}
    manifest_hash=hashlib.sha256((Path(args.data)/'manifest.csv').read_bytes()).hexdigest()
    train=Pairs(args.data,'train',True,args.limit);val=Pairs(args.data,'val',False,args.limit)
    if not any(not r['source'].startswith('logging') for r in val.rows):raise ValueError('No primary validation images')
    train_dl=loader(train,args.batch,args.workers,True,args.logging_fraction)
    val_dl=loader(val,args.batch,args.workers)
    model=make_model(config,pretrained=not args.no_pretrained and not args.resume).to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=args.lr,weight_decay=1e-3)
    sched=torch.optim.lr_scheduler.CosineAnnealingLR(opt,T_max=args.epochs,eta_min=args.lr*.03)
    scaler=torch.amp.GradScaler('cuda',enabled=device.type=='cuda')
    epoch0=0;best=-1.;bad=0;history=[]
    if args.resume:
        ck=torch.load(out/'last.pt',map_location='cpu',weights_only=False)
        if ck['config']!=config:raise ValueError('Resume model config mismatch')
        if ck['manifest_sha256']!=manifest_hash:raise ValueError('Resume dataset/split changed')
        if ck['arguments']['epochs']!=args.epochs:raise ValueError('Keep epochs unchanged for exact resume')
        model.load_state_dict(ck['state_dict']);opt.load_state_dict(ck['optimizer'])
        sched.load_state_dict(ck['scheduler']);scaler.load_state_dict(ck['scaler'])
        epoch0=ck['epoch']+1;best=ck['best'];bad=ck['bad'];history=ck['history']
        random.setstate(ck['python_rng']);np.random.set_state(ck['numpy_rng']);torch.set_rng_state(ck['torch_rng'])
        if device.type=='cuda' and ck.get('cuda_rng') is not None:torch.cuda.set_rng_state_all(ck['cuda_rng'])
    elif (out/'last.pt').exists():raise FileExistsError('Use --resume or a new experiment folder')
    (out/'config.json').write_text(json.dumps(vars(args),indent=2),encoding='utf-8')
    for epoch in range(epoch0,args.epochs):
        model.train();total=0.;n=0;t=time.time()
        for step,(x,y,_) in enumerate(train_dl):
            x,y=x.to(device),y.to(device)
            with torch.autocast(device_type=device.type,enabled=device.type=='cuda'):
                loss=loss_fn(model(x),y)/args.accumulation
            scaler.scale(loss).backward()
            if (step+1)%args.accumulation==0 or step+1==len(train_dl):
                scaler.unscale_(opt);torch.nn.utils.clip_grad_norm_(model.parameters(),1.)
                scaler.step(opt);scaler.update();opt.zero_grad(set_to_none=True)
            total+=float(loss.detach())*args.accumulation*len(x);n+=len(x)
            if step%50==0:print(f'epoch {epoch+1} step {step}/{len(train_dl)} loss {total/n:.4f}',flush=True)
        sched.step()
        print('Validating submitted polygon geometry...',flush=True)
        metrics=evaluate(model,val_dl,device)
        score=metrics['primary']['score']
        entry={'epoch':epoch+1,'train_loss':total/n,'seconds':time.time()-t,'validation':metrics}
        history.append(entry)
        if score>best:
            best=score;bad=0
            atomic_save({'state_dict':model.state_dict(),'config':config,'epoch':epoch,
                         'validation':metrics,'post':DEFAULT_POST,'manifest_sha256':manifest_hash},out/'best.pt')
        else:bad+=1
        atomic_save({'state_dict':model.state_dict(),'config':config,'epoch':epoch,'best':best,'bad':bad,
                     'optimizer':opt.state_dict(),'scheduler':sched.state_dict(),'scaler':scaler.state_dict(),
                     'history':history,'arguments':vars(args),'manifest_sha256':manifest_hash,'python_rng':random.getstate(),
                     'numpy_rng':np.random.get_state(),'torch_rng':torch.get_rng_state(),
                     'cuda_rng':torch.cuda.get_rng_state_all() if device.type=='cuda' else None},out/'last.pt')
        (out/'history.json').write_text(json.dumps(history,indent=2),encoding='utf-8')
        print(json.dumps(entry),flush=True)
        if bad>=args.patience:print('Early stopping',flush=True);break
    print('Best primary validation score:',best,flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--data',required=True);p.add_argument('--out',required=True)
    p.add_argument('--architecture',choices=['siamese_unet','unet'],default='siamese_unet')
    p.add_argument('--encoder',default='resnet34');p.add_argument('--epochs',type=int,default=40)
    p.add_argument('--batch',type=int,default=8);p.add_argument('--workers',type=int,default=2)
    p.add_argument('--accumulation',type=int,default=2);p.add_argument('--lr',type=float,default=1e-4)
    p.add_argument('--patience',type=int,default=8);p.add_argument('--seed',type=int,default=42)
    p.add_argument('--logging-fraction',type=float,default=.15)
    p.add_argument('--no-pretrained',action='store_true');p.add_argument('--resume',action='store_true')
    p.add_argument('--limit',type=int,default=0,help='Smoke test only: cap source pairs per split')
    fit(p.parse_args())
