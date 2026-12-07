import argparse,hashlib,json,shutil,zipfile
from pathlib import Path
import torch

REQUIREMENTS='torch>=2.5,<3\nsegmentation-models-pytorch==0.5.0\nnumpy>=1.26,<3\nopencv-python-headless>=4.10,<5\npillow>=10,<13\nshapely>=2.0,<3\n'

def export(run,out):
    run,out=Path(run),Path(out)
    if out.exists() and any(out.iterdir()):raise FileExistsError(f'Use an empty export folder: {out}')
    ck=torch.load(run/'best.pt',map_location='cpu',weights_only=True)
    post=json.loads((run/'postprocess.json').read_text())
    digest=hashlib.sha256((run/'best.pt').read_bytes()).hexdigest()
    if digest!=post['checkpoint_sha256']:raise ValueError('Calibrate the current best.pt before exporting')
    assets=out/'assets';(assets/'model').mkdir(parents=True,exist_ok=True)
    shutil.copy2(run/'best.pt',assets/'model'/'best.pt');shutil.copy2(run/'postprocess.json',assets/'postprocess.json')
    here=Path(__file__).parent
    for name in ('core.py','inference.py'):shutil.copy2(here/name,assets/name)
    code="""import os, sys
from pathlib import Path
assert Path('assets/model/best.pt').is_file(), 'Submission working directory must contain assets/'
sys.path.insert(0, str(Path('assets').resolve()))
from inference import predict
predict(os.environ['AIF_INPUT_DIR'], os.environ['AIF_PREDICTION_PATH'],
        'assets/model/best.pt', 'assets/postprocess.json', batch=8)
"""
    nb={'nbformat':4,'nbformat_minor':5,'metadata':{'kernelspec':{'display_name':'Python 3','language':'python','name':'python3'}},
        'cells':[{'cell_type':'code','execution_count':None,'metadata':{},'outputs':[],'source':code.splitlines(True)}]}
    (out/'predict.ipynb').write_text(json.dumps(nb,indent=2),encoding='utf-8')
    (out/'requirements.txt').write_text(REQUIREMENTS)
    with zipfile.ZipFile(str(out)+'.zip','w',zipfile.ZIP_DEFLATED,compresslevel=1) as z:
        for p in sorted(out.rglob('*')):
            if p.is_file() and '__pycache__' not in p.parts:z.write(p,p.relative_to(out))
    print('Created',str(out)+'.zip','model',ck['config'])

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run',required=True);p.add_argument('--out',required=True)
    a=p.parse_args();export(a.run,a.out)
