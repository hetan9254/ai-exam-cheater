// ESP32 invigilator pager: silent alert on new flags, button pauses/resumes flagging.
// Wiring: button GPIO14 -> GND. Vibration motor on GPIO4 THROUGH a transistor + diode
// (never straight from the pin). Onboard LED GPIO2: on = monitoring.
#include <WiFi.h>
#include <HTTPClient.h>

const char* WIFI_SSID = "your-wifi";
const char* WIFI_PASS = "your-password";
const char* SERVER = "http://192.168.1.10:5000";  // computer running app.py
const char* TOKEN = "same-as-DEVICE_TOKEN";

const int BUTTON = 14, MOTOR = 4, LED = 2;
int lastPending = -1;
unsigned long lastPoll = 0;
bool wasDown = false;

void setup() {
  pinMode(BUTTON, INPUT_PULLUP);
  pinMode(MOTOR, OUTPUT);
  pinMode(LED, OUTPUT);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
}

// Server replies "monitoring,pending", for example "1,3".
void call(const char* path, bool post) {
  if (WiFi.status() != WL_CONNECTED) { digitalWrite(LED, millis() / 200 % 2); return; }
  HTTPClient http;
  http.setTimeout(2000);
  http.begin(String(SERVER) + path);
  http.addHeader("X-Device-Token", TOKEN);
  http.addHeader("Content-Type", "application/json");
  int code = post ? http.POST("{}") : http.GET();
  if (code == 200) {
    String body = http.getString();
    int pending = body.substring(body.indexOf(',') + 1).toInt();
    digitalWrite(LED, body.startsWith("1"));
    if (lastPending >= 0 && pending > lastPending) {
      digitalWrite(MOTOR, HIGH); delay(300); digitalWrite(MOTOR, LOW);
    }
    lastPending = pending;
  } else {
    digitalWrite(LED, millis() / 200 % 2);  // blinking = cannot reach server
  }
  http.end();
}

void loop() {
  bool down = digitalRead(BUTTON) == LOW;
  if (down && !wasDown) call("/api/device/toggle", true);
  wasDown = down;
  if (millis() - lastPoll > 2000) { lastPoll = millis(); call("/api/device/state", false); }
  delay(30);
}
