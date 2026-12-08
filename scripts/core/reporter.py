#!/usr/bin/env python3
import argparse
import glob
import os
import re

from discovery import ProjectDiscovery
from perf_profiler import PerfettoProfiler


def _fmt_ms(val):
    try:
        return f"{float(val):.2f}"
    except (TypeError, ValueError):
        return str(val)


class CrashReporter:
    """
    Phân tích toàn bộ log trong logs/subagent/ và tổng hợp báo cáo Crash Hunter 3.0 Markdown:
    - Tính Delta RAM PSS (+ kiểm tra JVM heap dump nếu có)
    - Bắt ngoại lệ FATAL EXCEPTION, OOM, ANR
    - Bóc tách Timber (FileName.kt:LineNumber)
    - Đếm instance Launcher Activity trong Backstack (deduplicate theo ActivityRecord ID / Hist #)
    - Phân tích `*_gfx.txt` & Perfetto `.perfetto-trace` qua `trace_processor` daemon
    - Đề xuất routing động sang official Google skills
    """

    def __init__(
        self,
        log_dir="logs/subagent",
        report_file="CRASH_REPORT_FINAL.md",
        package_id=None,
        launcher_activity=None,
        project_dir=None,
        analyze_perf=False,
    ):
        self.log_dir = log_dir
        self.report_file = report_file
        self.package_id = package_id
        self.launcher_activity = launcher_activity or ".MainActivity"
        self.project_dir = project_dir
        self.analyze_perf = analyze_perf

    def extract_pss(self, file_path):
        if not os.path.exists(file_path):
            return 0
        with open(file_path, "r", errors="ignore") as f:
            for line in f:
                if "TOTAL PSS:" in line:
                    match = re.search(r"TOTAL PSS:\s+(\d+)", line)
                    if match:
                        return int(match.group(1)) // 1024
        return 0

    def extract_gfx_summary(self, file_path):
        """Đọc số frame tổng và janky frames từ `dumpsys gfxinfo`."""
        if not os.path.exists(file_path):
            return None
        total_frames = None
        janky_frames = None
        janky_pct = None
        with open(file_path, "r", errors="ignore") as f:
            for line in f:
                m_total = re.search(r"Total frames rendered:\s+(\d+)", line)
                if m_total:
                    total_frames = int(m_total.group(1))
                m_jank = re.search(
                    r"Janky frames:\s+(\d+)\s*\(([\d.]+)%\)", line
                )
                if m_jank:
                    janky_frames = int(m_jank.group(1))
                    janky_pct = float(m_jank.group(2))
        if total_frames is None:
            return None
        return {
            "total_frames": total_frames,
            "janky_frames": janky_frames or 0,
            "janky_pct": janky_pct or 0.0,
        }

    def count_backstack_instances(self, backstack_file):
        """
        Đếm số instance Activity chính thực sự trong backstack.
        Deduplicate theo ActivityRecord{<hex_id>} hoặc chỉ xét dòng `Hist #N:` để tránh
        1 Activity xuất hiện trên nhiều dòng (`Hist`, `TaskRecord`, `topResumedActivity`) bị đếm trùng.
        """
        if not os.path.exists(backstack_file):
            return 0
        activity_short = self.launcher_activity.split(".")[-1]
        tokens = [t for t in {activity_short, self.launcher_activity} if t]
        if self.package_id:
            tokens.append(f"{self.package_id}/{self.launcher_activity}")

        seen_record_ids = set()
        hist_lines = 0
        fallback_lines = 0

        with open(backstack_file, "r", errors="ignore") as f:
            for line in f:
                if not any(tok in line for tok in tokens):
                    continue
                rec_match = re.search(r"ActivityRecord\{([0-9a-fA-F]+)", line)
                if rec_match:
                    seen_record_ids.add(rec_match.group(1))
                elif re.search(r"Hist\s+#\d+:", line):
                    hist_lines += 1
                else:
                    fallback_lines += 1

        if seen_record_ids:
            return len(seen_record_ids)
        if hist_lines:
            return hist_lines
        return fallback_lines

    def _collect_cases(self):
        case_ids = set()
        for pattern, suffix in (
            ("*_mem_before.txt", "_mem_before.txt"),
            ("*_filtered.txt", "_filtered.txt"),
            ("*_perfetto.perfetto-trace", "_perfetto.perfetto-trace"),
        ):
            for p in glob.glob(os.path.join(self.log_dir, pattern)):
                case_ids.add(os.path.basename(p).replace(suffix, ""))
        return sorted(case_ids)

    def generate_report(self):
        if not os.path.exists(self.log_dir):
            print(f"Log directory '{self.log_dir}' not found.")
            return

        cases = self._collect_cases()
        if not cases:
            print("No test logs found to analyze.")
            return

        debuggable_note = None
        if self.project_dir:
            try:
                disc = ProjectDiscovery(self.project_dir)
                meta = disc.get_device_metadata(disc.get_active_device(), self.package_id)
                if meta.get("app_debuggable") is True and not meta.get("app_profileable"):
                    debuggable_note = (
                        "Target APK is `debuggable` (ART/debugger overhead applies; "
                        "benchmark FPS/startup on a `profileable` or `release` build)."
                    )
            except Exception:
                pass

        report_lines = [
            "# Crash Hunter 3.0 Comprehensive Stress & Auto-Perf Report",
            "",
            "> **Generated by:** Antigravity Crash Hunter 3.0 (Maestro + ADB Chaos + Perfetto QA)",
            f"> **Target Package:** `{self.package_id or 'Auto-Detected'}`",
            f"> **Launcher Activity:** `{self.launcher_activity}`",
            f"> **Total Cases Evaluated:** {len(cases)}",
        ]
        if debuggable_note:
            report_lines.append(f"> **Build Caveat:** {debuggable_note}")

        report_lines.extend(
            [
                "",
                "## 1. Executive Summary Table",
                "",
                "| Case ID | Status | RAM Before | RAM After | RAM Delta | Crashes / ANR | Jank (Perfetto / Gfx) | Code Origin (File:Line) |",
                "|---------|--------|------------|-----------|-----------|---------------|-----------------------|-------------------------|",
            ]
        )

        total_crashes = 0
        total_anrs = 0
        total_leaks = 0
        jank_case_ids = []
        compose_jank_case_ids = []
        total_lmk_kills = 0
        failures = 0
        detailed_errors = []
        perf_findings = []
        profiler = PerfettoProfiler(self.package_id or "")

        for case in cases:
            before_file = os.path.join(self.log_dir, f"{case}_mem_before.txt")
            after_file = os.path.join(self.log_dir, f"{case}_mem_after.txt")
            filtered_file = os.path.join(self.log_dir, f"{case}_filtered.txt")
            backstack_file = os.path.join(self.log_dir, f"{case}_backstack.txt")
            gfx_file = os.path.join(self.log_dir, f"{case}_gfx.txt")
            trace_file = os.path.join(self.log_dir, f"{case}_perfetto.perfetto-trace")
            heap_file = os.path.join(self.log_dir, f"{case}_heap.perfetto-trace")

            ram_before = self.extract_pss(before_file)
            ram_after = self.extract_pss(after_file)
            ram_delta = ram_after - ram_before if (ram_before > 0 and ram_after > 0) else 0

            fatal_crashes = 0
            anr_hits = 0
            code_origin = "-"

            if os.path.exists(filtered_file):
                with open(filtered_file, "r", errors="ignore") as f:
                    content = f.read()
                fatal_crashes = len(
                    re.findall(r"FATAL EXCEPTION|OutOfMemoryError", content, re.IGNORECASE)
                )
                anr_hits = len(re.findall(r"ANR in", content, re.IGNORECASE))
                timber_matches = re.findall(
                    r"Timber_[a-zA-Z0-9_]+:\s*\(([a-zA-Z0-9_]+\.kt:\d+)\)", content
                )
                if timber_matches:
                    code_origin = f"`{timber_matches[0]}`"

            backstack_count = self.count_backstack_instances(backstack_file)
            gfx_info = self.extract_gfx_summary(gfx_file)

            perf_result = None
            jank_cell = "-"
            is_high_jank = False
            if (self.analyze_perf or os.path.exists(trace_file)) and os.path.exists(trace_file):
                perf_result = profiler.analyze_trace(trace_file)
                if perf_result.get("analyzed"):
                    app_jank = perf_result.get("app_jank_frames", 0)
                    tot_frames = perf_result.get("total_frames", 0)
                    max_ms = _fmt_ms(perf_result.get("max_frame_ms", 0.0))
                    total_lmk_kills += perf_result.get("lmk_kills", 0)
                    if tot_frames > 0:
                        jank_cell = f"{app_jank}/{tot_frames} missed (max {max_ms}ms)"
                    elif gfx_info:
                        jank_cell = f"gfx {gfx_info['janky_frames']}/{gfx_info['total_frames']} ({gfx_info['janky_pct']}%)"
                    if app_jank > 10:
                        is_high_jank = True
                        jank_case_ids.append(case)
                    if perf_result.get("compose_phases"):
                        compose_jank_case_ids.append(case)
                    perf_findings.append(
                        (case, perf_result, heap_file if os.path.exists(heap_file) else None)
                    )
            elif gfx_info:
                jank_cell = f"gfx {gfx_info['janky_frames']}/{gfx_info['total_frames']} ({gfx_info['janky_pct']}%)"

            total_crashes += fatal_crashes
            total_anrs += anr_hits
            if ram_delta > 100:
                total_leaks += 1

            status = "✅ PASS"
            if fatal_crashes > 0:
                status = "🔴 CRASH"
                failures += 1
            elif anr_hits > 0:
                status = "🔴 ANR"
                failures += 1
            elif ram_delta > 100:
                status = "🟡 RAM LEAK"
                failures += 1
            elif backstack_count > 2:
                status = "🟡 NAV LEAK"
                failures += 1
            elif is_high_jank:
                status = "🟡 JANK"
                failures += 1

            crash_anr_cell = f"{fatal_crashes} / {anr_hits}"
            report_lines.append(
                f"| `{case}` | **{status}** | {ram_before} MB | {ram_after} MB | {ram_delta:+d} MB | {crash_anr_cell} | {jank_cell} | {code_origin} |"
            )

            if fatal_crashes > 0 or anr_hits > 0:
                detailed_errors.append(f"### Case `{case}` Stacktrace / ANR:\n")
                if os.path.exists(filtered_file):
                    with open(filtered_file, "r", errors="ignore") as f:
                        snippets = [
                            line
                            for line in f
                            if any(
                                k in line
                                for k in ("FATAL", "ANR", "Exception", "Error", "Caused by")
                            )
                        ][:25]
                    if snippets:
                        detailed_errors.append("```text\n" + "".join(snippets) + "\n```\n")

        report_lines.extend(
            [
                "",
                "## 2. Statistical Vitals",
                f"- **Total Fatal Crashes / OOM:** {total_crashes}",
                f"- **Total ANRs:** {total_anrs}",
                f"- **Memory Leaks (>100MB PSS):** {total_leaks}",
                f"- **Perfetto Traces Analyzed:** {len(perf_findings)}",
                f"- **High-Jank Cases (>10 App Deadline Missed):** {len(jank_case_ids)}",
                f"- **LMK Events Observed:** {total_lmk_kills}",
                f"- **Overall Health:** {'✅ ZERO DEFECTS / PASS' if failures == 0 else f'⚠️ ISSUES DETECTED ({failures} cases flagged)'}",
                "",
            ]
        )

        has_binder_stall = False

        if perf_findings:
            report_lines.append("## 3. Perfetto Auto-Perf QA Diagnosis (`trace_processor`)")
            report_lines.append("")
            for case, res, heap_path in perf_findings:
                report_lines.append(f"### Trace: `{case}`")
                report_lines.append(
                    f"- **Trace Path:** `{res['trace_path']}` | **Data Loss:** {res['data_loss']} | **LMK Kills:** {res['lmk_kills']}"
                )
                if heap_path:
                    report_lines.append(f"- **Auto Heap Dump Captured:** `{heap_path}`")
                if res.get("startups"):
                    s0 = res["startups"][0]
                    report_lines.append(
                        f"- **Startup:** `{s0.get('startup_type')}` = {_fmt_ms(s0.get('startup_ms'))} ms"
                    )
                if res.get("frames"):
                    f0 = res["frames"][0]
                    report_lines.append(
                        f"- **Frame Timeline (`App Deadline Missed`):** {f0.get('app_jank_frames')} / {f0.get('total_frames')} frames (max {_fmt_ms(f0.get('max_frame_ms'))} ms)"
                    )
                if res.get("compose_phases"):
                    top_c = ", ".join(
                        f"`{c['name']}` ({_fmt_ms(c['total_ms'])}ms / {c['count']}x)"
                        for c in res["compose_phases"][:5]
                    )
                    report_lines.append(f"- **Compose / UI Draw Phases:** {top_c}")
                if res.get("binder_contention"):
                    top_b = res["binder_contention"][0]
                    if float(top_b.get("client_ms") or 0) >= 16.0:
                        has_binder_stall = True
                    report_lines.append(
                        f"- **Top Main-Thread Binder Txn:** `{top_b.get('aidl_name') or top_b.get('server_process')}` ({_fmt_ms(top_b.get('client_ms'))} ms)"
                        + (
                            f" — contention: `{top_b.get('short_blocked_method')}`"
                            if top_b.get("short_blocked_method")
                            else ""
                        )
                    )
                if res.get("blocked_main_states"):
                    top_s = res["blocked_main_states"][0]
                    report_lines.append(
                        f"- **Main-Thread Blocked State (`{top_s.get('state')}`):** `{top_s.get('blocked_function')}` total {_fmt_ms(top_s.get('total_ms'))} ms ({top_s.get('occurrences')}x)"
                    )
                if res.get("warnings"):
                    report_lines.append(f"- **Data Gaps / Caveats:** {'; '.join(res['warnings'])}")
                report_lines.append("")

        if detailed_errors:
            report_lines.append("## 4. Crash & ANR Stacktraces")
            report_lines.extend(detailed_errors)

        # Dynamic Skill triage routing
        report_lines.extend(["## 5. Recommended Next-Step Skill Routing", ""])
        routed = False
        if total_anrs > 0 or has_binder_stall:
            report_lines.append(
                "- **ANR / Main-Thread Contention:** Invoke `anr-audit-and-fix` to audit blocking I/O, locks, and binder calls on the main thread."
            )
            routed = True
        if jank_case_ids:
            affected = ", ".join(f"`{c}`" for c in jank_case_ids)
            report_lines.append(
                f"- **UI Jank (`App Deadline Missed`):** Invoke `jetpack-compose-performance` and `android-auto-perf-qa` for high-jank cases ({affected})."
            )
            routed = True
        elif compose_jank_case_ids:
            affected = ", ".join(f"`{c}`" for c in compose_jank_case_ids)
            report_lines.append(
                f"- **Compose Work Observed:** If UI lag is noticed, inspect Compose recomposition & stability on {affected} with `jetpack-compose-performance`."
            )
            routed = True
        if total_leaks > 0:
            report_lines.append(
                "- **Memory Leak (>100MB PSS):** Inspect captured `*_heap.perfetto-trace` or re-run with `java_heap_dump` / `heap_profile` via `android-auto-perf-qa` & `android-profiler`."
            )
            routed = True
        if not routed:
            report_lines.append(
                "- No critical routing triggered. For release readiness, verify ProGuard/R8 rules with `r8-analyzer` and validate cold startup/scroll on a `profileable` build via `android-auto-perf-qa`."
            )

        with open(self.report_file, "w") as f:
            f.write("\n".join(report_lines) + "\n")

        print(f"[*] Báo cáo nghiệm thu đã xuất tại: {self.report_file}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Crash Hunter 3.0 Diagnostic Reporter")
    parser.add_argument("--log-dir", default="logs/subagent")
    parser.add_argument("--report", default="CRASH_REPORT_FINAL.md")
    parser.add_argument("--package", default=None)
    parser.add_argument("--activity", default=None)
    parser.add_argument("--project-dir", default=None)
    parser.add_argument("--analyze-perf", action="store_true")
    args = parser.parse_args()

    reporter = CrashReporter(
        log_dir=args.log_dir,
        report_file=args.report,
        package_id=args.package,
        launcher_activity=args.activity,
        project_dir=args.project_dir,
        analyze_perf=args.analyze_perf,
    )
    reporter.generate_report()
