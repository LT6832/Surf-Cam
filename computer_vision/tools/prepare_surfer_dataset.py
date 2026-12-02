"""
Prepare the Roboflow "surfers" COCO export for viewing and for YOLO training.

What it makes (all inside --data-root):
  surfer_pairs/clean/<split>/<file>.jpg    original images, byte-for-byte copies
  surfer_pairs/marked/<split>/<file>.jpg   same images with boxes + "surfer" drawn on
  surfer_yolo/images/<split>/<file>.jpg    clean images again, in the layout YOLO expects
  surfer_yolo/labels/<split>/<file>.txt    one line per box: "class cx cy w h" (0-1 scale)
  surfer_yolo/data.yaml                    tells `yolo train` / `yolo val` where things are

The original extracted COCO folder is only READ, never changed.

Rerun with:
  .venv\\Scripts\\python.exe -I computer_vision\\tools\\prepare_surfer_dataset.py --overwrite
"""

import argparse
import json
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SPLITS = ["train", "valid", "test"]   # Roboflow names the validation split "valid"
ANNOTATION_FILE = "_annotations.coco.json"
TINY_BOX_PIXELS = 32 * 32             # COCO's definition of a "small" object (area < 32x32 px)


def load_split(coco_dir, split, problems):
    """Read one split's COCO JSON and return a list of (image_info, [boxes]) pairs.

    Each box is a dict: {"name": class name, "x", "y", "w", "h"} in pixels.
    Anything odd gets appended to `problems` instead of being silently dropped.
    """
    with open(coco_dir / split / ANNOTATION_FILE, encoding="utf-8") as f:
        coco = json.load(f)

    # Lookup tables: id -> category name, id -> image record
    category_names = {c["id"]: c["name"] for c in coco["categories"]}
    images = {img["id"]: img for img in coco["images"]}
    boxes_by_image = {img_id: [] for img_id in images}   # images with no boxes keep []

    for ann in coco["annotations"]:
        tag = f"{split} annotation id={ann['id']}"
        if ann["image_id"] not in images:
            problems.append(f"{tag}: image_id {ann['image_id']} not in images list")
            continue
        if ann["category_id"] not in category_names:
            problems.append(f"{tag}: unknown category_id {ann['category_id']}")
            continue

        img = images[ann["image_id"]]
        x, y, w, h = ann["bbox"]          # COCO = top-left corner + width/height, in pixels
        if w <= 0 or h <= 0:
            problems.append(f"{tag}: zero/negative size bbox {ann['bbox']} in {img['file_name']}")
            continue
        if x < 0 or y < 0 or x + w > img["width"] + 0.5 or y + h > img["height"] + 0.5:
            # Kept (and clipped later for YOLO), but reported.
            problems.append(f"{tag}: bbox {ann['bbox']} extends past image edge in {img['file_name']}")

        boxes_by_image[img["id"]].append(
            {"name": category_names[ann["category_id"]], "x": x, "y": y, "w": w, "h": h}
        )

    # Check that every listed image actually exists and has the size the JSON claims
    pairs = []
    for img_id, img in images.items():
        path = coco_dir / split / img["file_name"]
        if not path.exists():
            problems.append(f"{split}: missing image file {img['file_name']}")
            continue
        with Image.open(path) as im:
            if im.size != (img["width"], img["height"]):
                problems.append(
                    f"{split}: {img['file_name']} is {im.size} on disk but JSON says "
                    f"{(img['width'], img['height'])}"
                )
        pairs.append((img, boxes_by_image[img_id]))

    # Images on disk that the JSON never mentions
    listed = {img["file_name"] for img in images.values()}
    for path in (coco_dir / split).glob("*.jpg"):
        if path.name not in listed:
            problems.append(f"{split}: image on disk has no JSON entry: {path.name}")

    return pairs


def draw_marked(src_path, dst_path, boxes, font):
    """Save a copy of the image with each box outlined and labelled."""
    with Image.open(src_path) as im:
        im = im.convert("RGB")
        draw = ImageDraw.Draw(im)
        for b in boxes:
            x0, y0, x1, y1 = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
            draw.rectangle([x0, y0, x1, y1], outline=(255, 0, 0), width=2)
            # Label sits just above the box (or inside it if the box touches the top edge)
            tx0, ty0, tx1, ty1 = draw.textbbox((0, 0), b["name"], font=font)
            text_h = ty1 - ty0
            label_y = y0 - text_h - 4 if y0 - text_h - 4 >= 0 else y0 + 2
            draw.rectangle([x0, label_y, x0 + (tx1 - tx0) + 4, label_y + text_h + 4], fill=(255, 0, 0))
            draw.text((x0 + 2, label_y + 2 - ty0), b["name"], fill=(255, 255, 255), font=font)
        im.save(dst_path, quality=95)   # same pixel dimensions as the original


def yolo_line(box, img_w, img_h):
    """Convert one COCO pixel box to a YOLO label line (class 0 = surfer).

    YOLO wants the box CENTER and size, each divided by the image size so they're 0-1.
    """
    # Clip to the image first so values never go below 0 or above 1
    x0 = max(0.0, box["x"])
    y0 = max(0.0, box["y"])
    x1 = min(float(img_w), box["x"] + box["w"])
    y1 = min(float(img_h), box["y"] + box["h"])
    cx = (x0 + x1) / 2 / img_w
    cy = (y0 + y1) / 2 / img_h
    w = (x1 - x0) / img_w
    h = (y1 - y0) / img_h
    return f"0 {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}"


def verify(pairs_dir, yolo_dir):
    """Check clean/marked have identical relative paths + sizes, and YOLO images match labels."""
    clean = {p.relative_to(pairs_dir / "clean") for p in (pairs_dir / "clean").rglob("*.jpg")}
    marked = {p.relative_to(pairs_dir / "marked") for p in (pairs_dir / "marked").rglob("*.jpg")}
    errors = [f"only in clean: {p}" for p in sorted(clean - marked)]
    errors += [f"only in marked: {p}" for p in sorted(marked - clean)]
    for rel in sorted(clean & marked):
        with Image.open(pairs_dir / "clean" / rel) as a, Image.open(pairs_dir / "marked" / rel) as b:
            if a.size != b.size:
                errors.append(f"size mismatch {rel}: clean {a.size} vs marked {b.size}")
    for split in SPLITS:
        imgs = {p.stem for p in (yolo_dir / "images" / split).glob("*.jpg")}
        labels = {p.stem for p in (yolo_dir / "labels" / split).glob("*.txt")}
        if imgs != labels:
            errors.append(f"YOLO {split}: {len(imgs ^ labels)} images/labels don't pair up")
    return len(clean), errors


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", default="C:/Users/logan/surf_data",
                        help="folder holding surfers_coco/ (outputs are written here too)")
    parser.add_argument("--overwrite", action="store_true",
                        help="delete and rebuild surfer_pairs/ and surfer_yolo/ if they exist")
    args = parser.parse_args()

    root = Path(args.data_root)
    coco_dir = root / "surfers_coco"
    pairs_dir = root / "surfer_pairs"
    yolo_dir = root / "surfer_yolo"

    for out in (pairs_dir, yolo_dir):
        if out.exists():
            if not args.overwrite:
                raise SystemExit(f"{out} already exists - rerun with --overwrite to rebuild it")
            shutil.rmtree(out)

    font = ImageFont.load_default(size=14)
    problems = []
    print(f"{'split':<6} {'images':>6} {'no-box':>6} {'boxes':>6} {'tiny':>6} {'max/img':>7}")

    for split in SPLITS:
        pairs = load_split(coco_dir, split, problems)
        for sub in (pairs_dir / "clean" / split, pairs_dir / "marked" / split,
                    yolo_dir / "images" / split, yolo_dir / "labels" / split):
            sub.mkdir(parents=True, exist_ok=True)

        n_boxes = n_tiny = n_empty = most = 0
        for img, boxes in pairs:
            name = img["file_name"]
            src = coco_dir / split / name
            shutil.copy2(src, pairs_dir / "clean" / split / name)           # untouched copy
            shutil.copy2(src, yolo_dir / "images" / split / name)           # untouched copy
            draw_marked(src, pairs_dir / "marked" / split / name, boxes, font)
            lines = [yolo_line(b, img["width"], img["height"]) for b in boxes]
            # An empty .txt is correct for an image with no surfers (a "background" image)
            (yolo_dir / "labels" / split / (Path(name).stem + ".txt")).write_text(
                "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

            n_boxes += len(boxes)
            n_tiny += sum(1 for b in boxes if b["w"] * b["h"] < TINY_BOX_PIXELS)
            n_empty += not boxes
            most = max(most, len(boxes))
        print(f"{split:<6} {len(pairs):>6} {n_empty:>6} {n_boxes:>6} {n_tiny:>6} {most:>7}")

    # data.yaml: paths are relative to `path`. Class 0 = surfer (COCO category 1).
    (yolo_dir / "data.yaml").write_text(
        f"path: {yolo_dir.as_posix()}\n"
        "train: images/train\n"
        "val: images/valid\n"
        "test: images/test\n"
        "names:\n"
        "  0: surfer\n",
        encoding="utf-8",
    )

    n_pairs, errors = verify(pairs_dir, yolo_dir)
    print(f"\n'tiny' = box area under {TINY_BOX_PIXELS} px (smaller than 32x32)")
    print(f"\nProblems found in the source data: {len(problems)}")
    for p in problems:
        print("  -", p)
    print(f"Verification: {n_pairs} clean/marked pairs, {len(errors)} errors")
    for e in errors:
        print("  -", e)
    print(f"\nOutputs:\n  {pairs_dir}\n  {yolo_dir}\n  {yolo_dir / 'data.yaml'}")


if __name__ == "__main__":
    main()
