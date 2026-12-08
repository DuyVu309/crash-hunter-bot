#!/usr/bin/env python3
import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid


def _sanitize_pkg(pkg):
    """Chỉ giữ ký tự hợp lệ của Android package/process name để an toàn khi nội suy vào PerfettoSQL."""
    if not pkg:
        return ""
    return re.sub(r"[^a-zA-Z0-9_.:-]", "", pkg)


class PerfettoProfiler:
    """
    Wrapper tích hợp Android CLI (`android profiler`) + 4 Perfetto helper scripts
    + `trace_processor` daemon mode để chạy Google's 6 Diagnosis Checks.
    """

    TOOL_DIRS = [
        "~/.local/bin",
        "~/.local/share/android-agent-auto-profiler-qa-kit/perfetto-tools",
    ]

    def __init__(self, package_id, device_id=None):
        self.package_id = _sanitize_pkg(package_id)
        self.device_id = device_id or os.environ.get("ANDROID_SERIAL")
        self.android_cli = self._find_bin("android")
        self.trace_processor = self._find_bin("trace_processor")
        self.record_android_trace = self._find_bin("record_android_trace")
        self.java_heap_dump = self._find_bin("java_heap_dump")
        self.cpu_profile = self._find_bin("cpu_profile")
        self.heap_profile = self._find_bin("heap_profile")

    def _find_bin(self, name):
        found = shutil.which(name)
        if found:
            return found
        for base in self.TOOL_DIRS:
            candidate = os.path.join(os.path.expanduser(base), name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def _env_with_serial(self):
        env = os.environ.copy()
        if self.device_id:
            env["ANDROID_SERIAL"] = self.device_id
        return env

    def capture_heap_dump(self, output_path):
        """
        Chụp JVM heap snapshot bằng `android profiler heapdump capture` (ưu tiên)
        hoặc fallback sang `java_heap_dump`.
        """
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        env = self._env_with_serial()

        if self.android_cli and self.package_id:
            cmd = [
                self.android_cli,
                "profiler",
                "heapdump",
                "capture",
                "--process",
                self.package_id,
                "--type",
                "perfetto",
                "--output",
                output_path,
            ]
            if self.device_id:
                cmd.extend(["--device", self.device_id])
            try:
                res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
                if res.returncode == 0 and os.path.exists(output_path):
                    return True, f"android profiler heapdump -> {output_path}"
            except Exception:
                pass

        if self.java_heap_dump and self.package_id:
            cmd = [self.java_heap_dump, "-n", self.package_id, "-o", output_path]
            try:
                res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
                if res.returncode == 0 and os.path.exists(output_path):
                    return True, f"java_heap_dump -> {output_path}"
            except Exception as e:
                return False, str(e)

        return False, "No heap dump tool available (android profiler / java_heap_dump)."

    def start_system_trace(self, output_path, session_id=None, duration_s=None):
        """
        Bắt đầu ghi Perfetto system trace qua `android profiler systemtrace start`.
        Trả về dict metadata (dùng để stop_system_trace) hoặc None nếu không khả dụng.
        """
        if not self.android_cli:
            return None
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        sid = session_id or f"ch_{uuid.uuid4().hex[:10]}"
        cmd = [
            self.android_cli,
            "profiler",
            "systemtrace",
            "start",
            "--session",
            sid,
            "--output",
            output_path,
            "--enable",
            "compose",
        ]
        if self.package_id:
            cmd.extend(["--package", self.package_id])
        if self.device_id:
            cmd.extend(["--device", self.device_id])
        if duration_s:
            cmd.extend(["--duration", str(duration_s)])

        try:
            res = subprocess.run(
                cmd, env=self._env_with_serial(), capture_output=True, text=True, timeout=20
            )
            if res.returncode == 0:
                return {"backend": "android_cli", "session_id": sid, "output": output_path}
        except Exception:
            pass
        return None

    def stop_system_trace(self, session_id):
        """Dừng session systemtrace đang chạy và kéo file .perfetto-trace về."""
        if not self.android_cli or not session_id:
            return False
        cmd = [
            self.android_cli,
            "profiler",
            "systemtrace",
            "stop",
            "--session",
            session_id,
        ]
        if self.device_id:
            cmd.extend(["--device", self.device_id])
        try:
            res = subprocess.run(
                cmd, env=self._env_with_serial(), capture_output=True, text=True, timeout=45
            )
            return res.returncode == 0
        except Exception:
            return False

    def _query_remote_csv(self, session_name, sql):
        """Chạy PerfettoSQL query qua daemon `trace_processor --remote` và trả về list[dict]."""
        cmd = [
            self.trace_processor,
            "query",
            "--no-progress",
            "--quiet",
            "--remote",
            session_name,
            "--format",
            "csv",
            sql,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or f"trace_processor query failed ({res.returncode})")
        text = res.stdout.strip()
        if not text:
            return []
        reader = csv.DictReader(io.StringIO(text))
        return list(reader)

    def analyze_trace(self, trace_path):
        """
        Load trace một lần vào `trace_processor server unix --daemonize`,
        chạy 6 Google Diagnosis Checks, và luôn kill daemon khi xong.
        """
        result = {
            "trace_path": trace_path,
            "analyzed": False,
            "data_loss": 0,
            "lmk_kills": 0,
            "startups": [],
            "frames": [],
            "app_jank_frames": 0,
            "total_frames": 0,
            "max_frame_ms": 0.0,
            "binder_contention": [],
            "blocked_main_states": [],
            "compose_phases": [],
            "warnings": [],
        }

        if not self.trace_processor:
            result["warnings"].append("trace_processor not found on PATH.")
            return result
        if not os.path.isfile(trace_path) or os.path.getsize(trace_path) == 0:
            result["warnings"].append("Trace file missing or empty.")
            return result

        session_name = f"ch_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        start_cmd = [
            self.trace_processor,
            "server",
            "unix",
            "--name",
            session_name,
            "--daemonize",
            "--no-progress",
            "--quiet",
            trace_path,
        ]
        start_res = subprocess.run(start_cmd, capture_output=True, text=True, timeout=60)
        if start_res.returncode != 0:
            result["warnings"].append(
                f"Failed to start trace_processor daemon: {start_res.stderr.strip()}"
            )
            return result

        pkg = self.package_id
        pkg_filter_frames = f"WHERE af.process_name GLOB '{pkg}*'" if pkg else ""
        pkg_filter_binder = f"AND bt.client_process GLOB '{pkg}*'" if pkg else ""
        pkg_filter_proc = f"p.name = '{pkg}'" if pkg else "1=1"
        pkg_filter_startup = f"WHERE s.package = '{pkg}'" if pkg else ""

        try:
            # Check 1: Trace health & LMK
            try:
                rows = self._query_remote_csv(
                    session_name,
                    "INCLUDE PERFETTO MODULE android.memory.lmk; "
                    "SELECT "
                    "(SELECT COALESCE(SUM(st.value), 0) FROM stats AS st "
                    " WHERE st.severity IN ('data_loss', 'error')) AS data_loss, "
                    "(SELECT COUNT(*) FROM android_lmk_events) AS lmk_kills;",
                )
                if rows:
                    result["data_loss"] = int(float(rows[0].get("data_loss") or 0))
                    result["lmk_kills"] = int(float(rows[0].get("lmk_kills") or 0))
            except Exception as e:
                result["warnings"].append(f"Check 1 (health/lmk): {e}")

            # Check 2: Startups
            try:
                rows = self._query_remote_csv(
                    session_name,
                    "INCLUDE PERFETTO MODULE android.startup.startups; "
                    "SELECT s.startup_id, s.package, s.startup_type, "
                    "ROUND(s.dur / 1e6, 2) AS startup_ms "
                    f"FROM android_startups AS s {pkg_filter_startup} "
                    "ORDER BY s.ts DESC LIMIT 5;",
                )
                result["startups"] = rows
            except Exception as e:
                result["warnings"].append(f"Check 2 (startups): {e}")

            # Check 3: Janky frames (App Deadline Missed only)
            try:
                rows = self._query_remote_csv(
                    session_name,
                    "INCLUDE PERFETTO MODULE android.frames.timeline; "
                    "SELECT af.process_name, COUNT(*) AS total_frames, "
                    "SUM(CASE WHEN afts.jank_type GLOB '*App Deadline Missed*' THEN 1 ELSE 0 END) AS app_jank_frames, "
                    "ROUND(MAX(af.dur) / 1e6, 2) AS max_frame_ms "
                    "FROM android_frames AS af "
                    "JOIN actual_frame_timeline_slice AS afts ON af.actual_frame_timeline_id = afts.id "
                    f"{pkg_filter_frames} "
                    "GROUP BY af.process_name "
                    "ORDER BY app_jank_frames DESC LIMIT 5;",
                )
                result["frames"] = rows
                for r in rows:
                    result["total_frames"] += int(float(r.get("total_frames") or 0))
                    result["app_jank_frames"] += int(float(r.get("app_jank_frames") or 0))
                    mf = float(r.get("max_frame_ms") or 0.0)
                    if mf > result["max_frame_ms"]:
                        result["max_frame_ms"] = mf
            except Exception as e:
                result["warnings"].append(f"Check 3 (frames): {e}")

            # Check 4: Binder & Monitor contention on main thread
            try:
                rows = self._query_remote_csv(
                    session_name,
                    "INCLUDE PERFETTO MODULE android.binder; "
                    "INCLUDE PERFETTO MODULE android.monitor_contention; "
                    "SELECT bt.client_process, bt.server_process, bt.aidl_name, "
                    "ROUND(bt.client_dur / 1e6, 2) AS client_ms, "
                    "mc.blocked_thread_name, mc.blocking_thread_name, mc.short_blocked_method "
                    "FROM android_binder_txns AS bt "
                    "LEFT JOIN android_monitor_contention AS mc ON bt.binder_reply_id = mc.binder_reply_id "
                    f"WHERE bt.is_main_thread = 1 {pkg_filter_binder} "
                    "ORDER BY bt.client_dur DESC LIMIT 10;",
                )
                result["binder_contention"] = rows
            except Exception as e:
                result["warnings"].append(f"Check 4 (binder/contention): {e}")

            # Check 5: Main-thread uninterruptible D-state or named blocked functions (>10ms)
            # (Exclude normal idle 'S' sleep where blocked_function is NULL)
            try:
                rows = self._query_remote_csv(
                    session_name,
                    "SELECT ts_state.state, ts_state.io_wait, "
                    "COALESCE(ts_state.blocked_function, '-') AS blocked_function, "
                    "COUNT(*) AS occurrences, "
                    "ROUND(SUM(IIF(ts_state.dur = -1, 0, ts_state.dur)) / 1e6, 2) AS total_ms "
                    "FROM thread_state AS ts_state "
                    "JOIN thread AS t ON ts_state.utid = t.utid "
                    "JOIN process AS p ON t.upid = p.upid "
                    f"WHERE {pkg_filter_proc} AND t.is_main_thread = 1 "
                    "AND (ts_state.state = 'D' OR (ts_state.state = 'S' AND ts_state.blocked_function IS NOT NULL)) "
                    "AND ts_state.dur > 10000000 "
                    "GROUP BY ts_state.state, ts_state.io_wait, ts_state.blocked_function "
                    "ORDER BY total_ms DESC LIMIT 8;",
                )
                result["blocked_main_states"] = rows
            except Exception as e:
                result["warnings"].append(f"Check 5 (thread_state): {e}")

            # Check 6: Jetpack Compose & Draw phases
            try:
                rows = self._query_remote_csv(
                    session_name,
                    "SELECT s.name, COUNT(*) AS count, "
                    "ROUND(SUM(s.dur) / 1e6, 2) AS total_ms, "
                    "ROUND(MAX(s.dur) / 1e6, 2) AS max_ms "
                    "FROM slice AS s "
                    "JOIN thread_track AS tt ON s.track_id = tt.id "
                    "JOIN thread AS t ON tt.utid = t.utid "
                    "JOIN process AS p ON t.upid = p.upid "
                    f"WHERE {pkg_filter_proc} AND t.is_main_thread = 1 AND s.dur >= 0 "
                    "AND (s.name IN ("
                    "'Recomposer:recompose', 'Compose:recompose', "
                    "'AndroidOwner:measureAndLayout', 'AndroidOwner:onMeasure', "
                    "'AndroidOwner:onLayout', 'AndroidOwner:draw', "
                    "'Record View#draw()', 'Compose:onRemembered', 'Compose:onForgotten'"
                    ") OR s.name GLOB 'compose:lazy:prefetch:*') "
                    "GROUP BY s.name ORDER BY total_ms DESC LIMIT 12;",
                )
                result["compose_phases"] = rows
            except Exception as e:
                result["warnings"].append(f"Check 6 (compose): {e}")

            result["analyzed"] = True
        finally:
            subprocess.run(
                [self.trace_processor, "server", "kill", session_name],
                capture_output=True,
                text=True,
                timeout=10,
            )

        return result


def main():
    parser = argparse.ArgumentParser(description="Crash Hunter 3.0 Perfetto Profiler & Triage")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_analyze = sub.add_parser("analyze", help="Analyze a .perfetto-trace via trace_processor")
    p_analyze.add_argument("trace_file", help="Path to .perfetto-trace")
    p_analyze.add_argument("--package", default="", help="Target Android package ID")

    p_heap = sub.add_parser("heapdump", help="Capture JVM heap dump")
    p_heap.add_argument("--package", required=True, help="Target Android package ID")
    p_heap.add_argument("--output", required=True, help="Output file path")
    p_heap.add_argument("--device", default=None, help="ADB serial")

    p_start = sub.add_parser("start-trace", help="Start android profiler systemtrace session")
    p_start.add_argument("--package", default="", help="Target Android package ID")
    p_start.add_argument("--output", required=True, help="Output .perfetto-trace path")
    p_start.add_argument("--session", required=True, help="Session ID")
    p_start.add_argument("--device", default=None, help="ADB serial")
    p_start.add_argument("--duration", type=int, default=None, help="Duration seconds")

    p_stop = sub.add_parser("stop-trace", help="Stop android profiler systemtrace session")
    p_stop.add_argument("--session", required=True, help="Session ID")
    p_stop.add_argument("--device", default=None, help="ADB serial")

    args = parser.parse_args()

    if args.cmd == "analyze":
        profiler = PerfettoProfiler(args.package)
        print(json.dumps(profiler.analyze_trace(args.trace_file), indent=2))
    elif args.cmd == "heapdump":
        profiler = PerfettoProfiler(args.package, device_id=args.device)
        ok, msg = profiler.capture_heap_dump(args.output)
        print(msg)
        sys.exit(0 if ok else 1)
    elif args.cmd == "start-trace":
        profiler = PerfettoProfiler(args.package, device_id=args.device)
        meta = profiler.start_system_trace(
            args.output, session_id=args.session, duration_s=args.duration
        )
        if not meta:
            sys.exit(1)
        print(json.dumps(meta))
    elif args.cmd == "stop-trace":
        profiler = PerfettoProfiler("", device_id=args.device)
        ok = profiler.stop_system_trace(args.session)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
