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
CHECK_TRIES = 3            # YOLO checks after motion
CHECK_GAP_S = 1            # seconds between those checks
PHOTO_INTERVAL_S = 3       # photo every 3 s once all checks pass
ALERT_DURATION_S = 30      # how long to keep sending photos
CAM_INDEX = 0

BASE = pathlib.Path.home()
PHOTO_DIR = BASE / "photos"
LOG_FILE = BASE / "security" / "events.csv"


def load_env(path=BASE / "security" / ".hub_env"):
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
cam_timer = None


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


# ===== CAMERA =====
class Camera:
    """Opened when the door opens. A thread keeps the newest frame ready."""

    def __init__(self, index):
        self.index = index
        self.ctl = threading.Lock()        # protects start/stop
        self.lock = threading.Lock()       # protects self.frame
        self.cap = None
        self.thread = None
        self.running = False
        self.frame = None

    def start(self):
        with self.ctl:
            if self.running:
                return True
            cap = cv2.VideoCapture(self.index, cv2.CAP_V4L2)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not cap.isOpened():
                cap.release()
                return False
            self.cap = cap
            with self.lock:
                self.frame = None
            self.running = True
            self.thread = threading.Thread(target=self._loop, args=(cap,), daemon=True)
            self.thread.start()
            say("Camera opened")
            return True

    def _loop(self, cap):
        while self.running and self.cap is cap:
            ok, f = cap.read()
            if ok:
                with self.lock:
                    self.frame = f
            else:
                time.sleep(0.05)
        cap.release()

    def stop(self):
        with self.ctl:
            if not self.running:
                return
            self.running = False
            self.cap = None
            if self.thread is not None:
                self.thread.join(timeout=3)
            with self.lock:
                self.frame = None
            say("Camera closed")

    def latest(self):
        with self.lock:
            return None if self.frame is None else self.frame.copy()

    def wait_frame(self, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            f = self.latest()
            if f is not None:
                return f
            time.sleep(0.05)
        return None


cam = Camera(CAM_INDEX)


def camera_timeout():
    """No motion after door_open: release the camera."""
    with state_lock:
        if busy:
            return
    cam.stop()
    say("No motion in time, camera closed")


def arm_camera_timeout():
    global cam_timer
    if cam_timer is not None:
        cam_timer.cancel()
    cam_timer = threading.Timer(DOOR_TO_MOTION_S + 2, camera_timeout)
    cam_timer.daemon = True
    cam_timer.start()


# ===== PHOTOS / TELEGRAM =====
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


# ===== MAIN SEQUENCE (starts when motion arrives) =====
def run_sequence(d_node, m_node):
    """Runs in its own thread: YOLO check, then photo every 3 s."""
    global busy, door_open_at
    try:
        if not cam.start():                       # normally already open
            say("Camera could not be opened")
            log_row(m_node, "motion", "camera_error")
            return
        if cam.wait_frame() is None:
            say("Camera gave no frames")
            log_row(m_node, "motion", "camera_error")
            return

        # --- Check: is there a person? ---
        first_frame = None
        for attempt in range(1, CHECK_TRIES + 1):
            frame = cam.latest()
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
            if next_t >= end or time.time() >= end:
                break
            time.sleep(max(0, next_t - time.time()))
            frame = cam.latest()
        say(f"Alert finished, {n} photos sent")
    except Exception as e:
        say(f"Sequence error: {e}")
    finally:
        cam.stop()
        with state_lock:
            busy = False
            door_open_at = 0.0       # need a fresh door_open for the next alert


def trigger_motion(node):
    """Called when a motion event arrives (or door_open carries motion=true)."""
    global busy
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


# ===== MQTT =====
def on_connect(client, userdata, flags, rc, *extra):
    code = rc if isinstance(rc, int) else getattr(rc, "value", rc)
    if code == 0:
        say("Connected to broker")
        for t in EVENT_TOPICS:
            client.subscribe(t, qos=1)
    else:
        say(f"Connection refused (code {code}), check MQTT_USER / MQTT_PASS")


def on_message(client, userdata, msg):
    global door_open_at, door_node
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
            if busy:                       # alert already running
                return
            door_open_at = time.time()
            door_node = node
        say("Door open noted, opening camera")
        # open the camera now, in a thread so MQTT is not blocked
        threading.Thread(target=cam.start, daemon=True).start()
        arm_camera_timeout()
        if data.get("motion") is True:     # firmware merged a quick motion into door_open
            trigger_motion(node)

    elif etype == "motion":
        trigger_motion(node)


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
    cam.stop()
    client.disconnect()
