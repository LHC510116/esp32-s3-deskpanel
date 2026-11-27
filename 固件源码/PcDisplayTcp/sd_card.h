// ============================================================
//  sd_card.h —— TF 卡（microSD，SDIO 4 线）挂载与文件接口
// ------------------------------------------------------------
//  这块板子的卡座是 4 线 SDIO：CLK / CMD / D0 / D1 / D2 / D3，
//  引脚全部放在 config.h 第 7 节，换板子只改那一处。
//
//  设计红线：没插卡时，屏幕 / Wi-Fi / 投屏 / 触摸一个都不能受影响。
//    1) 挂载跑在独立 FreeRTOS 任务里（core 0），主循环不等它，
//       所以开机瞬间有没有卡、卡坏不坏，都不会拖慢开机画面；
//    2) 挂载失败只把 sdReady 置 false，/status 里报 "sd":false，
//       上位机据此把按钮置灰，不弹窗不报错；
//    3) 之后任何一次 /sd 请求发现没挂上，会异步再试一次
//       （拔插卡不用重启板子，也不用重新连网）。
//
//  这个文件被 PcDisplayTcp.ino 在 webServer / tokenOk 之后 include，
//  所有函数都是 static，只编译进这一个翻译单元。
// ============================================================
#pragma once

#include <dirent.h>
#include <sys/stat.h>

// ---------- 小工具 ----------

// JSON 字符串转义（UTF-8 字节原样保留，只转义引号/反斜杠/控制字符）
static String sdJsonEscape(const String& in) {
  String out;
  out.reserve(in.length() + 8);
  for (size_t i = 0; i < in.length(); i++) {
    char c = in[i];
    switch (c) {
      case '"':  out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n";  break;
      case '\r': out += "\\r";  break;
      case '\t': out += "\\t";  break;
      default:
        if ((uint8_t)c < 0x20) {
          char buf[7];
          snprintf(buf, sizeof(buf), "\\u%04x", (uint8_t)c);
          out += buf;
        } else {
          out += c;
        }
    }
  }
  return out;
}

// 路径归一化：去掉首尾空白、强制以 / 开头、折叠重复斜杠、
// 拒绝含 ".." 的路径。返回空串表示路径非法。
// 注意：参数已经是 WebServer 解码过的，这里不要再解一次（文件名里的 % 会被吃掉）
static String sdNormPath(const String& raw) {
  String p = raw;
  p.trim();
  if (p.length() == 0) return String("/");
  if (p.indexOf("..") >= 0) return String();
  if (p.indexOf('\r') >= 0 || p.indexOf('\n') >= 0) return String();
  if (!p.startsWith("/")) p = "/" + p;
  String out;
  out.reserve(p.length());
  bool lastSlash = false;
  for (size_t i = 0; i < p.length(); i++) {
    char c = p[i];
    if (c == '/') {
      if (lastSlash) continue;
      lastSlash = true;
    } else {
      lastSlash = false;
    }
    out += c;
  }
  if (out.length() == 0) out = "/";
  return out;
}

// 只取文件名部分，并挡掉 FAT 不认的字符
static String sdSafeName(const String& raw) {
  String s = raw;
  int slash = s.lastIndexOf('/');
  if (slash >= 0) s = s.substring(slash + 1);
  slash = s.lastIndexOf('\\');
  if (slash >= 0) s = s.substring(slash + 1);
  String out;
  out.reserve(s.length());
  for (size_t i = 0; i < s.length() && out.length() < 96; i++) {
    char c = s[i];
    if (c == ':' || c == '*' || c == '?' || c == '"' || c == '<' || c == '>' || c == '|') out += '_';
    else if ((uint8_t)c < 0x20) continue;
    else out += c;
  }
  out.trim();
  if (out == "." || out == "..") out = "";
  return out;
}

// 百分号编码（只用于 Content-Disposition 头里的 filename*，RFC 5987）
static String sdUrlEncodeName(const String& in) {
  static const char* hex = "0123456789ABCDEF";
  String out;
  out.reserve(in.length() * 3);
  for (size_t i = 0; i < in.length(); i++) {
    uint8_t c = (uint8_t)in[i];
    if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
        c == '-' || c == '_' || c == '.' || c == '~') {
      out += (char)c;
    } else {
      out += '%';
      out += hex[c >> 4];
      out += hex[c & 0x0F];
    }
  }
  return out;
}

static void sdSendJson(int code, const String& body) {
  webServer.sendHeader("Access-Control-Allow-Origin", "*");
  webServer.sendHeader("Cache-Control", "no-store");
  webServer.send(code, "application/json; charset=utf-8", body);
}

static void sdSendErr(int code, const String& msg) {
  sdSendJson(code, String("{\"ok\":false,\"error\":\"") + sdJsonEscape(msg) + "\"}");
}

// ---------- 挂载 ----------

static void sdRefreshCapacity() {
  if (!sdReady) {
    sdTotalBytes = 0;
    sdUsedBytes  = 0;
    return;
  }
  sdTotalBytes = SD_MMC.totalBytes();
  sdUsedBytes  = SD_MMC.usedBytes();
}

// 真正去挂一次。会阻塞（几十毫秒到 1 秒），只允许在 sdInitTask 里调
// 挂载时依次尝试的几组参数：板子上数据线可能只走了 1 根，或者高速跑不稳。
// 第一组是 config.h 里的默认值，成功了就用它；全失败才算「没有卡」。
struct SdTryCfg {
  bool four;
  uint32_t khz;
  const char* tag;
};
static bool sdCfgFour = SD_BUS_WIDTH_4BIT;
static uint32_t sdCfgKhz = SD_FREQ_KHZ;

static bool sdTryOne(bool four, uint32_t khz, const char* tag) {
  if (four) {
    SD_MMC.setPins(PIN_SD_CLK, PIN_SD_CMD, PIN_SD_D0, PIN_SD_D1, PIN_SD_D2, PIN_SD_D3);
  } else {
    SD_MMC.setPins(PIN_SD_CLK, PIN_SD_CMD, PIN_SD_D0);
  }
  // 第二个参数 mode1bit：4 线时传 false
  uint32_t t0 = millis();
  bool ok = SD_MMC.begin("/sdcard", !four, false, khz, 4);
  uint32_t dt = millis() - t0;
  Serial.printf("[sd]   %s → %s，%u ms，cardType=%d\n", tag, ok ? "成功" : "失败", (unsigned)dt,
                (int)SD_MMC.cardType());
  if (ok) {
    sdCfgFour = four;
    sdCfgKhz  = khz;
  }
  return ok;
}

static bool sdMountOnce() {
  if (sdMounted) {
    SD_MMC.end();
    sdMounted = false;
  }
  Serial.printf("[sd] 引脚 CLK=%d CMD=%d D0=%d D1=%d D2=%d D3=%d，开始依次试：\n", PIN_SD_CLK,
                PIN_SD_CMD, PIN_SD_D0, PIN_SD_D1, PIN_SD_D2, PIN_SD_D3);
  bool ok = false;
  if (!ok) ok = sdTryOne(true, SD_FREQ_KHZ, "4线 20MHz");
  if (!ok) {
    SD_MMC.end();
    delay(20);
    ok = sdTryOne(true, 400, "4线 400kHz");
  }
  if (!ok) {
    SD_MMC.end();
    delay(20);
    ok = sdTryOne(false, SD_FREQ_KHZ, "1线 20MHz");
  }
  if (!ok) {
    SD_MMC.end();
    delay(20);
    ok = sdTryOne(false, 400, "1线 400kHz");
  }
  if (!ok) {
    SD_MMC.end();
    return false;
  }
  sdMounted = true;
  // 卡上的固定文件夹，不存在就建（失败不算错，可能卡是只读/写保护）
  if (!SD_MMC.exists(SD_SHOT_DIR)) SD_MMC.mkdir(SD_SHOT_DIR);
  if (!SD_MMC.exists(SD_THEME_DIR)) SD_MMC.mkdir(SD_THEME_DIR);
  if (!SD_MMC.exists(SD_ALBUM_DIR)) SD_MMC.mkdir(SD_ALBUM_DIR);
  return true;
}

static void sdInitTask(void*) {
  uint32_t t0 = millis();
  bool ok = sdMountOnce();
  sdReady = ok;
  if (ok) {
    sdRefreshCapacity();
    Serial.printf("[sd] mounted: %llu MB total, %llu MB used (%u ms)，用 %s @ %u kHz\n",
                  (unsigned long long)(sdTotalBytes >> 20),
                  (unsigned long long)(sdUsedBytes >> 20), (unsigned)(millis() - t0),
                  sdCfgFour ? "4线" : "1线", (unsigned)sdCfgKhz);
    Serial.printf("[sd] 目录 /shots %s，/theme %s\n",
                  SD_MMC.exists(SD_SHOT_DIR) ? "在" : "没建上",
                  SD_MMC.exists(SD_THEME_DIR) ? "在" : "没建上");
  } else {
    Serial.printf("[sd] 四组参数全失败（%u ms）：卡没插到底 / 卡座没接线 / 引脚不对\n",
                  (unsigned)(millis() - t0));
  }
  sdLastTryMs = millis();
  sdTrying    = false;
  vTaskDelete(nullptr);
}

// 后台起一次挂载尝试。已经挂上 / 正在试 / 刚失败不到 3 秒，都直接返回
static void sdBeginAsync() {
  if (sdReady || sdTrying) return;
  if (sdLastTryMs != 0 && millis() - sdLastTryMs < 3000) return;
  sdTrying = true;
  BaseType_t r = xTaskCreatePinnedToCore(sdInitTask, "sdinit", 6144, nullptr, 1, nullptr, 0);
  if (r != pdPASS) {
    sdTrying    = false;
    sdLastTryMs = millis();
    Serial.println("[sd] 无法创建挂载任务（内存不足？）");
  }
}

// ---------- 格卡（会把卡上内容全清空，只在用户明确要求时用）----------
// 用途：卡是 exFAT / 没格式化 / 分区表不认识时，FAT 挂载会失败（表现为
// "Failed to mount filesystem"），这时用 format_if_mount_failed=true 让板子
// 自己格成 FAT32 再挂。
static void sdFormatTask(void*) {
  uint32_t t0 = millis();
  if (sdMounted) {
    SD_MMC.end();
    sdMounted = false;
  }
  sdReady = false;
  Serial.println("[sd] 开始格式化（会清空卡上所有内容）…");
  bool ok = false;
  // 先用最慢最稳的 1 线 400kHz 格：格卡只是写几十 KB 的 FAT 表，慢一点无所谓，
  // 高速下时序稍有偏差就会卡死在写里
  for (int i = 0; i < 2 && !ok; ++i) {
    bool four     = (i == 1);
    uint32_t khz  = (i == 0) ? 400 : SD_FREQ_KHZ;
    if (four) {
      SD_MMC.setPins(PIN_SD_CLK, PIN_SD_CMD, PIN_SD_D0, PIN_SD_D1, PIN_SD_D2, PIN_SD_D3);
    } else {
      SD_MMC.setPins(PIN_SD_CLK, PIN_SD_CMD, PIN_SD_D0);
    }
    Serial.printf("[sd]   准备 %s@%uk 格式化…\n", four ? "4线" : "1线", (unsigned)khz);
    uint32_t s0 = millis();
    ok          = SD_MMC.begin("/sdcard", !four, true, khz, 5);
    Serial.printf("[sd]   %s@%uk → %s，%u ms\n", four ? "4线" : "1线", (unsigned)khz,
                  ok ? "成功" : "失败", (unsigned)(millis() - s0));
    if (ok) {
      sdCfgFour = four;
      sdCfgKhz  = khz;
    } else {
      SD_MMC.end();
      delay(50);
    }
  }
  if (ok) {
    sdMounted = true;
    sdReady   = true;
    if (!SD_MMC.exists(SD_SHOT_DIR)) SD_MMC.mkdir(SD_SHOT_DIR);
    if (!SD_MMC.exists(SD_THEME_DIR)) SD_MMC.mkdir(SD_THEME_DIR);
    if (!SD_MMC.exists(SD_ALBUM_DIR)) SD_MMC.mkdir(SD_ALBUM_DIR);
    sdRefreshCapacity();
    Serial.printf("[sd] 格式化完成，已挂载：总 %llu MB，已用 %llu MB（共 %u ms）\n",
                  (unsigned long long)(sdTotalBytes >> 20),
                  (unsigned long long)(sdUsedBytes >> 20), (unsigned)(millis() - t0));
  } else {
    Serial.println("[sd] 格式化也失败——卡本身可能坏了 / 卡座没接对");
  }
  sdFormatting = false;
  sdLastTryMs  = millis();
  vTaskDelete(nullptr);
}

static void sdFormatAsync() {
  if (sdFormatting) return;
  sdFormatting = true;
  BaseType_t r = xTaskCreatePinnedToCore(sdFormatTask, "sdformat", 6144, nullptr, 1, nullptr, 0);
  if (r != pdPASS) {
    sdFormatting = false;
    Serial.println("[sd] 格式化任务建不起来（内存不足？）");
  }
}

// ---------- 列目录 ----------
// File API 的 openNextFile() 在“卡根目录”上会返回空（子目录正常），
// 所以这里直接用 POSIX readdir 走 VFS，路径要带上挂载点（/sdcard）。
// 拿不到 opendir 时退回 File API，保证子目录列表永远可用。
// 过滤卡根目录里的残渣：FAT 上被删除的条目首字节是 0xE5（目录里也可能读成 0x05），
// readdir 会把它们当普通名字吐出来，sdSafeName 之后再变成一串下划线。
static bool sdUtf8Ok(const char* s) {
  const unsigned char* p = (const unsigned char*)s;
  while (*p) {
    unsigned char c = *p;
    if (c < 0x20 || c == 0x7F) return false;   // 控制字符
    int n;
    if (c < 0x80) n = 0;
    else if ((c & 0xE0) == 0xC0) { if (c < 0xC2) return false; n = 1; }
    else if ((c & 0xF0) == 0xE0) n = 2;
    else if ((c & 0xF8) == 0xF0) { if (c > 0xF4) return false; n = 3; }
    else return false;                         // 0x80-0xBF 不能出现在首字节
    p++;
    for (int i = 0; i < n; i++, p++) {
      if ((*p & 0xC0) != 0x80) return false;
    }
  }
  return true;
}

static bool sdEntryBad(const char* raw) {
  if (!raw || !raw[0]) return true;
  if (raw[0] == '.') return true;              // . 与 ..
  int len = (int)strlen(raw);
  if (len > 200) return true;
  // 被删掉的 FAT 条目会吐出乱字节（或首字节 0xE5/0x05），它们几乎不可能是合法 UTF-8；
  // 中文名是合法 UTF-8，所以按编码判断比按首字节猜安全得多。
  if (!sdUtf8Ok(raw)) return true;
  if (len == 1 && raw[0] == '_') return true;
  return false;
}

static int sdListPosix(const String& path, String& json, int& n) {
  const char* mp = SD_MMC.mountpoint();
  if (!mp || !mp[0]) return -1;
  String base = String(mp) + (path == "/" ? String("") : path);
  DIR* d = opendir(base.c_str());
  if (!d) d = opendir((base + "/").c_str());
  if (!d) return -1;
  struct dirent* e;
  while ((e = readdir(d)) != nullptr && n < SD_MAX_LIST) {
    if (sdEntryBad(e->d_name)) continue;
    String nm = String(e->d_name);
    String safe = sdSafeName(nm);
    if (safe.length() == 0) continue;
    // 名字被兜底成一串下划线 = 读不懂的残渣（被删条目的 LFN 槽、卷标、未初始化项）
    bool all_us = true;
    for (size_t i = 0; i < safe.length(); i++) {
      if (safe[i] != '_') { all_us = false; break; }
    }
    if (all_us) continue;
    String one = base + "/" + nm;
    struct stat st;
    if (stat(one.c_str(), &st) != 0) continue;   // 连 stat 都拿不到，别往界面上送
    bool isDir = S_ISDIR(st.st_mode);
    unsigned long sz = (unsigned long)st.st_size;
    if (n) json += ",";
    json += "{\"name\":\"" + sdJsonEscape(safe) + "\",";
    json += "\"dir\":" + String(isDir ? "true" : "false") + ",";
    json += "\"size\":" + String(sz) + "}";
    n++;
  }
  closedir(d);
  return n;
}

static int sdListFileApi(const String& path, String& json, int& n) {
  File dir = SD_MMC.open(path);
  if (!dir) return -1;
  if (!dir.isDirectory()) { dir.close(); return -2; }
  File f = dir.openNextFile();
  while (f && n < SD_MAX_LIST) {
    String nm = sdSafeName(String(f.name()));
    if (nm.length() == 0) { f.close(); f = dir.openNextFile(); continue; }
    if (n) json += ",";
    json += "{\"name\":\"" + sdJsonEscape(nm) + "\",";
    json += "\"dir\":" + String(f.isDirectory() ? "true" : "false") + ",";
    json += "\"size\":" + String((unsigned long)f.size()) + "}";
    n++;
    f.close();
    f = dir.openNextFile();
  }
  if (f) f.close();
  dir.close();
  return n;
}

// 串口 `sd ls` 用：把两种列举方式的结果都打出来
// 只给串口用：把根目录原始条目按名字 hex 打出来，排查残渣时靠它
static void sdDebugRaw() {
  const char* mp = SD_MMC.mountpoint();
  if (!mp || !mp[0]) return;
  DIR* d = opendir(mp);
  if (!d) { Serial.println("[sd] 原始目录打不开"); return; }
  struct dirent* e; int shown = 0;
  while ((e = readdir(d)) != nullptr && shown < 40) {
    unsigned char* p = (unsigned char*)e->d_name;
    char hex[3 * 32 + 1]; int hp = 0;
    for (int i = 0; p[i] && i < 32 && hp < 93; i++) {
      hp += snprintf(hex + hp, sizeof(hex) - hp, "%02X ", p[i]);
    }
    hex[hp] = 0;
    struct stat st; bool ok = false; unsigned long sz = 0;
    String one = String(mp) + "/" + String(e->d_name);
    if (stat(one.c_str(), &st) == 0) { ok = true; sz = (unsigned long)st.st_size; }
    Serial.printf("[sd raw] type=%d stat=%d size=%lu utf8=%d hex=%s\n",
                  (int)e->d_type, ok ? 1 : 0, sz, sdUtf8Ok(e->d_name) ? 1 : 0, hex);
    shown++;
  }
  closedir(d);
}

static void sdDebugList() {
  Serial.printf("[sd] mountpoint=%s\n", SD_MMC.mountpoint());
  String j1 = ""; int n1 = 0;
  int r1 = sdListPosix("/", j1, n1);
  Serial.printf("[sd] opendir 方式：返回 %d，条目 %d 个\n", r1, n1);
  Serial.printf("[sd]   %s\n", j1.c_str());
  String j2 = ""; int n2 = 0;
  int r2 = sdListFileApi("/", j2, n2);
  Serial.printf("[sd] FileAPI 方式：返回 %d，条目 %d 个\n", r2, n2);
  Serial.printf("[sd]   %s\n", j2.c_str());
  sdDebugRaw();
}

// ---------- HTTP 接口 ----------

// GET /sd?path=/            → {"sd":true,"path":"/","total":..,"used":..,"free":..,"count":n,"files":[{name,dir,size}]}
// GET /sd?path=/shots       → 同上
static void handleSdJson() {
  String path = sdNormPath(webServer.hasArg("path") ? webServer.arg("path") : "/");
  if (path.length() == 0) {
    sdSendErr(400, "路径不合法");
    return;
  }
  if (!sdReady) {
    // 没挂上：顺手再试一次（异步，这次请求立刻回 false，上位机置灰按钮）
    sdBeginAsync();
    sdSendJson(200, String("{\"sd\":false,\"retrying\":") +
                     (sdTrying ? "true" : "false") +
                     ",\"path\":\"" + sdJsonEscape(path) + "\",\"count\":0,\"files\":[]}");
    return;
  }

  sdRefreshCapacity();
  String json = "{";
  json += "\"sd\":true,";
  json += "\"path\":\"" + sdJsonEscape(path) + "\",";
  json += "\"total\":" + String((unsigned long)(sdTotalBytes / 1024)) + ",";
  json += "\"used\":" + String((unsigned long)(sdUsedBytes / 1024)) + ",";
  json += "\"free\":" + String((unsigned long)((sdTotalBytes > sdUsedBytes ? sdTotalBytes - sdUsedBytes : 0) / 1024)) + ",";
  json += "\"files\":[";

  int n = 0;
  int r = sdListPosix(path, json, n);
  if (r < 0 || n == 0) {
    int n2 = n;
    int r2 = sdListFileApi(path, json, n2);
    if (r2 == -1 && r < 0 && n == 0) {
      sdSendErr(404, "打不开这个目录");
      return;
    }
    if (r2 == -2 && r < 0 && n == 0) {
      sdSendErr(400, "不是目录");
      return;
    }
    n = n2;
  }

  json += "],\"count\":" + String(n) + "}";
  sdSendJson(200, json);
}

// GET /sd/download?path=/shots/a.jpg  → 文件流
static void handleSdDownload() {
  if (!sdReady) {
    sdSendErr(503, "没有卡");
    return;
  }
  String path = sdNormPath(webServer.arg("path"));
  if (path.length() == 0 || path == "/") {
    sdSendErr(400, "路径不合法");
    return;
  }
  File f = SD_MMC.open(path, FILE_READ);
  if (!f) {
    sdSendErr(404, "没有这个文件");
    return;
  }
  if (f.isDirectory()) {
    f.close();
    sdSendErr(400, "这是目录");
    return;
  }
  String fname = path.substring(path.lastIndexOf('/') + 1);
  sdDownActive = true;   // 通知 loop：这期间别收投屏帧
  webServer.sendHeader("Access-Control-Allow-Origin", "*");
  webServer.sendHeader("Cache-Control", "no-store");
  webServer.sendHeader("Content-Disposition",
                       "attachment; filename=\"download.bin\"; filename*=UTF-8''" +
                       sdUrlEncodeName(fname));
  webServer.streamFile(f, "application/octet-stream");
  f.close();
  sdDownActive = false;
}

// POST /sd/upload?path=/shots/a.jpg  （multipart/form-data，字段名随意）
// 目标路径从查询串取；没给就用上传文件名落到 /shots
static void handleSdUploadChunk() {
  HTTPUpload& up = webServer.upload();

  if (up.status == UPLOAD_FILE_START) {
    sdUpActive  = false;
    sdUpOk      = false;
    sdUpWritten = 0;
    sdUpMsg     = "";
    sdUpPath    = "";
    if (!sdReady) {
      sdUpMsg = "没有卡";
      return;
    }
    String target = sdNormPath(webServer.arg("path"));
    if (target.length() == 0) {
      sdUpMsg = "路径不合法";
      return;
    }
    if (target == "/") {
      String fn = sdSafeName(up.filename);
      if (fn.length() == 0) {
        sdUpMsg = "文件名不合法";
        return;
      }
      target = String(SD_SHOT_DIR "/") + fn;
    }
    // 目标目录不存在就建一层（上位机常传 /shots/xxx）
    int slash = target.lastIndexOf('/');
    if (slash > 0) {
      String dir = target.substring(0, slash);
      if (!SD_MMC.exists(dir)) SD_MMC.mkdir(dir);
    }
    if (SD_MMC.exists(target)) SD_MMC.remove(target);  // 同名覆盖
    sdUpFile = SD_MMC.open(target, FILE_WRITE);
    if (!sdUpFile) {
      sdUpMsg = "卡上写不进去（只读或空间不足）";
      return;
    }
    sdUpPath   = target;
    sdUpActive = true;
    Serial.printf("[sd] upload -> %s\n", target.c_str());
    return;
  }

  if (up.status == UPLOAD_FILE_WRITE) {
    if (!sdUpActive) return;
    size_t n = sdUpFile.write(up.buf, up.currentSize);
    if (n != up.currentSize) {
      sdUpFile.close();
      sdUpActive = false;
      sdUpOk     = false;
      sdUpMsg    = "写入失败（卡满或拔了）";
      return;
    }
    sdUpWritten += n;
    return;
  }

  if (up.status == UPLOAD_FILE_END) {
    if (!sdUpActive) {
      if (sdUpMsg.length() == 0) sdUpMsg = "上传没开始";
      return;
    }
    sdUpFile.flush();
    sdUpFile.close();
    sdUpActive = false;
    sdUpOk     = true;
    sdRefreshCapacity();
    Serial.printf("[sd] upload done %u bytes -> %s\n", (unsigned)sdUpWritten, sdUpPath.c_str());
    return;
  }

  if (up.status == UPLOAD_FILE_ABORTED) {
    if (sdUpActive) {
      sdUpFile.close();
      sdUpActive = false;
    }
    sdUpOk  = false;
    sdUpMsg = "上传被中断";
  }
}

// 上传收尾：把结果告诉上位机
static void handleSdUploadDone() {
  String msg = sdUpOk ? "" : (sdUpMsg.length() ? sdUpMsg : "上传失败");
  String j = "{";
  j += "\"ok\":" + String(sdUpOk ? "true" : "false") + ",";
  j += "\"path\":\"" + sdJsonEscape(sdUpPath) + "\",";
  j += "\"size\":" + String((unsigned long)sdUpWritten);
  if (!sdUpOk) j += ",\"error\":\"" + sdJsonEscape(msg) + "\"";
  j += "}";
  sdSendJson(200, j);
  if (sdUpOk) sdRefreshCapacity();
}

// POST|GET /sd/delete?path=/shots/a.jpg
static void handleSdDelete() {
  if (!sdReady) {
    sdSendErr(503, "没有卡");
    return;
  }
  String path = sdNormPath(webServer.arg("path"));
  if (path.length() == 0 || path == "/") {
    sdSendErr(400, "不允许删根目录");
    return;
  }
  if (!SD_MMC.exists(path)) {
    sdSendErr(404, "没有这个东西");
    return;
  }
  bool isDir = false;
  File f = SD_MMC.open(path);
  if (f) {
    isDir = f.isDirectory();
    f.close();
  }
  bool ok = isDir ? SD_MMC.rmdir(path) : SD_MMC.remove(path);
  if (!ok) {
    sdSendErr(500, isDir ? "删不掉（目录可能非空）" : "删不掉");
    return;
  }
  sdRefreshCapacity();
  Serial.printf("[sd] deleted %s\n", path.c_str());
  sdSendJson(200, String("{\"ok\":true,\"path\":\"") + sdJsonEscape(path) + "\"}");
}

// POST|GET /sd/mkdir?path=/theme
static void handleSdMkdir() {
  if (!sdReady) {
    sdSendErr(503, "没有卡");
    return;
  }
  String path = sdNormPath(webServer.arg("path"));
  if (path.length() == 0 || path == "/") {
    sdSendErr(400, "路径不合法");
    return;
  }
  if (SD_MMC.exists(path)) {
    sdSendJson(200, String("{\"ok\":true,\"path\":\"") + sdJsonEscape(path) + "\",\"existed\":true}");
    return;
  }
  if (!SD_MMC.mkdir(path)) {
    sdSendErr(500, "建不了目录");
    return;
  }
  sdSendJson(200, String("{\"ok\":true,\"path\":\"") + sdJsonEscape(path) + "\"}");
}
// POST /sd/format?confirm=1  → 把卡格成 FAT32 并立即挂载（会清空卡上全部内容）
// 故意要求显式 confirm=1，避免误触
static void handleSdFormat() {
  if (sdFormatting) {
    sdSendJson(200, "{\"ok\":true,\"formatting\":true}");
    return;
  }
  if (!webServer.hasArg("confirm") || webServer.arg("confirm") != "1") {
    sdSendErr(400, "要格式化必须带 confirm=1（会清空卡上全部内容）");
    return;
  }
  sdFormatAsync();
  sdSendJson(200, "{\"ok\":true,\"formatting\":true}");
}

// ---------- 裸读写探针：绕开 FAT，直接读 0 号扇区，看看卡到底怎么了 ----------
// 用来区分三种情况：
//   ① 卡压根不响应（sdmmc_card_init 报错）→ 接线/供电问题
//   ② 初始化成功但读扇区报错 → 数据线（D0）有问题
//   ③ 读得到、头几个字节是 "EXFAT   " → 卡是 exFAT，格成 FAT32 就好
#include <driver/sdmmc_host.h>
#include <sdmmc_cmd.h>

static void sdProbeOne(bool four, uint32_t khz) {
  sdmmc_host_t host     = SDMMC_HOST_DEFAULT();
  host.flags            = four ? SDMMC_HOST_FLAG_4BIT : SDMMC_HOST_FLAG_1BIT;
  host.max_freq_khz     = khz;
  sdmmc_slot_config_t slot = SDMMC_SLOT_CONFIG_DEFAULT();
  slot.clk   = (gpio_num_t)PIN_SD_CLK;
  slot.cmd   = (gpio_num_t)PIN_SD_CMD;
  slot.d0    = (gpio_num_t)PIN_SD_D0;
  slot.d1    = four ? (gpio_num_t)PIN_SD_D1 : GPIO_NUM_NC;
  slot.d2    = four ? (gpio_num_t)PIN_SD_D2 : GPIO_NUM_NC;
  slot.d3    = four ? (gpio_num_t)PIN_SD_D3 : GPIO_NUM_NC;
  slot.width = four ? 4 : 1;
  slot.flags = 0;

  esp_err_t r = sdmmc_host_init();
  if (r != ESP_OK) {
    Serial.printf("[probe] %s@%uk host_init 失败 0x%x\n", four ? "4线" : "1线", (unsigned)khz, r);
    return;
  }
  r = sdmmc_host_init_slot(host.slot, &slot);
  if (r != ESP_OK) {
    Serial.printf("[probe] %s@%uk init_slot 失败 0x%x\n", four ? "4线" : "1线", (unsigned)khz, r);
    sdmmc_host_deinit();
    return;
  }
  sdmmc_card_t* card = (sdmmc_card_t*)calloc(1, sizeof(sdmmc_card_t));
  if (card == nullptr) {
    sdmmc_host_deinit();
    return;
  }
  r = sdmmc_card_init(&host, card);
  if (r != ESP_OK) {
    Serial.printf("[probe] %s@%uk 卡初始化失败 0x%x（卡没应答 → 接线/供电）\n",
                  four ? "4线" : "1线", (unsigned)khz, r);
    sdmmc_host_deinit();
    return;
  }
  Serial.printf("[probe] %s@%uk 初始化 OK，容量 %llu MB，CSD 版本 %d\n", four ? "4线" : "1线",
                (unsigned)khz,
                (unsigned long long)((uint64_t)card->csd.capacity / 2048ULL),
                (int)card->csd.csd_ver);

  uint8_t* buf = (uint8_t*)malloc(512);
  if (buf == nullptr) {
    free(card);
    sdmmc_host_deinit();
    return;
  }
  r = sdmmc_read_sectors(card, buf, 0, 1);
  if (r != ESP_OK) {
    Serial.printf("[probe]   读 0 号扇区失败 0x%x（数据线有问题 / 卡坏）\n", r);
  } else {
    Serial.printf("[probe]   读 0 号扇区 OK：%02X %02X %02X | %c%c%c%c%c%c%c%c\n", buf[0], buf[1],
                  buf[2], buf[3], buf[4], buf[5], buf[6], buf[7], buf[8], buf[9], buf[10]);
    // 写回去同样的内容，验证写通道（写不动就是卡写保护/坏块）
    esp_err_t w = sdmmc_write_sectors(card, buf, 0, 1);
    Serial.printf("[probe]   写 0 号扇区（写回原内容）：%s\n", w == ESP_OK ? "OK" : "失败");
  }
  free(buf);
  free(card);
  sdmmc_host_deinit();
}

static void sdProbeTask(void*) {
  Serial.println("[probe] ==== 开始裸探针 ====");
  sdProbeOne(false, 400);
  sdProbeOne(true, 400);
  Serial.println("[probe] ==== 探针结束 ====");
  vTaskDelete(nullptr);
}

static void sdProbeAsync() {
  xTaskCreatePinnedToCore(sdProbeTask, "sdprobe", 8192, nullptr, 1, nullptr, 0);
}

// ============================================================
// 阶段二：看图 / 离线相册轮播 / 截图存卡
// ------------------------------------------------------------
// 板子只解 JPEG（PNG 等格式由上位机先转成 320x240 的 JPEG 再传上来），
// 这样解码缓冲小、翻页快，不会因为一张大图卡住屏幕。
// ============================================================
static uint32_t albumFailCount   = 0;
static String   albumLastPath    = "";

static bool sdIsJpegName(const String& name) {
  String n = name;
  n.toLowerCase();
  return n.endsWith(".jpg") || n.endsWith(".jpeg");
}

// 把远程路径拼成 SD_MMC 能开的全路径（/sdcard/xxx）
// 只给 opendir/stat 这类 POSIX 调用用。SD_MMC.open() 自己会拼挂载点，
// 传 "/sdcard/xxx" 会变成 "/sdcard/sdcard/xxx"（core 3.3.13 的 VFSImpl::open 里
// temp = _mountpoint + fpath），所以 FS 接口一律传相对卡根的路径。
static String sdFullPath(const String& path) {
  String p = path;
  if (!p.startsWith("/")) p = "/" + p;
  return String(SD_MMC.mountpoint()) + p;
}

// 收集目录里的 JPEG 文件名（跳过目录和残渣），返回个数
static int sdCollectImages(const String& dir, String* out, int maxItems) {
  int n = 0;
  String base = String(SD_MMC.mountpoint()) + dir;
  DIR* d = opendir(base.c_str());
  if (!d) d = opendir((base + "/").c_str());
  if (!d) return 0;
  struct dirent* e;
  while ((e = readdir(d)) != nullptr && n < maxItems) {
    if (!e->d_name || e->d_name[0] == 0) continue;
    String raw = String(e->d_name);
    if (raw == "." || raw == "..") continue;
    if (sdEntryBad(e->d_name)) continue;
    if (!sdIsJpegName(raw)) continue;
    String full = base + "/" + raw;
    struct stat st;
    if (stat(full.c_str(), &st) != 0 || !S_ISREG(st.st_mode)) continue;
    out[n++] = sdSafeName(raw);
  }
  closedir(d);
  // 按名字排序，保证每次轮播顺序稳定
  for (int i = 1; i < n; i++) {
    String k = out[i];
    int j = i - 1;
    while (j >= 0 && out[j] > k) {
      out[j + 1] = out[j];
      j--;
    }
    out[j + 1] = k;
  }
  return n;
}

// 全屏显示卡上的一张 JPEG
// 走的是收帧同一个解码器（TJpgDec），不依赖 LovyanGFX 的文件绘图接口。
// 上位机在「设为屏保 / 加入相册」时会把图片转成 320x240 的 JPEG，
// 所以这里按 1:1 铺满；真塞进一张大图也能画，只是会被屏幕裁掉边。
static bool sdShowImage(const String& path) {
  if (!sdReady) return false;
  File f = SD_MMC.open(path.c_str(), FILE_READ);   // 相对卡根，别用 full
  if (!f || f.isDirectory()) {
    if (f) f.close();
    return false;
  }
  size_t sz = f.size();
  if (sz == 0 || sz > 4u * 1024u * 1024u) {
    f.close();
    Serial.printf("[album] 文件大小不合适: %u\n", (unsigned)sz);
    return false;
  }
  uint8_t* buf = (uint8_t*)heap_caps_malloc(sz, MALLOC_CAP_SPIRAM);
  if (!buf) buf = (uint8_t*)malloc(sz);
  if (!buf) {
    f.close();
    Serial.println("[album] 内存不够，读不进来");
    return false;
  }
  size_t got = f.read(buf, sz);
  f.close();
  if (got != sz) {
    free(buf);
    Serial.println("[album] 读文件没读完");
    return false;
  }
  bool ok = (TJpgDec.drawJpg(0, 0, buf, (uint32_t)sz) == JDR_OK);
  free(buf);
  if (ok) {
    albumLastPath = path;
    Serial.printf("[album] show %s (%u B)\n", path.c_str(), (unsigned)sz);
  } else {
    Serial.printf("[album] decode failed: %s\n", path.c_str());
  }
  return ok;
}

// GET /sd/view?path=/album/a.jpg —— 立刻把这张图铺到屏幕上
static void handleSdView() {
  String path = sdNormPath(webServer.hasArg("path") ? webServer.arg("path") : "");
  if (path.length() == 0) {
    sdSendErr(400, "路径不合法");
    return;
  }
  if (!sdReady) {
    sdBeginAsync();
    sdSendErr(503, "TF 卡还没准备好");
    return;
  }
  if (!sdIsJpegName(path)) {
    sdSendErr(400, "只支持 JPEG（PNG 请先用上位机转成屏幕尺寸的 JPEG）");
    return;
  }
  bool ok = sdShowImage(path);
  if (!ok) {
    sdSendErr(404, "这张图打不开或解不出来");
    return;
  }
  sdSendJson(200, String("{\"ok\":true,\"path\":\"") + sdJsonEscape(path) + "\"}");
}

// /album?on=1&interval=8&dir=/album  —— 开关离线相册
static void handleAlbum() {
  String onArg = webServer.hasArg("on") ? webServer.arg("on") : "";
  String ivArg = webServer.hasArg("interval") ? webServer.arg("interval") : "";
  String dirArg = webServer.hasArg("dir") ? webServer.arg("dir") : "";

  if (dirArg.length()) {
    String d = sdNormPath(dirArg);
    if (d.length() == 0) {
      sdSendErr(400, "目录不合法");
      return;
    }
    albumDir = d;
  }
  if (ivArg.length()) {
    long v = ivArg.toInt();
    if (v < 2) v = 2;
    if (v > 3600) v = 3600;
    albumIntervalMs = (uint32_t)v * 1000UL;
  }
  if (onArg.length()) {
    bool want = (onArg == "1" || onArg == "true" || onArg == "on");
    if (want && !sdReady) {
      sdBeginAsync();
      sdSendErr(503, "TF 卡还没准备好");
      return;
    }
    albumOn = want;
    if (want) {
      albumLastMs = 0;     // 立刻先显示一张，不用等间隔
      albumShown = 0;
      Serial.printf("[album] on, dir=%s, %u s\n", albumDir.c_str(), (unsigned)(albumIntervalMs / 1000));
    } else {
      Serial.println("[album] off");
    }
  }

  int count = 0;
  if (sdReady) {
    static String tmp[SD_MAX_LIST > 64 ? 64 : SD_MAX_LIST];
    count = sdCollectImages(albumDir, tmp, (int)(sizeof(tmp) / sizeof(tmp[0])));
  }
  sdSendJson(200, String("{\"ok\":true,\"on\":") + (albumOn ? "true" : "false") +
                      ",\"interval\":" + String(albumIntervalMs / 1000) +
                      ",\"dir\":\"" + sdJsonEscape(albumDir) + "\"" +
                      ",\"count\":" + String(count) + "}");
}

// loop 每次调一次：没在投屏、屏幕没睡、到点了就换下一张
static void sdAlbumTick() {
  if (!albumOn || !sdReady) return;
  if (screenSleeping || shutdownConfirmActive) return;
  if (sdUpActive || sdDownActive) return;
  // 电脑正在投屏就别抢屏（超过 3 秒没新帧才算空闲）
  bool streaming = (activeClient && activeClient.connected()) &&
                   (lastFrameMs && millis() - lastFrameMs < 3000);
  if (streaming) return;
  if (albumLastMs && millis() - albumLastMs < albumIntervalMs) return;
  albumLastMs = millis();

  static String files[64];
  int n = sdCollectImages(albumDir, files, 64);
  if (n <= 0) {
    if (albumShown == 0) Serial.printf("[album] %s 里没有 jpg\n", albumDir.c_str());
    return;
  }
  int idx = (int)(albumShown % (uint32_t)n);
  if (!sdShowImage(albumDir + "/" + files[idx])) {
    if (++albumFailCount > 6) {
      albumOn = false;
      Serial.println("[album] 连续解不开，已自动停止");
    }
  } else {
    albumFailCount = 0;
  }
  albumShown++;
}

// POST /capture —— 把屏幕上正在显示的这一帧存到卡上
static void handleCapture() {
  if (!sdReady) {
    sdBeginAsync();
    sdSendErr(503, "TF 卡还没准备好");
    return;
  }
  if (!lastFrameLen || !jpegBuffer) {
    sdSendErr(409, "还没有收到过画面，先投屏一下再截图");
    return;
  }
  char name[40];
  unsigned long t = millis() / 1000;
  snprintf(name, sizeof(name), "/shots/%lu-%02lu%02lu.jpg", t,
           (unsigned long)((t / 60) % 60), (unsigned long)(t % 60));
  String path = String(name);
  File f = SD_MMC.open(path.c_str(), FILE_WRITE);   // 相对卡根
  if (!f) {
    sdSendErr(500, "卡上写不进文件");
    return;
  }
  size_t wrote = f.write(jpegBuffer, lastFrameLen);
  f.close();
  if (wrote != lastFrameLen) {
    sdSendErr(500, "写卡没写完");
    return;
  }
  sdRefreshCapacity();
  sdSendJson(200, String("{\"ok\":true,\"path\":\"") + sdJsonEscape(path) +
                      "\",\"size\":" + String((unsigned long)wrote) + "}");
}

// ============================================================
// 壁纸 / 锁屏（3.8.0）
//   GET|POST /wall?show=1&clock=1&path=/theme/screensaver.jpg
//     show=1  立刻把这张图铺到屏上（并记住"壁纸模式"开着）
//     show=0  退出壁纸模式（回到投屏/待机画面）
//     clock=0|1  是否在图上叠时间与日期
//   loop 里每 30 秒重画一次，刷新时间；电脑来帧时自动让位。
// ============================================================

// 在图上画时间与日期（底部一块黑底，时间用 7 段字体，日期用中文 16px）
// 壁纸/相册在台上时，板子上的 BOOT 键要能把它们撤掉 ——
// 不然按了键只发一个 MODE_NEXT，屏幕还停在那张照片上，看起来像"没反应"。
static void sdExitOverlays() {
  bool wasWall = wallActive;
  bool wasAlbum = albumOn;
  if (!wasWall && !wasAlbum) return;
  wallActive = false;
  albumOn = false;
  // 撤掉之后没有电脑画面可画，给一块干净的"等电脑"提示屏，
  // 这样按键的效果肉眼可见。
  tft.fillScreen(TFT_BLACK);
  tft.setTextDatum(textdatum_t::middle_center);
  useChineseFont();
  tft.setTextColor(TFT_WHITE, TFT_BLACK);
  tft.drawString(wasAlbum ? "相册轮播已停" : "壁纸已退出", tft.width() / 2, tft.height() / 2 - 18);
  tft.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
  tft.drawString("在电脑上点「开始投屏」继续", tft.width() / 2, tft.height() / 2 + 22);
  tft.setTextDatum(textdatum_t::top_left);
  Serial.println("[sd] BOOT 键：已退出壁纸/相册，等电脑投屏");
}

// 在壁纸上叠时间与日期：不铺黑底，只在字后面描一圈黑边，
// 这样整张壁纸从头到尾都看得见（以前底部 92px 是纯黑条，等于把下面 38% 的图盖掉了）。
// 时钟样式（0 居中 / 1 左上 / 2 左下 / 3 右下 / 4 顶部居中 / 5 只显示时间）
static void sdWallClockOverlay() {
  time_t now = time(nullptr);
  bool synced = now > 1600000000;     // NTP 没同步时是 1970 年附近
  struct tm tmv;
  localtime_r(&now, &tmv);

  const int W = tft.width();
  const int H = tft.height();

  // 描边：先在周围画一圈黑字再叠白字，任何壁纸上都读得清（不铺黑底，别挡图）
  auto shadowText = [&](const char* txt, int x, int y, textdatum_t datum) {
    tft.setTextDatum(datum);
    tft.setTextColor(TFT_BLACK);
    tft.drawString(txt, x + 1, y);
    tft.drawString(txt, x - 1, y);
    tft.drawString(txt, x, y + 1);
    tft.drawString(txt, x, y - 1);
    tft.drawString(txt, x + 2, y + 2);
    tft.setTextColor(TFT_WHITE);
    tft.drawString(txt, x, y);
  };

  int st = wallStyle;
  if (st < 0 || st > 5) st = 0;

  int         tx  = W / 2, ty = H / 2 - 6;
  textdatum_t tdt = textdatum_t::middle_center;
  int         dx  = W / 2, dy = H / 2 + 38;
  textdatum_t ddt = textdatum_t::middle_center;
  bool        showDate = true;

  switch (st) {
    case 1:  tx = 14;   ty = 34;    tdt = textdatum_t::middle_left;  dx = 14;    dy = 80;    ddt = textdatum_t::middle_left;  break;
    case 2:  tx = 14;   ty = H - 58; tdt = textdatum_t::middle_left; dx = 14;    dy = H - 22; ddt = textdatum_t::middle_left;  break;
    case 3:  tx = W - 14; ty = H - 58; tdt = textdatum_t::middle_right; dx = W - 14; dy = H - 22; ddt = textdatum_t::middle_right; break;
    case 4:  tx = W / 2; ty = 42;   tdt = textdatum_t::middle_center; dx = W / 2; dy = 92;    ddt = textdatum_t::middle_center; break;
    case 5:  showDate = false; break;
    default: break;
  }

  if (synced) {
    char hhmm[8];
    snprintf(hhmm, sizeof(hhmm), "%02d:%02d", tmv.tm_hour, tmv.tm_min);
    tft.setFont(&fonts::Font7);                    // 大号数字，锁屏那种
    shadowText(hhmm, tx, ty, tdt);

    if (showDate) {
      static const char* wd[] = {"周日", "周一", "周二", "周三", "周四", "周五", "周六"};
      char line[40];
      snprintf(line, sizeof(line), "%d月%d日 %s",
               tmv.tm_mon + 1, tmv.tm_mday, wd[tmv.tm_wday % 7]);
      useChineseFont();                            // 16px 中文
      shadowText(line, dx, dy, ddt);
    }
  } else {
    useChineseFont();
    shadowText("时间同步中…", tx, ty, tdt);
  }

  // ---- WiFi 信号（四格竖条）：底部版式挪到右上，其它放左下，避免压字 ----
  bool bottomStyle = (st == 2 || st == 3);
  if (WiFi.status() == WL_CONNECTED) {
    int rssi = WiFi.RSSI();
    int bars = (rssi >= -55) ? 4 : (rssi >= -65) ? 3 : (rssi >= -75) ? 2 : 1;
    const int bw = 5, gap = 3, hi = 16;
    const int bx = bottomStyle ? (W - 10 - (4 * bw + 3 * gap)) : 10;
    const int by = bottomStyle ? 34 : (H - 30);
    for (int i = 0; i < 4; i++) {
      int h = 5 + i * 4;                           // 5/9/13/17
      int x = bx + i * (bw + gap);
      int y = by + hi - h;
      if (i < bars) {
        tft.fillRect(x - 1, y - 1, bw + 2, h + 2, TFT_BLACK);
        tft.fillRect(x, y, bw, h, TFT_WHITE);
      } else {
        tft.fillRect(x, y, bw, h, TFT_BLACK);      // 空格子用黑描出轮廓
        tft.fillRect(x + 1, y + 1, bw - 2, h - 2, 0x39C7);
      }
    }
  }

  // ---- 右上：电量百分比（接了电池才画）----
  if (batMv > BAT_PRESENT_MV) {
    char bat[12];
    snprintf(bat, sizeof(bat), "%d%%", batPct);
    tft.setFont(&fonts::Font4);
    shadowText(bat, W - 8, 8, textdatum_t::top_right);
  }
  tft.setTextDatum(textdatum_t::top_left);
  tft.setTextSize(1);
}

static bool sdWallRender() {
  if (!sdShowImage(wallPath)) return false;
  if (wallClockOn) sdWallClockOverlay();
  wallDrawMs = millis();
  wallActive = true;
  return true;
}

// loop 每次调用：只在"壁纸模式 + 开了时钟 + 没在投屏"时才重画
static void sdWallTick() {
  if (!wallActive || !sdReady || !wallClockOn) return;
  if (screenSleeping || shutdownConfirmActive) return;
  if (sdUpActive || sdDownActive) return;
  if (millis() - wallDrawMs < WALL_CLOCK_REFRESH_MS) return;
  bool streaming = (activeClient && activeClient.connected()) &&
                   (lastFrameMs && millis() - lastFrameMs < 3000);
  if (streaming) return;
  sdWallRender();
}

// GET|POST /wall
static void handleWall() {
  String showArg  = webServer.hasArg("show")  ? webServer.arg("show")  : "";
  String clockArg = webServer.hasArg("clock") ? webServer.arg("clock") : "";
  String pathArg  = webServer.hasArg("path")  ? webServer.arg("path")  : "";
  String styleArg = webServer.hasArg("style") ? webServer.arg("style") : "";

  if (pathArg.length()) {
    String p = sdNormPath(pathArg);
    if (p.length() == 0) { sdSendErr(400, "路径不合法"); return; }
    if (!sdIsJpegName(p)) { sdSendErr(400, "壁纸只支持 JPEG"); return; }
    wallPath = p;
  }
  if (clockArg.length()) {
    wallClockOn = (clockArg == "1" || clockArg == "true" || clockArg == "on");
  }
  if (styleArg.length()) {
    int v = styleArg.toInt();
    if (v < 0) v = 0;
    if (v > 5) v = 5;
    wallStyle = v;
  }
  if (showArg.length()) {
    bool want = (showArg == "1" || showArg == "true" || showArg == "on");
    if (!want) {
      wallActive = false;
    } else {
      if (!sdReady) { sdBeginAsync(); sdSendErr(503, "TF 卡还没准备好"); return; }
      if (!sdWallRender()) { sdSendErr(404, "这张图打不开或解不出来"); return; }
    }
  }

  time_t now = time(nullptr);
  bool synced = now > 1600000000;
  char nb[8] = "";
  if (synced) { struct tm tmv; localtime_r(&now, &tmv); snprintf(nb, sizeof(nb), "%02d:%02d", tmv.tm_hour, tmv.tm_min); }
  sdSendJson(200, String("{\"ok\":true,\"show\":") + (wallActive ? "true" : "false") +
                      ",\"clock\":" + (wallClockOn ? "true" : "false") +
                      ",\"style\":" + String(wallStyle) +
                      ",\"path\":\"" + sdJsonEscape(wallPath) + "\"" +
                      ",\"clockSynced\":" + (synced ? "true" : "false") +
                      ",\"now\":\"" + String(nb) + "\"}");
}
