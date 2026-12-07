"""Balance entire logging scene groups, including mosaic count; primary splits unchanged."""
import csv,json,argparse
from pathlib import Path
from collections import defaultdict,Counter
import numpy as np

def main(root):
    root=Path(root);rows=list(csv.DictReader(open(root/'manifest.csv',encoding='utf-8-sig')))
    gs=defaultdict(list)
    for r in rows:gs[r['group']].append(r)
    groups=[rs for _,rs in sorted(gs.items()) if all(r['source'].startswith('logging') for r in rs)]
    sizes=np.array([[sum(r['source']=='logging' for r in rs),sum(r['source']=='logging_mosaic' for r in rs)] for rs in groups])
    ratios=np.array([.7,.1,.1,.1]);target=ratios[:,None]*sizes.sum(0)[None,:]
    rng=np.random.default_rng(143);best=None;best_error=float('inf')
    for _ in range(5000):
        assignment=rng.choice(4,len(groups),p=ratios)
        counts=np.stack([sizes[assignment==s].sum(0) for s in range(4)])
        error=float((((counts-target)/(target+1))**2).sum())
        if sizes[:,1].sum()>=40 and (counts[:,1]<5).any():continue
        if error<best_error:best_error=error;best=assignment.copy()
    if best is None:raise ValueError('Unable to balance scene groups')
    names=['train','val','calibration','test']
    for s,rs in zip(best,groups):
        for r in rs:r['split']=names[s]
    with open(root/'manifest.csv','w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    audit=json.loads((root/'audit.json').read_text(encoding='utf-8'))
    audit.update(split_counts=dict(Counter(r['split'] for r in rows)),
        by_split_source=dict(Counter(r['split']+'/'+r['source'] for r in rows)),
        logging_split_method='Seed 143, 5000 candidate scene-group assignments; balance original and mosaic counts without using model predictions.')
    (root/'audit.json').write_text(json.dumps(audit,indent=2,ensure_ascii=False),encoding='utf-8')
    original=json.loads((root/'logging_original_audit.json').read_text(encoding='utf-8'));byid={r['id']:r for r in rows}
    for b in original['mosaics']:b['split']=byid[b['id']]['split']
    (root/'logging_original_audit.json').write_text(json.dumps(original,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(audit['by_split_source'],indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root');main(p.parse_args().root)
