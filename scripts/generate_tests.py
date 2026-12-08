#!/usr/bin/env python3
import argparse
import glob
import os
import sys

# Thêm đường dẫn core vào sys.path
CORE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "core")
sys.path.insert(0, CORE_DIR)
from discovery import ProjectDiscovery

BASE_TEMPLATE = r"""#!/bin/bash
# __CASE_NAME__
APP_PKG="__APP_PKG__"
LAUNCHER_ACT="__LAUNCHER_ACT__"
LOG_DIR="logs/subagent"
CASE_ID="__CASE_ID__"
DEVICE_ID="__DEVICE_ID__"
ADB="adb __DEVICE_PARAM__"
PERF_PROFILER="__PERF_PROFILER__"
LAYOUT_HELPER="__LAYOUT_HELPER__"
AUTO_BOOTSTRAP="${AUTO_BOOTSTRAP:-__AUTO_BOOTSTRAP__}"
ENABLE_PERF="${ENABLE_PERF:-__ENABLE_PERF__}"
PERF_CASES="${PERF_CASES:-03_background_resume_stress,08_gesture_seek_swipe,11_tab_switch_fury,12_long_list_fling_memory,15_low_memory_chaos}"
MUTATES_SETTINGS="__MUTATES_SETTINGS__"

mkdir -p "$LOG_DIR"
TRACE_FILE="$LOG_DIR/${CASE_ID}_perfetto.perfetto-trace"
TRACE_SESSION="ch_${CASE_ID}_$$"
TRACE_BACKEND=""
TRACE_PID=""

cleanup() {
  if [ "$TRACE_BACKEND" = "android_cli" ] && [ -f "$PERF_PROFILER" ]; then
    python3 "$PERF_PROFILER" stop-trace --session "$TRACE_SESSION" ${DEVICE_ID:+--device "$DEVICE_ID"} >/dev/null 2>&1 || true
    TRACE_BACKEND=""
  elif [ -n "$TRACE_PID" ] && kill -0 "$TRACE_PID" 2>/dev/null; then
    kill -INT "$TRACE_PID" 2>/dev/null || true
    wait "$TRACE_PID" 2>/dev/null || true
    TRACE_PID=""
  fi
  if [ "$MUTATES_SETTINGS" = "1" ]; then
    $ADB shell settings put system user_rotation 0 >/dev/null 2>&1 || true
    $ADB shell settings put system accelerometer_rotation 1 >/dev/null 2>&1 || true
    $ADB shell settings put system font_scale 1.0 >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

should_profile_case() {
  [ "$ENABLE_PERF" = "1" ] || return 1
  [ "$PERF_CASES" = "ALL" ] && return 0
  case ",$PERF_CASES," in
    *",$CASE_ID,"*) return 0 ;;
    *) return 1 ;;
  esac
}

# Tự động tính toán tọa độ theo tỷ lệ màn hình thực tế (Chống toạ độ mù)
RAW_SIZE=$($ADB shell wm size 2>/dev/null | awk '{print $3}' | tail -n 1)
SCREEN_W=$(echo "$RAW_SIZE" | cut -d'x' -f1)
SCREEN_H=$(echo "$RAW_SIZE" | cut -d'x' -f2)
SCREEN_W=${SCREEN_W:-__SCREEN_W__}
SCREEN_H=${SCREEN_H:-__SCREEN_H__}

# Dynamic Relative Coordinates
X_CENTER=$((SCREEN_W * 50 / 100))
X_LEFT=$((SCREEN_W * 20 / 100))
X_RIGHT=$((SCREEN_W * 85 / 100))

Y_TOP_BAR=$((SCREEN_H * 8 / 100))
Y_TOP=$((SCREEN_H * 20 / 100))
Y_CENTER=$((SCREEN_H * 50 / 100))
Y_BOTTOM=$((SCREEN_H * 75 / 100))
Y_BOTTOM_BAR=$((SCREEN_H * 90 / 100))

echo "Starting $CASE_ID: __CASE_NAME__ (Target: $SCREEN_W x $SCREEN_H)"
$ADB logcat -c
$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2

# Tự động vượt Permission / Consent / Onboarding & lấy tọa độ UI thật qua `android layout`
if [ "$AUTO_BOOTSTRAP" = "1" ] && [ -f "$LAYOUT_HELPER" ]; then
  python3 "$LAYOUT_HELPER" bootstrap --package "$APP_PKG" ${DEVICE_ID:+--device "$DEVICE_ID"} >/dev/null 2>&1 || true
fi
if [ -f "$LAYOUT_HELPER" ]; then
  eval "$(python3 "$LAYOUT_HELPER" resolve --shell --package "$APP_PKG" ${DEVICE_ID:+--device "$DEVICE_ID"} 2>/dev/null || true)"
fi

SCROLL_X="${LH_SCROLL_X:-$X_CENTER}"
SCROLL_TOP="${LH_SCROLL_TOP:-$Y_TOP}"
SCROLL_BOTTOM="${LH_SCROLL_BOTTOM:-$Y_BOTTOM}"
SEEK_LEFT="${LH_SEEK_LEFT:-$X_LEFT}"
SEEK_RIGHT="${LH_SEEK_RIGHT:-$X_RIGHT}"
SEEK_Y="${LH_SEEK_Y:-$Y_BOTTOM}"
PRIMARY_X="${LH_PRIMARY_X:-$X_CENTER}"
PRIMARY_Y="${LH_PRIMARY_Y:-$Y_CENTER}"
TAB_COORDS="${LH_TABS:-}"

$ADB shell dumpsys meminfo "$APP_PKG" > "$LOG_DIR/${CASE_ID}_mem_before.txt"
$ADB shell dumpsys gfxinfo "$APP_PKG" reset > /dev/null 2>&1 || true

# Bắt đầu Perfetto System Trace nếu bật --perf và đúng case nặng UI/RAM
if should_profile_case; then
  echo "[Perf] Capturing Perfetto trace for $CASE_ID..."
  if [ -f "$PERF_PROFILER" ] && python3 "$PERF_PROFILER" start-trace \
      --package "$APP_PKG" --output "$TRACE_FILE" --session "$TRACE_SESSION" \
      ${DEVICE_ID:+--device "$DEVICE_ID"} >/dev/null 2>&1; then
    TRACE_BACKEND="android_cli"
  elif command -v record_android_trace >/dev/null 2>&1; then
    record_android_trace -n ${DEVICE_ID:+-s "$DEVICE_ID"} -o "$TRACE_FILE" -t 90s -b 64mb \
      sched freq idle am wm gfx view binder_driver hal dalvik memory -a "$APP_PKG" \
      >"$LOG_DIR/${CASE_ID}_trace_rec.log" 2>&1 &
    TRACE_PID=$!
    TRACE_BACKEND="record_android_trace"
    sleep 1
  fi
fi

# === TEST LOGIC START ===
__LOGIC__
# === TEST LOGIC END ===

# Dừng Perfetto trace trước khi force-stop app
if [ "$TRACE_BACKEND" = "android_cli" ] && [ -f "$PERF_PROFILER" ]; then
  python3 "$PERF_PROFILER" stop-trace --session "$TRACE_SESSION" ${DEVICE_ID:+--device "$DEVICE_ID"} >/dev/null 2>&1 || true
  TRACE_BACKEND=""
elif [ -n "$TRACE_PID" ] && kill -0 "$TRACE_PID" 2>/dev/null; then
  kill -INT "$TRACE_PID" 2>/dev/null || true
  wait "$TRACE_PID" 2>/dev/null || true
  TRACE_PID=""
fi

echo "Dumping diagnostic logs for $CASE_ID..."
$ADB logcat -d > "$LOG_DIR/${CASE_ID}_full_logcat.txt"
$ADB shell dumpsys meminfo "$APP_PKG" > "$LOG_DIR/${CASE_ID}_mem_after.txt"
$ADB shell dumpsys gfxinfo "$APP_PKG" > "$LOG_DIR/${CASE_ID}_gfx.txt"
$ADB shell dumpsys activity activities | grep -E "Hist[[:space:]]+#" > "$LOG_DIR/${CASE_ID}_backstack.txt" || true

if command -v android >/dev/null 2>&1; then
  android layout ${DEVICE_ID:+--device="$DEVICE_ID"} --pretty > "$LOG_DIR/${CASE_ID}_layout.json" 2>/dev/null || true
fi

# Auto-Heapdump khi phát hiện PSS tăng > 100MB lúc bật --perf
if [ "$ENABLE_PERF" = "1" ] && [ -f "$PERF_PROFILER" ]; then
  PSS_B=$(grep -i "TOTAL PSS:" "$LOG_DIR/${CASE_ID}_mem_before.txt" | head -n1 | awk '{print $3}' 2>/dev/null || echo 0)
  PSS_A=$(grep -i "TOTAL PSS:" "$LOG_DIR/${CASE_ID}_mem_after.txt" | head -n1 | awk '{print $3}' 2>/dev/null || echo 0)
  PSS_B=${PSS_B:-0}; PSS_A=${PSS_A:-0}
  if [ "$PSS_A" -gt 0 ] && [ "$PSS_B" -gt 0 ]; then
    DELTA_MB=$(( (PSS_A - PSS_B) / 1024 ))
    if [ "$DELTA_MB" -gt 100 ]; then
      echo "[Perf] RAM Delta +${DELTA_MB}MB (>100MB) — Capturing JVM heap dump..."
      python3 "$PERF_PROFILER" heapdump --package "$APP_PKG" \
        --output "$LOG_DIR/${CASE_ID}_heap.perfetto-trace" \
        ${DEVICE_ID:+--device "$DEVICE_ID"} >/dev/null 2>&1 || true
    fi
  fi
fi

# Filter logs (Tóm gọn Timber_ và các lỗi runtime nghiêm trọng)
grep -i "Timber_\|FATAL EXCEPTION\|ANR in\|OutOfMemory\|SQLite\|StrictMode\|CancellationException\|MediaCodec\|ExoPlayer\|Media3\|AudioRecord\|NavController\|IllegalArgument\|IllegalState" "$LOG_DIR/${CASE_ID}_full_logcat.txt" > "$LOG_DIR/${CASE_ID}_filtered.txt" || true

$ADB shell am force-stop "$APP_PKG"
echo "$CASE_ID complete."
"""


def build_scripts(deep_links, secondary_activities=None):
    secondary_act = secondary_activities[0] if secondary_activities else None
    secondary_launch_cmd = (
        f'$ADB shell am start -n "$APP_PKG/{secondary_act}" 2>/dev/null || $ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"'
        if secondary_act
        else '$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"'
    )

    scripts = {
        "01_lifecycle_rotation": (
            "App Lifecycle & Screen Rotation Stress",
            True,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 3
for i in {1..15}; do
  $ADB shell input keyevent KEYCODE_HOME
  sleep 1
  $ADB shell input keyevent KEYCODE_APP_SWITCH
  sleep 1
  $ADB shell monkey -p "$APP_PKG" -c android.intent.category.LAUNCHER 1
  sleep 2
  $ADB shell settings put system accelerometer_rotation 0
  $ADB shell settings put system user_rotation 1
  sleep 1
  $ADB shell settings put system user_rotation 0
  sleep 1
done""",
        ),
        "02_monkey_chaos": (
            "Native ADB Monkey Chaos Crash Hunting",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
$ADB shell monkey -p "$APP_PKG" \\
  --pct-touch 40 \\
  --pct-motion 25 \\
  --pct-appswitch 15 \\
  --pct-syskeys 5 \\
  --pct-nav 10 \\
  --pct-majornav 5 \\
  --ignore-crashes \\
  --ignore-timeouts \\
  --throttle 100 \\
  -v 5000""",
        ),
        "03_background_resume_stress": (
            "Background / Foreground Lifecycle & Resume Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
for i in {1..10}; do
  # Interact on primary screen then background & resume rapidly
  $ADB shell input tap $PRIMARY_X $PRIMARY_Y
  sleep 1
  $ADB shell input keyevent KEYCODE_HOME
  sleep 1
  $ADB shell monkey -p "$APP_PKG" -c android.intent.category.LAUNCHER 1
  sleep 1
  $ADB shell input swipe $SCROLL_X $SCROLL_BOTTOM $SCROLL_X $SCROLL_TOP 150
  sleep 1
done""",
        ),
        "04_network_drop_stress": (
            "Network Drop & Recovery during Background Work",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
for i in {1..8}; do
  $ADB shell cmd connectivity airplane-mode enable 2>/dev/null || $ADB shell svc wifi disable
  sleep 2
  $ADB shell cmd connectivity airplane-mode disable 2>/dev/null || $ADB shell svc wifi enable
  sleep 4
done""",
        ),
        "05_rapid_tap_concurrency": (
            "Rapid UI Tap & Double-Click Concurrency Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
for i in {1..15}; do
  $ADB shell input tap $X_RIGHT $Y_TOP_BAR
  sleep 0.15
  $ADB shell input tap $X_RIGHT $Y_TOP_BAR
  sleep 0.3
  $ADB shell input tap $PRIMARY_X $PRIMARY_Y
  sleep 0.3
done""",
        ),
        "06_search_ime_input": (
            "Search Input & IME Keyboard Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
$ADB shell input tap $X_CENTER $Y_TOP_BAR
sleep 1
for i in {1..5}; do
  $ADB shell input text "Stress_Query_$i"
  sleep 0.5
  for j in {1..20}; do $ADB shell input keyevent 67; done
  sleep 0.2
done
$ADB shell input keyevent KEYCODE_BACK""",
        ),
        "07_nav_backstack_spam": (
            "Navigation & Fast Backstack Pop Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
for i in {1..25}; do
  $ADB shell input tap $PRIMARY_X $PRIMARY_Y
  sleep 0.3
  $ADB shell input keyevent KEYCODE_BACK
  sleep 0.2
  $ADB shell input tap $X_RIGHT $Y_TOP_BAR
  sleep 0.3
  $ADB shell input keyevent KEYCODE_BACK
  sleep 0.2
done""",
        ),
        "08_gesture_seek_swipe": (
            "Horizontal Gesture / Seekbar / Pager Swipe Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
$ADB shell input tap $PRIMARY_X $PRIMARY_Y
sleep 2
for i in {1..20}; do
  $ADB shell input tap $X_CENTER $Y_BOTTOM_BAR
  sleep 0.2
  $ADB shell input swipe $SEEK_LEFT $SEEK_Y $SEEK_RIGHT $SEEK_Y 80
  sleep 0.1
  $ADB shell input swipe $SEEK_RIGHT $SEEK_Y $SEEK_LEFT $SEEK_Y 80
  sleep 0.1
done""",
        ),
        "09_modal_sheet_spam": (
            "ModalBottomSheet & Dialog Spam Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
for i in {1..25}; do
  $ADB shell input tap $X_RIGHT $Y_CENTER
  sleep 0.3
  $ADB shell input tap $X_CENTER $Y_TOP_BAR
  sleep 0.2
done""",
        ),
        "10_process_kill_restore": (
            "Process Force-Stop & State Restoration Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
$ADB shell input tap $PRIMARY_X $PRIMARY_Y
sleep 1
$ADB shell am force-stop "$APP_PKG"
sleep 2
$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2""",
        ),
        "11_tab_switch_fury": (
            "Multi-Tab Fast Switching Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
if [ -n "$TAB_COORDS" ]; then
  for i in {1..15}; do
    for pt in $TAB_COORDS; do
      tx=${pt%,*}
      ty=${pt#*,}
      $ADB shell input tap "$tx" "$ty"
      sleep 0.1
    done
  done
else
  for i in {1..20}; do
    $ADB shell input tap $((SCREEN_W * 20 / 100)) $Y_BOTTOM_BAR
    sleep 0.08
    $ADB shell input tap $((SCREEN_W * 50 / 100)) $Y_BOTTOM_BAR
    sleep 0.08
    $ADB shell input tap $((SCREEN_W * 80 / 100)) $Y_BOTTOM_BAR
    sleep 0.08
  done
fi""",
        ),
        "12_long_list_fling_memory": (
            "Long List Fling & PSS Memory Stress",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
for i in {1..30}; do
  $ADB shell input swipe $SCROLL_X $SCROLL_BOTTOM $SCROLL_X $SCROLL_TOP 80
  sleep 0.1
  $ADB shell input swipe $SCROLL_X $SCROLL_TOP $SCROLL_X $SCROLL_BOTTOM 80
  sleep 0.1
done""",
        ),
        "13_secondary_activity_race": (
            "Secondary Activity Launch & Back Race",
            False,
            f"""for i in {{1..10}}; do
  {secondary_launch_cmd}
  sleep 0.5
  $ADB shell input keyevent KEYCODE_BACK
  sleep 0.2
  $ADB shell input keyevent KEYCODE_BACK
  sleep 0.3
done""",
        ),
        "14_config_font_scale": (
            "Theme & Font Scale Configuration Stress",
            True,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
for i in {1..8}; do
  $ADB shell settings put system font_scale 1.3
  sleep 1
  $ADB shell settings put system font_scale 1.0
  sleep 1
done""",
        ),
        "15_low_memory_chaos": (
            "Low Memory Trim + Chaos Monkey",
            False,
            """$ADB shell am start -n "$APP_PKG/$LAUNCHER_ACT"
sleep 2
for i in {1..5}; do
  $ADB shell am send-trim-memory "$APP_PKG" RUNNING_CRITICAL
  sleep 1
  $ADB shell monkey -p "$APP_PKG" --pct-touch 50 --pct-motion 30 --pct-appswitch 20 -v 500
  sleep 1
done""",
        ),
    }

    if deep_links:
        links_payload = "\n".join(
            [
                f'  $ADB shell am start -W -a android.intent.action.VIEW -d "{link}/fuzz_$i" "$APP_PKG"\n  sleep 0.3'
                for link in deep_links
            ]
        )
        scripts["16_auto_deeplink_bom"] = (
            "DeepLink Fuzzing Bomb",
            False,
            f"""for i in {{1..15}}; do
{links_payload}
done""",
        )

    return scripts


def generate(
    target_dir=".",
    output_dir="scripts/subagent",
    device_id=None,
    enable_perf=False,
    auto_bootstrap=True,
):
    discovery = ProjectDiscovery(target_dir, device_id=device_id)
    env_info = discovery.discover_all()

    app_pkg = env_info["package_id"] or "com.example.app"
    launcher_act = env_info["launcher_activity"] or ".MainActivity"
    secondary_acts = env_info.get("secondary_activities") or []
    active_device = env_info["device_id"] or ""
    screen_w = env_info["screen_width"]
    screen_h = env_info["screen_height"]
    deep_links = env_info["deep_links"]
    device_param = f"-s {active_device}" if active_device else ""
    perf_profiler_path = os.path.join(CORE_DIR, "perf_profiler.py")
    layout_helper_path = os.path.join(CORE_DIR, "layout_helper.py")
    reporter_path = os.path.join(CORE_DIR, "reporter.py")

    print("[*] Đã tự động phát hiện:")
    print(f"    - Package ID:        {app_pkg}")
    print(f"    - Launcher Activity: {launcher_act}")
    print(f"    - Device:            {active_device or 'Default ADB Device'}")
    print(f"    - Screen Resolution: {screen_w}x{screen_h}")
    print(f"    - Perfetto Kit:      {'Available' if env_info['has_perf_kit'] else 'Not found'}")
    if deep_links:
        print(f"    - DeepLinks:         {', '.join(deep_links)}")

    scripts = build_scripts(deep_links, secondary_activities=secondary_acts)

    os.makedirs(output_dir, exist_ok=True)
    # Xóa các script cũ trong output_dir để tránh lẫn kịch bản của dự án/phiên bản khác
    for old_sh in glob.glob(os.path.join(output_dir, "[0-9]*.sh")):
        try:
            os.remove(old_sh)
        except OSError:
            pass

    os.makedirs(os.path.join(target_dir, "logs/subagent"), exist_ok=True)

    for case_id, (name, mutates_settings, logic) in scripts.items():
        content = BASE_TEMPLATE
        replacements = {
            "__CASE_ID__": case_id,
            "__CASE_NAME__": name,
            "__APP_PKG__": app_pkg,
            "__LAUNCHER_ACT__": launcher_act,
            "__DEVICE_ID__": active_device,
            "__DEVICE_PARAM__": device_param,
            "__SCREEN_W__": str(screen_w),
            "__SCREEN_H__": str(screen_h),
            "__PERF_PROFILER__": perf_profiler_path,
            "__LAYOUT_HELPER__": layout_helper_path,
            "__AUTO_BOOTSTRAP__": "1" if auto_bootstrap else "0",
            "__ENABLE_PERF__": "1" if enable_perf else "0",
            "__MUTATES_SETTINGS__": "1" if mutates_settings else "0",
            "__LOGIC__": logic,
        }
        for key, val in replacements.items():
            content = content.replace(key, val)

        file_path = os.path.join(output_dir, f"{case_id}.sh")
        with open(file_path, "w") as f:
            f.write(content)
        os.chmod(file_path, 0o755)

    master = f"""#!/bin/bash
set -e
mkdir -p logs/subagent
APP_PKG="{app_pkg}"
LAUNCHER_ACT="{launcher_act}"
ENABLE_PERF="${{ENABLE_PERF:-{'1' if enable_perf else '0'}}}"
export ENABLE_PERF

echo "===================================================================="
echo " 🚀 Crash Hunter 3.0: Running All Stress Test Cases for $APP_PKG"
echo " Launcher: $LAUNCHER_ACT | Resolution: {screen_w}x{screen_h} | Perfetto: $ENABLE_PERF"
echo "===================================================================="

for case_sh in $(ls "{output_dir}"/[0-9]*.sh | sort); do
    cid=$(basename "$case_sh" .sh)
    echo ""
    echo ">>> Running $cid..."
    bash "$case_sh" || true
done

if [ -f "{reporter_path}" ]; then
    PERF_FLAG=""
    [ "$ENABLE_PERF" = "1" ] && PERF_FLAG="--analyze-perf"
    python3 "{reporter_path}" --log-dir logs/subagent --report CRASH_REPORT_FINAL.md \
        --package "$APP_PKG" --activity "$LAUNCHER_ACT" --project-dir "{os.path.abspath(target_dir)}" \
        $PERF_FLAG
fi
"""

    master_path = os.path.join(output_dir, "run_all.sh")
    with open(master_path, "w") as f:
        f.write(master)
    os.chmod(master_path, 0o755)
    print(f"[*] Đã sinh xong {len(scripts)} kịch bản test (app-agnostic) trong {output_dir}/")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Crash Hunter 3.0 Test Generator")
    parser.add_argument("target_dir", nargs="?", default=".", help="Android project directory")
    parser.add_argument("--output-dir", default="scripts/subagent", help="Generated scripts dir")
    parser.add_argument("--device", default=None, help="ADB serial")
    parser.add_argument("--perf", action="store_true", help="Enable Perfetto tracing hooks")
    parser.add_argument("--no-bootstrap", action="store_true", help="Skip android layout bootstrap")
    args = parser.parse_args()

    generate(
        target_dir=args.target_dir,
        output_dir=args.output_dir,
        device_id=args.device,
        enable_perf=args.perf,
        auto_bootstrap=not args.no_bootstrap,
    )
