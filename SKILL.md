---
name: crash-hunter-bot
description: Kích hoạt quy trình kiểm thử tự động Crash Hunter 3.0 (Maestro Semantic UI + ADB Chaos Fuzzing + Rabbit 3 Android CLI + Perfetto Auto-Perf QA) để săn lỗi Crash, ANR, RAM Leak, UI Jank (`App Deadline Missed`), và Navigation Leak. Phân tích đến từng dòng code nhờ Timber log và Perfetto `trace_processor`.
argument-hint: "[--perf] [--generate-only] [--device <serial>]"
---

# Crash Hunter 3.0 (Antigravity QA + Rabbit 3 + Perfetto Engine)

Khi User yêu cầu chạy "Crash Hunter", "Stress Test", hoặc kiểm thử săn lỗi Crash / ANR / RAM Leak / UI Jank / Nav Leak trên dự án Android:

**Nguyên tắc cốt lõi:** Chỉ kết luận từ bằng chứng log / trace / heap dump thật đã thu được (`logs/subagent/`), không suy đoán.

---

## 1. Bước 0 — Chuẩn Bị Thiết Bị & Build (`android-rabbit-dev-qa`)

1. **Chọn target qua `android` CLI / `adb`**:
   - Kiểm tra `adb devices` (hoặc khởi động emulator bằng `android emulator start <avd>` và chờ `sys.boot_completed = 1`, hoặc kết nối thiết bị thật cloud qua `android device remote` / `android device hub`).
   - Nếu có nhiều thiết bị, luôn truyền `--device <serial>` (hoặc `export ANDROID_SERIAL=<serial>`).
2. **Kiểm tra Build Type (Quy tắc 2-Pass)**:
   - **Pass 1 (Crash / Timber / Logic):** Chạy trên build `debug` để giữ stacktrace + log `Timber_` `(FileName.kt:LineNumber)` rõ ràng.
   - **Pass 2 (Perfetto Jank / Startup / Heap):** Khi đo hiệu năng bằng `--perf`, ưu tiên build `profileable` hoặc `release` (có mapping file); nếu bắt buộc chạy trên `debuggable`, phải ghi rõ caveat về ART/debugger overhead trong báo cáo.
3. **Inspect UI chính xác khi cần viết/sửa Maestro hoặc điều khiển custom flow**:
   - Dùng `android layout --device=<serial> --pretty` trước (nhanh, JSON có cấu trúc); chỉ dùng `android screen capture --annotate` + `android screen resolve` cho WebView/Canvas.

---

## 2. Khởi Động Nhanh (`hunt.sh` CLI)

```bash
# Chạy toàn bộ (Maestro Semantic UI + 16 ADB Chaos Cases)
bash hunt.sh -d /path/to/project

# Chạy toàn bộ KÈM Perfetto systemtrace + trace_processor + auto heapdump
bash hunt.sh -d /path/to/project --perf

# Chạy nhanh bộ Perf-critical cases (03, 08, 11, 12, 15 + Maestro) với Perfetto
bash hunt.sh -d /path/to/project -m perf

# Chỉ định thiết bị cụ thể / Sinh nháp .maestro từ android layout / Chỉ sinh script
bash hunt.sh -d /path/to/project --device emulator-5554 --perf
bash hunt.sh -d /path/to/project --draft-maestro
bash hunt.sh -d /path/to/project --generate-only
```

---

## 3. Cơ Chế Dual-Engine + Perfetto Auto-Perf QA

- **Engine 1 — Maestro Semantic UI (`.maestro/*.yaml`)**: Đo `dumpsys meminfo`, `dumpsys gfxinfo`, `android layout`, backstack, và tùy chọn ghi `.perfetto-trace`.
- **Engine 2 — 16 Kịch Bản Dynamic ADB Chaos (`scripts/subagent/*.sh`)**:
  - Tự động resolve `LAUNCHER_ACTIVITY` và secondary activities (không hardcode `.MainActivity`), có `trap cleanup EXIT` để khôi phục `user_rotation` / `font_scale` và dừng Perfetto session an toàn.
  - Mặc định `hunt.sh` tự dọn `logs/subagent/*` và `[0-9]*.sh` cũ trước khi chạy để không trộn kết quả giữa các lần test hoặc dự án khác (dùng `--keep-logs` nếu muốn giữ log cũ).
  - Khi bật `--perf`: tự động ghi `.perfetto-trace` cho các case nặng UI/render/memory (`03_background_resume_stress`, `08_gesture_seek_swipe`, `11_tab_switch_fury`, `12_long_list_fling_memory`, `15_low_memory_chaos`), và tự động chụp `*_heap.perfetto-trace` (`android profiler heapdump` / `java_heap_dump`) nếu `RAM Delta > 100 MB`.
- **Phân tích bằng `trace_processor` daemon (`scripts/core/perf_profiler.py`)**:
  - Load 1 lần qua `trace_processor server unix --name <id> --daemonize`, chạy 6 kiểm tra chuẩn Google (Trace health & LMK, Startup, `App Deadline Missed` frames, Binder/Monitor contention, `D`/`S` blocked functions, Compose phase breakdown), rồi kill daemon. Tuyệt đối không export sang SQLite.

---

## 4. Triage & Routing Sang Official Skills Sau Khi Có `CRASH_REPORT_FINAL.md`

Đọc `CRASH_REPORT_FINAL.md` và `logs/subagent/*_filtered.txt`:
- **CRASH (`FATAL EXCEPTION` / `OutOfMemoryError`)**: Trích dẫn dòng log thật + `(FileName.kt:LineNumber)` từ Timber và sửa trực tiếp.
- **ANR / Main-thread Binder hoặc Lock Contention**: Chuyển sang skill `anr-audit-and-fix` để rà blocking I/O / lock trên main thread.
- **UI Jank (`App Deadline Missed`) / Compose Recomposition cao (`08`, `11`, `12`)**: Chuyển sang skill `jetpack-compose-performance` (và `android-profiler` nếu cần query `slices.self_dur`).
- **RAM Leak (`> 100 MB` PSS) / Native Leak**: Phân tích `*_heap.perfetto-trace` hoặc chạy bổ sung `cpu_profile` / `heap_profile` theo `android-auto-perf-qa`.
- **Release / R8 Verification**: Dùng `r8-analyzer` kiểm tra keep rules trước khi phát hành.
- **Dọn phiên Remote Device (nếu dùng cloud)**: Nhớ `android device remote disconnect` và `remove` sau khi hoàn tất QA.
