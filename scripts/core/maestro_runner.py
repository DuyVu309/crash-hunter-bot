#!/usr/bin/env python3
import glob
import os
import re
import shutil
import subprocess

from perf_profiler import PerfettoProfiler


class MaestroRunner:
    """
    Điều khiển và thực thi các kịch bản Maestro UI kèm theo Diagnostic Profiling:
    - dumpsys meminfo trước và sau flow (+ auto heapdump khi leak >100MB và bật Perfetto)
    - dumpsys gfxinfo & optional Perfetto systemtrace (.perfetto-trace)
    - dumpsys activity activities (Audit Backstack Leak)
    - android layout snapshot (nếu có `android` CLI)
    - logcat full & filtered (Timber File:Line extraction)
    """

    def __init__(
        self,
        package_id,
        device_id=None,
        maestro_bin=None,
        log_dir="logs/subagent",
        enable_perf=False,
    ):
        self.package_id = package_id
        self.device_id = device_id
        self.maestro_bin = maestro_bin or "maestro"
        self.log_dir = log_dir
        self.enable_perf = enable_perf
        self.profiler = PerfettoProfiler(package_id, device_id=device_id) if enable_perf else None
        self.android_cli = shutil.which("android") or (
            os.path.expanduser("~/.local/bin/android")
            if os.path.isfile(os.path.expanduser("~/.local/bin/android"))
            else None
        )
        os.makedirs(self.log_dir, exist_ok=True)

    def _adb_cmd(self, *args):
        cmd = ["adb"]
        if self.device_id:
            cmd.extend(["-s", self.device_id])
        cmd.extend(args)
        return cmd

    def _extract_pss_mb(self, mem_file):
        if not os.path.isfile(mem_file):
            return 0
        with open(mem_file, "r", errors="ignore") as f:
            for line in f:
                if "TOTAL PSS:" in line:
                    m = re.search(r"TOTAL PSS:\s+(\d+)", line)
                    if m:
                        return int(m.group(1)) // 1024
        return 0

    def run_case(self, yaml_path, case_id):
        print("====================================================================")
        print(f" [*] Maestro Smart Runner: {case_id}")
        print(f"     Target Flow: {yaml_path}")
        print(f"     Perfetto:    {'ON' if self.enable_perf else 'OFF'}")
        print("====================================================================")

        mem_before_file = os.path.join(self.log_dir, f"{case_id}_mem_before.txt")
        mem_after_file = os.path.join(self.log_dir, f"{case_id}_mem_after.txt")
        logcat_full_file = os.path.join(self.log_dir, f"{case_id}_full_logcat.txt")
        logcat_filtered_file = os.path.join(self.log_dir, f"{case_id}_filtered.txt")
        backstack_file = os.path.join(self.log_dir, f"{case_id}_backstack.txt")
        gfx_file = os.path.join(self.log_dir, f"{case_id}_gfx.txt")
        layout_file = os.path.join(self.log_dir, f"{case_id}_layout.json")
        trace_file = os.path.join(self.log_dir, f"{case_id}_perfetto.perfetto-trace")
        heap_file = os.path.join(self.log_dir, f"{case_id}_heap.perfetto-trace")

        # 1. Reset logcat & gfxinfo
        subprocess.run(self._adb_cmd("logcat", "-c"), stderr=subprocess.DEVNULL)
        subprocess.run(
            self._adb_cmd("shell", "dumpsys", "gfxinfo", self.package_id, "reset"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # 2. Record pre-test memory
        with open(mem_before_file, "w") as f:
            subprocess.run(
                self._adb_cmd("shell", "dumpsys", "meminfo", self.package_id),
                stdout=f,
                stderr=f,
            )

        # 3. Optional Perfetto systemtrace start
        trace_session = None
        trace_proc = None
        if self.enable_perf and self.profiler:
            trace_meta = self.profiler.start_system_trace(trace_file)
            if trace_meta:
                trace_session = trace_meta["session_id"]
            elif self.profiler.record_android_trace:
                cmd = [
                    self.profiler.record_android_trace,
                    "-n",
                    "-o",
                    trace_file,
                    "-t",
                    "90s",
                    "-b",
                    "64mb",
                    "sched",
                    "freq",
                    "idle",
                    "am",
                    "wm",
                    "gfx",
                    "view",
                    "binder_driver",
                    "hal",
                    "dalvik",
                    "memory",
                    "-a",
                    self.package_id,
                ]
                if self.device_id:
                    cmd[2:2] = ["-s", self.device_id]
                trace_proc = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )

        # 4. Execute Maestro Flow
        maestro_cmd = [self.maestro_bin]
        if self.device_id:
            maestro_cmd.extend(["--device", self.device_id])
        maestro_cmd.extend(["test", yaml_path])

        status_code = 0
        try:
            res = subprocess.run(maestro_cmd)
            status_code = res.returncode
        except Exception as e:
            print(f"ERROR: Không thể thực thi Maestro: {e}")
            status_code = 1
        finally:
            if trace_session and self.profiler:
                self.profiler.stop_system_trace(trace_session)
            elif trace_proc:
                import signal

                trace_proc.send_signal(signal.SIGINT)
                try:
                    trace_proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    trace_proc.kill()

        # 5. Dump diagnostics
        with open(logcat_full_file, "w") as f:
            subprocess.run(self._adb_cmd("logcat", "-d"), stdout=f, stderr=f)

        with open(mem_after_file, "w") as f:
            subprocess.run(
                self._adb_cmd("shell", "dumpsys", "meminfo", self.package_id),
                stdout=f,
                stderr=f,
            )

        with open(gfx_file, "w") as f:
            subprocess.run(
                self._adb_cmd("shell", "dumpsys", "gfxinfo", self.package_id),
                stdout=f,
                stderr=f,
            )

        try:
            out = subprocess.check_output(
                self._adb_cmd("shell", "dumpsys", "activity", "activities"),
                text=True,
                errors="ignore",
                timeout=15,
            )
            with open(backstack_file, "w") as f:
                for line in out.splitlines():
                    if any(
                        k in line
                        for k in ("Hist", "TaskRecord", "ActivityRecord", f"{self.package_id}/")
                    ):
                        f.write(line + "\n")
        except Exception:
            pass

        if self.android_cli:
            cmd = [self.android_cli, "layout", "--pretty"]
            if self.device_id:
                cmd.extend(["--device", self.device_id])
            try:
                with open(layout_file, "w") as f:
                    subprocess.run(cmd, stdout=f, stderr=subprocess.DEVNULL, timeout=15)
            except Exception:
                pass

        if self.enable_perf and self.profiler:
            delta_mb = self._extract_pss_mb(mem_after_file) - self._extract_pss_mb(mem_before_file)
            if delta_mb > 100:
                print(f"[Perf] RAM Delta +{delta_mb}MB (>100MB) — Capturing JVM heap dump...")
                self.profiler.capture_heap_dump(heap_file)

        # 6. Filter logcat safely in Python (avoid shell quoting pitfalls)
        pattern = re.compile(
            r"Timber_|FATAL EXCEPTION|ANR in|OutOfMemory|SQLite|StrictMode|"
            r"CancellationException|MediaCodec|AudioRecord|AudioCaptureManager|"
            r"NavController|IllegalArgument|IllegalState",
            re.IGNORECASE,
        )
        if os.path.isfile(logcat_full_file):
            with open(logcat_full_file, "r", errors="ignore") as src, open(
                logcat_filtered_file, "w"
            ) as dst:
                for line in src:
                    if pattern.search(line):
                        dst.write(line)

        return status_code

    def discover_and_run_all(self, maestro_dir=".maestro"):
        if not os.path.isdir(maestro_dir):
            print(f"WARNING: Thư mục '{maestro_dir}' không tồn tại.")
            return

        yaml_files = sorted(glob.glob(os.path.join(maestro_dir, "**/*.yaml"), recursive=True))
        yaml_files += sorted(glob.glob(os.path.join(maestro_dir, "**/*.yml"), recursive=True))
        target_files = [f for f in yaml_files if "subflows" not in f]

        if not target_files:
            print(f"WARNING: Không tìm thấy file kịch bản Maestro nào trong {maestro_dir}.")
            return

        print(f"[*] Tìm thấy {len(target_files)} kịch bản Maestro UI testing.")
        for idx, file_path in enumerate(target_files, 1):
            case_id = (
                f"MAESTRO_{idx:02d}_"
                + os.path.basename(file_path).replace(".yaml", "").replace(".yml", "").upper()
            )
            self.run_case(file_path, case_id)
