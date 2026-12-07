"""
국립공원 시설물 변화탐지 - 학습 데이터 통합 스크립트

입력 (raw/):
  jl1/train/_annotations.coco.json      Roboflow COCO (Al factory v5), [A|B] 좌우로 붙은 1024x512
  myfirst/train/_annotations.coco.json  Roboflow COCO (My First Project v2), [A|B] 좌우로 붙은 1024x512
  logging/정상용 벌목/{A,B,label}         이미 쌍 데이터, 512x512, label 0/255 (벌목)

출력 (dataset/):
  A/{id}.png, B/{id}.png                전/후 영상 (512x512)
  label/{id}.png                        클래스 마스크 0=배경, 1=new_building, 2=tree_removal (겹치면 증축)
  label_new_building/{id}.png           이진 마스크 0/255
  label_tree_removal/{id}.png           이진 마스크 0/255
  annotations.coco.json                 B 영상 기준 폴리곤
  meta.csv                              id, 출처, 원본 파일명, 클래스별 폴리곤 수
"""
import csv
import json
import os
from collections import Counter

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(ROOT, "raw")
OUT = os.path.join(ROOT, "dataset")
SIZE = 512

CLASSES = {"new_building": 1, "tree_removal": 2}
# Roboflow 원본 라벨 → 통합 라벨. None 이면 제외 (대회 평가 클래스가 아님)
LABEL_MAP = {
    "new_building": "new_building",
    "tree_removal": "tree_removal",
    "road": None,
    "change": None,
}
MIN_AREA = 4.0  # 변환 후 이 면적(px) 미만 폴리곤은 버림

stats = Counter()
coco_images, coco_anns, meta_rows = [], [], []


def poly_area(pts):
    xs, ys = np.array(pts[0::2]), np.array(pts[1::2])
    return float(0.5 * abs(np.dot(xs, np.roll(ys, 1)) - np.dot(ys, np.roll(xs, 1))))


def save_pair(pid, img_a, img_b, polys, source, orig_name, raw_mask=None):
    """polys: [(class_name, [x1,y1,x2,y2,...]), ...] 512x512 B 좌표계.
    raw_mask: 폴리곤 대신 쓸 원본 픽셀 마스크 {class_name: bool array} (구멍 보존용)"""
    img_a.save(os.path.join(OUT, "A", pid + ".png"))
    img_b.save(os.path.join(OUT, "B", pid + ".png"))

    masks = {}
    for c in CLASSES:
        if raw_mask and c in raw_mask:
            masks[c] = raw_mask[c]
        else:
            m = Image.new("L", (SIZE, SIZE), 0)
            for cls, pts in polys:
                if cls == c:
                    ImageDraw.Draw(m).polygon(pts, fill=255)
            masks[c] = np.array(m) > 0
        Image.fromarray(masks[c].astype(np.uint8) * 255).save(os.path.join(OUT, "label_" + c, pid + ".png"))

    label = np.zeros((SIZE, SIZE), np.uint8)
    label[masks["tree_removal"]] = CLASSES["tree_removal"]
    label[masks["new_building"]] = CLASSES["new_building"]  # 겹치면 증축 우선
    stats["overlap_px"] += int((masks["tree_removal"] & masks["new_building"]).sum())
    Image.fromarray(label).save(os.path.join(OUT, "label", pid + ".png"))

    img_id = len(coco_images) + 1
    coco_images.append({"id": img_id, "file_name": pid + ".png", "width": SIZE, "height": SIZE,
                        "source": source, "original_name": orig_name})
    for cls, pts in polys:
        xs, ys = pts[0::2], pts[1::2]
        coco_anns.append({"id": len(coco_anns) + 1, "image_id": img_id, "category_id": CLASSES[cls],
                          "segmentation": [[round(float(v), 2) for v in pts]],
                          "bbox": [float(min(xs)), float(min(ys)), float(max(xs) - min(xs)), float(max(ys) - min(ys))],
                          "area": poly_area(pts), "iscrowd": 0})
    cnt = Counter(c for c, _ in polys)
    meta_rows.append([pid, source, orig_name, cnt["new_building"], cnt["tree_removal"]])
    stats["pairs_" + source] += 1


def convert_roboflow(folder, source, prefix):
    """[A|B] 좌우로 붙은 이미지를 A, B로 분리. 라벨은 오른쪽(B) 절반에 있음."""
    d = os.path.join(RAW, folder, "train")
    j = json.load(open(os.path.join(d, "_annotations.coco.json"), encoding="utf-8"))
    cats = {c["id"]: c["name"] for c in j["categories"]}
    anns = {}
    for a in j["annotations"]:
        anns.setdefault(a["image_id"], []).append(a)

    for im in j["images"]:
        W, H = im["width"], im["height"]
        half = W // 2
        sx, sy = SIZE / half, SIZE / H   # 원본 1024x512 이면 1.0
        if (sx, sy) != (1.0, 1.0):
            stats[f"{source}:resized"] += 1
        full = Image.open(os.path.join(d, im["file_name"])).convert("RGB")
        img_a = full.crop((0, 0, half, H)).resize((SIZE, SIZE), Image.BICUBIC)
        img_b = full.crop((half, 0, W, H)).resize((SIZE, SIZE), Image.BICUBIC)

        polys = []
        for a in anns.get(im["id"], []):
            src_name = cats[a["category_id"]]
            cls = LABEL_MAP.get(src_name)
            stats[f"{source}:{src_name}->{cls}"] += 1
            if cls is None:
                continue
            for seg in a["segmentation"]:
                if len(seg) < 6:
                    continue
                pts = []
                for x, y in zip(seg[0::2], seg[1::2]):
                    # B 절반 좌표로 옮기고, 가운데 경계를 몇 px 넘긴 점은 잘라냄
                    pts += [min(max((x - half) * sx, 0), SIZE), min(max(y * sy, 0), SIZE)]
                if poly_area(pts) < MIN_AREA:
                    stats["dropped_tiny"] += 1
                    continue
                polys.append((cls, pts))

        orig = im.get("extra", {}).get("name", im["file_name"])
        pid = prefix + os.path.splitext(orig)[0].replace("_png", "")
        save_pair(pid, img_a, img_b, polys, source, orig)


def convert_logging():
    """이미 A/B/label 쌍으로 된 벌목 데이터. 마스크 → tree_removal (폴리곤은 외곽선으로 추출)."""
    d = os.path.join(RAW, "logging", "정상용 벌목")
    for f in sorted(os.listdir(os.path.join(d, "label"))):
        img_a = Image.open(os.path.join(d, "A", f)).convert("RGB")
        img_b = Image.open(os.path.join(d, "B", f)).convert("RGB")
        mask = np.array(Image.open(os.path.join(d, "label", f)).convert("L")) > 127
        assert img_a.size == img_b.size == (SIZE, SIZE) and mask.shape == (SIZE, SIZE), f

        polys = []
        contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            c = c.reshape(-1, 2)
            if len(c) < 3:
                continue
            pts = c.astype(float).flatten().tolist()
            if poly_area(pts) < MIN_AREA:
                stats["dropped_tiny"] += 1
                continue
            polys.append(("tree_removal", pts))
        stats["logging:mask->tree_removal"] += len(polys)

        save_pair("log_" + os.path.splitext(f)[0], img_a, img_b, polys, "logging", f,
                  raw_mask={"tree_removal": mask})


def main():
    for sub in ["A", "B", "label"] + ["label_" + c for c in CLASSES]:
        os.makedirs(os.path.join(OUT, sub), exist_ok=True)

    convert_roboflow("myfirst", "myfirst", "mf_")
    convert_roboflow("jl1", "jl1", "jl1_")
    convert_logging()

    json.dump({"images": coco_images, "annotations": coco_anns,
               "categories": [{"id": i, "name": n} for n, i in CLASSES.items()]},
              open(os.path.join(OUT, "annotations.coco.json"), "w", encoding="utf-8"), ensure_ascii=False)
    with open(os.path.join(OUT, "meta.csv"), "w", newline="", encoding="utf-8-sig") as fp:
        w = csv.writer(fp)
        w.writerow(["id", "source", "original_name", "n_new_building", "n_tree_removal"])
        w.writerows(meta_rows)

    for k, v in sorted(stats.items()):
        print(f"{k}: {v}")
    print("total pairs:", len(coco_images), "total polygons:", len(coco_anns))


if __name__ == "__main__":
    main()
