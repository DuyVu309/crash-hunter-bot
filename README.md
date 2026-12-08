# 🎯 Crash Hunter 3.0 — Antigravity QA + Rabbit 3 + Perfetto Engine

Hệ thống kiểm thử tự động toàn diện dành cho Android, kết hợp **Maestro Semantic UI Testing**, **Dynamic ADB Chaos/Monkey Fuzzing**, **Google `android` CLI (Rabbit 2/3)** và **Perfetto `trace_processor` Auto-Perf QA** để săn và chẩn đoán tận gốc: **Crash (FATAL/ANR)**, **RAM/Native Leak**, **UI Jank (`App Deadline Missed`)**, **Navigation Backstack Leak**, và **Binder/Compose Bottlenecks**.

---

## ⚡ Tính Năng Mới Trên Crash Hunter 3.0

1. **Dual-Engine + Perfetto Auto-Perf QA (`--perf` / `-m perf`)**:
   - **Engine 1 (Maestro Semantic UI)**: Thực thi `.maestro/*.yaml`, chụp `dumpsys meminfo`, `dumpsys gfxinfo`, `android layout --pretty`, backstack và Perfetto system trace.
   - **Engine 2 (16 Kịch Bản Dynamic ADB Chaos)**: Tự động resolve **Launcher Activity** (không hardcode `.MainActivity`), nội suy tọa độ theo `wm size`, và gắn `trap cleanup` tự khôi phục rotation/font scale nếu bị ngắt giữa chừng.
   - **Perfetto Tracing & `trace_processor` Daemon (`scripts/core/perf_profiler.py`)**: Ghi `.perfetto-trace` cho các kịch bản nặng UI/render/memory (`03`, `08`, `11`, `12`, `15`), load một lần vào `trace_processor server unix --daemonize` để chạy 6 kiểm tra chuẩn Google (Data Loss & LMK, Startup, `App Deadline Missed`, Binder/Monitor Contention, Blocked `D`/`S` thread state, Compose phases).
   - **Auto JVM Heap Dump**: Tự động chụp `*_heap.perfetto-trace` qua `android profiler heapdump capture` hoặc `java_heap_dump` ngay khi phát hiện `RAM Delta > 100 MB` trước khi `force-stop` app.
2. **Tích Hợp Android Studio Rabbit 3 & `android` CLI**:
   - Hỗ trợ chọn target qua `--device <serial>` / `ANDROID_SERIAL` (tương thích emulator, USB và `android device remote` / `android device hub`).
   - Tự phát hiện build type (`debuggable` vs `profileable`) và cảnh báo trong báo cáo nếu benchmark trên bản debuggable.
3. **Báo Cáo Hợp Nhất + Skill Routing (`CRASH_REPORT_FINAL.md`)**:
   - Tổng hợp bảng Crashes/ANR, RAM Delta, Perfetto/Gfx Jank, `Timber_` `(FileName.kt:LineNumber)`, chi tiết Perfetto Diagnosis và gợi ý routing sang official Google skills (`anr-audit-and-fix`, `jetpack-compose-performance`, `r8-analyzer`, `android-profiler`).

---

## 🚀 Cách Dùng Nhanh (CLI Runner)

```bash
# 1. Chạy toàn bộ (Maestro + 16 ADB Chaos Cases):
./hunt.sh -d /path/to/your/AndroidProject

# 2. Chạy toàn bộ KÈM Perfetto systemtrace + trace_processor + auto heapdump:
./hunt.sh -d /path/to/your/AndroidProject --perf

# 3. Chạy nhanh mode Perf (chỉ các case nặng UI/RAM 03, 08, 11, 12, 15 + Maestro):
./hunt.sh -d /path/to/your/AndroidProject -m perf

# 4. Chỉ định device cụ thể (emulator / remote physical device):
./hunt.sh -d /path/to/your/AndroidProject --device emulator-5554 --perf

# 5. Chỉ sinh script vào scripts/subagent/ (không chạy trên thiết bị):
./hunt.sh -d /path/to/your/AndroidProject --generate-only
```

### Quy Trình 2-Pass Khuyến Nghị
- **Pass 1 (Tìm Crash & Logic Bug):** Build `debug` + chạy `./hunt.sh -d <project>` để bắt `FATAL EXCEPTION` và dòng code `Timber_` `(FileName.kt:LineNumber)`.
- **Pass 2 (Đo Jank, Startup & Memory thật):** Build `profileable` hoặc `release` + chạy `./hunt.sh -d <project> -m perf` để phân tích chính xác qua Perfetto `trace_processor`.

---

## 📋 Danh Mục 16 Kịch Bản ADB Chaos Fuzzing

| Mã Case | Tên Kịch Bản | Perfetto Hook (`--perf`) | Mục Tiêu & Cơ Chế Kiểm Thử |
|---|---|---|---|
| `01_lifecycle` | App Lifecycle & Rotation | - | Xoay màn hình 0°/90°, Home/App Switch, tự khôi phục rotation khi thoát |
| `02_monkey_stress` | Native ADB Monkey | - | 5000 random touch/gesture events (throttle 100ms) |
| `03_recording_service_stress` | Foreground Service Stress | Auto Trace | Service chạy nền, Pause/Resume/Stop, MediaCodec & Notification |
| `04_network_toggle_workmanager` | Network Drop & WorkManager | - | Bật/tắt WiFi/Airplane khi Worker nền đang chạy |
| `05_folder_db_io_stress` | Room Database Rapid Mutations | - | Thao tác ghi/tạo nhanh để phát hiện khóa DB / SQLiteBusyException |
| `06_search_ime_stress` | Search IME & Keyboard Stress | - | Gõ query & Backspace spam liên tục |
| `07_navigation_backstack_spam` | Navigation Backstack Spam | - | Nhấn Back cực nhanh kiểm tra Duplicate Activity / ViewModel leak |
| `08_audio_player_timeline_seek` | Player Timeline Seekbar | Auto Trace | Kéo thanh Seekbar liên tục để đo Compose Recomposition & Jank |
| `09_bottom_sheet_modal_spam` | BottomSheet & Dialog Spam | - | Đóng mở liên tục BottomSheet/Dialog để bắt lỗi WindowManager leak |
| `10_upload_worker_kill_restore` | Upload Worker Kill & Restore | - | Ép dừng tiến trình khi đang chạy, kiểm tra khôi phục trạng thái |
| `11_tab_switch_fury` | Multi-Tab Fast Switching | Auto Trace | Chuyển tab liên tục để kiểm tra frame drop & binder contention |
| `12_oom_large_note_stress` | Long List Fling & PSS Memory | Auto Trace | Cuộn danh sách quán tính lớn, đo LazyLayout jank & RAM PSS |
| `13_paywall_back_race` | Paywall Navigation Race | - | Mở Paywall rồi bấm Back tức thì để bắt lỗi Race Condition |
| `14_locale_config_change` | Theme & Font Scale Stress | - | Đổi `font_scale`, tự khôi phục về `1.0` khi kết thúc |
| `15_full_chaos_monkey` | Memory Trimming & Monkey | Auto Trace | `am send-trim-memory RUNNING_CRITICAL` + Monkey, kiểm tra LMK |
| `16_auto_deeplink_bom` | DeepLink Bomb | - | Tự động sinh nếu phát hiện DeepLink scheme trong AndroidManifest |

---

## 💡 Bí Kíp Tối Ưu Với Timber (Truy Vết Đến Từng Dòng Code)

Để Crash Hunter nhặt ra **CHÍNH XÁC dòng code gây lỗi** `(FileName.kt:LineNumber)` trên báo cáo Markdown:

```kotlin
if (BuildConfig.DEBUG) {
    Timber.plant(object : Timber.DebugTree() {
        override fun log(priority: Int, tag: String?, message: String, t: Throwable?) {
            val element = Throwable().stackTrace.getOrNull(5)
            val customMessage = if (element != null) {
                "(${element.fileName}:${element.lineNumber}) $message"
            } else message
            super.log(priority, tag, customMessage, t)
        }
    })
}
```
