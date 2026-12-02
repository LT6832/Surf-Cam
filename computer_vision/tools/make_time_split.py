"""
Re-split the YOLO surfer dataset by TIME instead of randomly.

Why: Roboflow split the frames randomly, so almost every test image has a
near-identical neighbour frame in the training set. Here, for each source video
we sort the frames in order and take:
    first 70%  -> train
    next 15%   -> valid
    last 15%   -> test
and drop a few "buffer" frames between blocks so neighbouring frames never
end up on both sides of a split.

Reads:  <data-root>/surfer_yolo/            (made by prepare_surfer_dataset.py)
Writes: <data-root>/surfer_yolo_timesplit/  (new folder; the original is untouched)

Rerun with:
  .venv\\Scripts\\python.exe -I computer_vision\\tools\\make_time_split.py --overwrite
"""

import argparse
import re
import shutil
from collections import defaultdict
from pathlib import Path

# Roboflow filenames look like: <video>_mp4-<frame>_jpg.rf.<random>.jpg
NAME_PATTERN = re.compile(r"(?P<video>.+)_mp4-(?P<frame>\d+)_jpg\.rf\.")
TRAIN_FRACTION = 0.70
VALID_FRACTION = 0.15      # whatever is left over (about 15%) becomes test
BUFFER_IMAGES = 10         # images thrown away between train|valid and valid|test


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", default="C:/Users/logan/surf_data")
    parser.add_argument("--overwrite", action="store_true", help="rebuild the output folder if it exists")
    args = parser.parse_args()

    src = Path(args.data_root) / "surfer_yolo"
    dst = Path(args.data_root) / "surfer_yolo_timesplit"
    if dst.exists():
        if not args.overwrite:
            raise SystemExit(f"{dst} already exists - rerun with --overwrite to rebuild it")
        shutil.rmtree(dst)

    # 1) Group every image (from all three old splits) by source video.
    #    videos["surfers"] = [(frame_number, image_path), ...]
    videos = defaultdict(list)
    for image_path in src.glob("images/*/*.jpg"):
        match = NAME_PATTERN.match(image_path.name)
        if not match:
            raise SystemExit(f"Can't read video/frame from filename: {image_path.name}")
        videos[match["video"]].append((int(match["frame"]), image_path))

    # 2) For each video, sort by frame number and cut it into time blocks.
    print(f"{'video':<32} {'train':>5} {'valid':>5} {'test':>5} {'dropped':>7}")
    totals = defaultdict(int)
    for video, frames in sorted(videos.items()):
        frames.sort()                                  # earliest frame first
        n = len(frames)
        n_train = round(n * TRAIN_FRACTION)
        n_valid = round(n * VALID_FRACTION)
        blocks = {
            "train": frames[: n_train - BUFFER_IMAGES],
            "valid": frames[n_train : n_train + n_valid - BUFFER_IMAGES],
            "test": frames[n_train + n_valid :],
        }
        dropped = n - sum(len(b) for b in blocks.values())

        # 3) Copy each image and its matching label file into the new split folder.
        for split, block in blocks.items():
            (dst / "images" / split).mkdir(parents=True, exist_ok=True)
            (dst / "labels" / split).mkdir(parents=True, exist_ok=True)
            for _, image_path in block:
                old_split = image_path.parent.name
                label_path = src / "labels" / old_split / (image_path.stem + ".txt")
                shutil.copy2(image_path, dst / "images" / split / image_path.name)
                shutil.copy2(label_path, dst / "labels" / split / label_path.name)
            totals[split] += len(block)
        totals["dropped"] += dropped
        print(f"{video[:32]:<32} {len(blocks['train']):>5} {len(blocks['valid']):>5} "
              f"{len(blocks['test']):>5} {dropped:>7}")

    print(f"{'TOTAL':<32} {totals['train']:>5} {totals['valid']:>5} {totals['test']:>5} {totals['dropped']:>7}")

    (dst / "data.yaml").write_text(
        f"path: {dst.as_posix()}\n"
        "train: images/train\n"
        "val: images/valid\n"
        "test: images/test\n"
        "names:\n"
        "  0: surfer\n",
        encoding="utf-8",
    )
    print(f"\nWrote {dst / 'data.yaml'}")


if __name__ == "__main__":
    main()
