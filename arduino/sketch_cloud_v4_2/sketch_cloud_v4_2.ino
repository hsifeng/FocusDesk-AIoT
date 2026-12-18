
#include "secrets.h"
#include <Wire.h>
#include <EEPROM.h>
#include <ArduinoJson.h>
#include <time.h>
#include <IRremoteESP8266.h>
#include <IRrecv.h>
#include <IRutils.h>
#include <ESP8266WiFi.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClientSecureBearSSL.h>

// ==============================
// WiFi 與 ThingSpeak 設定
// ==============================

const char* ssid = WIFI_SSID;
const char* password = WIFI_PASSWORD;
const char* apiKey = THINGSPEAK_A_WRITE_KEY;

const unsigned long uploadInterval = 20000;
const char* readKeyB = THINGSPEAK_B_READ_KEY;
const unsigned long readInterval = 15000;
unsigned long lastReadB = 0;
unsigned long lastCloudEnd = 0;
const unsigned long cloudGap = 1500;
unsigned long lastSensorLog = 0;
unsigned long maxLoopGap = 0;
unsigned long lastLocalRun = 0;
int posture = -1;
bool postureReminder = false;
time_t postureTimestamp = 0;


// ==============================
// 腳位設定
// ==============================

#define ADDR 0x39
#define SOUND D0
#define IR_PIN D5
#define LED1 D6
#define LED2 D7
#define BUZZER D8
#define MQ135 A0

// 實際電氣驗證合格後才能啟用
const bool ENABLE_MQ135 = false;
const bool ENABLE_BUZZER = false; // Enable only after driver/load verified.
bool notifications = true;
unsigned long noticeStart = 0, soundGuard = 0;
unsigned int noticeLength = 0;
void notify(unsigned int count) {
    if (!notifications) return;
    noticeStart = millis(); noticeLength = count * 240;
    Serial.printf("Notification: %u beep(s)\n", count);
}
void cancelNotice() { noticeLength = 0; }
bool noticeActive() { return noticeLength && millis()-noticeStart < noticeLength; }


// ==============================
// 遙控器設定
// ==============================

#define KEY_CH 0xFF629D
#define KEY_1  0xFF30CF
#define KEY_2  0xFF18E7
#define KEY_3  0xFF7A85
#define KEY_4  0xFF10EF

// ==============================
// 感測器門檻
// ==============================

struct LightConfig { uint32_t magic, revision, calibrated; int baseline, onPct, offPct; };
LightConfig cfg = {0x4C563401, 0, 0, 0, 50, 70};
uint32_t pendingCal = 0;
bool calibrating = false;
unsigned long calStart = 0;
uint32_t calSum = 0, calCount = 0;
void saveLight() { EEPROM.put(0, cfg); if (!EEPROM.commit()) Serial.println("EEPROM save failed"); }
void beginCal(uint32_t token) { pendingCal=token; calibrating=true; calStart=millis(); calSum=calCount=0; }
void loadLight() {
    EEPROM.begin(128); LightConfig saved; EEPROM.get(0,saved);
    if (saved.magic==cfg.magic && saved.baseline>0 && saved.baseline<=65535 && saved.onPct>=10 && saved.offPct<=100 && saved.onPct<saved.offPct) cfg=saved;
    else beginCal(0);
}
void applyLight(JsonDocument& doc) {
    const char* r=doc["field8"] | ""; const char* c=doc["field7"] | "";
    uint32_t rev=strtoul(r,nullptr,10), token=strtoul(c,nullptr,10);
    int on=atoi(doc["field5"] | "0"), off=atoi(doc["field6"] | "0");
    if (!rev || rev<cfg.revision || token>rev || on<10 || off>100 || on>=off) return;
    if (rev>cfg.revision) { cfg.revision=rev; cfg.onPct=on; cfg.offPct=off; if(cfg.baseline>0) saveLight(); if(token<=cfg.calibrated) notify(1); }
    if (token>cfg.calibrated && (!calibrating || pendingCal!=token)) beginCal(token);
}

#define AIR_HIGH 200
#define AIR_LOW 160

// ==============================
// 全域變數
// ==============================

IRrecv irrecv(IR_PIN);
decode_results results;

bool systemOn = true;

bool led1State = false;
bool led2State = false;
bool buzzerState = false;

bool autoLED1 = true;
bool autoLED2 = true;
bool autoBuzzer = true;

bool triggered = false;
bool soundDetected = false;

unsigned long lastSound = 0;
unsigned long lastLight = 0;
unsigned long lastAir = 0;
unsigned long lastUpload = 0;
unsigned long lastWiFi = 0;

int light = -1;
int air = -1;

// ==============================
// WiFi 連線
// ==============================

void connectWiFi() {
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.begin(ssid, password);

    Serial.println("Connecting WiFi...");
}

void checkWiFi() {
    if (millis() - lastWiFi < 10000)
        return;

    lastWiFi = millis();

    if (WiFi.status() == WL_CONNECTED) {
        Serial.print("WiFi Connected, IP: ");
        Serial.println(WiFi.localIP());
    }
    else {
        Serial.println("WiFi Reconnecting...");
        WiFi.reconnect();
    }
}

// ==============================
// 光線感測器
// ==============================

void writeReg(byte reg, byte val) {
    Wire.beginTransmission(ADDR);
    Wire.write(0x80 | reg);
    Wire.write(val);
    Wire.endTransmission();
}

int readWord(byte reg) {
    Wire.beginTransmission(ADDR);
    Wire.write(0xA0 | reg);

    if (Wire.endTransmission(false) != 0)
        return -1;

    Wire.requestFrom(ADDR, 2);

    if (Wire.available() < 2)
        return -1;

    int low = Wire.read();
    int high = Wire.read();

    return low + high * 256;
}

void initLight() {
    writeReg(0x00, 0x00);
    writeReg(0x01, 0xDB);
    writeReg(0x0F, 0x00);
    writeReg(0x00, 0x01);

    delay(10);

    writeReg(0x00, 0x03);

    delay(200);
}

void checkLight() {
    if (millis() - lastLight < 100)
        return;

    lastLight = millis();

    light = readWord(0x14);

    if (light < 0) {
        Serial.println("Light Sensor Error");
        return;
    }

    

    if (calibrating) {
        calSum += light; ++calCount;
        if (millis()-calStart>=3000 && calCount>=10) {
            int mean=calSum/calCount;
            if (mean>0) { cfg.baseline=mean; cfg.calibrated=pendingCal; calibrating=false; saveLight(); if(systemOn) notify(2); Serial.printf("Light baseline: %d\n",mean); }
            else beginCal(pendingCal);
        }
        return;
    }
    if (!systemOn || !autoLED1 || cfg.baseline<=0) return;
    if (light*100L <= cfg.baseline*long(cfg.onPct)) led1State=true;
    else if (light*100L >= cfg.baseline*long(cfg.offPct)) led1State=false;
}

// ==============================
// 聲音感測器
// ==============================

void checkSound() {
    if (noticeActive() || (soundGuard && millis()-soundGuard < 500)) { triggered=true; lastSound=millis(); return; }
    int sound = digitalRead(SOUND);

    if (sound == LOW) {
        lastSound = millis();

        if (!triggered) {
            triggered = true;

            if (!(ENABLE_BUZZER && systemOn && buzzerState)) {
                soundDetected = true;

                Serial.println("Sound Detected");

                if (systemOn && autoLED2) {
                    led2State = !led2State;

                    Serial.println(
                        led2State ? "LED2 ON" : "LED2 OFF"
                    );
                }
            }
        }
    }

    if (triggered && millis() - lastSound >= 500)
        triggered = false;
}

// ==============================
// MQ-135 空氣感測器
// ==============================

void checkAir() {
    if (!ENABLE_MQ135)
        return;

    if (millis() - lastAir < 1000)
        return;

    lastAir = millis();

    air = analogRead(MQ135);

    

    if (!systemOn || !autoBuzzer)
        return;

    if (air > AIR_HIGH)
        buzzerState = true;
    else if (air < AIR_LOW)
        buzzerState = false;
}

// ==============================
// 紅外線遙控器
// ==============================

void checkIR() {
    if (!irrecv.decode(&results))
        return;

    if (results.decode_type == NEC &&
        results.bits == 32 &&
        !results.repeat) {

        uint64_t key = results.value;

        Serial.print("IR: 0x");
        Serial.println((uint32_t)key, HEX);

        if (key == KEY_CH) {
            systemOn = !systemOn;

            if (!systemOn) {
                led1State = false;
                led2State = false;
                buzzerState = false;
                cancelNotice();
            }

            Serial.println(
                systemOn ? "System ON" : "System OFF"
            );
        }
        else if (systemOn) {
            switch (key) {

                case KEY_1:
                    autoLED1 = false;
                    led1State = !led1State;
                    break;

                case KEY_2:
                    autoLED2 = false;
                    led2State = !led2State;
                    break;

                case KEY_3:
                    notifications = !notifications;
                    cancelNotice();
                    if (notifications) notify(1);
                    Serial.println(notifications ? "Notifications ON" : "Notifications OFF");
                    break;

                case KEY_4:
                    autoLED1 = true;
                    autoLED2 = true;
                    autoBuzzer = true;
                    buzzerState = false;

                    Serial.println("Auto Mode");
                    break;
            }
        }
    }

    irrecv.resume();
}

// ==============================
// 更新輸出
// ==============================

void updateOutput() {
    digitalWrite(LED1, systemOn && led1State);
    digitalWrite(LED2, systemOn && led2State);

    if (!systemOn || !notifications) cancelNotice();
    bool pulse = noticeActive() && (millis()-noticeStart)%240 < 90;
    if (pulse) soundGuard = millis();
    if (ENABLE_BUZZER) digitalWrite(BUZZER, pulse);
    buzzerState = ENABLE_BUZZER && pulse;
}

// ==============================
// ThingSpeak 上傳
// ==============================

// Parse ThingSpeak UTC timestamp without relying on local timezone.
time_t parseUtc(const char* value) {
    if (!value) return 0;
    int y, m, d, h, n, sec;
    if (sscanf(value, "%d-%d-%dT%d:%d:%dZ", &y, &m, &d, &h, &n, &sec) != 6) return 0;
    if (y < 2020 || m < 1 || m > 12 || d < 1 || d > 31 || h < 0 || h > 23 || n < 0 || n > 59 || sec < 0 || sec > 59) return 0;
    struct tm t = {};
    t.tm_year = y - 1900; t.tm_mon = m - 1; t.tm_mday = d;
    t.tm_hour = h; t.tm_min = n; t.tm_sec = sec;
    return mktime(&t); // configTime uses UTC below
}

void checkPostureCloud(bool allowRead) {
    time_t now = time(nullptr);
    if (WiFi.status() != WL_CONNECTED || now < 1700000000 ||
        postureTimestamp == 0 || now < postureTimestamp || now - postureTimestamp > 45) {
        posture = -1;
    }
    if (allowRead && WiFi.status() == WL_CONNECTED && millis() - lastReadB >= readInterval) {
        lastReadB = millis();
        posture = -1;
        BearSSL::WiFiClientSecure client;
        client.setInsecure(); // Demo only: certificate not verified
        HTTPClient http;
        String url = String("https://api.thingspeak.com/channels/") + THINGSPEAK_B_CHANNEL_ID + "/feeds/last.json?api_key=";
        url += readKeyB;
        if (http.begin(client, url)) {
            http.setTimeout(2000);
            if (http.GET() == 200) {
                StaticJsonDocument<2048> doc;
                if (!deserializeJson(doc, http.getString())) {
                    const char* status = doc["field1"] | "";
                    const char* active = doc["field4"] | "";
                    postureTimestamp = parseUtc(doc["created_at"] | "");
                    now = time(nullptr);
                    if (now >= 1700000000 && postureTimestamp > 0 && now >= postureTimestamp && now - postureTimestamp <= 45) {
                        applyLight(doc);
                        if (strcmp(active, "0") == 0) posture = 3;
                        else if (strcmp(active, "1") == 0 && strlen(status) == 1 && status[0] >= '0' && status[0] <= '2') posture = status[0] - '0';
                    }
                }
            }
            http.end();
        }
        lastCloudEnd = millis();
        Serial.print("IOT B Posture: "); Serial.println(posture);
    }
    bool next = systemOn && posture == 1;
    if (next != postureReminder) {
        postureReminder = next;
        Serial.println(next ? "Phone Reminder ON" : "Phone Reminder OFF");
        if (next) notify(2);
        else cancelNotice();
    }
}

void uploadThingSpeak() {
    if (millis() - lastUpload < uploadInterval)
        return;

    if (WiFi.status() != WL_CONNECTED)
        return;

    lastUpload = millis();

    BearSSL::WiFiClientSecure client;
    HTTPClient http;

    // 專題初步測試：暫不驗證伺服器憑證
    client.setInsecure();

    String url = "https://api.thingspeak.com/update";

    url += "?api_key=";
    url += apiKey;

    if (light >= 0) {
        url += "&field1=";
        url += String(light);
    }

    if (ENABLE_MQ135 && air >= 0) {
        url += "&field2=";
        url += String(air);
    }

    url += "&field3=";
    url += String((int)soundDetected);

    url += "&field4=";
    url += String((int)(systemOn && led1State));

    url += "&field5=";
    url += String((int)(systemOn && led2State));

    url += "&field6=";
    url += String((int)(ENABLE_BUZZER && systemOn && buzzerState));

    url += "&field7=";
    url += String(posture);

    url += "&field8=";
    url += String((int)systemOn);

    Serial.println("====================");
    Serial.println("Uploading ThingSpeak...");

    url += "&status=L4_" + String(cfg.revision) + "_" + String(cfg.calibrated) + "_" + String(cfg.baseline) + "_" + String(cfg.onPct) + "_" + String(cfg.offPct) + "_" + String(int(calibrating));
    if (!http.begin(client, url)) {
        Serial.println("HTTP Begin Failed");
        lastCloudEnd = millis();
        return;
    }

    http.setTimeout(2000);

    int httpCode = http.GET();

    if (httpCode == 200) {
        String response = http.getString();

        if (response.toInt() > 0) {
            Serial.println("Upload Success");

            Serial.print("Entry ID: ");
            Serial.println(response);

            soundDetected = false;
        }
        else {
            Serial.println("Upload Rejected");
        }
    }
    else {
        Serial.print("Upload Failed: ");
        Serial.println(httpCode);
    }

    http.end();
    lastCloudEnd = millis();

    Serial.println("====================");
}

// ==============================
// Setup
// ==============================

void setup() {
    Serial.begin(115200);

    pinMode(SOUND, INPUT);

    pinMode(LED1, OUTPUT);
    pinMode(LED2, OUTPUT);

    digitalWrite(LED1, LOW);
    digitalWrite(LED2, LOW);

    if (ENABLE_BUZZER) {
        pinMode(BUZZER, OUTPUT);
        digitalWrite(BUZZER, LOW);
    }

    Wire.begin(D2, D1);
    Wire.setClock(100000);

    initLight();
    loadLight();

    irrecv.enableIRIn();

    connectWiFi();
    configTime(0, 0, "pool.ntp.org", "time.nist.gov");

    Serial.println("====================");
    Serial.println("Smart Home System");
    Serial.println("System Ready");
    notify(1);
    Serial.println("====================");
}

// ==============================
// Loop
// ==============================

void serviceLocal() {
    unsigned long now = millis();
    if (lastLocalRun) {
        unsigned long gap = now - lastLocalRun;
        if (gap > maxLoopGap) maxLoopGap = gap;
    }
    lastLocalRun = now;
    checkIR();
    checkLight();
    checkSound();
    checkAir();
    updateOutput();
}

void loop() {
    serviceLocal();

    checkWiFi();
    checkPostureCloud(false); // always check freshness
    if (millis() - lastSensorLog >= 5000) {
        lastSensorLog = millis();
        Serial.printf("Light: %d, MQ135 Raw: %d, Max local gap: %lu ms\n", light, air, maxLoopGap);
        maxLoopGap = 0;
    }
    serviceLocal();
    if (!noticeActive() && WiFi.status() == WL_CONNECTED && millis() - lastCloudEnd >= cloudGap) {
        unsigned long cloudStart = millis();
        bool didCloud = false;
        if (millis() - lastUpload >= uploadInterval) {
            didCloud = true;
            uploadThingSpeak();
        } else if (millis() - lastReadB >= readInterval) {
            didCloud = true;
            checkPostureCloud(true);
        }
        serviceLocal();
        if (didCloud) Serial.printf("Cloud duration: %lu ms\n", millis() - cloudStart);
    }
    serviceLocal();
    checkPostureCloud(false);
    updateOutput();

    yield();
}
