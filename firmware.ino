
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <LittleFS.h>
#include <ArduinoJson.h>
#include <SPI.h>
#include <GxEPD2_BW.h>
#include <U8g2_for_Adafruit_GFX.h>
#include <esp_sleep.h>
#include <esp_system.h>
#include <vector>
#include <WebServer.h>
#include <DNSServer.h>

// ==========================================
// DAILYWISDOM CONFIGURATION
// ==========================================

const char* ARCHIVE_FILE = "/quotes_archive.json";
const char* TEMP_FILE = "/quotes_archive.tmp";
const char* BACKUP_FILE = "/quotes_archive.bak";
const char* STATE_FILE = "/quote_index.txt";
const char* INITIAL_UPDATE_FILE = "/initial_update_done.txt";

const char* ADVICE_ARCHIVE_FILE = "/advices_archive.json";
const char* ADVICE_BACKUP_FILE = "/advices_archive.bak";
const char* ADVICE_INDEX_FILE = "/advice_index.txt";
const char* ADVICE_MODE_FILE = "/advice_mode.txt";

const char* ARCHIVE_URL =
  "https://dailywisdom-dwov.onrender.com/api/quotes/archive";
const int EXPECTED_QUOTES = 720;
const int EXPECTED_ADVICES = 720;

// ==========================================
// WEB SERVER / ACCESS POINT
// ==========================================

WebServer server(80);
DNSServer dnsServer;

const byte DNS_PORT = 53;
const IPAddress AP_IP(192, 168, 4, 1);
const IPAddress AP_SUBNET(255, 255, 255, 0);

const char* AP_SSID = "DailyWisdom";
const char* AP_PASSWORD = nullptr;

bool validateArchive(const char* filename);
bool replaceArchive();
void enterDeepSleep(uint32_t sleepSeconds = 0);
bool validateAdviceArchive(const char* filename);
bool replaceAdviceArchive();
bool saveAdviceIndex(uint16_t index);
void fadeLED();

void handleRoot();
void handleUpload();
void handleUploadComplete();
void startAccessPoint();
void startWebServer();
bool saveIndexValue(uint16_t index);
bool refreshDisplayPending = false;
bool adviceArchiveInstalledPendingSleep = false;
bool adviceMode = false;
uint16_t adviceIndex = 0;

// Файл и состояние текущей загрузки
File uploadFile;
bool uploadFailed = false;
size_t uploadBytes = 0;

#define EPD_CS    7
#define EPD_BUSY  10
#define EPD_RST   3
#define EPD_DC    2
#define EPD_SCK   4
#define EPD_MOSI  6

#define LED_PIN 5

const int LED_MAX_BRIGHTNESS = 255;
const int LED_FADE_STEP = 5;
const int LED_FADE_DELAY = 15;

#define uS_TO_S_FACTOR 1000000ULL

const uint32_t MIN_SLEEP_HOURS = 1;
const uint32_t MAX_SLEEP_HOURS = 5;

// ==========================================
// DISPLAY
// ==========================================

GxEPD2_BW<GxEPD2_154_D67, GxEPD2_154_D67::HEIGHT> display(
  GxEPD2_154_D67(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY)
);

U8G2_FOR_ADAFRUIT_GFX u8g2;

// ==========================================
// RTC MEMORY
// ==========================================

RTC_DATA_ATTR uint32_t rtcMagic = 0;
RTC_DATA_ATTR uint16_t quoteIndex = 0;
RTC_DATA_ATTR int8_t lastMoodIndex = -1;

const uint32_t RTC_MAGIC_VALUE = 0xDA117157;

// ==========================================
// MOOD COLLECTION
// ==========================================


static const unsigned char PROGMEM image_paint_1_bits[] = {
  0x80,0x7f,0xe0,0x80,0x40,0x00,0x80,0x40,0x00,
  0x80,0x40,0x00,0x80,0x40,0x00,0x80,0x40,0x00,
  0x80,0x40,0x00,0x80,0x40,0x00,0x80,0x40,0x00,
  0xff,0xff,0xe0,0x00,0x40,0x20,0x00,0x40,0x20,
  0x00,0x40,0x20,0x00,0x40,0x20,0x00,0x40,0x20,
  0x00,0x40,0x20,0x00,0x40,0x20,0xff,0xc0,0x20
};


const char* moods[] = {
  "(^_^)",
  "(o_o)",
  "(>_<)",
  "(^o^)",
  "(T_T)",
  "(._.)",
  "(-_-)",
  "(^.^)",
  "(*_*)",
  "(>w<)",
  "(^_^)/",
  "(o_O)",
  "(UwU)",
  "(x_x)",
  "(^3^)",
  "(0_0)",
  "(;_;)",
  "(^▽^)",
  "(¬_¬)",
  "(^-^)",
  "(SECRET)" // Секретный смайлик
};

const int NORMAL_MOOD_COUNT = 20;
const int SECRET_MOOD_INDEX = NORMAL_MOOD_COUNT;
const int MOOD_COUNT =
  sizeof(moods) / sizeof(moods[0]);

const uint8_t moodWeights[NORMAL_MOOD_COUNT] = {
  10, 8, 5, 7, 4, 5, 6, 7, 4, 5,
  3, 4, 6, 2, 4, 2, 3, 4, 2, 3
};

// Шанс секретного смайлика: 1 к 200 (0,5%).
const uint16_t SECRET_MOOD_CHANCE = 6720;


int getRandomMood() {
  // Секретный смайлик: шанс 0.01488%.
  if (
    lastMoodIndex != SECRET_MOOD_INDEX &&
    random(SECRET_MOOD_CHANCE) == 0
  ) {
    lastMoodIndex = SECRET_MOOD_INDEX;
    Serial.println("SECRET MOOD UNLOCKED!");
    return SECRET_MOOD_INDEX;
  }

  uint16_t totalWeight = 0;

  for (int i = 0; i < NORMAL_MOOD_COUNT; i++) {
    if (i != lastMoodIndex) {
      totalWeight += moodWeights[i];
    }
  }

  uint16_t pick = random(totalWeight);

  for (int i = 0; i < NORMAL_MOOD_COUNT; i++) {
    if (i == lastMoodIndex) continue;

    if (pick < moodWeights[i]) {
      lastMoodIndex = i;
      return i;
    }

    pick -= moodWeights[i];
  }

  lastMoodIndex = 0;
  return 0;
}




void startAccessPoint() {

  Serial.println();
  Serial.println("=== STARTING DAILYWISDOM AP ===");

  WiFi.disconnect(true, true);
  delay(1000);

  WiFi.mode(WIFI_AP);
  WiFi.setSleep(false);

  // Устанавливаем максимальную мощность Wi-Fi-передатчика.
  WiFi.setTxPower(WIFI_POWER_19_5dBm);

  delay(1000);

  Serial.printf("WiFi mode: %d\n", WiFi.getMode());

  bool configOK = WiFi.softAPConfig(
    AP_IP,
    AP_IP,
    AP_SUBNET
  );

  Serial.printf(
    "AP config: %s\n",
    configOK ? "OK" : "FAILED"
  );

  // Канал 1, открытая сеть, до 4 подключений.
  bool apOK = WiFi.softAP(
    AP_SSID,
    AP_PASSWORD,
    6,
    0,
    4
  );

  Serial.printf(
    "AP start: %s\n",
    apOK ? "OK" : "FAILED"
  );

  delay(1000);

  Serial.print("SSID: ");
  Serial.println(WiFi.softAPSSID());

  Serial.print("IP: ");
  Serial.println(WiFi.softAPIP());

  Serial.print("MAC: ");
  Serial.println(WiFi.softAPmacAddress());

  Serial.println("=== AP STARTUP COMPLETE ===");

  dnsServer.start(DNS_PORT, "*", AP_IP);

  Serial.println("Captive Portal DNS started!");
}


void handleRoot() {

  Serial.println();
  Serial.println("================================");
  Serial.println("[HTTP] ROOT PAGE REQUEST");
  Serial.print("Client IP: ");
  Serial.println(server.client().remoteIP());
  Serial.println("================================");

  String html = R"rawliteral(
<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>DailyWisdom</title>
</head>
<body>
  <h1>DailyWisdom (^_^)</h1>
  <p>Пора пополнить запас советов!</p>

  <button id="loadButton" onclick="loadAdvices()">
    Загрузить советы
  </button>

  <p id="status">Готов к загрузке!</p>

  <script>
async function loadAdvices() {

  let currentStep = "Начало загрузки";

  const button = document.getElementById("loadButton");
  const status = document.getElementById("status");

  button.disabled = true;

  try {

    // ЭТАП 1: Скачивание с Render
    currentStep = "Скачивание архива советов с Render";

    status.textContent = "Скачиваю советы с сервера...";

    const response = await fetch(
      "https://dailywisdom-dwov.onrender.com/api/advice/archive",
      { cache: "no-store" }
    );

    if (!response.ok) {
      throw new Error("HTTP " + response.status);
    }

    const batchId = response.headers.get("X-Advice-Batch-ID");

    if (!batchId || !/^\d+$/.test(batchId)) {
      throw new Error("Сервер не передал корректный ID партии советов");
    }

    const archive = await response.blob();

    if (archive.size === 0) {
      throw new Error("Сервер вернул пустой архив");
    }

    // ЭТАП 2: Подготовка архива
    currentStep = "Подготовка архива";

    status.textContent =
      "Получено " + archive.size + " байт. Готовлю передачу...";

    const formData = new FormData();

    formData.append(
      "archive",
      archive,
      "advices_archive.json"
    );

    // ЭТАП 3: Передача на ESP32
    currentStep = "Передача архива на ESP32";

    status.textContent = "Передаю архив устройству...";

    const uploadResponse = await fetch("/upload", {
      method: "POST",
      body: formData
    });

    const result = await uploadResponse.text();

    if (!uploadResponse.ok) {
      throw new Error(result);
    }

    // ЭТАП 4: Подтверждаем серверу, что ESP32 приняла архив.
    currentStep = "Подтверждение получения архива серверу";
    status.textContent = "Архив установлен! Подтверждаю получение...";

    const confirmResponse = await fetch(
      "https://dailywisdom-dwov.onrender.com/api/advice/confirm",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ batch_id: Number(batchId) })
      }
    );

    const confirmation = await confirmResponse.json();

    if (!confirmResponse.ok || confirmation.status !== "ok") {
      throw new Error(
        "ESP32 уже сохранила архив, но сервер не подтвердил партию: " +
        (confirmation.message || confirmResponse.status)
      );
    }

    // УСПЕХ
    status.textContent =
      "Готово! Партия " + batchId + " загружена. " +
      "Сервер начал собирать следующую! (^▽^)";

  } catch (error) {

    console.error("DailyWisdom error:", error);

    status.textContent =
      "Ошибка на этапе: " + currentStep +
      ". Подробности: " + error.message;

    button.disabled = false;
  }
}
</script>
</body>
</html>
)rawliteral";

  server.sendHeader(
    "Cache-Control",
    "no-store, no-cache, must-revalidate"
  );

  server.sendHeader("Pragma", "no-cache");
  server.sendHeader("Expires", "-1");

  server.send(
    200,
    "text/html; charset=utf-8",
    html
  );

  Serial.println("[HTTP] HTML page sent");
}

void handleUpload() {

  HTTPUpload& upload = server.upload();

  switch (upload.status) {

    case UPLOAD_FILE_START: {

      Serial.println();
      Serial.println("[UPLOAD] Starting upload");

      Serial.print("Filename: ");
      Serial.println(upload.filename);

      uploadFailed = false;
      uploadBytes = 0;

      if (uploadFile) {
        uploadFile.close();
      }

      LittleFS.remove(TEMP_FILE);

      uploadFile = LittleFS.open(TEMP_FILE, "w");

      if (!uploadFile) {

        Serial.println("[UPLOAD] Cannot create temporary file!");

        uploadFailed = true;
      }

      break;
    }

    case UPLOAD_FILE_WRITE: {

      if (uploadFailed || !uploadFile) {
        break;
      }

      size_t written = uploadFile.write(
        upload.buf,
        upload.currentSize
      );

      if (written != upload.currentSize) {

        Serial.println("[UPLOAD] Write error!");

        uploadFailed = true;

        uploadFile.close();

        break;
      }

      uploadBytes += written;

      Serial.printf(
        "[UPLOAD] Received: %u bytes\n",
        (unsigned int)uploadBytes
      );

      break;
    }

    case UPLOAD_FILE_END: {

      Serial.println("[UPLOAD] Upload finished");

      if (uploadFile) {

        uploadFile.flush();
        uploadFile.close();
      }

      Serial.printf(
        "[UPLOAD] Total bytes: %u\n",
        (unsigned int)uploadBytes
      );

      break;
    }

    case UPLOAD_FILE_ABORTED: {

      Serial.println("[UPLOAD] Upload aborted!");

      uploadFailed = true;

      if (uploadFile) {
        uploadFile.close();
      }

      LittleFS.remove(TEMP_FILE);

      break;
    }

    default:
      break;
  }
}

void handleUploadComplete() {

  Serial.println();
  Serial.println("================================");
  Serial.println("[UPLOAD] CHECKING ADVICE ARCHIVE");
  Serial.println("================================");

  if (uploadFile) uploadFile.close();

  if (uploadFailed) {
    LittleFS.remove(TEMP_FILE);
    server.send(500, "text/plain; charset=utf-8", "Upload failed while writing the file!");
    return;
  }

  if (uploadBytes == 0 || !LittleFS.exists(TEMP_FILE)) {
    server.send(400, "text/plain; charset=utf-8", "Uploaded archive not found!");
    return;
  }

  if (!validateAdviceArchive(TEMP_FILE)) {
    Serial.println("[UPLOAD] Invalid advice archive!");
    LittleFS.remove(TEMP_FILE);
    server.send(400, "text/plain; charset=utf-8", "Invalid archive! Expected 720 complete advices with text and reply.");
    return;
  }

  if (!replaceAdviceArchive()) {
    server.send(500, "text/plain; charset=utf-8", "Could not install advice archive!");
    return;
  }

  if (!saveAdviceIndex(0)) {
    server.send(500, "text/plain; charset=utf-8", "Archive installed, but could not reset advice index!");
    return;
  }

  refreshDisplayPending = true;
  server.send(200, "text/plain; charset=utf-8", "Advice archive installed successfully! Advice index reset to zero.");
}

void startWebServer() {

  Serial.println();
  Serial.println("================================");
  Serial.println("STARTING WEB SERVER");
  Serial.println("================================");

  server.on("/", HTTP_GET, handleRoot);

  // Apple
  server.on("/hotspot-detect.html", HTTP_GET, handleRoot);
  server.on("/library/test/success.html", HTTP_GET, handleRoot);

  // Android
  server.on("/generate_204", HTTP_GET, handleRoot);
  server.on("/gen_204", HTTP_GET, handleRoot);

  // Windows
  server.on("/connecttest.txt", HTTP_GET, handleRoot);
  server.on("/ncsi.txt", HTTP_GET, handleRoot);
  server.on("/success.html", HTTP_GET, handleRoot);
  server.on("/canonical.html", HTTP_GET, handleRoot);
  server.on("/fwlink", HTTP_GET, handleRoot);

  // Загрузка архива
  server.on(
    "/upload",
    HTTP_POST,
    handleUploadComplete,
    handleUpload
  );

  // Неизвестные адреса перенаправляем на главную страницу
  server.onNotFound([]() {

    Serial.println();
    Serial.println("[HTTP] UNKNOWN REQUEST");

    Serial.print("URI: ");
    Serial.println(server.uri());

    Serial.print("Method: ");
    Serial.println(
      server.method() == HTTP_GET ? "GET" : "POST"
    );

    Serial.print("Client IP: ");
    Serial.println(server.client().remoteIP());

    handleRoot();
  });

  server.begin();

  Serial.println();
  Serial.println("WEB SERVER STARTED!");
  Serial.println("Captive Portal ready!");
  Serial.println("Address: http://192.168.4.1");
  Serial.println("================================");
}

// ==========================================
// INITIALIZE RTC
// ==========================================

void initializeRTC() {

  esp_sleep_wakeup_cause_t cause =
    esp_sleep_get_wakeup_cause();

  if (rtcMagic != RTC_MAGIC_VALUE) {

    Serial.println("First boot: initializing RTC state.");

    rtcMagic = RTC_MAGIC_VALUE;
    quoteIndex = 0;
    lastMoodIndex = -1;

    return;
  }

  if (cause == ESP_SLEEP_WAKEUP_TIMER) {
    Serial.println("Woke up from internal Deep Sleep timer.");
  } else {
    Serial.println("Restart detected.");
  }
}

// ==========================================
// RECOVER BACKUP ARCHIVE
// ==========================================

void recoverArchive() {

  if (
    !LittleFS.exists(ARCHIVE_FILE) &&
    LittleFS.exists(BACKUP_FILE)
  ) {

    Serial.println("Recovering backup archive...");

    LittleFS.rename(BACKUP_FILE, ARCHIVE_FILE);
  }

  if (
    !LittleFS.exists(ADVICE_ARCHIVE_FILE) &&
    LittleFS.exists(ADVICE_BACKUP_FILE)
  ) {
    Serial.println("Recovering advice backup archive...");
    LittleFS.rename(ADVICE_BACKUP_FILE, ADVICE_ARCHIVE_FILE);
  }

  if (LittleFS.exists(TEMP_FILE)) {
    LittleFS.remove(TEMP_FILE);
  }
}

// ==========================================
// PERSISTENT QUOTE INDEX
// ==========================================

void loadQuoteIndex() {

  Serial.println();
  Serial.println("Loading saved quote index...");

  File file = LittleFS.open(STATE_FILE, "r");

  if (!file) {

    quoteIndex = 0;

    Serial.println("No saved index found.");

    return;
  }

  String savedIndex = file.readString();

  file.close();

  savedIndex.trim();

  if (savedIndex.length() == 0) {
    quoteIndex = 0;
    return;
  }

  for (unsigned int i = 0; i < savedIndex.length(); i++) {

    if (!isDigit(savedIndex[i])) {

      quoteIndex = 0;

      Serial.println("Invalid index file.");

      return;
    }
  }

  long index = savedIndex.toInt();

  // 720 is a valid special value:
  // it means the archive has ended.

  if (index < 0 || index > EXPECTED_QUOTES) {

    quoteIndex = 0;

    Serial.println("Index out of range.");

    return;
  }

  quoteIndex = (uint16_t)index;

  Serial.print("Restored quote index: ");
  Serial.println(quoteIndex);

  if (quoteIndex == EXPECTED_QUOTES) {

    Serial.println("Archive is exhausted.");

  } else {

    Serial.print("Next quote: ");
    Serial.println(quoteIndex + 1);

  }
}

// Save an exact index.

bool saveIndexValue(uint16_t index) {

  File file = LittleFS.open(STATE_FILE, "w");

  if (!file) {

    Serial.println("ERROR: Cannot save index!");

    return false;
  }

  size_t written = file.print(index);

  file.flush();
  file.close();

  if (written == 0) {
    return false;
  }

  quoteIndex = index;

  Serial.print("Saved next index: ");
  Serial.println(index);

  return true;
}

// Save the index after displaying a quote.

bool saveNextQuoteIndex() {

  uint16_t nextIndex = quoteIndex + 1;

  if (nextIndex > EXPECTED_QUOTES) {
    return false;
  }

  return saveIndexValue(nextIndex);
}

void loadAdviceIndex() {

  File file = LittleFS.open(ADVICE_INDEX_FILE, "r");

  if (!file) {
    adviceIndex = 0;
    return;
  }

  String value = file.readString();
  file.close();
  value.trim();

  long index = value.toInt();

  if (value.length() == 0 || index < 0 || index > EXPECTED_ADVICES) {
    adviceIndex = 0;
    return;
  }

  adviceIndex = (uint16_t)index;
  Serial.printf("Restored advice index: %u\n", adviceIndex);
}

bool saveAdviceIndex(uint16_t index) {

  if (index > EXPECTED_ADVICES) {
    return false;
  }

  File file = LittleFS.open(ADVICE_INDEX_FILE, "w");

  if (!file) {
    Serial.println("ERROR: Cannot save advice index!");
    return false;
  }

  size_t written = file.print(index);
  file.flush();
  file.close();

  if (written == 0) {
    return false;
  }

  adviceIndex = index;
  Serial.printf("Saved next advice index: %u\n", index);
  return true;
}

// ==========================================
// STREAMING QUOTE READER
// ==========================================

bool readQuote(
  uint16_t index,
  String& quote,
  String& author
) {

  if (index >= EXPECTED_QUOTES) {
    return false;
  }

  File file = LittleFS.open(ARCHIVE_FILE, "r");

  if (!file) {

    Serial.println("Cannot open archive!");

    return false;
  }

  if (!file.find("\"quotes\"")) {

    Serial.println("Quotes array not found!");

    file.close();

    return false;
  }

  if (!file.find("[")) {

    Serial.println("Quotes array start not found!");

    file.close();

    return false;
  }

  StaticJsonDocument<64> filter;

  filter["text"] = true;
  filter["author"] = true;

  StaticJsonDocument<2048> document;

  for (uint16_t i = 0; i <= index; i++) {

    int c;

    do {
      c = file.read();
    } while (c != '{' && c != -1);

    if (c == -1) {

      Serial.println("Unexpected end of archive!");

      file.close();

      return false;
    }

    file.seek(file.position() - 1);

    document.clear();

    DeserializationError error = deserializeJson(
      document,
      file,
      DeserializationOption::Filter(filter)
    );

    if (error) {

      Serial.print("Quote JSON error: ");
      Serial.println(error.c_str());

      file.close();

      return false;
    }

    if (i == index) {

      quote = document["text"] | "";
      author = document["author"] | "";

      file.close();

      return quote.length() > 0;
    }
  }

  file.close();

  return false;
}

bool readAdvice(
  uint16_t index,
  String& advice,
  String& reply
) {

  if (index >= EXPECTED_ADVICES) {
    return false;
  }

  File file = LittleFS.open(ADVICE_ARCHIVE_FILE, "r");

  if (!file) {
    Serial.println("Cannot open advice archive!");
    return false;
  }

  if (!file.find("\"advices\"")) {
    Serial.println("Advices array not found!");
    file.close();
    return false;
  }

  if (!file.find("[")) {
    Serial.println("Advices array start not found!");
    file.close();
    return false;
  }

  StaticJsonDocument<64> filter;
  filter["text"] = true;
  filter["reply"] = true;

  StaticJsonDocument<2048> document;

  for (uint16_t i = 0; i <= index; i++) {

    int c;
    do {
      c = file.read();
    } while (c != '{' && c != -1);

    if (c == -1) {
      Serial.println("Unexpected end of advice archive!");
      file.close();
      return false;
    }

    file.seek(file.position() - 1);
    document.clear();

    DeserializationError error = deserializeJson(
      document,
      file,
      DeserializationOption::Filter(filter)
    );

    if (error) {
      Serial.print("Advice JSON error: ");
      Serial.println(error.c_str());
      file.close();
      return false;
    }

    if (i == index) {
      advice = document["text"] | "";
      reply = document["reply"] | "";
      file.close();
      return advice.length() > 0;
    }
  }

  file.close();
  return false;
}

// ==========================================
// TEXT WRAPPING
// ==========================================

void drawWrappedText(
  const String& text,
  int x,
  int y,
  int maxWidth,
  int maxLines,
  int lineHeight
) {

  String line = "";

  int linesDrawn = 0;
  int start = 0;

  while (start < text.length()) {

    int space = text.indexOf(' ', start);

    String word;

    if (space == -1) {

      word = text.substring(start);
      start = text.length();

    } else {

      word = text.substring(start, space);
      start = space + 1;

    }

    if (word.length() == 0) {
      continue;
    }

    String candidate = line.length() == 0
      ? word
      : line + " " + word;

    if (
      u8g2.getUTF8Width(candidate.c_str()) > maxWidth &&
      line.length() > 0
    ) {

      u8g2.drawUTF8(x, y, line.c_str());

      linesDrawn++;

      if (linesDrawn >= maxLines) {
        return;
      }

      y += lineHeight;

      line = word;

    } else {

      line = candidate;

    }
  }

  if (line.length() > 0 && linesDrawn < maxLines) {

    u8g2.drawUTF8(x, y, line.c_str());

  }
}


void drawJustifiedText(
  const String& text,
  int x,
  int y,
  int maxWidth,
  int maxLines,
  int lineHeight
) {
  std::vector<String> lines;
  String line = "";
  int start = 0;

  while (start < text.length()) {
    int space = text.indexOf(' ', start);

    String word;

    if (space == -1) {
      word = text.substring(start);
      start = text.length();
    } else {
      word = text.substring(start, space);
      start = space + 1;
    }

    if (word.length() == 0) continue;

    String candidate = line.length() == 0
      ? word
      : line + " " + word;

    if (
      u8g2.getUTF8Width(candidate.c_str()) > maxWidth &&
      line.length() > 0
    ) {
      lines.push_back(line);
      line = word;
    } else {
      line = candidate;
    }
  }

  if (line.length() > 0) {
    lines.push_back(line);
  }

  int count = min((int)lines.size(), maxLines);

  for (int i = 0; i < count; i++) {
    String current = lines[i];

    // Последнюю строку не растягиваем.
    if (i == count - 1) {
      u8g2.drawUTF8(x, y + i * lineHeight, current.c_str());
      continue;
    }

    std::vector<String> words;
    int pos = 0;

    while (pos < current.length()) {
      int space = current.indexOf(' ', pos);

      if (space == -1) {
        words.push_back(current.substring(pos));
        break;
      }

      words.push_back(current.substring(pos, space));
      pos = space + 1;
    }

    if (words.size() <= 1) {
      u8g2.drawUTF8(x, y + i * lineHeight, current.c_str());
      continue;
    }

    int wordsWidth = 0;

    for (const String& w : words) {
      wordsWidth += u8g2.getUTF8Width(w.c_str());
    }

    int gap = (maxWidth - wordsWidth) / (words.size() - 1);
    int remainder = (maxWidth - wordsWidth) % (words.size() - 1);

    int cursorX = x;

    for (int j = 0; j < words.size(); j++) {
      u8g2.drawUTF8(
        cursorX,
        y + i * lineHeight,
        words[j].c_str()
      );

      cursorX += u8g2.getUTF8Width(words[j].c_str());

      if (j < words.size() - 1) {
        cursorX += gap + (j < remainder ? 1 : 0);
      }
    }
  }
}


// ==========================================
// DISPLAY INITIALIZATION
// ==========================================

void initializeDisplay() {

  SPI.begin(
    EPD_SCK,
    -1,
    EPD_MOSI,
    EPD_CS
  );

  display.init(115200, true, 50, false);

  display.setRotation(0);

  display.setFullWindow();

  u8g2.begin(display);

  u8g2.setFontMode(1);

  u8g2.setForegroundColor(GxEPD_BLACK);

  u8g2.setBackgroundColor(GxEPD_WHITE);
}


void drawSecretMood() {
  // Левая скопированная картинка из Lopaka
  display.drawBitmap(
    61, 0,
    image_paint_1_bits,
    19, 19,
    GxEPD_BLACK
  );

  // Правая картинка
  display.drawBitmap(
    108, 0,
    image_paint_1_bits,
    19, 19,
    GxEPD_BLACK
  );

  // Остальные части смайлика
  u8g2.setFont(u8g2_font_10x20_t_cyrillic);

  u8g2.drawUTF8(43, 17, "(");
  u8g2.drawUTF8(91, 17, "_");
  u8g2.drawUTF8(128, 17, ")/");
}


// ==========================================
// SHOW STATUS / CHARACTER
// ==========================================

void showStatus(
  const String& face,
  const String& message
) {

  Serial.println();
  Serial.println(message);

  initializeDisplay();

  display.firstPage();

  do {

    display.fillScreen(GxEPD_WHITE);

    u8g2.setFont(
      u8g2_font_10x20_t_cyrillic
    );

    int faceWidth =
      u8g2.getUTF8Width(face.c_str());

    int faceX = (200 - faceWidth) / 2;

    u8g2.drawUTF8(
      faceX,
      20,
      face.c_str()
    );

    u8g2.setFont(
      u8g2_font_8x13_t_cyrillic
    );

    drawWrappedText(
      message,
      10,
      65,
      180,
      4,
      18
    );

  } while (display.nextPage());

  display.hibernate();
}

// ==========================================
// DISPLAY QUOTE WITH RANDOM MOOD
// ==========================================

void showQuote(
  const String& quote,
  const String& author
) {

  Serial.println();
  Serial.println("Updating E-Ink display...");

  int moodIndex = getRandomMood();

  String face = moods[moodIndex];

  Serial.print("Character mood: ");
  Serial.println(face);

  initializeDisplay();

  display.firstPage();

  do {

    display.fillScreen(GxEPD_WHITE);


    // Character

    if (moodIndex == SECRET_MOOD_INDEX) {
      drawSecretMood();
    } else {
      u8g2.setFont(u8g2_font_10x20_t_cyrillic);

      int faceWidth = u8g2.getUTF8Width(face.c_str());
      int faceX = (200 - faceWidth) / 2;

      u8g2.drawUTF8(faceX, 15, face.c_str());
    }


    // Quote

    u8g2.setFont(
      u8g2_font_10x20_t_cyrillic
    );

drawWrappedText(
  quote,
  10,
  42,
  180,
  5,
  21
);

    // Author

    u8g2.setFont(
      u8g2_font_8x13_t_cyrillic
    );

    String authorText = "— " + author;

    int authorWidth =
      u8g2.getUTF8Width(authorText.c_str());

    int authorX =
      200 - authorWidth - 10;

    if (authorX < 10) {
      authorX = 10;
    }

    u8g2.drawUTF8(
      authorX,
      190,
      authorText.c_str()
    );

  } while (display.nextPage());

  display.hibernate();

  Serial.println("E-Ink refresh complete!");
}



void showAdvice(
  const String& advice,
  const String& reply
) {
  Serial.println();
  Serial.println("Updating E-Ink display with advice...");

  int moodIndex = getRandomMood();
  String face = moods[moodIndex];

  Serial.print("Character mood: ");
  Serial.println(face);

  initializeDisplay();
  display.firstPage();

  do {
    display.fillScreen(GxEPD_WHITE);

    // Смайлик
    if (moodIndex == SECRET_MOOD_INDEX) {
      drawSecretMood();
    } else {
      u8g2.setFont(u8g2_font_10x20_t_cyrillic);

      int faceWidth = u8g2.getUTF8Width(face.c_str());
      int faceX = (200 - faceWidth) / 2;

      u8g2.drawUTF8(faceX, 15, face.c_str());
    }

    // Основной совет — компактнее
    u8g2.setFont(u8g2_font_8x13_t_cyrillic);

    drawWrappedText(
      advice,
      5,
      29,
      190,
      8,
      14
    );


    // Ответ Gemini — мелким шрифтом в скобках
    u8g2.setFont(u8g2_font_6x13_t_cyrillic);

    drawWrappedText(
      "(" + reply + ")",
      5,
      151,
      190,
      4,
      11
    );


  } while (display.nextPage());

  display.hibernate();
  Serial.println("Advice display refresh complete!");
}



void refreshDisplayAfterUpload() {

  if (!refreshDisplayPending) {
    return;
  }

  refreshDisplayPending = false;

  Serial.println();
  Serial.println("================================");
  Serial.println("REFRESHING DISPLAY AFTER ADVICE UPLOAD");
  Serial.println("================================");

  String advice;
  String reply;

  if (!readAdvice(0, advice, reply)) {

    Serial.println("Cannot read first advice!");
    showStatus("(;_;)", "Не удалось прочитать первый совет!");
    return;
  }

  File marker = LittleFS.open(ADVICE_MODE_FILE, "w");
  if (!marker) {
    Serial.println("Cannot save advice mode marker!");
    showStatus("(;_;)", "Не удалось сохранить режим советов!");
    return;
  }

  marker.print("enabled");
  marker.flush();
  marker.close();
  adviceMode = true;

  Serial.println("Displaying first advice:");
  Serial.println(advice);
  Serial.println(reply);

  showAdvice(advice, reply);
  fadeLED();

  if (!saveAdviceIndex(1)) {
    Serial.println("WARNING: Cannot save next advice index!");
    return;
  }

  adviceArchiveInstalledPendingSleep = true;
  Serial.println("Advice archive installed and ready!");
}

// ==========================================
// LED FADE ANIMATION — 3 BLINKS
// ==========================================

void fadeLED() {

  Serial.println();
  Serial.println("Starting 3 smooth LED blinks...");

  for (int blink = 1; blink <= 3; blink++) {

    Serial.print("Blink ");
    Serial.println(blink);

    for (
      int brightness = 0;
      brightness <= LED_MAX_BRIGHTNESS;
      brightness += LED_FADE_STEP
    ) {

      analogWrite(LED_PIN, brightness);
      delay(LED_FADE_DELAY);

    }

    analogWrite(LED_PIN, LED_MAX_BRIGHTNESS);

    delay(300);

    for (
      int brightness = LED_MAX_BRIGHTNESS;
      brightness >= 0;
      brightness -= LED_FADE_STEP
    ) {

      analogWrite(LED_PIN, brightness);
      delay(LED_FADE_DELAY);

    }

    analogWrite(LED_PIN, 0);

    if (blink < 3) {
      delay(250);
    }
  }

  Serial.println("3 LED blinks complete!");
}

// ==========================================
// CONNECT TO AN OPEN WI-FI NETWORK
// ==========================================



bool connectToOpenWiFi() {

  Serial.println();
  Serial.println("Scanning Wi-Fi networks...");

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);

  struct Network {
    String ssid;
    int rssi;
  };

  // Всего 10 попыток подключения.
  for (int attempt = 1; attempt <= 10; attempt++) {

    Serial.println();
    Serial.println("================================");
    Serial.printf("WI-FI ATTEMPT %d/10\n", attempt);
    Serial.println("================================");

    // Сканируем сети заново при каждой попытке.
    WiFi.scanDelete();

    int count = WiFi.scanNetworks();

    std::vector<Network> openNetworks;

    if (count > 0) {

      for (int i = 0; i < count; i++) {

        if (WiFi.encryptionType(i) == WIFI_AUTH_OPEN) {

          String ssid = WiFi.SSID(i);

          if (ssid.length() == 0) continue;

          Network network;
          network.ssid = ssid;
          network.rssi = WiFi.RSSI(i);

          openNetworks.push_back(network);

          Serial.printf(
            "OPEN: %s | Signal: %d dBm\n",
            ssid.c_str(),
            network.rssi
          );
        }
      }
    }

    WiFi.scanDelete();

    Serial.printf(
      "Open networks: %d\n",
      (int)openNetworks.size()
    );

    if (openNetworks.empty()) {

      Serial.println("No open networks found.");

      if (attempt < 10) {
        delay(3000);
      }

      continue;
    }

    // Поочерёдно пробуем разные сети.
    int networkIndex =
      (attempt - 1) % openNetworks.size();

    Network network = openNetworks[networkIndex];

    Serial.println();
    Serial.printf(
      "Connecting to: %s\n",
      network.ssid.c_str()
    );

    // Полностью перезапускаем Wi-Fi
    // перед следующей попыткой.
    WiFi.disconnect(true, true);

    delay(500);

    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);

    delay(500);

    WiFi.begin(network.ssid.c_str());

    unsigned long start = millis();

    while (
      WiFi.status() != WL_CONNECTED &&
      millis() - start < 15000
    ) {

      delay(500);

      Serial.printf(
        "Connecting... WiFi status: %d\n",
        (int)WiFi.status()
      );
    }

    if (WiFi.status() == WL_CONNECTED) {

      if (WiFi.localIP() != IPAddress(0, 0, 0, 0)) {

        Serial.println();
        Serial.println("Wi-Fi connected!");

        Serial.print("IP: ");
        Serial.println(WiFi.localIP());

        Serial.print("Gateway: ");
        Serial.println(WiFi.gatewayIP());

        Serial.print("DNS 1: ");
        Serial.println(WiFi.dnsIP(0));

        Serial.print("DNS 2: ");
        Serial.println(WiFi.dnsIP(1));

        return true;
      }
    }

    Serial.println("Connection failed!");

    Serial.printf(
      "Final WiFi status: %d\n",
      (int)WiFi.status()
    );

    WiFi.disconnect(true, true);

    delay(2000);
  }

  WiFi.disconnect(true, true);
  WiFi.mode(WIFI_OFF);

  Serial.println();
  Serial.println("All 10 Wi-Fi attempts failed.");

  return false;
}



// ==========================================
// VALIDATE DOWNLOADED ARCHIVE
// ==========================================

bool validateArchive(const char* filename) {

  Serial.println();
  Serial.println("Validating downloaded archive...");

  File file = LittleFS.open(filename, "r");

  if (!file) {

    Serial.println("Cannot open archive for validation!");

    return false;
  }

  // First: validate archive metadata.

  StaticJsonDocument<128> metadataFilter;

  metadataFilter["status"] = true;
  metadataFilter["complete"] = true;
  metadataFilter["count"] = true;
  metadataFilter["requested_quotes"] = true;
  metadataFilter["quotes"] = false;

  StaticJsonDocument<256> metadata;

  DeserializationError error = deserializeJson(
    metadata,
    file,
    DeserializationOption::Filter(metadataFilter)
  );

  file.close();

  if (error) {

    Serial.print("Metadata JSON error: ");
    Serial.println(error.c_str());

    return false;
  }

  if (strcmp(metadata["status"] | "", "ok") != 0) {

    Serial.println("Archive status is not OK!");

    return false;
  }

  if (!(metadata["complete"] | false)) {

    Serial.println("Archive is incomplete!");

    return false;
  }

  if (
    (metadata["count"] | 0) != EXPECTED_QUOTES ||
    (metadata["requested_quotes"] | 0) != EXPECTED_QUOTES
  ) {

    Serial.println("Unexpected archive quote count!");

    return false;
  }

  // Second: count and inspect all quote objects
  // without loading the complete archive into RAM.

  file = LittleFS.open(filename, "r");

  if (!file) {
    return false;
  }

  if (!file.find("\"quotes\"")) {

    file.close();

    Serial.println("Quotes array not found!");

    return false;
  }

  if (!file.find("[")) {

    file.close();

    return false;
  }

  StaticJsonDocument<64> quoteFilter;

  quoteFilter["text"] = true;
  quoteFilter["author"] = true;

  StaticJsonDocument<512> quoteDocument;

  int quoteCount = 0;

  while (true) {

    int c;

    do {
      c = file.read();
    } while (
      c != '{' &&
      c != ']' &&
      c != -1
    );

    if (c == ']') {
      break;
    }

    if (c == -1) {

      Serial.println("Unexpected end of JSON!");

      file.close();

      return false;
    }

    file.seek(file.position() - 1);

    quoteDocument.clear();

    error = deserializeJson(
      quoteDocument,
      file,
      DeserializationOption::Filter(quoteFilter)
    );

    if (error) {

      Serial.print("Quote validation error: ");
      Serial.println(error.c_str());

      file.close();

      return false;
    }

    const char* textValue =
      quoteDocument["text"] | "";

    if (strlen(textValue) == 0) {

      Serial.println("Found an empty quote!");

      file.close();

      return false;
    }

    quoteCount++;

    if (quoteCount > EXPECTED_QUOTES) {

      Serial.println("Too many quotes!");

      file.close();

      return false;
    }
  }

  file.close();

  Serial.print("Validated quotes: ");
  Serial.println(quoteCount);

  return quoteCount == EXPECTED_QUOTES;
}

bool validateAdviceArchive(const char* filename) {

  Serial.println();
  Serial.println("Validating downloaded advice archive...");

  File file = LittleFS.open(filename, "r");
  if (!file) {
    Serial.println("Cannot open advice archive for validation!");
    return false;
  }

  StaticJsonDocument<64> metadataFilter;
  metadataFilter["count"] = true;
  metadataFilter["complete"] = true;
  metadataFilter["advices"] = false;

  StaticJsonDocument<128> metadata;
  DeserializationError error = deserializeJson(
    metadata,
    file,
    DeserializationOption::Filter(metadataFilter)
  );
  file.close();

  if (error) {
    Serial.print("Advice metadata JSON error: ");
    Serial.println(error.c_str());
    return false;
  }

  if (!(metadata["complete"] | false) ||
      (metadata["count"] | 0) != EXPECTED_ADVICES) {
    Serial.println("Advice archive is incomplete or has wrong count!");
    return false;
  }

  file = LittleFS.open(filename, "r");
  if (!file) return false;

  if (!file.find("\"advices\"") || !file.find("[")) {
    file.close();
    Serial.println("Advices array not found!");
    return false;
  }

  StaticJsonDocument<64> adviceFilter;
  adviceFilter["text"] = true;
  adviceFilter["reply"] = true;
  StaticJsonDocument<2048> adviceDocument;

  int adviceCount = 0;

  while (true) {
    int c;
    do {
      c = file.read();
    } while (c != '{' && c != ']' && c != -1);

    if (c == ']') break;
    if (c == -1) {
      file.close();
      Serial.println("Unexpected end of advice JSON!");
      return false;
    }

    file.seek(file.position() - 1);
    adviceDocument.clear();
    error = deserializeJson(
      adviceDocument,
      file,
      DeserializationOption::Filter(adviceFilter)
    );

    if (error) {
      file.close();
      Serial.print("Advice validation JSON error: ");
      Serial.println(error.c_str());
      return false;
    }

    const char* adviceText = adviceDocument["text"] | "";
    const char* replyText = adviceDocument["reply"] | "";

    if (strlen(adviceText) == 0 || strlen(replyText) == 0) {
      file.close();
      Serial.println("Advice or Gemini reply is empty!");
      return false;
    }

    adviceCount++;
    if (adviceCount > EXPECTED_ADVICES) {
      file.close();
      Serial.println("Too many advice entries!");
      return false;
    }
  }

  file.close();
  Serial.printf("Validated advices: %d\n", adviceCount);
  return adviceCount == EXPECTED_ADVICES;
}

// ==========================================
// DOWNLOAD ARCHIVE TO TEMPORARY FILE
// ==========================================

bool downloadArchive() {

  Serial.println();
  Serial.println("Connecting to DailyWisdom server...");

  WiFiClientSecure client;

  // TEST MODE ONLY:
  // TLS encryption is enabled, but the server
  // certificate is NOT verified.

  client.setInsecure();

HTTPClient http;

http.setConnectTimeout(30000);
http.setTimeout(90000);

  if (!http.begin(client, ARCHIVE_URL)) {

    Serial.println("HTTPS initialization failed!");

    return false;
  }

  Serial.println("Sending GET request...");

  int responseCode = http.GET();

  Serial.print("HTTP status: ");
  Serial.println(responseCode);

  if (responseCode != HTTP_CODE_OK) {

    Serial.println("Server returned an error!");

    http.end();

    return false;
  }

  int contentLength = http.getSize();

  Serial.print("Expected archive size: ");
  Serial.println(contentLength);

  LittleFS.remove(TEMP_FILE);

  File tempFile = LittleFS.open(TEMP_FILE, "w");

  if (!tempFile) {

    Serial.println("Cannot create temporary archive!");

    http.end();

    return false;
  }

  Serial.println("Downloading archive...");

  int written = http.writeToStream(&tempFile);

  tempFile.flush();

  size_t actualSize = tempFile.size();

  tempFile.close();

  http.end();

  Serial.print("Bytes written: ");
  Serial.println(written);

  Serial.print("Actual file size: ");
  Serial.println(actualSize);

  if (written <= 0 || actualSize == 0) {

    Serial.println("Download failed!");

    LittleFS.remove(TEMP_FILE);

    return false;
  }

  if (
    contentLength > 0 &&
    actualSize != (size_t)contentLength
  ) {

    Serial.println("Downloaded size does not match!");

    LittleFS.remove(TEMP_FILE);

    return false;
  }

  if (!validateArchive(TEMP_FILE)) {

    Serial.println("Archive validation failed!");

    LittleFS.remove(TEMP_FILE);

    return false;
  }

  Serial.println("Archive successfully validated!");

  return true;
}

// ==========================================
// SAFELY REPLACE OLD ARCHIVE
// ==========================================

bool replaceArchive() {

  Serial.println();
  Serial.println("Installing new archive...");

  LittleFS.remove(BACKUP_FILE);

  bool hadOldArchive =
    LittleFS.exists(ARCHIVE_FILE);

  if (hadOldArchive) {

    if (!LittleFS.rename(ARCHIVE_FILE, BACKUP_FILE)) {

      Serial.println("Could not back up old archive!");

      return false;
    }
  }

  if (!LittleFS.rename(TEMP_FILE, ARCHIVE_FILE)) {

    Serial.println("Could not install new archive!");

    if (hadOldArchive) {
      LittleFS.rename(BACKUP_FILE, ARCHIVE_FILE);
    }

    return false;
  }

  LittleFS.remove(BACKUP_FILE);

  Serial.println("New archive installed!");

  return true;
}

bool replaceAdviceArchive() {

  Serial.println();
  Serial.println("Installing new advice archive...");

  LittleFS.remove(ADVICE_BACKUP_FILE);
  bool hadOldArchive = LittleFS.exists(ADVICE_ARCHIVE_FILE);

  if (hadOldArchive &&
      !LittleFS.rename(ADVICE_ARCHIVE_FILE, ADVICE_BACKUP_FILE)) {
    Serial.println("Could not back up old advice archive!");
    return false;
  }

  if (!LittleFS.rename(TEMP_FILE, ADVICE_ARCHIVE_FILE)) {
    Serial.println("Could not install new advice archive!");
    if (hadOldArchive) {
      LittleFS.rename(ADVICE_BACKUP_FILE, ADVICE_ARCHIVE_FILE);
    }
    return false;
  }

  LittleFS.remove(ADVICE_BACKUP_FILE);
  Serial.println("New advice archive installed!");
  return true;
}

// ==========================================
// ARCHIVE FINISHED — GET NEW KNOWLEDGE
// ==========================================

void updateFinishedArchive() {

  Serial.println();
  Serial.println("================================");
  Serial.println("CURRENT ARCHIVE FINISHED!");
  Serial.println("================================");

  showStatus("(._.)", adviceMode
    ? "Запас советов закончился. Пора пополнить!"
    : "Запас советов закончился. Пора пополнить!");

  delay(1500);
  showStatus("(o_o)", "Создаю точку доступа DailyWisdom...");

  startAccessPoint();
  startWebServer();

  showStatus("(^_^)", "Подключись к Wi-Fi DailyWisdom и открой в браузере http://192.168.4.1");

  Serial.println("Waiting for phone at http://192.168.4.1");

  while (true) {
    dnsServer.processNextRequest();
    server.handleClient();
    refreshDisplayAfterUpload();

    if (adviceArchiveInstalledPendingSleep) {
      adviceArchiveInstalledPendingSleep = false;
      Serial.println("Advice archive received. Turning off Access Point.");
      dnsServer.stop();
      WiFi.softAPdisconnect(true);
      WiFi.mode(WIFI_OFF);
      enterDeepSleep();
    }

    delay(2);
  }
}


// ==========================================
// INITIAL ARCHIVE UPDATE
// ==========================================

void performInitialArchiveUpdate() {

  Serial.println();
  Serial.println("================================");
  Serial.println("INITIAL ARCHIVE UPDATE");
  Serial.println("================================");

  showStatus(
    "(o_o)",
    "Пора получить новые знания!"
  );

  showStatus(
    "(^_^)",
    "Ищу интернет..."
  );

  // Connect to an available open network.

  if (!connectToOpenWiFi()) {

    Serial.println("No internet. Retry in one hour.");

    showStatus(
      "(;_;)",
      "Интернет не найден. Попробую через час!"
    );

    enterDeepSleep(3600);

    return;
  }

  showStatus(
    "(^_^)/",
    "Нашёл интернет! Загружаю знания..."
  );

  delay(1000);

  showStatus(
    "(*_*)",
    "Записываю новые знания..."
  );

  // Download archive with retries.

  bool downloadSuccess = false;

  for (int attempt = 1; attempt <= 3; attempt++) {

    Serial.println();
    Serial.println("================================");
    Serial.printf("INITIAL DOWNLOAD ATTEMPT %d/3\n", attempt);
    Serial.println("================================");

    if (downloadArchive()) {

      downloadSuccess = true;

      Serial.println("Archive downloaded successfully!");

      break;
    }

    Serial.println("Download attempt failed!");

    if (attempt < 3) {

      int waitTime = attempt * 10000;

      Serial.printf(
        "Waiting %d seconds before retry...\n",
        waitTime / 1000
      );

      delay(waitTime);
    }
  }

  if (!downloadSuccess) {

    Serial.println("Initial download failed!");

    WiFi.disconnect();
    WiFi.mode(WIFI_OFF);

    showStatus(
      "(;_;)",
      "Не получилось загрузить знания. Попробую позже!"
    );

    enterDeepSleep(3600);

    return;
  }

  // Safely install the new archive.

  if (!replaceArchive()) {

    Serial.println("Archive replacement failed!");

    WiFi.disconnect();
    WiFi.mode(WIFI_OFF);

    showStatus(
      "(._.)",
      "Не удалось сохранить новые знания!"
    );

    enterDeepSleep(3600);

    return;
  }

  WiFi.disconnect();
  WiFi.mode(WIFI_OFF);

  // Start from the first quote.

  quoteIndex = 0;

  String quote;
  String author;

  if (!readQuote(0, quote, author)) {

    Serial.println("Cannot read first quote!");

    showStatus(
      "(;_;)",
      "Не удалось прочитать первую цитату!"
    );

    enterDeepSleep(3600);

    return;
  }

  Serial.println();
  Serial.println("INITIAL ARCHIVE READY!");

  Serial.println(quote);
  Serial.println(author);

  showStatus(
    "(^▽^)",
    "Ура! Я получил новые знания!"
  );

  delay(1500);

  showQuote(quote, author);

  fadeLED();

  // Save the next quote index.

  if (!saveIndexValue(1)) {

    Serial.println("Cannot save quote index!");

    enterDeepSleep(3600);

    return;
  }

  // Mark initial update as completed.

  File marker = LittleFS.open(
    INITIAL_UPDATE_FILE,
    "w"
  );

  if (!marker) {

    Serial.println("Cannot save initial update marker!");

    enterDeepSleep(3600);

    return;
  }

  marker.print("done");
  marker.flush();
  marker.close();

  Serial.println();
  Serial.println("INITIAL UPDATE COMPLETED!");
  Serial.println("Next quote: 2");

  enterDeepSleep();
}


// ==========================================
// DEEP SLEEP
// ==========================================

void enterDeepSleep(uint32_t sleepSeconds) {

  Serial.println();
  Serial.println("Preparing Deep Sleep...");

  if (sleepSeconds == 0) {
    const uint32_t minSeconds = MIN_SLEEP_HOURS * 3600UL;
    const uint32_t maxSeconds = MAX_SLEEP_HOURS * 3600UL;
    // Random delay from exactly 1 hour up to exactly 5 hours.
    sleepSeconds = random(minSeconds, maxSeconds + 1);
  }

  Serial.printf(
    "Next wake-up in %lu seconds (%.1f hours).\n",
    (unsigned long)sleepSeconds,
    sleepSeconds / 3600.0
  );

  analogWrite(LED_PIN, 0);
  WiFi.disconnect(true, true);
  WiFi.mode(WIFI_OFF);
  Serial.flush();

  esp_sleep_enable_timer_wakeup(
    (uint64_t)sleepSeconds * uS_TO_S_FACTOR
  );

  esp_deep_sleep_start();
}


// ==========================================
// SETUP
// ==========================================

void setup() {

  Serial.begin(115200);

  unsigned long serialStart = millis();
  while (!Serial && millis() - serialStart < 10000) {
    delay(10);
  }

  delay(1000);

  Serial.println();
  Serial.println("================================");
  Serial.println("       DAILYWISDOM");
  Serial.println("       ESP32-C3");
  Serial.println("================================");

  pinMode(LED_PIN, OUTPUT);
  analogWrite(LED_PIN, 0);

  // Seed the random generator from the ESP32 hardware RNG.
  randomSeed(esp_random());

  initializeRTC();

  Serial.println();
  Serial.println("Initializing LittleFS...");

  if (!LittleFS.begin(true)) {
    Serial.println("LittleFS initialization failed!");
    while (true) delay(1000);
  }

  Serial.println("LittleFS ready!");
  Serial.printf("Total: %u bytes\n", LittleFS.totalBytes());
  Serial.printf("Used: %u bytes\n", LittleFS.usedBytes());
  Serial.printf("Free: %u bytes\n", LittleFS.totalBytes() - LittleFS.usedBytes());

recoverArchive();
loadQuoteIndex();

adviceMode = LittleFS.exists(ADVICE_MODE_FILE);


  // First boot: obtain the original 720-quote archive.
  if (!LittleFS.exists(INITIAL_UPDATE_FILE)) {
    Serial.println("Initial quote archive update required!");
    performInitialArchiveUpdate();
    return;
  }

  if (adviceMode) {

    Serial.println("Advice mode is active.");

    if (!LittleFS.exists(ADVICE_ARCHIVE_FILE)) {
      Serial.println("ERROR: Advice archive marker exists but archive is missing!");
      adviceMode = false;
      updateFinishedArchive();
      return;
    }

    loadAdviceIndex();

    if (adviceIndex >= EXPECTED_ADVICES) {
      updateFinishedArchive();
      return;
    }

    String advice;
    String reply;

    Serial.printf("Selected advice: %u\n", adviceIndex + 1);

    if (!readAdvice(adviceIndex, advice, reply)) {
      Serial.println("Cannot read advice!");
      showStatus("(;_;)", "Не удалось прочитать совет. Нужна новая загрузка!");
      updateFinishedArchive();
      return;
    }

    Serial.println("ADVICE:");
    Serial.println(advice);
    Serial.println("GEMINI REPLY:");
    Serial.println(reply);

    showAdvice(advice, reply);
    fadeLED();

    if (!saveAdviceIndex(adviceIndex + 1)) {
      Serial.println("WARNING: Advice index was not saved!");
    }

    if (adviceIndex >= EXPECTED_ADVICES) {
      updateFinishedArchive();
    } else {
      enterDeepSleep();
    }

    return;
  }

  // TEMPORARY TEST: force quote archive completion.
  Serial.println();
  Serial.println("=== FORCE QUOTE ARCHIVE COMPLETION ===");

  if (saveIndexValue(EXPECTED_QUOTES)) {
    Serial.printf("SUCCESS: quoteIndex = %u\n", quoteIndex);
  } else {
    Serial.println("ERROR: Failed to save quote index!");
    enterDeepSleep(3600);
    return;
  }

  if (!LittleFS.exists(ARCHIVE_FILE)) {
    Serial.println("ERROR: Quote archive not found!");
    while (true) delay(1000);
  }

  if (quoteIndex >= EXPECTED_QUOTES) {
    updateFinishedArchive();
    return;
  }

  String quote;
  String author;

  Serial.printf("Selected quote: %u\n", quoteIndex + 1);

  if (!readQuote(quoteIndex, quote, author)) {
    Serial.println("Cannot read quote!");
    while (true) delay(1000);
  }

  Serial.println("QUOTE:");
  Serial.println(quote);
  Serial.print("AUTHOR: ");
  Serial.println(author);

  showQuote(quote, author);
  fadeLED();

  if (!saveNextQuoteIndex()) {
    Serial.println("WARNING: Quote index was not saved!");
  }

  if (quoteIndex >= EXPECTED_QUOTES) {
    updateFinishedArchive();
  } else {
    enterDeepSleep();
  }
}

// ==========================================
// LOOP
// ==========================================

void loop() {
}
