// ============================================================
//  ESP32-S3 无线桌面显示器 · 固件
// ------------------------------------------------------------
//  作用：把电脑画面（JPEG 流）通过 Wi-Fi 推到这块 2.8 寸触摸屏上，
//        屏幕本身还能当一块外接触摸板用（手指 = 鼠标）。
//
//  接线、屏幕型号、端口、超时全在 config.h 里，改板子不用动这个文件。
//
//  协议（和上位机 pc_app 约定，改了要同步改上位机）：
//    发现  UDP 广播 "ESP32-DISCOVER" → 3334
//          板子回 "ESP32-DISPLAY|<板子IP>|3333|<固件版本>"
//    画面  TCP 3333，每帧 8 字节头 + JPEG
//          头 = "ESPF" + 4 字节小端长度
//    触摸板 GET /hid?on=1|0   或 GET /hid 切换
//
//  许可：MIT
// ============================================================

#include "config.h"

#include <WiFi.h>
#include <WiFiUdp.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#define LGFX_USE_V1
#include <LovyanGFX.hpp>
#include <TJpg_Decoder.h>
#include <esp_heap_caps.h>
#include <USB.h>
#include <USBHIDMouse.h>
#include <SD_MMC.h>          // TF 卡（SDIO 4 线）。没插卡时只是 begin() 失败，不影响其它功能
#include <FS.h>
#if ENABLE_OTA
#include <Update.h>
#include <esp_ota_ops.h>
#endif
#if ENABLE_MDNS
#include <ESPmDNS.h>
#endif

// ============================================================
// 屏幕驱动（LovyanGFX 内联配置）
// ============================================================
class LGFX : public lgfx::LGFX_Device {
  lgfx::Panel_ILI9341 _panel;
  lgfx::Bus_SPI       _bus;
  lgfx::Touch_FT5x06  _touch;
  lgfx::Light_PWM     _light;

 public:
  LGFX() {
    {
      auto cfg = _bus.config();
      cfg.spi_host    = SPI2_HOST;
      cfg.spi_mode    = 0;
      cfg.freq_write  = TFT_SPI_WRITE_FREQUENCY;
      cfg.freq_read   = TFT_SPI_READ_FREQUENCY;
      cfg.spi_3wire   = false;
      cfg.use_lock    = true;
      cfg.dma_channel = SPI_DMA_CH_AUTO;
      cfg.pin_sclk    = PIN_TFT_SCLK;
      cfg.pin_mosi    = PIN_TFT_MOSI;
      cfg.pin_miso    = PIN_TFT_MISO;
      cfg.pin_dc      = PIN_TFT_DC;
      _bus.config(cfg);
      _panel.setBus(&_bus);
    }
    {
      auto cfg = _panel.config();
      cfg.pin_cs        = PIN_TFT_CS;
      cfg.pin_rst       = PIN_TFT_RST;
      cfg.pin_busy      = -1;
      cfg.panel_width   = 240;
      cfg.panel_height  = 320;
      cfg.offset_x      = 0;
      cfg.offset_y      = 0;
      cfg.offset_rotation = 0;
      cfg.readable      = true;
      cfg.invert        = LCD_INVERT;
      cfg.rgb_order     = false;
      cfg.dlen_16bit    = false;
      cfg.bus_shared    = false;
      _panel.config(cfg);
    }
    {
      auto cfg = _touch.config();
      cfg.x_min      = 0;
      cfg.x_max      = 239;
      cfg.y_min      = 0;
      cfg.y_max      = 319;
      cfg.pin_int    = PIN_TOUCH_INT;
      cfg.pin_rst    = PIN_TOUCH_RST;
      cfg.bus_shared = false;
      cfg.offset_rotation = 0;
      cfg.spi_host   = -1;          // 触摸走 I2C
      cfg.i2c_port   = 0;
      cfg.pin_sda    = PIN_TOUCH_SDA;
      cfg.pin_scl    = PIN_TOUCH_SCL;
      cfg.freq       = 400000;
      cfg.i2c_addr   = 0x38;
      _touch.config(cfg);
      _panel.setTouch(&_touch);
    }
    {
      auto cfg = _light.config();
      cfg.pin_bl      = PIN_TFT_BL;
      cfg.invert      = !TFT_BL_ACTIVE_HIGH;
      cfg.freq        = 12000;
      cfg.pwm_channel = 7;
      _light.config(cfg);
      _panel.setLight(&_light);
    }
    setPanel(&_panel);
  }
};

// ============================================================
// 全局对象
// ============================================================
LGFX tft;
WiFiServer   tcpServer(TCP_STREAM_PORT);
WiFiUDP      udp;
WiFiClient   activeClient;
WebServer    webServer(80);
DNSServer    dnsServer;
Preferences  prefs;
USBHIDAbsoluteMouse absMouse;

static const char* HID_NS = "hid";
static const char* WIFI_NS = "wifi";

// 运行状态
static bool     hidEnabled          = HID_DEFAULT_ON;
static bool     portalActive        = false;
static bool     routesReady         = false;
static bool     webStarted          = false;
static bool     udpStarted          = false;
static bool     onlineServicesReady = false;
static bool     mdnsStarted         = false;
static bool     screenSleeping      = false;
static bool     bufferBroken        = false;

// 画面统计
static uint32_t frameCounter        = 0;
static uint32_t fpsWindowStartMs    = 0;
static float    currentFps          = 0.0f;
static uint32_t lastFrameMs         = 0;
static uint32_t totalFrames         = 0;

// JPEG 缓冲
static uint8_t* jpegBuffer    = nullptr;
static size_t   jpegCapacity  = 0;
static size_t   lastFrameLen  = 0;   // 最近一帧真实字节数（/capture 存卡用）

// 配网期间记住上一次的 SSID，方便页面回显
static String   configuredSSID;

// 触摸/手势状态
static bool     touchWasDown    = false;
static uint32_t touchDownMs     = 0;
static bool     longPressFired  = false;
static uint8_t  pendingClicks   = 0;
static uint32_t lastClickMs     = 0;

// 触摸板（HID）状态
static bool     hidPressed      = false;
static bool     hidLongHandled  = false;
static bool     hidMoved        = false;
static bool     hidNeedRelease  = false;
static uint32_t hidPressMs      = 0;
static uint32_t hidLastMoveMs   = 0;
static uint16_t hidLastX        = 0;
static uint16_t hidLastY        = 0;
static uint32_t hidToastUntilMs = 0;

// 关机确认
static bool     shutdownConfirmActive = false;
static uint32_t shutdownConfirmStartMs = 0;
static int      lastShutdownCountdown  = -1;

// BOOT 键
static bool     bootWasDown = false;
static uint32_t bootDownMs  = 0;
static bool     bootLongDone = false;
static bool     bootWarmed  = false;

// 网络健康
static uint32_t wifiLostSinceMs = 0;
static uint32_t lastWifiRetryMs = 0;
static uint8_t  softFailCount   = 0;
static uint32_t lastBroadcastMs = 0;

// ---- TF 卡（SDIO 4 线）----
// sdReady=false 时所有 SD 相关路由都只回 {"sd":false}，其它功能完全不受影响
static volatile bool sdReady      = false;   // 挂上了、能读写
static volatile bool sdTrying     = false;   // 正在后台尝试挂载
static volatile bool sdFormatting = false;   // 正在后台格式化（会清空卡）
static bool          sdMounted    = false;   // 底层 FS 是否已 begin 过（end() 用）
static uint32_t      sdLastTryMs  = 0;       // 上次尝试的时间，防抖
static uint64_t      sdTotalBytes = 0;
static uint64_t      sdUsedBytes  = 0;

// 上传状态（分片上传，一次只允许一个上传流）
static File     sdUpFile;
static bool     sdUpActive  = false;
// 下载（streamFile）也在占用 CPU 与 WiFi，同样要暂停收帧
static volatile bool sdDownActive = false;
// ---- 离线相册（阶段二）：循环里非阻塞轮播，来帧或息屏就让位 ----
static bool     albumOn         = false;
static uint32_t albumIntervalMs = SD_ALBUM_INTERVAL_MS;
static uint32_t albumLastMs     = 0;
static uint32_t albumShown      = 0;
static String   albumDir        = SD_ALBUM_DIR;
// ---- 壁纸/锁屏：显示一张 JPEG，可叠时间日期；来帧就自动让位 ----
static bool     wallActive      = false;
static bool     wallClockOn     = true;
static int      wallStyle       = WALL_CLOCK_STYLE;   // 时钟版式 0~5
static uint32_t wallDrawMs      = 0;
static String   wallPath        = SD_WALL_FILE;
static bool     ntpStarted      = false;
static bool     sdUpOk      = false;
static String   sdUpPath    = "";
static uint32_t sdUpWritten = 0;
static String   sdUpMsg     = "";

// ============================================================
// 前置声明
// ============================================================
static void useChineseFont();
static void drawCentered(const String& line1, const String& line2 = "", uint16_t color = TFT_WHITE);
static void drawNetworkReady();
static void drawPortalInfo();
static String discoveryMessage();
static String configApSsid();
static bool   readExact(WiFiClient& client, uint8_t* dst, size_t length, uint32_t timeoutMs);
static bool   allocateJpegBuffer();
static void   sdBeginAsync();
static void   sdExitOverlays();   // 实现在 sd_card.h（壁纸/相册退出），BOOT 键要用
static void   sdRefreshCapacity();
static void   sdAlbumTick();
static void   sdWallTick();
static void   batInit();
static void   batPoll();
static void   handleBat();
#if ENABLE_OTA
static const char* runningPartitionLabel();
#endif

// ---- 电池电量（板上 TP4054 充电管理，电池经分压接到 IO9）----
// batRawMv = 引脚上的毫伏；batMv = 换算后的电池电压毫伏
static int      batRawMv  = 0;
static int      batMv     = 0;
static int      batPct    = 0;
static bool     batSeen   = false;      // 有没有检测到电池（电压够高）
static uint32_t batLastMs = 0;
static float    batRatio  = BAT_DIV_RATIO;

// ============================================================
// 背光 / 息屏
// ============================================================
static void setBacklight(uint8_t level) {
  if (level > 0) {
    tft.setBrightness(level);
  } else {
    tft.setBrightness(0);
  }
}

static void setScreenSleeping(bool sleep) {
  if (screenSleeping == sleep) return;
  screenSleeping = sleep;
  if (sleep) {
    tft.fillScreen(TFT_BLACK);
    setBacklight(0);
    tft.sleep();
  } else {
    tft.wakeup();
    tft.setRotation(SCREEN_ROTATION);
    setBacklight(255);
    tft.fillScreen(TFT_BLACK);
    if (!activeClient || !activeClient.connected()) {
      drawNetworkReady();
    }
  }
}

// ============================================================
// 给电脑发按键事件（电脑端据此换主题 / 切模式 / 关机）
// ============================================================
static void sendButtonEvent(const char* action) {
  String msg = String("ESP32-BUTTON|") + action + "|" + WiFi.localIP().toString();
  IPAddress bc(255, 255, 255, 255);
  // 同时发受限广播和子网广播，总有一个能穿过去
  udp.beginPacket(bc, UDP_DISCOVERY_PORT);
  udp.write((const uint8_t*)msg.c_str(), msg.length());
  udp.endPacket();

  IPAddress sub = WiFi.localIP();
  IPAddress mask = WiFi.subnetMask();
  IPAddress subnetBc;
  for (int i = 0; i < 4; i++) subnetBc[i] = (uint8_t)(sub[i] | (~mask[i] & 0xFF));
  if (subnetBc != bc) {
    udp.beginPacket(subnetBc, UDP_DISCOVERY_PORT);
    udp.write((const uint8_t*)msg.c_str(), msg.length());
    udp.endPacket();
  }
  Serial.printf("[btn] %s -> %s\n", action, msg.c_str());
}

// ============================================================
// 关机确认流程（屏上倒计时，电脑端收到 PC_SHUTDOWN 自己关机）
// ============================================================
static void drawShutdownConfirm(int seconds) {
  tft.fillScreen(TFT_BLACK);
  useChineseFont();
  tft.setTextColor(TFT_ORANGE, TFT_BLACK);
  tft.setTextDatum(textdatum_t::top_center);
  tft.setTextSize(2);
  tft.drawString("关机确认", tft.width() / 2, 12);

  tft.setTextSize(1);
  tft.setTextColor(TFT_WHITE, TFT_BLACK);
  tft.drawString("再连按 5 下 关闭电脑", tft.width() / 2, 56);
  tft.setTextColor(TFT_DARKGREY, TFT_BLACK);
  tft.drawString("按 1 下取消", tft.width() / 2, 80);

  tft.setTextColor(seconds <= 3 ? TFT_RED : TFT_GREEN, TFT_BLACK);
  tft.setTextSize(4);
  tft.drawString(String(seconds), tft.width() / 2, 130);
  tft.setTextDatum(textdatum_t::top_left);
  tft.setTextSize(1);
  lastShutdownCountdown = seconds;
}

static void enterShutdownConfirm() {
  shutdownConfirmActive = true;
  shutdownConfirmStartMs = millis();
  lastShutdownCountdown = -1;
  drawShutdownConfirm(SHUTDOWN_CONFIRM_MS / 1000);
}

static void cancelShutdownConfirm() {
  shutdownConfirmActive = false;
  lastShutdownCountdown = -1;
  tft.fillScreen(TFT_BLACK);
  drawNetworkReady();
}

static void executeShutdownConfirm() {
  shutdownConfirmActive = false;
  lastShutdownCountdown = -1;
  useChineseFont();
  tft.fillScreen(TFT_BLACK);
  tft.setTextColor(TFT_RED, TFT_BLACK);
  tft.setTextDatum(textdatum_t::top_center);
  tft.setTextSize(2);
  tft.drawString("正在关闭电脑…", tft.width() / 2, 120);
  tft.setTextDatum(textdatum_t::top_left);
  tft.setTextSize(1);
  sendButtonEvent("PC_SHUTDOWN");
  delay(600);
  tft.fillScreen(TFT_BLACK);
  drawNetworkReady();
}

// 每秒只重画秒数，不整屏重绘（省 SPI 带宽，刷帧不掉）
static void updateShutdownConfirm() {
  if (!shutdownConfirmActive) return;
  uint32_t elapsed = millis() - shutdownConfirmStartMs;
  if (elapsed >= SHUTDOWN_CONFIRM_MS) {
    cancelShutdownConfirm();
    return;
  }
  int left = (int)((SHUTDOWN_CONFIRM_MS - elapsed) / 1000) + 1;
  if (left == lastShutdownCountdown) return;
  useChineseFont();
  int y = 130;
  // 只清秒数那块区域（含字号 4 的高度），其它内容不动
  tft.fillRect(0, y, tft.width(), 44, TFT_BLACK);
  tft.setTextColor(left <= 3 ? TFT_RED : TFT_GREEN, TFT_BLACK);
  tft.setTextDatum(textdatum_t::top_center);
  tft.setTextSize(4);
  tft.drawString(String(left), tft.width() / 2, y);
  tft.setTextDatum(textdatum_t::top_left);
  tft.setTextSize(1);
  lastShutdownCountdown = left;
}

// ============================================================
// 触摸读取（节流，避免每圈 loop 都打 I2C）
// ============================================================
struct TouchSample {
  bool     down = false;
  uint16_t x = 0;
  uint16_t y = 0;
};
static TouchSample touchCache;
static uint32_t touchPolledMs = 0;

// 节流轮询触摸屏；结果放在 touchCache 里
static void pollTouch() {
  uint32_t now = millis();
  if (now - touchPolledMs < TOUCH_POLL_INTERVAL_MS) return;
  touchPolledMs = now;
  uint16_t tx = 0, ty = 0;
  bool down = tft.getTouch(&tx, &ty);
  touchCache.down = down;
  if (down) {
    touchCache.x = tx;
    touchCache.y = ty;
  }
}

// ============================================================
// BOOT 键：轻按切模式，按住 5 秒恢复出厂
// ============================================================
static void factoryReset() {
  useChineseFont();
  tft.fillScreen(TFT_BLACK);
  tft.setTextColor(TFT_ORANGE, TFT_BLACK);
  tft.setTextDatum(textdatum_t::top_center);
  tft.setTextSize(2);
  tft.drawString("恢复出厂设置", tft.width() / 2, 110);
  tft.setTextSize(1);
  tft.setTextColor(TFT_WHITE, TFT_BLACK);
  tft.drawString("正在清除 Wi-Fi 配置并重启", tft.width() / 2, 150);
  tft.setTextDatum(textdatum_t::top_left);
  Serial.println("[boot] factory reset requested");
  for (const char* ns : {WIFI_NS, HID_NS}) {
    prefs.begin(ns, false);
    prefs.clear();
    prefs.end();
  }
  delay(600);
  ESP.restart();
}

static void handleBootButton() {
  if (!bootWarmed) {
    if (millis() >= BOOT_WARMUP_MS) {
      bootWarmed = true;
      int r = digitalRead(BOOT_BUTTON_PIN);
      Serial.printf("[boot] ready, GPIO0=%d (%s)\n", r, r == LOW ? "LOW 一直按住?" : "HIGH 正常");
      // 上电就是 LOW：说明按键卡住或该脚有下拉，把它当成已按下，只等它松开
      bootWasDown = (r == LOW);
      bootDownMs = millis();
    }
    return;
  }
  bool down = (digitalRead(BOOT_BUTTON_PIN) == LOW);
  uint32_t now = millis();

  if (down && !bootWasDown) {
    bootWasDown = true;
    bootDownMs = now;
    bootLongDone = false;
    return;
  }
  if (down && bootWasDown) {
    if (!bootLongDone && (now - bootDownMs) >= BOOT_FACTORY_RESET_MS) {
      bootLongDone = true;
      factoryReset();
    }
    return;
  }
  if (!down && bootWasDown) {
    bootWasDown = false;
    uint32_t held = now - bootDownMs;
    if (!bootLongDone && held >= BOOT_DEBOUNCE_MS) {
      sdExitOverlays();          // 壁纸/相册在台上时先撤掉，否则按键看不出效果
      sendButtonEvent("MODE_NEXT");
      Serial.printf("[boot] release-trigger, held %u ms\n", (unsigned)held);
    }
  }
}

// ============================================================
// 触摸板（HID）设置
// ============================================================
static void loadHidSetting() {
  prefs.begin(HID_NS, true);
  hidEnabled = prefs.getBool("on", HID_DEFAULT_ON);
  prefs.end();
}

static void saveHidSetting(bool on) {
  hidEnabled = on;
  prefs.begin(HID_NS, false);
  prefs.putBool("on", on);
  prefs.end();
}

static void showHidToast(const String& text) {
  hidToastUntilMs = millis() + 2000;
  useChineseFont();
  int h = 26;
  tft.fillRect(0, 0, tft.width(), h, TFT_BLACK);
  tft.setTextColor(TFT_GREEN, TFT_BLACK);
  tft.setTextDatum(textdatum_t::middle_center);
  tft.drawString(text, tft.width() / 2, h / 2);
  tft.setTextDatum(textdatum_t::top_left);
}

static void refreshHidToast() {
  if (hidToastUntilMs == 0) return;
  if ((int32_t)(millis() - hidToastUntilMs) < 0) return;
  hidToastUntilMs = 0;
  tft.fillRect(0, 0, tft.width(), 26, TFT_BLACK);
  // 顶部信息条被刷新时把标题补回来（只在没画面时才有意义）
  if (!activeClient || !activeClient.connected()) drawNetworkReady();
}

// 把屏幕坐标换成 HID 绝对坐标（0..32767），并按配置翻转
static void sendAbsMouse(uint16_t tx, uint16_t ty) {
  int32_t w = tft.width();
  int32_t h = tft.height();
  if (w < 2) w = 240;
  if (h < 2) h = 320;
  int32_t px = HID_FLIP_X ? (w - 1 - (int32_t)tx) : (int32_t)tx;
  int32_t py = HID_FLIP_Y ? (h - 1 - (int32_t)ty) : (int32_t)ty;
  if (px < 0) px = 0;
  if (py < 0) py = 0;
  if (px > w - 1) px = w - 1;
  if (py > h - 1) py = h - 1;
  absMouse.move((int16_t)(px * 32767 / (w - 1)), (int16_t)(py * 32767 / (h - 1)));
}

static void handleHidTouch() {
  TouchSample t = touchCache;
  uint32_t now = millis();

  // 强制松开之后要先抬手指，才认下一次按下（否则会一直连击）
  if (hidNeedRelease) {
    if (!t.down) hidNeedRelease = false;
    return;
  }

  if (t.down && !hidPressed) {
    hidPressed = true;
    hidLongHandled = false;
    hidMoved = false;
    hidPressMs = now;
    hidLastMoveMs = 0;
    hidLastX = t.x;
    hidLastY = t.y;
    sendAbsMouse(t.x, t.y);
    absMouse.press(MOUSE_LEFT);
    return;
  }

  if (t.down && hidPressed) {
    // 判断是不是在拖动（移动超过几个像素就不算"按住不动"）
    int dx = (int)t.x - (int)hidLastX;
    int dy = (int)t.y - (int)hidLastY;
    if (dx > 3 || dx < -3 || dy > 3 || dy < -3) hidMoved = true;

    // 移动：20ms 节流，位置没变就不发
    if (t.x != hidLastX || t.y != hidLastY) {
      if (now - hidLastMoveMs >= 20) {
        hidLastMoveMs = now;
        hidLastX = t.x;
        hidLastY = t.y;
        sendAbsMouse(t.x, t.y);
      }
    }
    uint32_t held = now - hidPressMs;
    // 按住不动 3 秒 = 息屏（拖动中不算，免得拖到一半黑屏）
    if (!hidLongHandled && !hidMoved && held >= BUTTON_LONG_PRESS_MS && !shutdownConfirmActive) {
      hidLongHandled = true;
      absMouse.release(MOUSE_LEFT);
      hidPressed = false;
      hidNeedRelease = true;
      setScreenSleeping(true);
      return;
    }
    // 按太久（8 秒）强制松开，避免鼠标一直按着卡住
    if (held >= 8000) {
      absMouse.release(MOUSE_LEFT);
      hidPressed = false;
      hidNeedRelease = true;
    }
    return;
  }

  if (!t.down && hidPressed) {
    hidPressed = false;
    absMouse.release(MOUSE_LEFT);
  }
}

// ============================================================
// 手势：1 下换主题、3 下切模式、5 下关机确认、长按息屏
// ============================================================
static void handleClickAction(uint8_t count) {
  if (shutdownConfirmActive) {
    if (count >= 5) {
      executeShutdownConfirm();
    } else if (count == 1) {
      cancelShutdownConfirm();
    }
    return;
  }
  if (count >= 5) {
    enterShutdownConfirm();
  } else if (count == 3) {
    sendButtonEvent("MODE_NEXT");
  } else if (count == 1) {
    sendButtonEvent("THEME_NEXT");
  }
}

static void flushPendingClicks(uint32_t now) {
  if (pendingClicks == 0) return;
  if (now - lastClickMs < BUTTON_MULTI_CLICK_GAP_MS) return;
  uint8_t count = pendingClicks;
  pendingClicks = 0;
  handleClickAction(count);
}

static void registerShortClick(uint32_t now) {
  if (pendingClicks < 9) pendingClicks++;
  lastClickMs = now;
}

static void handleTouchGestures() {
  pollTouch();
  TouchSample t = touchCache;
  uint32_t now = millis();

  // 先结算攒着的连点（手指又按下去时也要能结算，否则连点会一直攒着）
  flushPendingClicks(now);

  if (t.down && !touchWasDown) {
    touchWasDown = true;
    touchDownMs = now;
    longPressFired = false;
    return;
  }

  if (t.down && touchWasDown) {
    if (!longPressFired && !shutdownConfirmActive &&
        (now - touchDownMs) >= BUTTON_LONG_PRESS_MS) {
      longPressFired = true;
      setScreenSleeping(!screenSleeping);
    }
    return;
  }

  if (!t.down && touchWasDown) {
    touchWasDown = false;
    uint32_t held = now - touchDownMs;
    if (!longPressFired && held >= BUTTON_DEBOUNCE_MS) {
      registerShortClick(now);
    }
  }
}

// ============================================================
// 主循环里的触摸分发
// ============================================================
static void handleTouchInput() {
  pollTouch();
  TouchSample t = touchCache;

  // 息屏时：任何一次点击都唤醒（不吃掉这次点击）
  if (screenSleeping) {
    if (t.down && !touchWasDown) {
      touchWasDown = true;
      touchDownMs = millis();
      // 唤醒用的这一下不算点击，否则一唤醒就顺手把主题换掉了
      longPressFired = true;
      setScreenSleeping(false);
      // 关键：唤醒这一下不算"按下"，必须抬手指才认下一次，
      // 否则手指还按着就会被当成新一轮长按，3 秒后又息屏（表现成"亮不起来"）
      hidPressed = false;
      hidLongHandled = false;
      hidNeedRelease = true;
    }
    return;
  }

  // 顶部提示条到点收掉
  refreshHidToast();

  if (hidEnabled) {
    handleHidTouch();
    // 触摸板模式下也要让关机倒计时继续走（原来这里直接跳过，倒计时会停）
    updateShutdownConfirm();
    return;
  }

  handleTouchGestures();
}

// ============================================================
// 画图小工具
// ============================================================
static void useChineseFont() {
  tft.setFont(&fonts::efontCN_16);
  tft.setTextSize(1);
}

static void drawCentered(const String& line1, const String& line2, uint16_t color) {
  useChineseFont();
  tft.fillScreen(TFT_BLACK);
  tft.setTextColor(color, TFT_BLACK);
  tft.setTextDatum(textdatum_t::middle_center);
  int cx = tft.width() / 2;
  int cy = tft.height() / 2;
  tft.drawString(line1, cx, line2.length() ? cy - 16 : cy);
  if (line2.length()) {
    tft.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
    tft.drawString(line2, cx, cy + 16);
  }
  tft.setTextDatum(textdatum_t::top_left);
}

static void drawNetworkReady() {
  useChineseFont();
  tft.fillScreen(TFT_BLACK);
  int cx = tft.width() / 2;

  tft.setTextColor(TFT_GREEN, TFT_BLACK);
  tft.setTextDatum(textdatum_t::top_center);
  tft.setTextSize(2);
  tft.drawString("无线网络", cx, 24);
  tft.setTextSize(1);

  tft.setTextColor(TFT_WHITE, TFT_BLACK);
  tft.drawString(DEVICE_TITLE, cx, 66);

  tft.setTextColor(TFT_YELLOW, TFT_BLACK);
  tft.drawString("本机地址", cx, 108);
  tft.setTextSize(2);
  tft.setTextColor(TFT_CYAN, TFT_BLACK);
  tft.drawString(WiFi.localIP().toString(), cx, 128);
  tft.setTextSize(1);

  tft.setTextColor(TFT_DARKGREY, TFT_BLACK);
  tft.drawString("等待电脑端连接…", cx, 176);

  // 底部状态行：版本 / 触摸板 / 内存
  tft.setTextColor(TFT_DARKGREY, TFT_BLACK);
  tft.drawString(String("v") + FW_VERSION, cx, 220);
  tft.drawString(String("触摸板 ") + (hidEnabled ? "开" : "关"), cx, 244);
  tft.drawString(String("空闲内存 ") + (ESP.getFreeHeap() / 1024) + " KB", cx, 268);

  tft.setTextDatum(textdatum_t::top_left);
}

static String configApSsid() {
  char suffix[8];
  uint64_t mac = ESP.getEfuseMac();
  snprintf(suffix, sizeof(suffix), "%04X", (unsigned)(mac & 0xFFFF));
  return String(CONFIG_AP_PREFIX) + suffix;
}

static void drawPortalInfo() {
  useChineseFont();
  tft.fillScreen(TFT_BLACK);
  int cx = tft.width() / 2;

  tft.setTextColor(TFT_ORANGE, TFT_BLACK);
  tft.setTextDatum(textdatum_t::top_center);
  tft.setTextSize(2);
  tft.drawString("配网模式", cx, 20);
  tft.setTextSize(1);

  tft.setTextColor(TFT_WHITE, TFT_BLACK);
  tft.drawString("手机连这个热点", cx, 60);

  tft.setTextColor(TFT_YELLOW, TFT_BLACK);
  String ssid = configApSsid();
  tft.drawString(ssid, cx, 88);

  tft.setTextColor(TFT_WHITE, TFT_BLACK);
  tft.drawString(String("密码 ") + CONFIG_AP_PASSWORD, cx, 118);

  tft.setTextColor(TFT_DARKGREY, TFT_BLACK);
  tft.drawString("浏览器打开", cx, 158);
  tft.setTextColor(TFT_CYAN, TFT_BLACK);
  tft.setTextSize(2);
  tft.drawString("192.168.4.1", cx, 178);
  tft.setTextSize(1);

  tft.setTextColor(TFT_DARKGREY, TFT_BLACK);
  tft.drawString("选家里的 Wi-Fi 保存即可", cx, 214);
  tft.drawString(String("v") + FW_VERSION, cx, 268);

  tft.setTextDatum(textdatum_t::top_left);
}

// ============================================================
// JPEG 解码回调
// ============================================================
static bool jpegOutput(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t* bitmap) {
  if (y >= tft.height()) return false;
  tft.pushImage(x, y, w, h, bitmap);
  return true;
}

// ============================================================
// HTML 辅助
// ============================================================
static String htmlEscape(const String& in) {
  String out;
  out.reserve(in.length() + 8);
  for (size_t i = 0; i < in.length(); i++) {
    char c = in[i];
    switch (c) {
      case '&': out += "&amp;"; break;
      case '<': out += "&lt;"; break;
      case '>': out += "&gt;"; break;
      case '"': out += "&quot;"; break;
      case '\'': out += "&#39;"; break;
      default: out += c;
    }
  }
  return out;
}

static const char* PAGE_HEAD =
    "<!doctype html><html lang=zh><head><meta charset=utf-8>"
    "<meta name=viewport content='width=device-width,initial-scale=1'>"
    "<title>ESP32-S3 副屏</title><style>"
    "body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;background:#12151c;"
    "color:#e8ecf1;margin:0;padding:18px;line-height:1.6}"
    "h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:22px 0 8px;color:#8ea0b5}"
    ".card{background:#1a1f29;border:1px solid #262d3a;border-radius:12px;padding:14px;margin:12px 0}"
    "label{display:block;font-size:13px;color:#8ea0b5;margin:10px 0 4px}"
    "input,select{width:100%;box-sizing:border-box;background:#0f1319;color:#e8ecf1;"
    "border:1px solid #2c3544;border-radius:8px;padding:10px;font-size:15px}"
    "button{width:100%;margin-top:16px;background:#2f6fed;color:#fff;border:0;border-radius:8px;"
    "padding:12px;font-size:16px}"
    "a{color:#63b3ff}.row{display:flex;justify-content:space-between;font-size:14px;padding:6px 0;"
    "border-bottom:1px solid #222835}.row:last-child{border:0}"
    ".ok{color:#4ade80}.off{color:#f87171}.muted{color:#7d8b9c;font-size:12px}</style></head><body>";

static String buildConfigPage(const String& currentSsid) {
  String page = PAGE_HEAD;
  page += "<h1>ESP32-S3 副屏</h1><div class=muted>v";
  page += FW_VERSION;
  page += " · ";
  page += DEVICE_TITLE;
  page += "</div><div class=card><form method='post' action='/save'>";
  page += "<label>Wi-Fi 名称</label><input name='ssid' value='";
  page += htmlEscape(currentSsid);
  page += "' placeholder='家里的 Wi-Fi 名称'>";

  page += "<label>附近网络（点一下自动填名称）</label><select id=n onchange="
          "\"document.querySelector('input[name=ssid]').value=this.value\">"
          "<option value=''>— 选择 —</option>";
  int found = WiFi.scanNetworks(false, true);
  for (int i = 0; i < found && i < 20; i++) {
    String ssid = WiFi.SSID(i);
    if (ssid.length() == 0) continue;
    page += "<option value='";
    page += htmlEscape(ssid);
    page += "'>";
    page += htmlEscape(ssid);
    page += " (";
    page += String(WiFi.RSSI(i));
    page += " dBm";
    page += (WiFi.encryptionType(i) == WIFI_AUTH_OPEN) ? ", 开放" : "";
    page += ")</option>";
  }
  WiFi.scanDelete();

  page += "</select><label>Wi-Fi 密码</label>"
          "<input name='password' type='password' placeholder='没密码留空'>"
          "<button type='submit'>保存并重启</button></form>";
  page += "<div class=muted>保存后板子会重启并连这个网络。连不上会自动开热点重新配。</div>";
  page += "</div></body></html>";
  return page;
}

static String buildInfoPage() {
  String page = PAGE_HEAD;
  page += "<h1>";
  page += DEVICE_TITLE;
  page += "</h1><div class=muted>v";
  page += FW_VERSION;
  page += " · 编译 ";
  page += FW_BUILD_DATE;
  page += "</div><div class=card>";
  auto row = [&page](const char* k, const String& v) {
    page += "<div class=row><span class=muted>";
    page += k;
    page += "</span><span>";
    page += v;
    page += "</span></div>";
  };
  row("本机地址", WiFi.localIP().toString());
  row("信号强度", String(WiFi.RSSI()) + " dBm");
  row("已连 Wi-Fi", WiFi.SSID());
  row("实时帧率", String(currentFps, 1) + " fps");
  row("累计帧数", String(totalFrames));
  row("触摸板", hidEnabled ? String("<span class=ok>开启</span>")
                           : String("<span class=off>关闭</span>"));
  row("画面连接", (activeClient && activeClient.connected())
                      ? String("<span class=ok>已连接</span>")
                      : String("<span class=off>未连接</span>"));
  row("空闲内存", String(ESP.getFreeHeap() / 1024) + " KB");
  row("视频缓冲", String(jpegCapacity / 1024) + " KB");
  row("运行时长", String(millis() / 1000 / 60) + " 分钟");
  page += "</div><div class=card>";
  page += "<a href='/hid?on=";
  page += hidEnabled ? "0" : "1";
  page += "'>切换触摸板</a> &nbsp;|&nbsp; <a href='/?scan=1'>重新扫描 Wi-Fi</a>"
          " &nbsp;|&nbsp; <a href='/reboot'>重启</a>"
          " &nbsp;|&nbsp; <a href='/reset'>清空 Wi-Fi</a>";
  page += "</div></body></html>";
  return page;
}

// ============================================================
// 网页路由
// ============================================================
static bool tokenOk() {
  if (strlen(WEB_TOKEN) == 0) return true;
  return webServer.hasArg("token") && webServer.arg("token") == WEB_TOKEN;
}

static void handleRootPage() {
  if (portalActive) {
    webServer.send(200, "text/html; charset=utf-8", buildConfigPage(configuredSSID));
  } else if (webServer.hasArg("scan")) {
    // 已经连上网时点"重新扫描 Wi-Fi"：临时给一页配网页（不会断开当前连接）
    webServer.send(200, "text/html; charset=utf-8", buildConfigPage(configuredSSID));
  } else {
    webServer.send(200, "text/html; charset=utf-8", buildInfoPage());
  }
}

static void handleConfigSave() {
  if (!webServer.hasArg("ssid")) {
    webServer.send(400, "text/plain; charset=utf-8", "缺少 Wi-Fi 名称");
    return;
  }
  String ssid = webServer.arg("ssid");
  String pass = webServer.hasArg("password") ? webServer.arg("password") : "";
  ssid.trim();
  if (ssid.length() == 0) {
    webServer.send(400, "text/plain; charset=utf-8", "Wi-Fi 名称不能为空");
    return;
  }
  prefs.begin(WIFI_NS, false);
  prefs.putString("ssid", ssid);
  prefs.putString("password", pass);
  prefs.end();

  useChineseFont();
  drawCentered("已保存", "正在重启…", TFT_GREEN);
  webServer.send(200, "text/html; charset=utf-8",
                 String(PAGE_HEAD) + "<h1>已保存</h1><div class=card>板子正在重启并连接 <b>" +
                     htmlEscape(ssid) + "</b>，屏幕会显示连接结果。</div></body></html>");
  delay(900);
  ESP.restart();
}

static void handleHidPage() {
  if (!tokenOk()) {
    webServer.send(403, "text/plain; charset=utf-8", "token 不对");
    return;
  }
  // 有 on 参数就设成指定值，没有就切换
  if (webServer.hasArg("on")) {
    saveHidSetting(webServer.arg("on") == "1");
  } else {
    saveHidSetting(!hidEnabled);
  }
  // 注意：上位机靠 "触摸板现在是" 后面的文字判断状态，这几个字别改
  String page = PAGE_HEAD;
  page += "<h1>触摸板</h1><div class=card><div class=row><span class=muted>当前状态</span>";
  page += hidEnabled ? "<span class=ok>开启</span>" : "<span class=off>关闭</span>";
  page += "</div><div>触摸板现在是 ";
  page += hidEnabled ? "开启" : "关闭";
  page += "</div><div class=muted>开启后手指在这块屏上划就是鼠标，单击就是左键。</div>";
  page += "<a href='/hid?on=";
  page += hidEnabled ? "0" : "1";
  page += "'>点这里切换</a></div>";
  page += "<div class=card><a href='/'>返回设备信息</a></div></body></html>";
  webServer.send(200, "text/html; charset=utf-8", page);
  showHidToast(hidEnabled ? "触摸板 开" : "触摸板 关");
  Serial.printf("[web] hid -> %s\n", hidEnabled ? "on" : "off");
}

// /sleep?on=1|0  不改参数就切换；返回 {"sleeping":true/false}
static void handleSleepControl() {
  if (webServer.hasArg("on")) {
    String v = webServer.arg("on");
    bool want = (v == "1" || v == "true" || v == "on");
    setScreenSleeping(want);
  } else {
    setScreenSleeping(!screenSleeping);
  }
  webServer.sendHeader("Access-Control-Allow-Origin", "*");
  webServer.send(200, "application/json",
                 String("{\"sleeping\":") + (screenSleeping ? "true" : "false") + "}");
}

// /reconnect  只重连 WiFi，不清配置
static void handleReconnect() {
  webServer.sendHeader("Access-Control-Allow-Origin", "*");
  webServer.send(200, "application/json", "{\"ok\":true,\"msg\":\"reconnecting\"}");
  delay(150);
  WiFi.disconnect();
  delay(200);
  WiFi.begin();
}


// ============================================================
// 电池电量
// ============================================================
// 这块板子没有专门的电量芯片，就是电池正极经两个电阻分压后接 IO9。
// 用 analogReadMilliVolts 直接拿校准后的毫伏值（比 analogRead 的原始值准）。
static void batInit() {
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_BAT_ADC, ADC_11db);   // 0~3.1V 量程，够分压后的电压
  batLastMs = 0;
  Serial.printf("[bat] 电池检测脚 IO%d，分压系数 %.2f\n", PIN_BAT_ADC, batRatio);
}

// 4.2V 满 → 3.3V 空，按常见的锂电放电曲线分段插值
// （锂电中段很平，光线性换算会把 60% 显示成 50%，所以分段更接近真机感受）
static int batPctOf(int mv) {
  static const int mvTab[]  = {4200, 4000, 3900, 3800, 3700, 3600, 3500, 3400, 3300};
  static const int pctTab[] = { 100,   85,   75,   60,   45,   30,   18,    8,    0};
  const int N = 9;
  if (mv >= mvTab[0]) return 100;
  if (mv <= mvTab[N - 1]) return 0;
  for (int i = 0; i < N - 1; ++i) {
    if (mv <= mvTab[i] && mv >= mvTab[i + 1]) {
      int span = mvTab[i] - mvTab[i + 1];
      int drop = pctTab[i] - pctTab[i + 1];
      int off  = mvTab[i] - mv;
      return pctTab[i] - (span > 0 ? (drop * off) / span : 0);
    }
  }
  return 0;
}

static void batPoll() {
  uint32_t now = millis();
  if (batLastMs && (now - batLastMs) < BAT_SAMPLE_MS) return;
  batLastMs = now;

  // 采 16 次，丢掉最大最小各 3 个再平均，抗广告牌式的抖动
  const int N = 16;
  int buf[N];
  for (int i = 0; i < N; ++i) {
    buf[i] = analogReadMilliVolts(PIN_BAT_ADC);
    delayMicroseconds(300);
  }
  for (int i = 0; i < N; ++i) {
    for (int j = i + 1; j < N; ++j) {
      if (buf[j] < buf[i]) { int t = buf[i]; buf[i] = buf[j]; buf[j] = t; }
    }
  }
  long sum = 0;
  for (int i = 3; i < N - 3; ++i) sum += buf[i];
  int raw = (int)(sum / (N - 6));

  batRawMv = raw;
  batMv    = (int)(raw * batRatio + 0.5f);
  batSeen  = (batMv > BAT_PRESENT_MV);
  batPct   = batSeen ? batPctOf(batMv) : 0;
}

static void handleBat() {
  if (!tokenOk()) {
    webServer.send(403, "application/json", "{\"error\":\"token\"}");
    return;
  }
  String k = webServer.arg("k");
  if (k.length()) {
    float nv = k.toFloat();
    if (nv >= 1.0f && nv <= 6.0f) {
      batRatio = nv;
      batLastMs = 0;                 // 下一轮立刻重采
      Serial.printf("[bat] 分压系数改成 %.2f\n", batRatio);
    }
  }
  batPoll();
  String json = "{";
  json += "\"ok\":true,";
  json += "\"present\":" + String(batSeen ? "true" : "false") + ",";
  json += "\"rawMv\":" + String(batRawMv) + ",";
  json += "\"mv\":" + String(batMv) + ",";
  json += "\"pct\":" + String(batPct) + ",";
  json += "\"ratio\":" + String(batRatio, 2);
  json += "}";
  webServer.send(200, "application/json; charset=utf-8", json);
}

static void handleStatusJson() {
  if (!tokenOk()) {
    webServer.send(403, "application/json", "{\"error\":\"token\"}");
    return;
  }
  String json = "{";
  json += "\"name\":\"" DEVICE_TITLE "\",";
  json += "\"version\":\"" FW_VERSION "\",";
  json += "\"ip\":\"" + WiFi.localIP().toString() + "\",";
  json += "\"ssid\":\"" + WiFi.SSID() + "\",";
  json += "\"rssi\":" + String(WiFi.RSSI()) + ",";
  json += "\"fps\":" + String(currentFps, 1) + ",";
  json += "\"frames\":" + String(totalFrames) + ",";
  json += "\"hid\":" + String(hidEnabled ? "true" : "false") + ",";
  json += "\"sleeping\":" + String(screenSleeping ? "true" : "false") + ",";
  json += "\"streaming\":" + String((activeClient && activeClient.connected()) ? "true" : "false") + ",";
  json += "\"freeHeap\":" + String(ESP.getFreeHeap()) + ",";
  json += "\"bufferKB\":" + String(jpegCapacity / 1024) + ",";
  json += "\"uptime\":" + String(millis() / 1000);
  // ---- TF 卡状态：没插卡时 sd=false，上位机据此把相关按钮置灰 ----
  json += ",\"sd\":" + String(sdReady ? "true" : "false");
  json += ",\"sdRetry\":" + String(sdTrying ? "true" : "false");
  json += ",\"sdTotal\":" + String((unsigned long)(sdTotalBytes / 1024));
  json += ",\"sdUsed\":" + String((unsigned long)(sdUsedBytes / 1024));
  json += ",\"sdFree\":" + String((unsigned long)((sdTotalBytes > sdUsedBytes ? sdTotalBytes - sdUsedBytes : 0) / 1024));
  json += ",\"album\":" + String(albumOn ? "true" : "false");
  json += ",\"albumInterval\":" + String(albumIntervalMs / 1000);
  json += ",\"albumDir\":\"" + albumDir + "\"";
  // ---- 壁纸/锁屏 ----
  {
    time_t _now = time(nullptr);
    bool _synced = _now > 1600000000;
    char _t[8] = "";
    if (_synced) { struct tm _tmv; localtime_r(&_now, &_tmv); snprintf(_t, sizeof(_t), "%02d:%02d", _tmv.tm_hour, _tmv.tm_min); }
    json += ",\"wall\":" + String(wallActive ? "true" : "false");
    json += ",\"wallClock\":" + String(wallClockOn ? "true" : "false");
  json += ",\"wallStyle\":" + String(wallStyle);
    json += ",\"wallPath\":\"" + wallPath + "\"";
    json += ",\"clockSynced\":" + String(_synced ? "true" : "false");
    json += ",\"clockNow\":\"" + String(_t) + "\"";
  }
  // ---- 电池 ----
  json += ",\"bat\":" + String(batSeen ? "true" : "false");
  json += ",\"batMv\":" + String(batMv);
  json += ",\"batPct\":" + String(batPct);
  json += ",\"batRawMv\":" + String(batRawMv);
#if ENABLE_OTA
  json += ",\"partition\":\"" + String(runningPartitionLabel()) + "\"";
  json += ",\"ota\":true";
#endif
  json += "}";
  webServer.send(200, "application/json; charset=utf-8", json);
}

static void handleReboot() {
  if (!tokenOk()) {
    webServer.send(403, "text/plain; charset=utf-8", "token 不对");
    return;
  }
  webServer.send(200, "text/html; charset=utf-8",
                 String(PAGE_HEAD) + "<h1>正在重启…</h1></body></html>");
  delay(400);
  ESP.restart();
}

static void handleWifiReset() {
  if (!tokenOk()) {
    webServer.send(403, "text/plain; charset=utf-8", "token 不对");
    return;
  }
  webServer.send(200, "text/html; charset=utf-8",
                 String(PAGE_HEAD) + "<h1>已清空 Wi-Fi</h1><div class=card>板子将开启热点等待重新配网。</div></body></html>");
  delay(400);
  prefs.begin(WIFI_NS, false);
  prefs.clear();
  prefs.end();
  ESP.restart();
}

// ============================================================
// Wi-Fi 远程升级（OTA）
// ------------------------------------------------------------
// 浏览器打开 http://板子IP/update 选一个 .bin 上传即可，写完自动重启。
// 分区表是双 app：升级写的是「另一块」，写一半断了重启还是旧固件。
// ============================================================
#if ENABLE_OTA
static bool     otaActive   = false;
static bool     otaFailed   = false;
static size_t   otaTotal    = 0;
static size_t   otaWritten  = 0;
static uint32_t otaLastDraw = 0;

static const char* runningPartitionLabel() {
  const esp_partition_t* p = esp_ota_get_running_partition();
  return p ? p->label : "?";
}

static void drawOtaScreen(bool force = false) {
  uint32_t now = millis();
  if (!force && now - otaLastDraw < 120) return;
  otaLastDraw = now;
  const int w = tft.width();
  const int h = tft.height();
  int pct = 0;
  if (otaTotal > 0) pct = (int)((uint64_t)otaWritten * 100 / otaTotal);
  if (pct > 100) pct = 100;
  tft.fillScreen(TFT_BLACK);
  useChineseFont();
  tft.setTextDatum(textdatum_t::top_center);
  tft.setTextColor(TFT_WHITE, TFT_BLACK);
  tft.drawString("固件升级中", w / 2, h / 2 - 52);
  tft.setTextColor(otaFailed ? TFT_RED : TFT_GREENYELLOW, TFT_BLACK);
  tft.drawString(String(pct) + " %", w / 2, h / 2 - 24);
  int barX = 30, barY = h / 2 + 10, barW = w - 60;
  tft.drawRect(barX, barY, barW, 12, TFT_WHITE);
  if (pct > 0) {
    tft.fillRect(barX + 1, barY + 1, (barW - 2) * pct / 100, 10,
                 otaFailed ? TFT_RED : TFT_GREEN);
  }
  tft.setTextColor(TFT_DARKGREY, TFT_BLACK);
  tft.drawString(otaFailed ? "写入失败，重启后还是旧固件" : "别断电，等它自己重启",
                 w / 2, barY + 26);
  tft.setTextDatum(textdatum_t::top_left);
}

static void handleOtaPage() {
  if (!tokenOk()) {
    webServer.send(403, "text/plain; charset=utf-8", "token 不对");
    return;
  }
  String page = PAGE_HEAD;
  page += "<h1>固件升级</h1><div class=card>";
  page += "<div class=row><span class=muted>当前版本</span><span>v" FW_VERSION "</span></div>";
  page += "<div class=row><span class=muted>运行分区</span><span>";
  page += runningPartitionLabel();
  page += "</span></div>";
  page += "<div class=muted>选一个固件 .bin 上传，板子会写到另一块分区，写完自动重启。";
  page += "<br>写一半断了也没事：重启后还是旧固件（双分区）。</div>";
  page += "<form method='POST' action='/update";
  if (strlen(WEB_TOKEN) > 0) {
    page += "?token=";
    page += WEB_TOKEN;
  }
  page += "' enctype='multipart/form-data'>";
  page += "<div style='margin:12px 0'><input type='file' name='firmware' accept='.bin'></div>";
  page += "<input type='submit' value='开始升级' style='padding:8px 20px'>";
  page += "</form></div><div class=card><a href='/'>返回设备信息</a></div></body></html>";
  webServer.send(200, "text/html; charset=utf-8", page);
}

static void handleOtaUploadDone() {
  bool ok = (!otaFailed) && (!Update.hasError()) && otaWritten > 0;
  String page = PAGE_HEAD;
  page += ok ? "<h1>升级完成</h1>" : "<h1>升级没成功</h1>";
  page += "<div class=card>";
  if (ok) {
    page += "已写入 " + String((unsigned)(otaWritten / 1024)) + " KB，板子马上重启，";
    page += "重连之后浏览器刷新就能看到新版本号。";
  } else {
    page += "写入失败，板子继续用旧固件。可以再试一次，或者插线按住 BOOT 刷。";
  }
  page += "</div></body></html>";
  webServer.send(200, "text/html; charset=utf-8", page);
  if (ok) {
    Serial.println("[ota] ok, restarting");
    delay(700);
    ESP.restart();
  } else {
    otaActive = false;
  }
}

static void handleOtaUploadChunk() {
  HTTPUpload& up = webServer.upload();
  if (up.status == UPLOAD_FILE_START) {
    otaActive  = true;
    otaFailed  = false;
    otaWritten = 0;
    otaTotal   = up.totalSize;
    if (activeClient) activeClient.stop();
    // 设了口令就要求 ?token=，否则谁在同一个网里都能把固件换掉
    if (!tokenOk()) {
      otaFailed = true;
      otaActive = false;
      Serial.println("[ota] token 不对，拒绝");
      return;
    }
    Serial.printf("[ota] start %s (%u bytes)\n", up.filename.c_str(), (unsigned)up.totalSize);
    if (!Update.begin(UPDATE_SIZE_UNKNOWN)) {
      Update.printError(Serial);
      otaFailed = true;
    }
    drawOtaScreen(true);
  } else if (up.status == UPLOAD_FILE_WRITE) {
    if (!otaFailed) {
      if (Update.write(up.buf, up.currentSize) != up.currentSize) {
        Update.printError(Serial);
        otaFailed = true;
      } else {
        otaWritten += up.currentSize;
      }
    }
    drawOtaScreen();
  } else if (up.status == UPLOAD_FILE_END) {
    if (!otaFailed && !Update.end(true)) {
      Update.printError(Serial);
      otaFailed = true;
    }
    Serial.printf("[ota] end %u bytes -> %s\n", (unsigned)otaWritten,
                  otaFailed ? "FAILED" : "ok");
    drawOtaScreen(true);
  } else if (up.status == UPLOAD_FILE_ABORTED) {
    Update.abort();
    otaFailed = true;
    otaActive = false;
    Serial.println("[ota] aborted");
  }
}
#endif  // ENABLE_OTA

// ============================================================
// TF 卡（SDIO 4 线）—— 实现全在 sd_card.h
// ------------------------------------------------------------
// 挂载 / 列目录 / 上传 / 下载 / 删除 / 建目录。
// 没插卡时这一整块只回 {"sd":false}，其它功能零影响。
// ============================================================
#include "sd_card.h"

static void handleNotFound() {
  if (portalActive) {
    // 手机连上热点后一般会自动弹这个页面；这里兜住所有未知路径
    webServer.sendHeader("Location", String("http://192.168.4.1/"), true);
    webServer.send(302, "text/plain", "");
    return;
  }
  webServer.send(404, "text/plain; charset=utf-8", "没有这个页面");
}

// 路由只注册一次，进出配网模式不会重复注册
static void registerRoutes() {
  if (routesReady) return;
  routesReady = true;
  webServer.on("/", handleRootPage);
  webServer.on("/save", HTTP_POST, handleConfigSave);
  webServer.on("/hid", handleHidPage);
  webServer.on("/status", handleStatusJson);
  webServer.on("/bat", handleBat);
  webServer.on("/sleep", handleSleepControl);
  webServer.on("/reconnect", handleReconnect);
  webServer.on("/reboot", handleReboot);
  webServer.on("/reset", handleWifiReset);
  // ---- TF 卡 ----
  webServer.on("/sd", handleSdJson);
  webServer.on("/sd", HTTP_POST, handleSdJson);
  webServer.on("/sd/download", handleSdDownload);
  webServer.on("/sd/upload", HTTP_POST, handleSdUploadDone, handleSdUploadChunk);
  webServer.on("/sd/delete", handleSdDelete);
  webServer.on("/sd/delete", HTTP_POST, handleSdDelete);
  webServer.on("/sd/mkdir", HTTP_POST, handleSdMkdir);
  // ---- 阶段二：看图 / 相册 / 截图存卡 ----
  webServer.on("/sd/view", HTTP_GET, handleSdView);
  webServer.on("/album", handleAlbum);
  webServer.on("/album", HTTP_POST, handleAlbum);
  webServer.on("/capture", HTTP_POST, handleCapture);
  webServer.on("/wall", handleWall);
  webServer.on("/wall", HTTP_POST, handleWall);
  webServer.on("/sd/format", HTTP_POST, handleSdFormat);
#if ENABLE_OTA
  webServer.on("/update", HTTP_GET, handleOtaPage);
  webServer.on("/update", HTTP_POST, handleOtaUploadDone, handleOtaUploadChunk);
#endif
  webServer.onNotFound(handleNotFound);
}

// ============================================================
// 配网（热点 + 网页）
// ============================================================
static void loadWiFiConfig(String& ssid, String& password) {
  prefs.begin(WIFI_NS, true);
  ssid = prefs.getString("ssid", DEFAULT_WIFI_SSID);
  password = prefs.getString("password", DEFAULT_WIFI_PASSWORD);
  prefs.end();
  configuredSSID = ssid;
}

static bool connectConfiguredWiFi(uint32_t timeoutMs) {
  String ssid, password;
  loadWiFiConfig(ssid, password);
  if (ssid.length() == 0) return false;

  WiFi.persistent(false);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.mode(WIFI_STA);
  WiFi.begin(ssid.c_str(), password.c_str());
  Serial.printf("[wifi] connecting \"%s\"\n", ssid.c_str());

  drawCentered("正在连接 Wi-Fi", ssid, TFT_CYAN);

  uint32_t start = millis();
  while (millis() - start < timeoutMs) {
    if (WiFi.status() == WL_CONNECTED) {
      Serial.printf("[wifi] connected, ip=%s rssi=%d\n",
                    WiFi.localIP().toString().c_str(), WiFi.RSSI());
      return true;
    }
    delay(150);
  }
  Serial.println("[wifi] connect timeout");
  return false;
}

static void startConfigPortal() {
  if (portalActive) return;
  portalActive = true;
  Serial.println("[portal] starting config hotspot");

  WiFi.disconnect(true, false);
  WiFi.mode(WIFI_AP_STA);
  IPAddress apIP(192, 168, 4, 1);
  IPAddress apMask(255, 255, 255, 0);
  WiFi.softAPConfig(apIP, apIP, apMask);
  String apSsid = configApSsid();
  WiFi.softAP(apSsid.c_str(), CONFIG_AP_PASSWORD);

  registerRoutes();
  if (!webStarted) {
    webServer.begin();
    webStarted = true;
  }
  dnsServer.start(53, "*", WiFi.softAPIP());

  drawPortalInfo();
  Serial.printf("[portal] ssid=%s pass=%s open http://192.168.4.1\n",
                apSsid.c_str(), CONFIG_AP_PASSWORD);
}

static void stopConfigPortal() {
  if (!portalActive) return;
  dnsServer.stop();
  WiFi.softAPdisconnect(true);
  WiFi.mode(WIFI_STA);
  portalActive = false;
  Serial.println("[portal] stopped");
}

// ============================================================
// 上线后的服务：TCP 画面口 + UDP 发现口 + mDNS
// ============================================================
static void startOnlineServices() {
  if (onlineServicesReady) return;
  registerRoutes();
  if (!webStarted) {
    webServer.begin();
    webStarted = true;
  }
  tcpServer.begin();
  tcpServer.setNoDelay(true);
  if (!udpStarted) {
    udp.begin(UDP_LOCAL_PORT);
    udpStarted = true;
  }
  onlineServicesReady = true;

#if ENABLE_MDNS
  if (!mdnsStarted) {
    char host[32];
    snprintf(host, sizeof(host), "deskpanel-%04x", (unsigned)(ESP.getEfuseMac() & 0xFFFF));
    if (MDNS.begin(host)) {
      MDNS.addService("http", "tcp", 80);
      mdnsStarted = true;
      Serial.printf("[mdns] http://%s.local\n", host);
    }
  }
#endif
  if (!ntpStarted) {
    configTime(NTP_TZ_OFFSET_SEC, 0, NTP_SERVER_1, NTP_SERVER_2);
    ntpStarted = true;
    Serial.println("[ntp] 时间同步已启动（时区 +8）");
  }
  Serial.printf("[net] tcp=%u udp=%u web=80 ready\n",
                (unsigned)TCP_STREAM_PORT, (unsigned)UDP_DISCOVERY_PORT);
}

// ============================================================
// 发现协议
// ============================================================
static String discoveryMessage() {
  // 第 4 段是版本号，老上位机只取前 3 段，不影响
  return String("ESP32-DISPLAY|") + WiFi.localIP().toString() + "|" +
         String(TCP_STREAM_PORT) + "|" + FW_VERSION;
}

static void sendDiscoveryReply(IPAddress ip, uint16_t port) {
  String msg = discoveryMessage();
  udp.beginPacket(ip, port);
  udp.write((const uint8_t*)msg.c_str(), msg.length());
  udp.endPacket();
}

static void processDiscoveryQueries() {
  int size = udp.parsePacket();
  if (size <= 0) return;
  char buf[64];
  int len = udp.read(buf, sizeof(buf) - 1);
  if (len <= 0) return;
  buf[len] = '\0';
  if (strncmp(buf, "ESP32-DISCOVER", 14) == 0) {
    sendDiscoveryReply(udp.remoteIP(), udp.remotePort());
  }
}

static void sendDiscoveryBroadcast() {
  uint32_t now = millis();
  if (now - lastBroadcastMs < 1500) return;
  lastBroadcastMs = now;
  String msg = discoveryMessage();
  udp.beginPacket(IPAddress(255, 255, 255, 255), UDP_DISCOVERY_PORT);
  udp.write((const uint8_t*)msg.c_str(), msg.length());
  udp.endPacket();
}

// ============================================================
// 读数据（混合等待：先忙等一小会儿，再让出 CPU）
// ============================================================
static bool readExact(WiFiClient& client, uint8_t* dst, size_t length, uint32_t timeoutMs) {
  size_t received = 0;
  uint32_t lastProgressMs = millis();
  uint16_t spins = 0;

  while (received < length) {
    if (!client.connected()) return false;
    int avail = client.available();
    if (avail > 0) {
      size_t want = length - received;
      if (want > (size_t)avail) want = (size_t)avail;
      int got = client.read(dst + received, want);
      if (got > 0) {
        received += (size_t)got;
        lastProgressMs = millis();
        spins = 0;
        continue;
      }
    }
    if (millis() - lastProgressMs > timeoutMs) return false;
    // 数据没到：先空转几圈（同一帧的后续包通常几微秒后到），再 delay(1) 让出时间片
    if (++spins < 300) continue;
    spins = 0;
    delay(1);
  }
  return true;
}

static void drainBytes(WiFiClient& client, uint32_t count) {
  uint8_t scratch[256];
  uint32_t left = count;
  uint32_t start = millis();
  while (left > 0) {
    if (!client.connected()) return;
    size_t want = left > sizeof(scratch) ? sizeof(scratch) : left;
    if (readExact(client, scratch, want, 300)) {
      left -= want;
    } else {
      return;
    }
    if (millis() - start > 5000) return;
  }
}

// ============================================================
// 帧接收
// ============================================================
// 一帧的接收结果（不用 enum，避免 Arduino 自动前置声明的问题）
static constexpr uint8_t FRAME_OK        = 0;  // 收到并处理了一帧（或探测包）
static constexpr uint8_t FRAME_SOFT_FAIL = 1;  // 这次没数据，容忍几次再断
static constexpr uint8_t FRAME_HARD_FAIL = 2;  // 连接坏了，断开重来

// 找帧头标志。正常情况一次读 4 字节就命中；网络抖动导致错位时逐字节重新对齐，
// 不会因为错一个字节就一直断线。
static bool readFrameMagic(bool& isProbe, uint32_t timeoutMs) {
  uint8_t win[4];
  if (!readExact(activeClient, win, 4, timeoutMs)) return false;
  if (memcmp(win, "ESPF", 4) == 0) {
    isProbe = false;
    return true;
  }
  if (memcmp(win, "ESPH", 4) == 0) {
    isProbe = true;
    return true;
  }
  // 错位：把读到的 4 字节当滑动窗口继续找
  uint32_t scanned = 0;
  while (scanned < 8192) {
    if (!activeClient.connected()) return false;
    if (activeClient.available() <= 0) {
      if (millis() - lastFrameMs > timeoutMs) return false;
      delay(1);
      continue;
    }
    int b = activeClient.read();
    if (b < 0) continue;
    win[0] = win[1];
    win[1] = win[2];
    win[2] = win[3];
    win[3] = (uint8_t)b;
    scanned++;
    if (memcmp(win, "ESPF", 4) == 0) {
      isProbe = false;
      return true;
    }
    if (memcmp(win, "ESPH", 4) == 0) {
      isProbe = true;
      return true;
    }
  }
  return false;
}

static uint32_t readLittleEndianU32(const uint8_t* p) {
  return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint8_t receiveAndDisplayOneFrame() {
  if (!activeClient || !activeClient.connected()) return FRAME_HARD_FAIL;

  lastFrameMs = millis();
  bool isProbe = false;
  if (!readFrameMagic(isProbe, FRAME_READ_TIMEOUT_MS)) {
    return FRAME_SOFT_FAIL;
  }

  if (isProbe) {
    // 上位机的 TCP 探测包：回一句自己的地址，然后等它发真正的画面
    uint8_t rest[4];
    readExact(activeClient, rest, 4, 300);
    String msg = discoveryMessage() + "\n";
    activeClient.write((const uint8_t*)msg.c_str(), msg.length());
    return FRAME_OK;
  }

  uint8_t lenBuf[4];
  if (!readExact(activeClient, lenBuf, 4, FRAME_READ_TIMEOUT_MS)) {
    return FRAME_SOFT_FAIL;
  }
  uint32_t length = readLittleEndianU32(lenBuf);

  if (length == 0) return FRAME_SOFT_FAIL;

  if (length > jpegCapacity) {
    // 尺寸异常（不是真帧，或者缓冲变小了）：把这段数据丢掉，但不断线
    Serial.printf("[frame] oversize %u > %u, draining\n", length, (unsigned)jpegCapacity);
    drainBytes(activeClient, length);
    return FRAME_SOFT_FAIL;
  }

  if (!readExact(activeClient, jpegBuffer, length, FRAME_READ_TIMEOUT_MS)) {
    return FRAME_SOFT_FAIL;
  }
  lastFrameLen = length;

  frameCounter++;
  totalFrames++;

  // 息屏或关机确认时不解码，省 CPU，但照样把数据收下来（否则连接会积压）
  if (screenSleeping || shutdownConfirmActive) {
    return FRAME_OK;
  }

  albumOn = false;              // 电脑开始投屏 → 相册自动停，屏幕交回投屏
  wallActive = false;           // 壁纸同理，屏幕交回投屏
  if (TJpgDec.drawJpg(0, 0, jpegBuffer, length) != JDR_OK) {
    Serial.println("[frame] decode failed");
  }
  return FRAME_OK;
}

static void updateFpsCounter() {
  uint32_t now = millis();
  if (now - fpsWindowStartMs < 2000) return;
  uint32_t frames = frameCounter;
  frameCounter = 0;
  float secs = (now - fpsWindowStartMs) / 1000.0f;
  fpsWindowStartMs = now;
  currentFps = secs > 0 ? frames / secs : 0.0f;
  if (frames > 0 || (activeClient && activeClient.connected())) {
    Serial.printf("[stat] %.1f fps | free %u | maxblk %u | buf %u KB\n",
                  currentFps, (unsigned)ESP.getFreeHeap(),
                  (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT),
                  (unsigned)(jpegCapacity / 1024));
  }
}

static void acceptClientIfNeeded() {
  WiFiClient incoming = tcpServer.accept();
  if (!incoming) return;
  if (activeClient && activeClient.connected()) {
    Serial.println("[tcp] reject second client");
    incoming.stop();
    return;
  }
  activeClient = incoming;
  activeClient.setNoDelay(true);
  softFailCount = 0;
  Serial.printf("[tcp] client %s\n", activeClient.remoteIP().toString().c_str());
}

// ============================================================
// Wi-Fi 维护：重连、超时进配网
// ============================================================
static void maintainWiFi() {
  uint32_t now = millis();

  if (WiFi.status() == WL_CONNECTED) {
    wifiLostSinceMs = 0;
    if (portalActive) stopConfigPortal();
    if (!onlineServicesReady) startOnlineServices();
    return;
  }

  // 掉线了
  if (portalActive) {
    dnsServer.processNextRequest();
    return;
  }
  if (wifiLostSinceMs == 0) {
    wifiLostSinceMs = now;
    Serial.println("[wifi] lost");
    if (activeClient) {
      activeClient.stop();
      drawCentered("Wi-Fi 已断开", "正在重连…", TFT_ORANGE);
    }
  }
  if (onlineServicesReady) {
    // 尝试重新连上原来的 SSID；连不上就退回配网
    if (now - lastWifiRetryMs > WIFI_RETRY_INTERVAL_MS) {
      lastWifiRetryMs = now;
      String ssid, pass;
      loadWiFiConfig(ssid, pass);
      if (ssid.length() > 0) {
        WiFi.disconnect(false, false);
        WiFi.begin(ssid.c_str(), pass.c_str());
      }
    }
  }
  if (now - wifiLostSinceMs > WIFI_LOST_TO_AP_MS) {
    onlineServicesReady = false;
    startConfigPortal();
  }
}

// ============================================================
// JPEG 缓冲分配
// ============================================================
static uint8_t* tryAlloc(size_t size, bool preferPsram) {
  uint8_t* p = nullptr;
  if (preferPsram && psramFound()) {
    p = (uint8_t*)heap_caps_malloc(size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  }
  if (!p) {
    p = (uint8_t*)heap_caps_malloc(size, MALLOC_CAP_8BIT);
  }
  return p;
}

static bool allocateJpegBuffer() {
  if (jpegBuffer) return true;
  struct Attempt { size_t size; bool psram; };
  const Attempt attempts[] = {
      {JPEG_BUFFER_PSRAM_SIZE, true},
      {JPEG_BUFFER_PSRAM_FALLBACK, true},
      {JPEG_BUFFER_TARGET_SIZE, false},
      {JPEG_BUFFER_FALLBACK_SIZE, false},
      {JPEG_BUFFER_MIN_SIZE, false},
  };
  for (const auto& a : attempts) {
    uint8_t* p = tryAlloc(a.size, a.psram);
    if (p) {
      jpegBuffer = p;
      jpegCapacity = a.size;
      Serial.printf("[mem] jpeg buffer %u KB (%s)\n",
                    (unsigned)(a.size / 1024), a.psram ? "PSRAM" : "internal");
      return true;
    }
    Serial.printf("[mem] %u KB alloc failed\n", (unsigned)(a.size / 1024));
  }
  return false;
}

// ============================================================
// 串口命令
// ============================================================
static void printHelp() {
  Serial.println("命令：");
  Serial.println("  status          查看状态");
  Serial.println("  hid on|off      开关触摸板");
  Serial.println("  theme|mode      触发上位机换主题 / 切模式");
  Serial.println("  gpio            看 BOOT 键电平（排查按键没反应）");
  Serial.println("  reboot          重启");
  Serial.println("  reset           清空 Wi-Fi 并重启");
  Serial.println("  show            重新显示网络信息");
}

static void handleSerialCommand() {
  if (!Serial.available()) return;
  String cmd = Serial.readStringUntil('\n');
  cmd.trim();
  if (cmd.length() == 0 || cmd.length() > 40) return;

  if (cmd == "status" || cmd == "show") {
    Serial.printf("版本      %s (%s)\n", FW_VERSION, FW_BUILD_DATE);
    Serial.printf("地址      %s\n", WiFi.localIP().toString().c_str());
    Serial.printf("Wi-Fi     %s  %d dBm\n", WiFi.SSID().c_str(), WiFi.RSSI());
    Serial.printf("帧率      %.1f fps  累计 %u\n", currentFps, (unsigned)totalFrames);
    Serial.printf("触摸板    %s\n", hidEnabled ? "开" : "关");
    Serial.printf("画面连接  %s\n",
                  (activeClient && activeClient.connected()) ? "已连接" : "未连接");
    Serial.printf("空闲内存  %u KB  缓冲 %u KB\n", (unsigned)(ESP.getFreeHeap() / 1024),
                  (unsigned)(jpegCapacity / 1024));
    if (cmd == "show" && !portalActive && WiFi.status() == WL_CONNECTED) drawNetworkReady();
  } else if (cmd == "hid on") {
    saveHidSetting(true);
    Serial.println("触摸板 开");
    showHidToast("触摸板 开");
  } else if (cmd == "hid off") {
    saveHidSetting(false);
    Serial.println("触摸板 关");
    showHidToast("触摸板 关");
  } else if (cmd == "hid") {
    saveHidSetting(!hidEnabled);
    Serial.printf("触摸板 %s\n", hidEnabled ? "开" : "关");
    showHidToast(hidEnabled ? "触摸板 开" : "触摸板 关");
  } else if (cmd == "sd") {
    // 串口查卡：不插卡时这里也只是报一声，不动别的
    if (sdReady) {
      sdRefreshCapacity();
      Serial.printf("[sd] 已挂载  总 %llu MB  已用 %llu MB  空闲 %llu MB\n",
                    (unsigned long long)(sdTotalBytes >> 20),
                    (unsigned long long)(sdUsedBytes >> 20),
                    (unsigned long long)((sdTotalBytes - sdUsedBytes) >> 20));
    } else {
      Serial.println("[sd] 没挂上，现在把 4 组参数各试一遍（结果马上打出来）…");
      sdLastTryMs = 0;
      sdBeginAsync();
      Serial.println("[sd] 每组的耗时和 cardType 会逐行打印，最后一行是结论");
    }
  } else if (cmd == "sd ls") {
    if (!sdReady) {
      Serial.println("[sd] 没挂上，先敲 sd 重挂");
    } else {
      sdDebugList();
    }
  } else if (cmd == "sd probe") {
    Serial.println("[sd] 裸探针：绕开 FAT 直接读 0 号扇区，看卡到底怎么了");
    sdProbeAsync();
  } else if (cmd == "sd format" || cmd == "sd wipe") {
    // 只有手动敲这条才会格卡，别的地方绝不自动格
    Serial.println("[sd] 格卡：把卡格成 FAT32 并挂载，卡上内容会全部丢掉");
    sdFormatAsync();
  } else if (cmd.startsWith("wallstyle")) {
    int v = cmd.substring(9).toInt();
    if (cmd.length() <= 9) {
      Serial.printf("[wall] 当前时钟样式 %d（0 居中 / 1 左上 / 2 左下 / 3 右下 / 4 顶部 / 5 只时间）\n", wallStyle);
    } else {
      if (v < 0) v = 0;
      if (v > 5) v = 5;
      wallStyle = v;
      Serial.printf("[wall] 时钟样式改为 %d\n", wallStyle);
      if (wallActive) sdWallRender();
    }
  } else if (cmd == "bat") {
    batLastMs = 0;
    batPoll();
    Serial.printf("[bat] 引脚 %d mV  →  电池 %d mV (%.2f V)  分压系数 %.2f  电量 %d%%  %s\n",
                  batRawMv, batMv, batMv / 1000.0f, batRatio, batPct,
                  batSeen ? "(检测到电池)" : "(没接电池，或分压系数不对)");
    Serial.println("[bat] 校准：万用表量电池电压 V，用 V/(引脚 mV/1000) 得到系数，"
                   "敲 bat k=算出来的数 或改 config.h 的 BAT_DIV_RATIO");
  } else if (cmd.startsWith("bat k=")) {
    float nv = cmd.substring(6).toFloat();
    if (nv >= 1.0f && nv <= 6.0f) {
      batRatio = nv;
      batLastMs = 0;
      batPoll();
      Serial.printf("[bat] 分压系数改为 %.2f，现在：电池 %d mV，电量 %d%%\n",
                    batRatio, batMv, batPct);
    } else {
      Serial.println("[bat] 系数要在 1.0 ~ 6.0 之间");
    }
  } else if (cmd == "gpio") {
    Serial.printf("[gpio] GPIO0 raw=%d (LOW=按住/HIGH=松开) bootWarmed=%d wasDown=%d\n",
                  digitalRead(BOOT_BUTTON_PIN), bootWarmed ? 1 : 0, bootWasDown ? 1 : 0);
  } else if (cmd == "theme") {
    sendButtonEvent("THEME_NEXT");
  } else if (cmd == "mode") {
    sendButtonEvent("MODE_NEXT");
  } else if (cmd == "reboot") {
    ESP.restart();
  } else if (cmd == "reset") {
    prefs.begin(WIFI_NS, false);
    prefs.clear();
    prefs.end();
    ESP.restart();
  } else {
    printHelp();
  }
}

// ============================================================
// 启动信息
// ============================================================
static void printStartupInformation() {
  Serial.println();
  Serial.println("====================================");
  Serial.printf(" %s\n", DEVICE_TITLE);
  Serial.printf(" 固件 v%s  (%s)\n", FW_VERSION, FW_BUILD_DATE);
  Serial.println(" 许可 MIT · 协议：UDP 3334 发现 / TCP 3333 画面");
  Serial.println("====================================");
  Serial.printf("芯片 %s rev%d · %d 核 · PSRAM %s (%u KB)\n",
                ESP.getChipModel(), ESP.getChipRevision(), ESP.getChipCores(),
                psramFound() ? "有" : "无", (unsigned)(ESP.getPsramSize() / 1024));
  Serial.printf("Flash %u MB · 空闲内存 %u KB\n",
                (unsigned)(ESP.getFlashChipSize() / (1024 * 1024)),
                (unsigned)(ESP.getFreeHeap() / 1024));
  printHelp();
}

// ============================================================
// setup
// ============================================================
void setup() {
  Serial.begin(115200);
#if ENABLE_OTA
  // 万一把 bootloader 的回滚开关打开过：新固件跑起来了就告诉它「这次是好的」，
  // 否则下次上电可能自己退回上一块。没开回滚时这句是空操作。
  esp_ota_mark_app_valid_cancel_rollback();
#endif
  delay(200);
  printStartupInformation();

  // USB 设备信息：用芯片号拼，不留个人痕迹
  char product[32];
  char serial[16];
  uint64_t mac = ESP.getEfuseMac();
  snprintf(serial, sizeof(serial), "S3-%04X%04X",
           (unsigned)((mac >> 32) & 0xFFFF), (unsigned)(mac & 0xFFFF));
  snprintf(product, sizeof(product), "DeskPanel %s", DEVICE_MODEL);
  USB.manufacturerName("DeskPanel");
  USB.productName(product);
  USB.serialNumber(serial);
  absMouse.begin();

  loadHidSetting();

  pinMode(BOOT_BUTTON_PIN, INPUT_PULLUP);
  batInit();          // 电池检测脚，只是配好 ADC，不阻塞

  tft.init();
  tft.setRotation(SCREEN_ROTATION);
  setBacklight(255);

  TJpgDec.setJpgScale(1);
  TJpgDec.setSwapBytes(true);
  TJpgDec.setCallback(jpegOutput);

  if (!allocateJpegBuffer()) {
    bufferBroken = true;
    drawCentered("内存不足", "无法分配画面缓冲，将自动重试", TFT_RED);
    Serial.println("[mem] 缓冲分配失败，会在主循环里重试");
  }

  registerRoutes();

  // TF 卡挂载丢到 core 0 的后台任务里，这里不等它：
  // 有没有卡、卡好不好，都不会拖慢下面的 Wi-Fi 和屏幕
  sdBeginAsync();

  String ssid, pass;
  loadWiFiConfig(ssid, pass);
  Serial.printf("[wifi] saved ssid=\"%s\"\n", ssid.c_str());

  if (ssid.length() == 0) {
    startConfigPortal();
  } else {
    if (!connectConfiguredWiFi(WIFI_CONNECT_TIMEOUT_MS)) {
      startConfigPortal();
    } else {
      startOnlineServices();
      drawNetworkReady();
    }
  }

  if (!udpStarted) {
    udp.begin(UDP_LOCAL_PORT);
    udpStarted = true;
  }
  fpsWindowStartMs = millis();
}

// ============================================================
// loop
// ============================================================
void loop() {
  handleSerialCommand();
  batPoll();          // 2 秒采一次，内部自己节流
  handleBootButton();
  maintainWiFi();
  webServer.handleClient();

  // 正在收固件：这轮别去拉推流，否则屏幕上的进度会被画面覆盖
#if ENABLE_OTA
  if (otaActive) {
    delay(1);
    return;
  }
#endif

  // 缓冲没分到：每隔几秒重试一次，别把板子卡死
  if (bufferBroken) {
    static uint32_t lastRetry = 0;
    if (millis() - lastRetry > 5000) {
      lastRetry = millis();
      if (allocateJpegBuffer()) {
        bufferBroken = false;
        tft.fillScreen(TFT_BLACK);
        if (WiFi.status() == WL_CONNECTED) drawNetworkReady();
      }
    }
    delay(50);
    return;
  }

  if (portalActive) {
    delay(2);
    return;
  }
  if (WiFi.status() != WL_CONNECTED) {
    delay(10);
    return;
  }

  processDiscoveryQueries();
  sendDiscoveryBroadcast();

  handleTouchInput();
  updateShutdownConfirm();

  // TF 卡正在上传/下载：这一轮跳过收帧。屏幕保住最后一帧不清屏，
  // 把 CPU 和 WiFi 带宽让给文件传输——否则 2MB 以上的传输会被投屏挤断。
  if (sdUpActive || sdDownActive) {
    delay(2);
    return;
  }

  sdAlbumTick();     // 离线相册：没在投屏时按间隔换图，不阻塞
  sdWallTick();      // 壁纸上的时间叠层：每 30 秒重画一次

  acceptClientIfNeeded();

  if (!activeClient || !activeClient.connected()) {
    updateFpsCounter();
    return;
  }

  uint8_t outcome = receiveAndDisplayOneFrame();
  if (outcome == FRAME_OK) {
    softFailCount = 0;
  } else if (outcome == FRAME_SOFT_FAIL) {
    if (++softFailCount > FRAME_TIMEOUT_TOLERANCE) {
      Serial.println("[tcp] too many timeouts, drop client");
      activeClient.stop();
      softFailCount = 0;
      if (!screenSleeping) drawNetworkReady();
    }
  } else {
    activeClient.stop();
    softFailCount = 0;
    if (!screenSleeping) drawNetworkReady();
  }

  updateFpsCounter();
}