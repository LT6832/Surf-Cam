"""
Score a YOLO model on a labelled image folder, broken down by surfer SIZE,
and save pictures showing the correct boxes (green) vs the model's boxes (red).

Why this exists: `yolo val` gives one overall recall number. We also want to
know how many TINY (far-away) surfers the model finds, at one fixed confidence
threshold, so different runs can be compared fairly.

How a guess is scored:
  - The model's boxes are sorted from most to least confident.
  - Each one is matched to the not-yet-matched correct box it overlaps most.
    If that overlap (IoU) is at least --iou, it is a HIT (true positive).
  - A model box with no match is a FALSE ALARM (false positive).
  - A correct box nobody matched is a MISS (false negative).
  recall    = hits / all correct boxes      ("how many surfers did it find?")
  precision = hits / all model boxes        ("how many of its boxes were right?")

Example:
  .venv\\Scripts\\python.exe -I computer_vision\\tools\\evaluate_detections.py ^
      --model yolo26n.pt --split-dir C:/Users/logan/surf_data/surfer_yolo_timesplit ^
      --split test --imgsz 1280 --out C:/Users/logan/surf_data/runs/baseline_eval_1280
"""

import argparse
import csv
from pathlib import Path

from PIL import Image, ImageDraw
from ultralytics import YOLO

# Size buckets by box AREA in original-image pixels (COCO's standard cut-offs)
SIZE_BUCKETS = [("tiny (<32x32 px)", 0, 32 * 32),
                ("small (32-96 px)", 32 * 32, 96 * 96),
                ("large (>96x96 px)", 96 * 96, float("inf"))]


def iou(a, b):
    """Intersection-over-Union of two boxes [x0, y0, x1, y1]: 0 = no overlap, 1 = identical."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def read_yolo_labels(label_path, img_w, img_h):
    """Turn YOLO label lines (class cx cy w h, all 0-1) back into pixel boxes [x0, y0, x1, y1]."""
    boxes = []
    if label_path.exists():
        for line in label_path.read_text().split("\n"):
            if line.strip():
                _, cx, cy, w, h = map(float, line.split())
                boxes.append([(cx - w / 2) * img_w, (cy - h / 2) * img_h,
                              (cx + w / 2) * img_w, (cy + h / 2) * img_h])
    return boxes


def size_bucket(box):
    area = (box[2] - box[0]) * (box[3] - box[1])
    for name, low, high in SIZE_BUCKETS:
        if low <= area < high:
            return name


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", default="yolo26n.pt")
    p.add_argument("--split-dir", required=True, help="dataset folder holding images/ and labels/")
    p.add_argument("--split", default="test")
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--conf", type=float, default=0.25, help="ignore model boxes below this confidence")
    p.add_argument("--iou", type=float, default=0.5, help="overlap needed to count as a hit")
    p.add_argument("--classes", type=int, nargs="*", default=[0],
                   help="model classes to keep (0 = 'person' in the pretrained model, 'surfer' after fine-tuning)")
    p.add_argument("--out", required=True, help="folder for summary.txt, per_image.csv, images/")
    args = p.parse_args()

    image_dir = Path(args.split_dir) / "images" / args.split
    label_dir = Path(args.split_dir) / "labels" / args.split
    out = Path(args.out)
    (out / "images").mkdir(parents=True, exist_ok=True)

    model = YOLO(args.model)
    hits_by_size = {name: 0 for name, _, _ in SIZE_BUCKETS}
    total_by_size = {name: 0 for name, _, _ in SIZE_BUCKETS}
    total_hits = total_false_alarms = total_misses = 0
    rows = []

    image_paths = sorted(image_dir.glob("*.jpg"))
    # stream=True hands results back one image at a time (keeps memory low)
    results = model.predict([str(x) for x in image_paths], imgsz=args.imgsz, conf=args.conf,
                            classes=args.classes, stream=True, verbose=False)
    for image_path, result in zip(image_paths, results):
        img_h, img_w = result.orig_shape
        truth = read_yolo_labels(label_dir / (image_path.stem + ".txt"), img_w, img_h)
        guesses = sorted(zip(result.boxes.xyxy.tolist(), result.boxes.conf.tolist()),
                         key=lambda g: -g[1])                     # most confident first

        matched = [False] * len(truth)
        hits = 0
        for box, _ in guesses:
            best_i, best_iou = -1, args.iou
            for i, t in enumerate(truth):
                if not matched[i] and iou(box, t) >= best_iou:
                    best_i, best_iou = i, iou(box, t)
            if best_i >= 0:
                matched[best_i] = True
                hits += 1
        for t, was_found in zip(truth, matched):
            bucket = size_bucket(t)
            total_by_size[bucket] += 1
            hits_by_size[bucket] += was_found

        false_alarms = len(guesses) - hits
        misses = len(truth) - hits
        total_hits += hits
        total_false_alarms += false_alarms
        total_misses += misses
        rows.append([image_path.name, len(truth), len(guesses), hits, false_alarms, misses])

        # Picture: green = correct answer (label), red = model's guess with its confidence
        with Image.open(image_path) as im:
            im = im.convert("RGB")
            draw = ImageDraw.Draw(im)
            for t in truth:
                draw.rectangle(t, outline=(0, 220, 0), width=2)
            for box, conf in guesses:
                draw.rectangle(box, outline=(255, 0, 0), width=2)
                draw.text((box[0], box[3] + 2), f"{conf:.2f}", fill=(255, 0, 0))
            draw.rectangle([0, 0, 470, 22], fill=(0, 0, 0))
            draw.text((6, 5), f"green = correct ({len(truth)})   red = model ({len(guesses)})   hits = {hits}",
                      fill=(255, 255, 255))
            im.save(out / "images" / image_path.name, quality=90)

    # Summary
    n_truth = total_hits + total_misses
    n_guess = total_hits + total_false_alarms
    lines = [
        f"model={args.model}  split={args.split}  imgsz={args.imgsz}  conf={args.conf}  iou={args.iou}",
        f"images: {len(rows)}   correct boxes: {n_truth}   model boxes: {n_guess}",
        f"hits: {total_hits}   misses: {total_misses}   false alarms: {total_false_alarms}",
        f"recall:    {total_hits / n_truth:.3f}" if n_truth else "recall: n/a",
        f"precision: {total_hits / n_guess:.3f}" if n_guess else "precision: n/a (model drew no boxes)",
        "recall by surfer size:",
    ]
    for name, _, _ in SIZE_BUCKETS:
        n = total_by_size[name]
        r = f"{hits_by_size[name] / n:.3f}" if n else "n/a"
        lines.append(f"  {name:<18} {hits_by_size[name]:>4} / {n:<4} = {r}")
    summary = "\n".join(lines)
    print(summary)
    (out / "summary.txt").write_text(summary + "\n", encoding="utf-8")

    with open(out / "per_image.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["image", "correct_boxes", "model_boxes", "hits", "false_alarms", "misses"])
        writer.writerows(rows)


if __name__ == "__main__":
    main()
