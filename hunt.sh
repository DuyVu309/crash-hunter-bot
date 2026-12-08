#!/bin/bash
set -e

# ==============================================================================
# 🎯 Crash Hunter 3.0: Antigravity QA + Rabbit 3 Android CLI + Perfetto Engine
# ==============================================================================

BOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="."
MODE="all"          # all, maestro, adb, perf
ENABLE_PERF=0
GENERATE_ONLY=0
DRAFT_MAESTRO=0
NO_BOOTSTRAP=0
KEEP_LOGS=0
DEVICE_OVERRIDE="${ANDROID_SERIAL:-}"

print_help() {
    echo "===================================================================="
    echo " 🎯 Crash Hunter 3.0 CLI — Antigravity QA + Perfetto Engine"
    echo "===================================================================="
    echo "Usage: ./hunt.sh [options]"
    echo ""
    echo "Options:"
    echo "  -d, --dir <path>       Đường dẫn thư mục dự án Android (Mặc định: .)"
    echo "  -m, --mode <mode>      Chế độ: 'all' (Mặc định), 'maestro', 'adb', 'perf'"
    echo "      --perf             Bật Perfetto systemtrace + trace_processor + auto heapdump"
    echo "      --device <serial>  Chỉ định serial thiết bị / emulator / remote device"
    echo "      --no-bootstrap     Bỏ qua bước tự vượt Permission/Consent/Onboarding bằng android layout"
    echo "      --draft-maestro    Dùng android layout sinh nháp .maestro/ vào dự án rồi thoát"
    echo "      --keep-logs        Giữ lại logs/subagent cũ (mặc định sẽ dọn sạch trước khi chạy)"
    echo "      --generate-only    Chỉ sinh scripts/subagent/*.sh, không chạy trên máy"
    echo "  -h, --help             Hiển thị hướng dẫn sử dụng"
    echo ""
    echo "Examples:"
    echo "  ./hunt.sh                             # Quét & chạy toàn bộ trong dự án hiện tại"
    echo "  ./hunt.sh -d ~/MyApp --perf           # Stress test kèm Perfetto + trace_processor"
    echo "  ./hunt.sh -d ~/MyApp -m perf          # Chỉ chạy các case nặng UI/RAM kèm Perfetto"
    echo "  ./hunt.sh -d ~/MyApp --device emulator-5554 -m adb"
    echo "  ./hunt.sh -d ~/MyApp --generate-only  # Chỉ sinh script vào scripts/subagent/"
    echo "===================================================================="
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -d|--dir)
            TARGET_DIR="$2"
            shift 2
            ;;
        -m|--mode)
            MODE="$2"
            shift 2
            ;;
        --perf)
            ENABLE_PERF=1
            shift
            ;;
        --device)
            DEVICE_OVERRIDE="$2"
            shift 2
            ;;
        --keep-logs)
            KEEP_LOGS=1
            shift
            ;;
        --no-bootstrap)
            NO_BOOTSTRAP=1
            shift
            ;;
        --draft-maestro)
            DRAFT_MAESTRO=1
            shift
            ;;
        --generate-only)
            GENERATE_ONLY=1
            shift
            ;;
        -h|--help)
            print_help
            exit 0
            ;;
        *)
            echo "ERROR: Tùy chọn không hợp lệ '$1'"
            print_help
            exit 1
            ;;
    esac
done

case "$MODE" in
    all|maestro|adb|perf) ;;
    *)
        echo "ERROR: Mode không hợp lệ '$MODE' (chọn: all, maestro, adb, perf)"
        exit 1
        ;;
esac

if [ "$MODE" = "perf" ]; then
    ENABLE_PERF=1
fi

TARGET_DIR="$(cd "$TARGET_DIR" && pwd)"

# Đảm bảo ~/.local/bin nằm trong PATH (android CLI, trace_processor, 4 Perfetto scripts)
if [ -d "$HOME/.local/bin" ] && [[ ":$PATH:" != *":$HOME/.local/bin:"* ]]; then
    export PATH="$HOME/.local/bin:$PATH"
fi

echo "===================================================================="
echo " 🚀 Khởi động Crash Hunter 3.0"
echo " 📂 Target Directory: $TARGET_DIR"
echo " ⚙️  Execution Mode:   $MODE (Perfetto: $([ "$ENABLE_PERF" = "1" ] && echo "ON" || echo "OFF"))"
echo "===================================================================="

# 1. Kiểm tra môi trường cơ bản (Python3, ADB)
if ! command -v python3 &> /dev/null; then
    echo "ERROR: Python 3 chưa được cài đặt."
    exit 1
fi

if ! command -v adb &> /dev/null; then
    if [ -d "$HOME/Android/Sdk/platform-tools" ]; then
        export PATH="$PATH:$HOME/Android/Sdk/platform-tools"
    elif [ -n "${ANDROID_HOME:-}" ] && [ -d "$ANDROID_HOME/platform-tools" ]; then
        export PATH="$PATH:$ANDROID_HOME/platform-tools"
    else
        echo "ERROR: Không tìm thấy lệnh 'adb'. Vui lòng cài đặt Android Platform Tools."
        exit 1
    fi
fi

# 2. Khám phá cấu hình tự động (Discovery)
echo "[1/4] Đang quét cấu hình dự án, thiết bị & Perfetto toolchain..."
DISC_ARGS=("$TARGET_DIR")
if [ -n "$DEVICE_OVERRIDE" ]; then
    DISC_ARGS+=(--device "$DEVICE_OVERRIDE")
fi
DISCOVERY_JSON=$(python3 "$BOT_DIR/scripts/core/discovery.py" "${DISC_ARGS[@]}")

read_json_field() {
    echo "$DISCOVERY_JSON" | python3 -c "import sys, json; d=json.load(sys.stdin); v=d.get('$1'); print('' if v is None else v)"
}

PACKAGE_ID=$(read_json_field package_id)
LAUNCHER_ACT=$(read_json_field launcher_activity)
DEVICE_ID=$(read_json_field device_id)
SCREEN_W=$(read_json_field screen_width)
SCREEN_H=$(read_json_field screen_height)
HAS_MAESTRO_CLI=$(read_json_field has_maestro_cli)
MAESTRO_BIN=$(read_json_field maestro_bin)
HAS_PROJECT_MAESTRO=$(read_json_field has_project_maestro)
HAS_ANDROID_CLI=$(read_json_field has_android_cli)
HAS_PERF_KIT=$(read_json_field has_perf_kit)
APP_INSTALLED=$(read_json_field app_installed)
APP_DEBUGGABLE=$(read_json_field app_debuggable)
APP_PROFILEABLE=$(read_json_field app_profileable)

if [ -z "$PACKAGE_ID" ]; then
    echo "ERROR: Không thể tự động phát hiện Application ID. Hãy đảm bảo bạn đang trỏ vào thư mục project Android."
    exit 1
fi

if [ "$GENERATE_ONLY" = "0" ] && [ -z "$DEVICE_ID" ]; then
    echo "ERROR: Không tìm thấy thiết bị Android nào kết nối qua ADB."
    echo "       Gợi ý: chạy 'android emulator start <avd>' hoặc 'android device remote create/connect'."
    exit 1
fi

if [ -n "$DEVICE_ID" ]; then
    export ANDROID_SERIAL="$DEVICE_ID"
fi

echo "     ✔ Target Package:    $PACKAGE_ID"
echo "     ✔ Launcher Activity: ${LAUNCHER_ACT:-.MainActivity}"
echo "     ✔ Active Device:     ${DEVICE_ID:-None (generate-only)}"
echo "     ✔ Resolution:        ${SCREEN_W}x${SCREEN_H}"
echo "     ✔ Maestro CLI:       ${MAESTRO_BIN:-Chưa cài đặt} (Project flows: $HAS_PROJECT_MAESTRO)"
echo "     ✔ Android CLI:       $HAS_ANDROID_CLI | Perfetto Kit: $HAS_PERF_KIT"

if [ "$ENABLE_PERF" = "1" ] && [ "$HAS_PERF_KIT" != "True" ]; then
    echo "WARNING: --perf được bật nhưng chưa thấy trace_processor / record_android_trace / android CLI."
fi

if [ "$ENABLE_PERF" = "1" ] && [ "$APP_DEBUGGABLE" = "True" ] && [ "$APP_PROFILEABLE" != "True" ]; then
    echo "WARNING: Build đang ở chế độ DEBUGGABLE — số liệu FPS/startup từ Perfetto chỉ dùng để debug,"
    echo "         không dùng làm benchmark chính thức (khuyến nghị test perf trên profileable/release build)."
fi

if [ "$GENERATE_ONLY" = "0" ] && [ "$APP_INSTALLED" = "False" ]; then
    echo "WARNING: Package '$PACKAGE_ID' chưa thấy cài trên thiết bị '$DEVICE_ID' (có thể cài bằng 'android run' hoặc './gradlew installDebug')."
fi

# Nếu --draft-maestro: dùng `android layout` sinh nháp `.maestro/` vào dự án rồi thoát
if [ "$DRAFT_MAESTRO" = "1" ]; then
    echo ""
    echo "[2/4] Đang inspect UI bằng 'android layout' để sinh nháp $TARGET_DIR/.maestro/..."
    if [ "$NO_BOOTSTRAP" = "0" ]; then
        python3 "$BOT_DIR/scripts/core/layout_helper.py" bootstrap --package "$PACKAGE_ID" ${DEVICE_ID:+--device "$DEVICE_ID"} >/dev/null 2>&1 || true
    fi
    python3 "$BOT_DIR/scripts/core/layout_helper.py" draft-maestro \
        --output-dir "$TARGET_DIR/.maestro" --package "$PACKAGE_ID" \
        ${DEVICE_ID:+--device "$DEVICE_ID"}
    echo "✅ Đã sinh nháp tại $TARGET_DIR/.maestro/ (bạn có thể tinh chỉnh rồi chạy '-m maestro --perf')."
    exit 0
fi

# Nếu chỉ --generate-only thì sinh script rồi thoát
if [ "$GENERATE_ONLY" = "1" ]; then
    echo ""
    echo "[2/4] Sinh kịch bản vào $TARGET_DIR/scripts/subagent/ (--generate-only)..."
    cd "$TARGET_DIR"
    GEN_ARGS=("$TARGET_DIR" --output-dir "$TARGET_DIR/scripts/subagent")
    [ -n "$DEVICE_ID" ] && GEN_ARGS+=(--device "$DEVICE_ID")
    [ "$ENABLE_PERF" = "1" ] && GEN_ARGS+=(--perf)
    [ "$NO_BOOTSTRAP" = "1" ] && GEN_ARGS+=(--no-bootstrap)
    python3 "$BOT_DIR/scripts/generate_tests.py" "${GEN_ARGS[@]}"
    echo "✅ Hoàn tất sinh kịch bản (chưa thực thi trên thiết bị)."
    exit 0
fi

export ENABLE_PERF

# Dọn logs/subagent cũ trước khi chạy mới để tránh trộn báo cáo từ lần test hoặc dự án trước
if [ "$KEEP_LOGS" = "0" ] && [ -d "$TARGET_DIR/logs/subagent" ]; then
    rm -rf "$TARGET_DIR/logs/subagent/"*
fi
mkdir -p "$TARGET_DIR/logs/subagent"

# 3. Thực thi Engine 1: Maestro Semantic UI (nếu có)
if [ "$MODE" = "all" ] || [ "$MODE" = "maestro" ] || [ "$MODE" = "perf" ]; then
    if [ "$HAS_MAESTRO_CLI" = "True" ] && [ "$HAS_PROJECT_MAESTRO" = "True" ]; then
        echo ""
        echo "[2/4] [Engine 1] Chạy kịch bản Maestro Semantic UI Testing..."
        python3 -c "
import sys; sys.path.insert(0, '$BOT_DIR/scripts/core')
from maestro_runner import MaestroRunner
runner = MaestroRunner(
    package_id='$PACKAGE_ID',
    device_id='$DEVICE_ID' or None,
    maestro_bin='$MAESTRO_BIN',
    log_dir='$TARGET_DIR/logs/subagent',
    enable_perf=($ENABLE_PERF == 1),
)
runner.discover_and_run_all('$TARGET_DIR/.maestro')
"
    else
        if [ "$MODE" = "maestro" ]; then
            echo "WARNING: Bỏ qua Maestro Engine (Maestro CLI chưa cài đặt hoặc project chưa có thư mục .maestro/)."
        fi
    fi
fi

# 4. Thực thi Engine 2: Dynamic ADB Chaos/Stress (+ Perfetto hooks nếu bật)
if [ "$MODE" = "all" ] || [ "$MODE" = "adb" ] || [ "$MODE" = "perf" ]; then
    echo ""
    echo "[3/4] [Engine 2] Sinh và thực thi bộ ADB Chaos/Monkey Fuzzing..."
    cd "$TARGET_DIR"
    GEN_ARGS=("$TARGET_DIR" --output-dir "$TARGET_DIR/scripts/subagent")
    [ -n "$DEVICE_ID" ] && GEN_ARGS+=(--device "$DEVICE_ID")
    [ "$ENABLE_PERF" = "1" ] && GEN_ARGS+=(--perf)
    [ "$NO_BOOTSTRAP" = "1" ] && GEN_ARGS+=(--no-bootstrap)
    python3 "$BOT_DIR/scripts/generate_tests.py" "${GEN_ARGS[@]}"

    if [ "$MODE" = "perf" ]; then
        # Mode 'perf' tập trung chạy các kịch bản nặng UI / Render / Memory + Perfetto
        PERF_TARGETS=(
            03_background_resume_stress
            08_gesture_seek_swipe
            11_tab_switch_fury
            12_long_list_fling_memory
            15_low_memory_chaos
        )
        for cid in "${PERF_TARGETS[@]}"; do
            if [ -f "$TARGET_DIR/scripts/subagent/${cid}.sh" ]; then
                echo ">>> [Perf Mode] Running $cid..."
                bash "$TARGET_DIR/scripts/subagent/${cid}.sh" || true
            fi
        done
    elif [ -f "$TARGET_DIR/scripts/subagent/run_all.sh" ]; then
        bash "$TARGET_DIR/scripts/subagent/run_all.sh" || true
    fi
    cd "$BOT_DIR"
fi

# 5. Phân tích kết quả và xuất Báo Cáo
echo ""
echo "[4/4] Đang tổng hợp báo cáo chẩn đoán..."
REP_ARGS=(
    --log-dir "$TARGET_DIR/logs/subagent"
    --report "$TARGET_DIR/CRASH_REPORT_FINAL.md"
    --package "$PACKAGE_ID"
    --activity "${LAUNCHER_ACT:-.MainActivity}"
    --project-dir "$TARGET_DIR"
)
[ "$ENABLE_PERF" = "1" ] && REP_ARGS+=(--analyze-perf)
python3 "$BOT_DIR/scripts/core/reporter.py" "${REP_ARGS[@]}"

if [ -f "$TARGET_DIR/CRASH_REPORT_FINAL.md" ]; then
    echo ""
    echo "===================================================================="
    echo " 📊 KẾT QUẢ NGHIỆM THU CUỐI CÙNG"
    echo "===================================================================="
    cat "$TARGET_DIR/CRASH_REPORT_FINAL.md"
fi

echo ""
echo "===================================================================="
echo " ✅ Hoàn tất! Báo cáo chi tiết đã lưu tại: $TARGET_DIR/CRASH_REPORT_FINAL.md"
echo "===================================================================="
