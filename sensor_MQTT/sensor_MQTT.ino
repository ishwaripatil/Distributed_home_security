#include <WiFi.h>
#include <PubSubClient.h>

// ===== SETTINGS: change these =====
//const char* WIFI_SSID = "I_iphone";
//const char* WIFI_PASS = "kpit12345";
const char* WIFI_SSID = "Sandra";
const char* WIFI_PASS = "qwertyuiop";

const char* MQTT_HOST = "172.20.10.3";   // Pi's IP from: hostname -I
const uint16_t MQTT_PORT = 1883;
const char* NODE = "node1";              // node name used in topics

const char* MQTT_USER = "node1";
const char* MQTT_PASS = "123456";

// ===== PINS =====
const int PIR_PIN = 4;
const int MAGNET_PIN = 5;
const int ARM_PIN = 20;                   // toggle switch: closed to GND = armed

// ===== TIMING =====
const unsigned long DEBOUNCE_MS = 50;
const unsigned long PIR_WARMUP_MS = 45000;
const unsigned long HEARTBEAT_MS = 60000;
const unsigned long RETRY_MS = 5000;
const unsigned long DOOR_MOTION_WINDOW_MS = 3000;

// ===== TOPICS =====
char eventTopic[64];
char statusTopic[64];
char armTopic[64];

// ===== STATE =====
volatile bool pirIrq = false;
volatile bool magnetIrq = false;

bool armed = false;
int armReading = HIGH;
int armStable = HIGH;
unsigned long armChangedAt = 0;

bool pirStable = false;
int magnetStable = HIGH;
bool pirPending = false, magnetPending = false;
unsigned long pirPendingAt = 0, magnetPendingAt = 0;
unsigned long bootAt = 0, lastRetry = 0, lastHeartbeat = 0;

bool doorWindowOpen = false;
bool motionInWindow = false;
unsigned long doorOpenAt = 0;

WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

void IRAM_ATTR onPirChange() { pirIrq = true; }
void IRAM_ATTR onMagnetChange() { magnetIrq = true; }

void publishPayload(const char* payload) {
  if (!armed) {
    Serial.printf("Disarmed, not sent: %s\n", payload);
    return;
  }
  if (!mqtt.connected()) {
    Serial.printf("MQTT down, dropped %s\n", payload);
    return;
  }
  bool ok = mqtt.publish(eventTopic, payload);
  Serial.printf("Sent %s: %s\n", ok ? "OK" : "FAIL", payload);
}

void publishEvent(const char* type) {
  char payload[96];
  snprintf(payload, sizeof(payload), "{\"node\":\"%s\",\"type\":\"%s\"}", NODE, type);
  publishPayload(payload);
}

void flushDoorOpen() {
  if (!doorWindowOpen) return;
  doorWindowOpen = false;
  char payload[112];
  snprintf(payload, sizeof(payload),
           "{\"node\":\"%s\",\"type\":\"door_open\",\"motion\":%s}",
           NODE, motionInWindow ? "true" : "false");
  publishPayload(payload);
}

void publishArmState() {
  const char* s = armed ? "armed" : "disarmed";
  if (mqtt.connected()) mqtt.publish(armTopic, s, true);
  Serial.printf("System %s\n", s);
}

void handleArmSwitch() {
  int reading = digitalRead(ARM_PIN);
  if (reading != armReading) {
    armReading = reading;
    armChangedAt = millis();
  }
  if (millis() - armChangedAt >= DEBOUNCE_MS && armReading != armStable) {
    armStable = armReading;
    armed = (armStable == LOW);
    publishArmState();
    if (!armed) {
      doorWindowOpen = false;     // drop any pending door_open when disarmed
    }
  }
}

void handleSensors() {
  // PIR: debounce, then act on a rising edge (after warm-up)
  if (pirIrq) {
    pirIrq = false;
    pirPending = true;
    pirPendingAt = millis();
  }
  if (pirPending && millis() - pirPendingAt >= DEBOUNCE_MS) {
    pirPending = false;
    bool now = digitalRead(PIR_PIN) == HIGH;
    if (now != pirStable) {
      pirStable = now;
      if (now && millis() - bootAt >= PIR_WARMUP_MS) {
        if (doorWindowOpen) {
          motionInWindow = true;
        } else {
          publishEvent("motion");
        }
      }
    }
  }

  // Door (reed switch): debounce, then act on every change
  if (magnetIrq) {
    magnetIrq = false;
    magnetPending = true;
    magnetPendingAt = millis();
  }
  if (magnetPending && millis() - magnetPendingAt >= DEBOUNCE_MS) {
    magnetPending = false;
    int now = digitalRead(MAGNET_PIN);
    if (now != magnetStable) {
      magnetStable = now;
      if (now == HIGH) {
        doorWindowOpen = true;
        motionInWindow = false;
        doorOpenAt = millis();
      } else {
        flushDoorOpen();
        publishEvent("door_closed");
      }
    }
  }

  if (doorWindowOpen && millis() - doorOpenAt >= DOOR_MOTION_WINDOW_MS) {
    flushDoorOpen();
  }
}

void connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED) {
    delay(2000);
    Serial.printf("status %d after %lu s\n", WiFi.status(), (millis() - start) / 1000);
    if (millis() - start > 30000) {
      WiFi.disconnect();
      delay(1000);
      WiFi.begin(WIFI_SSID, WIFI_PASS);
      start = millis();
    }
  }
  Serial.printf("\nWiFi connected, ESP IP %s\n", WiFi.localIP().toString().c_str());
}

bool connectMqtt() {
  String clientId = String("esp-") + NODE;
  bool ok = mqtt.connect(clientId.c_str(), MQTT_USER, MQTT_PASS, statusTopic, 1, true, "offline");
  if (ok) {
    mqtt.publish(statusTopic, "online", true);
    publishArmState();
    lastHeartbeat = millis();
    Serial.println("MQTT connected");
  } else {
    Serial.printf("MQTT failed, state %d\n", mqtt.state());
  }
  return ok;
}

void setup() {
  Serial.begin(115200);
  delay(1000);

  snprintf(eventTopic, sizeof(eventTopic), "security/%s/event", NODE);
  snprintf(statusTopic, sizeof(statusTopic), "security/%s/status", NODE);
  snprintf(armTopic, sizeof(armTopic), "security/%s/armed", NODE);

  pinMode(PIR_PIN, INPUT);
  pinMode(MAGNET_PIN, INPUT_PULLUP);
  pinMode(ARM_PIN, INPUT_PULLUP);

  pirStable = digitalRead(PIR_PIN) == HIGH;
  magnetStable = digitalRead(MAGNET_PIN);
  armReading = armStable = digitalRead(ARM_PIN);
  armed = (armStable == LOW);

  attachInterrupt(digitalPinToInterrupt(PIR_PIN), onPirChange, CHANGE);
  attachInterrupt(digitalPinToInterrupt(MAGNET_PIN), onMagnetChange, CHANGE);

  bootAt = millis();
  connectWiFi();
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  connectMqtt();
  Serial.println("Node ready. PIR warming up for 45 s.");
}

void loop() {
  mqtt.loop();
  handleArmSwitch();

  if (WiFi.status() != WL_CONNECTED) {
    if (millis() - lastRetry >= RETRY_MS) {
      lastRetry = millis();
      Serial.println("WiFi down, reconnecting");
      WiFi.reconnect();
    }
  } else if (!mqtt.connected()) {
    if (millis() - lastRetry >= RETRY_MS) {
      lastRetry = millis();
      connectMqtt();
    }
  } else if (millis() - lastHeartbeat >= HEARTBEAT_MS) {
    lastHeartbeat = millis();
    mqtt.publish(statusTopic, "online", true);
  }

  handleSensors();
}