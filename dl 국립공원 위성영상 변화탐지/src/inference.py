import csv,json,os,time
from pathlib import Path
from PIL import Image
import numpy as np
import torch
from core import make_model,normalize_pair,probabilities,prediction_geometries,geometry_json,CLASSES

def predict(input_dir,prediction_path,checkpoint,post_path,batch=8):
    torch.set_num_threads(4)
    device=torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    ck=torch.load(checkpoint,map_location='cpu',weights_only=True)
    post=json.loads(Path(post_path).read_text())
    model=make_model(ck['config'],pretrained=False).to(device)
    model.load_state_dict(ck['state_dict']);model.eval()
    lists=list(Path(input_dir).rglob('pairs.csv'))
    if len(lists)!=1:raise ValueError(f'Expected exactly one pairs.csv, found {len(lists)}')
    root=lists[0].parent
    with open(lists[0],encoding='utf-8-sig') as f:ids=[r['id'].strip() for r in csv.DictReader(f) if r['id'].strip()]
    if len(ids)!=len(set(ids)):raise ValueError('Duplicate input IDs')
    out=Path(prediction_path);out.parent.mkdir(parents=True,exist_ok=True)
    t=time.time()
    with open(out,'w',newline='',encoding='utf-8') as f:
        writer=csv.writer(f);writer.writerow(['id',*CLASSES])
        for start in range(0,len(ids),batch):
            keys=ids[start:start+batch];xs=[]
            for key in keys:
                a,b=[np.array(Image.open(root/'images'/key/f'{name}.png').convert('RGB')) for name in ('pre','post')]
                if a.shape!=(256,256,3) or b.shape!=a.shape:raise ValueError(f'Unexpected image size: {key}')
                xs.append(normalize_pair(a,b))
            # Float32 matches calibration inference, no hidden precision change.
            prob=probabilities(model,torch.stack(xs).to(device),post['tta']).cpu().numpy()
            for key,p in zip(keys,prob):writer.writerow([key,*[geometry_json(g) for g in prediction_geometries(p,post)]])
            if start%(batch*10)==0:print(f'{min(start+batch,len(ids))}/{len(ids)} {time.time()-t:.1f}s',flush=True)
    print('Saved',out,flush=True)

if __name__=='__main__':
    predict(os.environ['AIF_INPUT_DIR'],os.environ['AIF_PREDICTION_PATH'],
            'assets/model/best.pt','assets/postprocess.json')
