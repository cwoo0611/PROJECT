import csv,json
from pathlib import Path
from collections import defaultdict,Counter
import numpy as np
from data import Pairs

def main(root):
    root=Path(root);rows=list(csv.DictReader(open(root/'manifest.csv',encoding='utf-8-sig')))
    assert len({r['id'] for r in rows})==len(rows)
    groups=defaultdict(set)
    for r in rows:
        groups[r['group']].add(r['split'])
        for folder in ('A','B','label_new_building','label_tree_removal'):assert (root/folder/f"{r['id']}.png").is_file()
    assert all(len(s)==1 for s in groups.values())
    restore=json.loads((root/'logging_original_audit.json').read_text(encoding='utf-8'))
    byid={r['id']:r for r in rows}
    for block in restore['mosaics']:
        members=[byid[i] for i in [block['id'],*block['members']]]
        assert len({r['split'] for r in members})==1
        assert len({r['group'] for r in members})==1
    count={}
    for split in ('train','val','calibration','test'):
        ds=Pairs(root,split,split=='train')
        first={}
        for i,item in enumerate(ds.items):first.setdefault(ds.source(i),i)
        for source,i in first.items():
            x,y,_=ds[i]
            assert x.shape==(6,256,256) and y.shape==(2,256,256)
            assert np.isfinite(x.numpy()).all() and y.min()>=0 and y.max()<=1
            if split!='train':
                assert all(g.is_valid for g in ds.truth(i))
        count[split]={'pairs':len(ds.rows),'model_inputs':len(ds),'sources':sorted(first)}
    report={'passed':True,'pairs':len(rows),'groups':len(groups),'group_leakage':0,
            'mosaic_blocks':len(restore['mosaics']),'split_details':count}
    print(json.dumps(report,indent=2))
    return report

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('root');p.add_argument('--report')
    a=p.parse_args();r=main(a.root)
    if a.report:Path(a.report).write_text(json.dumps(r,indent=2))
