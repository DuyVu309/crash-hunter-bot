#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET


class ProjectDiscovery:
    """
    Tự động khám phá cấu hình thiết bị, môi trường, Android CLI / Perfetto Kit và dự án Android:
    - Package ID (Application ID) & Launcher Activity
    - DeepLink Schemes
    - Thiết bị ADB (hỗ trợ ANDROID_SERIAL / --device), API level & build flags (debuggable/profileable)
    - Độ phân giải màn hình (wm size)
    - Công cụ Maestro CLI & Kịch bản Maestro có sẵn
    - Android CLI (`android`) & Perfetto toolchain (`trace_processor`, `record_android_trace`, `cpu_profile`, `heap_profile`, `java_heap_dump`)
    """

    ANDROID_NS = "{http://schemas.android.com/apk/res/android}"

    def __init__(self, project_dir=".", device_id=None):
        self.project_dir = os.path.abspath(project_dir)
        self.requested_device = device_id or os.environ.get("ANDROID_SERIAL")

    def _find_binary(self, name, extra_dirs=None):
        found = shutil.which(name)
        if found:
            return found
        for base in extra_dirs or []:
            candidate = os.path.join(os.path.expanduser(base), name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def _adb_cmd(self, device_id, *args):
        cmd = ["adb"]
        if device_id:
            cmd.extend(["-s", device_id])
        cmd.extend(args)
        return cmd

    def _run_text(self, cmd, timeout=5):
        try:
            return subprocess.check_output(
                cmd, text=True, stderr=subprocess.DEVNULL, timeout=timeout
            ).strip()
        except Exception:
            return ""

    def get_application_id(self):
        """Tìm Application ID từ build.gradle.kts, build.gradle hoặc AndroidManifest.xml"""
        gradle_files = [
            os.path.join(self.project_dir, "app/build.gradle.kts"),
            os.path.join(self.project_dir, "app/build.gradle"),
            os.path.join(self.project_dir, "build.gradle.kts"),
            os.path.join(self.project_dir, "build.gradle"),
        ]

        for path in gradle_files:
            if os.path.exists(path):
                try:
                    with open(path, "r", errors="ignore") as f:
                        content = f.read()
                    match = re.search(r'applicationId\s*=?\s*["\']([^"\']+)["\']', content)
                    if match:
                        return match.group(1)
                    match_ns = re.search(r'namespace\s*=?\s*["\']([^"\']+)["\']', content)
                    if match_ns:
                        return match_ns.group(1)
                except Exception:
                    pass

        manifest_path = os.path.join(self.project_dir, "app/src/main/AndroidManifest.xml")
        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, "r", errors="ignore") as f:
                    content = f.read()
                match = re.search(r'package=["\']([^"\']+)["\']', content)
                if match:
                    return match.group(1)
            except Exception:
                pass

        return None

    def get_launcher_activity(self, package_id=None, device_id=None):
        """Tìm Launcher Activity thực tế qua `cmd package resolve-activity` hoặc AndroidManifest.xml."""
        if package_id and device_id:
            out = self._run_text(
                self._adb_cmd(
                    device_id,
                    "shell",
                    "cmd",
                    "package",
                    "resolve-activity",
                    "--brief",
                    package_id,
                )
            )
            for line in reversed(out.splitlines()):
                line = line.strip()
                if "/" in line and not line.startswith("priority"):
                    _, activity = line.split("/", 1)
                    if activity:
                        return activity

        manifest_path = os.path.join(self.project_dir, "app/src/main/AndroidManifest.xml")
        if os.path.exists(manifest_path):
            try:
                tree = ET.parse(manifest_path)
                root = tree.getroot()
                for activity in root.findall(".//activity") + root.findall(".//activity-alias"):
                    for intent in activity.findall("intent-filter"):
                        actions = {
                            el.attrib.get(f"{self.ANDROID_NS}name", "")
                            for el in intent.findall("action")
                        }
                        cats = {
                            el.attrib.get(f"{self.ANDROID_NS}name", "")
                            for el in intent.findall("category")
                        }
                        if (
                            "android.intent.action.MAIN" in actions
                            and "android.intent.category.LAUNCHER" in cats
                        ):
                            name = activity.attrib.get(f"{self.ANDROID_NS}name", "")
                            if name:
                                return name
            except Exception:
                pass

        return ".MainActivity"

    def get_secondary_activities(self, launcher_activity=None):
        """Tìm các Activity phụ trong AndroidManifest.xml (khác launcher) để test back/launch race."""
        activities = []
        manifest_path = os.path.join(self.project_dir, "app/src/main/AndroidManifest.xml")
        if os.path.exists(manifest_path):
            try:
                tree = ET.parse(manifest_path)
                root = tree.getroot()
                for activity in root.findall(".//activity"):
                    name = activity.attrib.get(f"{self.ANDROID_NS}name", "")
                    if not name or name == launcher_activity:
                        continue
                    # Chỉ lấy activity exported=true (có thể start qua am start mà không cần root)
                    if activity.attrib.get(f"{self.ANDROID_NS}exported", "").lower() == "true":
                        activities.append(name)
            except Exception:
                pass
        return activities

    def get_deep_links(self):
        """Quét toàn bộ schemes/hosts định nghĩa trong AndroidManifest.xml"""
        links = []
        manifest_path = os.path.join(self.project_dir, "app/src/main/AndroidManifest.xml")
        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, "r", errors="ignore") as f:
                    content = f.read()
                matches = re.finditer(
                    r'<data[^>]*android:scheme=["\']([^"\']+)["\'][^>]*android:host=["\']([^"\']+)["\']',
                    content,
                )
                for match in matches:
                    links.append(f"{match.group(1)}://{match.group(2)}")
            except Exception:
                pass
        return sorted(set(links))

    def get_connected_devices(self):
        """Trả về danh sách tất cả device serial ở trạng thái `device`."""
        out = self._run_text(["adb", "devices"])
        devices = []
        for line in out.splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        return devices

    def get_active_device(self):
        """Ưu tiên requested_device / ANDROID_SERIAL nếu đang online, ngược lại lấy device đầu tiên."""
        devices = self.get_connected_devices()
        if not devices:
            return None
        if self.requested_device and self.requested_device in devices:
            return self.requested_device
        return devices[0]

    def get_device_metadata(self, device_id=None, package_id=None):
        """Đọc API level, model, và build type (debuggable/profileable) của app mục tiêu."""
        meta = {
            "device_model": None,
            "api_level": None,
            "is_emulator": False,
            "app_installed": False,
            "app_debuggable": None,
            "app_profileable": None,
        }
        if not device_id:
            return meta

        meta["is_emulator"] = device_id.startswith("emulator-")
        meta["device_model"] = self._run_text(
            self._adb_cmd(device_id, "shell", "getprop", "ro.product.model")
        ) or None
        sdk_str = self._run_text(
            self._adb_cmd(device_id, "shell", "getprop", "ro.build.version.sdk")
        )
        if sdk_str.isdigit():
            meta["api_level"] = int(sdk_str)

        if package_id:
            pkg_out = self._run_text(
                self._adb_cmd(device_id, "shell", "dumpsys", "package", package_id),
                timeout=8,
            )
            if pkg_out and f"Package [{package_id}]" in pkg_out:
                meta["app_installed"] = True
                meta["app_debuggable"] = "DEBUGGABLE" in pkg_out
                meta["app_profileable"] = (
                    "profileable" in pkg_out.lower() or "PROFILEABLE" in pkg_out
                )
        return meta

    def get_screen_resolution(self, device_id=None):
        """Lấy độ phân giải màn hình thực tế (Width, Height) qua `adb shell wm size`"""
        out = self._run_text(self._adb_cmd(device_id, "shell", "wm", "size"))
        matches = re.findall(r"(\d+)x(\d+)", out)
        if matches:
            last_match = matches[-1]
            return int(last_match[0]), int(last_match[1])
        return 1080, 2400

    def detect_maestro(self):
        """Kiểm tra đường dẫn binary của Maestro CLI"""
        return self._find_binary("maestro", ["~/.maestro/bin"])

    def has_project_maestro(self):
        """Kiểm tra xem project có sẵn thư mục .maestro/ với các file .yaml/.yml hay không"""
        maestro_dir = os.path.join(self.project_dir, ".maestro")
        if os.path.isdir(maestro_dir):
            for _, _, files in os.walk(maestro_dir):
                for f in files:
                    if f.endswith(".yaml") or f.endswith(".yml"):
                        return True
        return False

    def detect_android_cli(self):
        """Tìm binary Google `android` CLI (Rabbit 2/3)."""
        return self._find_binary("android", ["~/.local/bin"])

    def detect_perfetto_tools(self):
        """Tìm `trace_processor` và 4 official Perfetto helper scripts."""
        search_dirs = [
            "~/.local/bin",
            "~/.local/share/android-agent-auto-profiler-qa-kit/perfetto-tools",
        ]
        tools = {}
        for name in (
            "trace_processor",
            "record_android_trace",
            "cpu_profile",
            "heap_profile",
            "java_heap_dump",
        ):
            tools[name] = self._find_binary(name, search_dirs)
        return tools

    def discover_all(self):
        device = self.get_active_device()
        width, height = self.get_screen_resolution(device)
        app_id = self.get_application_id()
        launcher_activity = self.get_launcher_activity(app_id, device)
        deep_links = self.get_deep_links()
        maestro_bin = self.detect_maestro()
        has_maestro_flows = self.has_project_maestro()
        android_cli = self.detect_android_cli()
        perfetto_tools = self.detect_perfetto_tools()
        device_meta = self.get_device_metadata(device, app_id)

        has_perf_kit = bool(
            perfetto_tools.get("trace_processor")
            and (perfetto_tools.get("record_android_trace") or android_cli)
        )

        return {
            "project_dir": self.project_dir,
            "package_id": app_id,
            "launcher_activity": launcher_activity,
            "secondary_activities": self.get_secondary_activities(launcher_activity),
            "device_id": device,
            "connected_devices": self.get_connected_devices(),
            "screen_width": width,
            "screen_height": height,
            "deep_links": deep_links,
            "has_maestro_cli": maestro_bin is not None,
            "maestro_bin": maestro_bin,
            "has_project_maestro": has_maestro_flows,
            "android_cli_bin": android_cli,
            "has_android_cli": android_cli is not None,
            "perfetto_tools": perfetto_tools,
            "has_perf_kit": has_perf_kit,
            **device_meta,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Crash Hunter 3.0 Project & Toolchain Discovery")
    parser.add_argument("target_dir", nargs="?", default=".", help="Android project directory")
    parser.add_argument("--device", default=None, help="Specific ADB serial")
    args = parser.parse_args()

    discovery = ProjectDiscovery(args.target_dir, device_id=args.device)
    print(json.dumps(discovery.discover_all(), indent=2))
