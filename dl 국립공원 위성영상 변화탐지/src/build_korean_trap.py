"""Build 256px Korean "trap" crops (bare soil that is NOT logging) in the same format as korean_v4.zip.

Source: 국립공원sample_함정쌍 (A/B/label/meta.csv) + 국립공원sample (original seasonal pairs).
Trap soil is recovered exactly as the pixels where trap A differs from the original A (only trap rendering
changes A). Those pixels get label 3 = certain negative (full loss weight), unlike weak seasonal zeros.
Label values: 0 weak negative, 2 logging (only in "mixed" pairs), 3 certain negative (trap soil), 255 ignore.
Two crops per pair, kind 'kr_trap': centred on real logging (mixed) or trap soil.
"""
from pathlib import Path
import argparse, collections, csv, hashlib, io, json, time, zipfile
import cv2
import numpy as np
from PIL import Image

SPLITS = {'SS15': 'val', 'SS14': 'calibration', 'SS17': 'test'}   # build_korean.py 와 같은 지역 분할


def build(args):
    trap, original, out = Path(args.trap), Path(args.original), Path(args.out)
    dest = out / 'korean_trap_v4.zip'
    if dest.exists():
        raise FileExistsError(dest)
    rows = list(csv.DictReader(open(trap / 'meta.csv', encoding='utf-8-sig')))
    records, counts, start = [], collections.Counter(), time.time()
    with zipfile.ZipFile(dest, 'w', compression=zipfile.ZIP_STORED) as z:
        for i, r in enumerate(rows):
            sid = r['id']
            region = r['a_key'][:4]
            split = SPLITS.get(region, 'train')
            rng = np.random.default_rng(int(hashlib.sha256(sid.encode()).hexdigest()[:8], 16))
            a = np.array(Image.open(trap / 'A' / f'{sid}.png').convert('RGB'))
            b = np.array(Image.open(trap / 'B' / f'{sid}.png').convert('RGB'))
            lab = np.array(Image.open(trap / 'label' / f'{sid}.png'))
            oid = 'sky_' + sid[sid.index('_SS') + 1:]          # skytrap_<type>_SSxxxx_... -> sky_SSxxxx_...
            oa = np.array(Image.open(original / 'A' / f'{oid}.png').convert('RGB'))
            valid = np.array(Image.open(original / 'label' / f'{oid}.png')) != 255
            assert a.shape == oa.shape == b.shape and lab.shape == a.shape[:2], sid
            assert set(np.unique(lab)).issubset({0, 2, 255}), sid
            tm_path = trap / 'trapmask' / f'{sid}.png'
            if tm_path.exists():   # v3: explicit trap mask (A may also contain synthetic cloud)
                trap_mask = (np.array(Image.open(tm_path)) > 0) & valid
            else:
                trap_mask = (np.abs(a.astype(int) - oa.astype(int)).max(2) > 0) & valid
            assert trap_mask.any(), (sid, 'no trap soil found')
            raw = lab.copy()
            raw[trap_mask & (raw != 2)] = 3
            raw[~valid] = 255
            pos = np.argwhere(raw == 2)
            neg = np.argwhere(raw == 3)
            for j in range(2):
                gsd = float(rng.uniform(.55, .70)) if split == 'train' else .62
                side = round(256 * gsd / float(r['gsd']))
                pts = pos if (j == 0 and len(pos)) else neg
                cy, cx = pts[int(rng.integers(len(pts)))]
                x = int(np.clip(cx - side // 2 + rng.integers(-side // 5, side // 5 + 1), 0, a.shape[1] - side))
                y = int(np.clip(cy - side // 2 + rng.integers(-side // 5, side // 5 + 1), 0, a.shape[0] - side))
                crop = lambda arr, interp: cv2.resize(arr[y:y + side, x:x + side], (256, 256), interpolation=interp)
                aa, bb = crop(a, cv2.INTER_AREA), crop(b, cv2.INTER_AREA)
                ll = crop(raw, cv2.INTER_NEAREST)
                key = f'{sid}_{j}'
                buf = io.BytesIO()
                np.savez_compressed(buf, a=aa, b=bb, label=ll)
                z.writestr('tiles/' + key + '.npz', buf.getvalue())
                records.append(dict(id=key, parent=sid, region=region, split=split, kind='kr_trap',
                                    trap_type=r['trap_type'], gsd=gsd, x=x, y=y, side=side,
                                    positive_pixels=int((ll == 2).sum()), trap_pixels=int((ll == 3).sum())))
                counts[split + '/' + r['trap_type']] += 1
            if (i + 1) % 100 == 0:
                print(f'{i + 1}/{len(rows)} trap pairs prepared ({time.time() - start:.0f}s)', flush=True)
        z.writestr('manifest.json', json.dumps(records))
        z.writestr('provenance.json', json.dumps(dict(
            trap=str(trap), original=str(original), label_values=[0, 2, 3, 255],
            notes=['3 = trap soil, certainly not logging (present in A, or unchanged in A and B).',
                   'Trap soil is synthetic, rendered with the same texture bank as kr_synth.']), ensure_ascii=False))
    report = dict(trap_pairs=len(rows), tiles=len(records), counts=dict(counts),
                  archive_bytes=dest.stat().st_size, seconds=time.time() - start)
    (out / 'data_audit_trap.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(report, flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--trap', required=True)
    p.add_argument('--original', required=True)
    p.add_argument('--out', required=True)
    build(p.parse_args())
