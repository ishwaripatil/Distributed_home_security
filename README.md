# Distributed Door-Entry Security System with Photo Alerts

An ESP32-S3 sensor node (door and motion) publish events over Wi-Fi using MQTT to a Raspberry Pi hub. The hub raises an alert only when a door-open event is followed by motion within 30 seconds and a YOLO person detector confirms a human in a USB-camera frame. It then sends a photo to a Telegram bot every 3 seconds and logs every event to a CSV file.

The system reports a probable entry. It does not identify the person.

## How it works

1. A node publishes a JSON event (`door_open`, `door_closed`, `motion`) to `security/<node>/event`.
2. The hub starts a 30 s window on `door_open`. A `motion` event inside the window qualifies.
3. The hub captures frames and runs the YOLO person check. No person means no alert.
4. If a person is found, the hub saves the photo, sends it to Telegram and repeats every 3 s.
5. Every event and action is appended to `events.csv`.
6. To avoid triggering unwanted alerts, a push button is used to arm and disarm the system.

Topics: `security/<node>/event` and `security/<node>/status` (retained, with `offline` as Last Will).


## Hardware

- 2 x Waveshare ESP32-S3 Mini
- MC-38 magnetic reed switch 
- Motion sensor: HC-SR501 
- Raspberry Pi 4 with a 5.1 V / 3 A supply
- USB camera 

Pins: motion sensor OUT on GPIO4, MC-38 on GPIO5 (internal pull-up, HIGH = open). [Confirm against your final wiring.]

## Setup on the Raspberry Pi

### 1. Install packages

```bash
sudo apt update
sudo apt install -y mosquitto mosquitto-clients python3-opencv python3-numpy
pip install --break-system-packages paho-mqtt onnxruntime requests
```

### 2. Configure the broker

`/etc/mosquitto/conf.d/hub.conf`:

```
listener 1883
allow_anonymous false
password_file /etc/mosquitto/passwd
acl_file /etc/mosquitto/acl
```

Create the users (you will be asked for each password):

```bash
sudo mosquitto_passwd -c /etc/mosquitto/passwd hub
sudo mosquitto_passwd /etc/mosquitto/passwd node1
sudo mosquitto_passwd /etc/mosquitto/passwd node2
```

`/etc/mosquitto/acl`:

```
user hub
topic readwrite security/#

user node1
topic write security/node1/#

user node2
topic write security/node2/#
```

```bash
sudo chown root:root /etc/mosquitto/passwd /etc/mosquitto/acl
sudo systemctl restart mosquitto
sudo systemctl enable mosquitto
```

### 3. Create the Telegram bot

1. In Telegram, message @BotFather, send `/newbot` and copy the token.
2. Send any message to your new bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and read your chat ID.

### 4. Add the secrets

`~/security/.hub_env`:

```
TELEGRAM_TOKEN=[your bot token]
TELEGRAM_CHAT_ID=[your chat id]
MQTT_USER=hub
MQTT_PASS=[hub password]
```

```bash
chmod 600 ~/security/.hub_env
```

### 5. Copy the model

Copy the model to the Pi:

```bash
scp yolov5su.onnx pi@<pi-ip>:~/security/
```

### 6. Check the camera and Telegram

```bash
v4l2-ctl --list-devices        # camera should be /dev/video0
python3 ~/security/photo_alert.py
```

A photo should arrive on your phone.

## Setup on the ESP32 nodes

Install the Arduino IDE with the ESP32 board package and the **PubSubClient** library. Select the ESP32-S3 board for your Waveshare Mini and set USB CDC on boot as needed.

In each sketch, set:

```cpp
const char* WIFI_SSID   = "[wifi name]";
const char* WIFI_PASS   = "[wifi password]";
const char* MQTT_BROKER = "[pi ip address]";   // use a fixed or reserved address
const int   MQTT_PORT   = 1883;
const char* NODE_NAME   = "[node1 or node2]";
const char* MQTT_USER   = "[node1 or node2]";
const char* MQTT_PASS   = "[node password]";
```

The Pi and the nodes must be on the same network (the Pi needs a stable address).

### Door node (MC-38)

```
[Placeholder: wiring photo or diagram. MC-38 wire A to GPIO5, wire B to GND.]
[Placeholder: paste or link door_node.ino here. Publishes door_open and door_closed to security/node1/event.]
```

### Motion node

```
[Placeholder: wiring photo or diagram. Sensor OUT to GPIO4, VCC to 5 V, GND shared.]
[Placeholder: paste or link motion_node.ino here. 45 s warm-up, then publishes motion to security/node2/event.]
```

### Message format

```
Topic:   security/node1/event
Payload: {"node":"node1","type":"door_open"}

Topic:   security/node1/status   (retained)
Payload: online   (offline is sent by the broker as the Last Will)
```

## Run

1. Start the broker (already running if enabled): `sudo systemctl status mosquitto`
2. Optional MQTT check: open a second terminal and run

   ```bash
   mosquitto_sub -h localhost -u hub -P '[hub password]' -t 'security/#' -v
   ```

3. Start the hub:

   ```bash
   cd ~/security
   python3 security_hub.py
   ```

4. Power the nodes. Wait 45 s for the motion sensor warm-up.
5. Open the door, then walk into the camera view within 30 s. Photos arrive on Telegram.

Check `events.csv` (columns: time, node, type, action) and `~/photos/<date>/` for the log and saved photos.


## Notes

- Never commit `.hub_env`, Wi-Fi passwords or the Telegram token. Revoke any token that has been shared in a chat or report.
- Run the hub on mains power. A power bank is fine for a demo only.
- To start the hub on boot, add a systemd service. [Placeholder: unit file.]
