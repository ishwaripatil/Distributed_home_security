#!/usr/bin/env python3
import datetime
import os
import pathlib
import sys

import cv2
import requests

CAM_INDEX = 0                                  # /dev/video0
PHOTO_DIR = pathlib.Path.home() / "photos"


def load_env(path=pathlib.Path.home() / ".hub_env"):
    """Read TELEGRAM_TOKEN and TELEGRAM_CHAT_ID from ~/.hub_env if not already set."""
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def take_photo(node):
    now = datetime.datetime.now()
    folder = PHOTO_DIR / now.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{now.strftime('%H%M%S')}_{node}.jpg"

    cap = cv2.VideoCapture(CAM_INDEX)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    if not cap.isOpened():
        raise RuntimeError("Camera could not be opened")
    for _ in range(10):          # skip early dark frames while exposure settles
        cap.read()
    ok, frame = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError("Camera returned no frame")
    cv2.imwrite(str(path), frame)
    return path, now


def send_photo(path, caption):
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendPhoto"
    with open(path, "rb") as f:
        r = requests.post(
            url,
            data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "caption": caption},
            files={"photo": f},
            timeout=20,
        )
    r.raise_for_status()


if __name__ == "__main__":
    load_env()
    node = sys.argv[1] if len(sys.argv) > 1 else "manual"
    path, now = take_photo(node)
    send_photo(path, f"Entry alert from {node} at {now.strftime('%Y-%m-%d %H:%M:%S')}")
    print("Sent", path)
