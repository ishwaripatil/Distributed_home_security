#!/usr/bin/env python3
import csv
import datetime
import json
import os
import pathlib
import threading
import time

import cv2
import requests
import paho.mqtt.client as mqtt

from person_detect import detect_person      # your YOLO ONNX function

# ===== SETTINGS =====
MQTT_HOST = "localhost"
MQTT_PORT = 1883
EVENT_TOPICS = ["security/+/event", "security/+/status"]

DOOR_TO_MOTION_S = 30      # motion must follow door_open within this time
CHECK_TRIES = 3            # photos to try for finding a person after motion
CHECK_GAP_S = 2            # seconds between those tries
PHOTO_INTERVAL_S = 3       # photo every 3 s once all checks pass
ALERT_DURATION_S = 60      # how long to keep sending photos
CAM_INDEX = 0

BASE = pathlib.Path.home()
PHOTO_DIR = BASE / "photos"
LOG_FILE = BASE / "security" / "events.csv"


def load_env(path=BASE /"security"/ ".hub_env"):
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
MQTT_USER = os.environ.get("MQTT_USER", "hub")
MQTT_PASS = os.environ.get("MQTT_PASS", "")
TG_TOKEN = os.environ["TELEGRAM_TOKEN"]
TG_CHAT = os.environ["TELEGRAM_CHAT_ID"]

# ===== STATE =====
state_lock = threading.Lock()
log_lock = threading.Lock()
door_open_at = 0.0
door_node = ""
busy = False


def log_row(node, etype, action):
    with log_lock:
        new = not LOG_FILE.exists()
        with open(LOG_FILE, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "node", "type", "action"])
            w.writerow([datetime.datetime.now().isoformat(timespec="seconds"),
                        node, etype, action])


def say(msg):
    print(f"[{datetime.datetime.now():%H:%M:%S}] {msg}", flush=True)


def grab_frame(cap):
    for _ in range(5):          # drop stale buffered frames
        cap.grab()
    ok, frame = cap.read()
    return frame if ok else None


def save_frame(frame, tag):
    now = datetime.datetime.now()
    folder = PHOTO_DIR / now.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{now:%H%M%S}_{tag}.jpg"
    cv2.imwrite(str(path), frame)
    return path


def send_photo(path, caption):
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto"
    with open(path, "rb") as f:
        r = requests.post(url, data={"chat_id": TG_CHAT, "caption": caption},
                          files={"photo": f}, timeout=20)
    r.raise_for_status()


def run_sequence(d_node, m_node):
    """Runs in its own thread: YOLO check, then photo every 3 s."""
    global busy, door_open_at
    cap = None
    try:
        cap = cv2.VideoCapture(CAM_INDEX)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if not cap.isOpened():
            say("Camera could not be opened")
            log_row(m_node, "motion", "camera_error")
            return
        for _ in range(10):     # let exposure settle
            cap.read()

        # --- Check 3: is there a person? ---
        first_frame = None
        for attempt in range(1, CHECK_TRIES + 1):
            frame = grab_frame(cap)
            if frame is None:
                continue
            dets = detect_person(frame)
            say(f"YOLO check {attempt}/{CHECK_TRIES}: {len(dets)} person(s)")
            if dets:
                for x, y, w, h, c in dets:
                    cv2.rectangle(frame, (int(x), int(y)), (int(x + w), int(y + h)),
                                  (0, 255, 0), 2)
                first_frame = frame
                break
            time.sleep(CHECK_GAP_S)

        if first_frame is None:
            say("No person found, no alert")
            log_row(m_node, "motion", "no_person")
            return

        # --- All checks passed: photo every 3 s ---
        say("ALL CHECKS PASSED, sending photos")
        log_row(m_node, "motion", "alert_started")
        end = time.time() + ALERT_DURATION_S
        next_t = time.time()
        n = 0
        frame = first_frame
        while True:
            if frame is not None:
                n += 1
                path = save_frame(frame, f"{m_node}_alert")
                caption = (f"Probable entry\nDoor: {d_node}  Motion: {m_node}\n"
                           f"Photo {n} at {datetime.datetime.now():%Y-%m-%d %H:%M:%S}")
                try:
                    send_photo(path, caption)
                    say(f"Sent photo {n}: {path.name}")
                    log_row(m_node, "alert", f"sent_{n}")
                except Exception as e:
                    say(f"Telegram send failed: {e}")
                    log_row(m_node, "alert", "send_failed")
            next_t += PHOTO_INTERVAL_S
            if next_t >= end:
                break
            time.sleep(max(0, next_t - time.time()))
            frame = grab_frame(cap)
        say(f"Alert finished, {n} photos sent")
    except Exception as e:
        say(f"Sequence error: {e}")
    finally:
        if cap is not None:
            cap.release()
        with state_lock:
            busy = False
            door_open_at = 0.0       # need a fresh door_open for the next alert


def on_connect(client, userdata, flags, rc, *extra):
    code = rc if isinstance(rc, int) else getattr(rc, "value", rc)
    if code == 0:
        say("Connected to broker")
        for t in EVENT_TOPICS:
            client.subscribe(t, qos=1)
    else:
        say(f"Connection refused (code {code}), check MQTT_USER / MQTT_PASS")


def on_message(client, userdata, msg):
    global door_open_at, door_node, busy
    if msg.retain and msg.topic.endswith("/event"):
        return
    text = msg.payload.decode("utf-8", errors="replace")

    if msg.topic.endswith("/status"):
        node = msg.topic.split("/")[1]
        say(f"Status {node}: {text}")
        log_row(node, "status", text)
        return

    try:
        data = json.loads(text)
        node = data.get("node") or msg.topic.split("/")[1]
        etype = data.get("type", "")
    except (json.JSONDecodeError, AttributeError):
        say(f"Bad payload on {msg.topic}: {text}")
        return

    say(f"Event {node}: {etype}")
    log_row(node, etype, "received")

    if etype == "door_open":
        with state_lock:
            door_open_at = time.time()
            door_node = node
        say("Door open noted, waiting for motion")

    elif etype == "motion":
        with state_lock:
            recent = door_open_at and (time.time() - door_open_at) <= DOOR_TO_MOTION_S
            if not recent:
                say("Motion without a recent door_open, ignored")
                return
            if busy:
                return
            busy = True
            d_node = door_node
        say("Door open + motion, running person check")
        threading.Thread(target=run_sequence, args=(d_node, node), daemon=True).start()


if hasattr(mqtt, "CallbackAPIVersion"):
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
else:
    client = mqtt.Client()
client.username_pw_set(MQTT_USER, MQTT_PASS)
client.on_connect = on_connect
client.on_message = on_message
client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)

say("Hub running. Waiting for door_open then motion.")
try:
    client.loop_forever()
except KeyboardInterrupt:
    say("Stopped")
    client.disconnect()
