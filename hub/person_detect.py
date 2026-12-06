#!/usr/bin/env python3
import pathlib
import sys

import cv2
import numpy as np
import onnxruntime as ort

MODEL = pathlib.Path.home() / "security" / "yolov5su.onnx"   # adjust if renamed
IMGSZ = 640          # must match the export size
CONF = 0.40
IOU = 0.45
PERSON_ID = 0

session = ort.InferenceSession(str(MODEL), providers=["CPUExecutionProvider"])
input_name = session.get_inputs()[0].name


def letterbox(img, size=IMGSZ):
    h, w = img.shape[:2]
    r = min(size / h, size / w)
    nh, nw = int(round(h * r)), int(round(w * r))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    top, left = (size - nh) // 2, (size - nw) // 2
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    canvas[top:top + nh, left:left + nw] = resized
    return canvas, r, left, top


def detect_person(img):
    """Return a list of (x, y, w, h, confidence) in original image pixels."""
    canvas, r, left, top = letterbox(img)
    blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    blob = np.transpose(blob, (2, 0, 1))[None]

    out = session.run(None, {input_name: blob})[0]      # (1, 84, 8400)
    preds = out[0].T                                    # (8400, 84)
    scores = preds[:, 4 + PERSON_ID]
    keep = scores >= CONF
    preds, scores = preds[keep], scores[keep]
    if len(scores) == 0:
        return []

    H, W = img.shape[:2]
    cx, cy, w, h = preds[:, 0], preds[:, 1], preds[:, 2], preds[:, 3]
    x = np.clip((cx - w / 2 - left) / r, 0, W - 1)
    y = np.clip((cy - h / 2 - top) / r, 0, H - 1)
    bw = np.minimum(w / r, W - x)
    bh = np.minimum(h / r, H - y)

    boxes = np.stack([x, y, bw, bh], axis=1).tolist()
    idx = cv2.dnn.NMSBoxes(boxes, scores.tolist(), CONF, IOU)
    return [(*boxes[i], float(scores[i])) for i in np.array(idx).flatten()]


if __name__ == "__main__":
    target = pathlib.Path(sys.argv[1])
    files = (
        sorted(p for p in target.rglob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
        if target.is_dir() else [target]
    )
    out_dir = pathlib.Path("detections")
    out_dir.mkdir(exist_ok=True)

    for f in files:
        img = cv2.imread(str(f))
        if img is None:
            print(f"{f.name}: could not read")
            continue
        dets = detect_person(img)
        for x, y, w, h, c in dets:
            cv2.rectangle(img, (int(x), int(y)), (int(x + w), int(y + h)), (0, 255, 0), 2)
            cv2.putText(img, f"person {c:.2f}", (int(x), max(int(y) - 6, 12)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        cv2.imwrite(str(out_dir / f.name), img)
        confs = [round(d[4], 2) for d in dets]
        print(f"{f.name}: {'PERSON' if dets else 'no person'} ({len(dets)} found, conf {confs})")
