"""Shared training/export inference and geometric scoring. SMP 0.5.0."""
import json
import numpy as np
import cv2
import torch
from torch import nn
import segmentation_models_pytorch as smp
from shapely.geometry import Polygon, MultiPolygon, GeometryCollection, box
from shapely.ops import unary_union

CLASSES = ('new_building', 'tree_removal')
MEAN = np.array([.485, .456, .406], np.float32)
STD = np.array([.229, .224, .225], np.float32)

def normalize_pair(a, b):
    x = np.concatenate([(a.astype(np.float32)/255-MEAN)/STD,
                        (b.astype(np.float32)/255-MEAN)/STD], axis=2)
    return torch.from_numpy(np.ascontiguousarray(x.transpose(2,0,1)))

class SiameseUNet(nn.Module):
    """Shared encoder; ordered pre/post plus absolute difference at every scale."""
    def __init__(self, encoder='resnet34', pretrained=False):
        super().__init__()
        base = smp.Unet(encoder_name=encoder, encoder_weights='imagenet' if pretrained else None,
                        in_channels=3, classes=2)
        self.encoder, self.decoder, self.head = base.encoder, base.decoder, base.segmentation_head
        self.fuse = nn.ModuleList([nn.Sequential(nn.Conv2d(c*3,c,1,bias=False),
                                   nn.BatchNorm2d(c), nn.ReLU(inplace=True))
                                   for c in self.encoder.out_channels])

    def forward(self, x):
        n = len(x)
        # One encoder pass keeps BatchNorm statistics symmetric across dates.
        features = self.encoder(torch.cat([x[:,:3], x[:,3:]], dim=0))
        fused = [f(torch.cat([z[:n],z[n:],torch.abs(z[n:]-z[:n])], dim=1))
                 for f,z in zip(self.fuse,features)]
        return self.head(self.decoder(fused))

def make_model(config, pretrained=False):
    if config['architecture'] == 'siamese_unet':
        return SiameseUNet(config['encoder'],pretrained)
    if config['architecture'] == 'unet':
        return smp.Unet(encoder_name=config['encoder'],
                        encoder_weights='imagenet' if pretrained else None,in_channels=6,classes=2)
    raise ValueError(config['architecture'])

def polygon_parts(g):
    if isinstance(g, Polygon):
        return [g] if not g.is_empty else []
    if hasattr(g, 'geoms'):
        return [p for item in g.geoms for p in polygon_parts(item)]
    return []

def mask_geometry(mask, min_area=20, simplify=.5):
    """Exactly the polygon representation written into submission CSV (no holes)."""
    m = np.asarray(mask,np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(m,connectivity=4)
    keep = np.zeros(n,np.uint8)
    keep[1:] = stats[1:,cv2.CC_STAT_AREA] >= min_area
    m = keep[labels]
    if not m.any(): return GeometryCollection()
    runs=[]
    for r in np.flatnonzero(m.any(1)):
        edges=np.flatnonzero(np.diff(np.pad(m[r].astype(np.int8),(1,1))))
        runs.extend(box(float(s),float(r),float(e),float(r+1)) for s,e in zip(edges[::2],edges[1::2]))
    parts=[]
    for p in polygon_parts(unary_union(runs)):
        p=p.simplify(simplify,preserve_topology=True)
        if not p.is_empty:
            p=Polygon([(round(x,2),round(y,2)) for x,y in list(p.exterior.coords)[:-1]])
            if not p.is_valid: p=p.buffer(0)
            parts.extend(polygon_parts(p))
    g=unary_union(parts)
    return g if g.area >= 20 else GeometryCollection()

def geometry_json(g):
    parts=polygon_parts(g)
    return json.dumps([[[float(x),float(y)] for x,y in list(p.exterior.coords)[:-1]]
                       for p in parts],separators=(',',':')) if parts else ''

def json_geometry(s):
    return unary_union([Polygon(p) for p in json.loads(s)]) if s else GeometryCollection()

class Score:
    """Public description reproduction, not the organizer's private evaluator.
    Binary macro F1 uses explicit [negative,positive], zero division -> 0.
    Geometry buffers are mitred by one pixel, with no image-boundary clipping.
    """
    def __init__(self):
        self.count=np.zeros((2,4),np.int64) # TP FP FN TN
        self.shapes=[[],[]]

    def update(self, preds, truths):
        for k,(p,g) in enumerate(zip(preds,truths)):
            pp,gp=p.area>=20,not g.is_empty and g.area>0
            self.count[k,0 if pp and gp else 1 if pp else 2 if gp else 3]+=1
            if gp:
                shape=0.
                if pp:
                    precision=p.intersection(g.buffer(1,join_style=2)).area/p.area
                    recall=g.intersection(p.buffer(1,join_style=2)).area/g.area
                    shape=2*precision*recall/(precision+recall) if precision+recall else 0.
                self.shapes[k].append(shape)

    def result(self):
        out={}
        for k,name in enumerate(CLASSES):
            tp,fp,fn,tn=map(int,self.count[k])
            fpos=2*tp/max(2*tp+fp+fn,1)
            fneg=2*tn/max(2*tn+fp+fn,1)
            macro=(fpos+fneg)/2
            shape=float(np.mean(self.shapes[k])) if self.shapes[k] else 0.
            out[name]={'macro_f1':macro,'positive_f1':fpos,'negative_f1':fneg,
                       'shape':shape,'score':(macro+shape)/2,'tp':tp,'fp':fp,'fn':fn,'tn':tn}
        out['score']=float(np.mean([out[n]['score'] for n in CLASSES]))
        return out

@torch.inference_mode()
def probabilities(model,x,tta=False):
    p=model(x).sigmoid().float()
    if tta:
        for dims in [(-1,),(-2,),(-2,-1)]:
            p+=model(torch.flip(x,dims)).sigmoid().float().flip(dims)
        p/=4
    return p

def prediction_geometries(prob,post):
    return [mask_geometry(prob[k]>=post['thresholds'][k],post['min_areas'][k],post['simplify'])
            for k in range(2)]
