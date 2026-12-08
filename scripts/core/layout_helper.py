#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time


CONSENT_TEXT_PATTERNS = re.compile(
    r"^(consent|accept( all)?|agree|i agree|allow all|continue|got it|ok|"
    r"đồng ý|chấp nhận|tiếp tục)$",
    re.IGNORECASE,
)

PERMISSION_TEXT_PATTERNS = re.compile(
    r"^(while using the app|only this time|allow|allow all|"
    r"trong khi dùng ứng dụng|chỉ lần này|cho phép)$",
    re.IGNORECASE,
)

ONBOARDING_ACTION_PATTERNS = re.compile(
    r"^(skip|next|done|get started|start|finish|close|dismiss|"
    r"bỏ qua|tiếp theo|xong|bắt đầu|đóng)$",
    re.IGNORECASE,
)

ONBOARDING_SCREEN_HINTS = re.compile(
    r"(language|welcome|choose|select|onboarding|get started|ngôn ngữ|chào mừng)",
    re.IGNORECASE,
)


def _find_android_cli():
    found = shutil.which("android")
    if found:
        return found
    candidate = os.path.expanduser("~/.local/bin/android")
    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return candidate
    return None


def _parse_bounds(bounds_str):
    """Parse '[x1,y1][x2,y2]' -> (x1, y1, x2, y2) or None."""
    if not bounds_str:
        return None
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", str(bounds_str).strip())
    if not m:
        return None
    return tuple(int(v) for v in m.groups())


def _parse_center(node):
    """Lấy tọa độ tâm (cx, cy) từ field `center` hoặc nội suy từ `bounds`."""
    center_str = node.get("center")
    if center_str:
        m = re.match(r"\[(\d+),(\d+)\]", str(center_str).strip())
        if m:
            return int(m.group(1)), int(m.group(2))
    b = _parse_bounds(node.get("bounds"))
    if b:
        return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
    return None


def _iter_nodes(nodes):
    """Duyệt DFS toàn bộ node trong cây `content` / `children`."""
    for node in nodes or []:
        yield node
        yield from _iter_nodes(node.get("children"))


class LayoutHelper:
    """
    Helper tương tác với `android layout --pretty`:
    - Tự vượt Runtime Permission, GDPR/UMP Consent và màn Onboarding (`bootstrap`)
    - Tự phát hiện tọa độ thật của Scrollable list, Tab bar, Seek/Swipe region (`resolve`)
    - Sinh nháp `.maestro/` YAML từ selector thật của màn hình hiện tại (`draft-maestro`)
    """

    def __init__(self, device_id=None, package_id=None):
        self.device_id = device_id or os.environ.get("ANDROID_SERIAL")
        self.package_id = package_id
        self.android_cli = _find_android_cli()

    def _adb_tap(self, x, y):
        cmd = ["adb"]
        if self.device_id:
            cmd.extend(["-s", self.device_id])
        cmd.extend(["shell", "input", "tap", str(x), str(y)])
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)

    def fetch_layout(self, from_file=None):
        """Gọi `android layout --pretty` hoặc đọc từ JSON file có sẵn."""
        if from_file:
            with open(from_file, "r", errors="ignore") as f:
                return json.load(f)

        if not self.android_cli:
            return []

        cmd = [self.android_cli, "layout", "--pretty"]
        if self.device_id:
            cmd.extend(["--device", self.device_id])
        try:
            out = subprocess.check_output(
                cmd, text=True, stderr=subprocess.DEVNULL, timeout=15
            )
            data = json.loads(out)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _select_windows(self, windows):
        """Tách các window liên quan: permission dialog, app active window, window bounds."""
        app_wins = []
        perm_wins = []
        for win in windows:
            pkg = win.get("package", "")
            wtype = win.get("type", "")
            if "permissioncontroller" in pkg:
                perm_wins.append(win)
            elif wtype == "APPLICATION":
                if self.package_id and pkg == self.package_id:
                    app_wins.insert(0, win)
                elif win.get("active") or win.get("focused"):
                    app_wins.append(win)
        return perm_wins, app_wins

    def _find_blocker_tap(self, windows):
        """Tìm 1 nút blocker cần bấm (permission / consent / onboarding) và trả về (reason, x, y)."""
        perm_wins, app_wins = self._select_windows(windows)

        # 1. Runtime Permission dialog
        for win in perm_wins:
            for node in _iter_nodes(win.get("content")):
                label = (node.get("text") or "").strip() or (node.get("content-desc") or "").strip()
                interactions = node.get("interactions") or []
                if label and PERMISSION_TEXT_PATTERNS.match(label) and (
                    "CLICKABLE" in interactions or "button" in (node.get("class") or "").lower()
                ):
                    c = _parse_center(node)
                    if c:
                        return f"permission:{label}", c[0], c[1]

        # 2. App-level Consent / Onboarding blockers
        for win in app_wins:
            wb = _parse_bounds(win.get("bounds")) or (0, 0, 1080, 2400)
            win_w = max(1, wb[2] - wb[0])
            win_h = max(1, wb[3] - wb[1])
            nodes = list(_iter_nodes(win.get("content")))

            all_texts = " ".join(
                ((n.get("text") or "").strip() or (n.get("content-desc") or "").strip())
                for n in nodes
                if n.get("text") or n.get("content-desc")
            )
            is_dialog = any(
                "AlertDialog" in (n.get("class") or "")
                or "consent" in (n.get("text") or "").lower()
                or "consent" in (n.get("content-desc") or "").lower()
                or "publisher test ads" in (n.get("text") or "").lower()
                for n in nodes
            )
            is_onboarding = bool(ONBOARDING_SCREEN_HINTS.search(all_texts))

            # 2a. Explicit Consent / Accept / Continue inside dialog or screen
            if is_dialog or "consent" in all_texts.lower():
                for node in nodes:
                    label = (node.get("text") or "").strip() or (node.get("content-desc") or "").strip()
                    interactions = node.get("interactions") or []
                    if label and CONSENT_TEXT_PATTERNS.match(label) and (
                        "CLICKABLE" in interactions
                        or "button" in (node.get("class") or "").lower()
                    ):
                        c = _parse_center(node)
                        if c:
                            return f"consent:{label}", c[0], c[1]

            # 2b. Onboarding explicit action button (Skip / Next / Done / Get Started)
            if is_onboarding:
                for node in nodes:
                    text = (node.get("text") or "").strip()
                    desc = (node.get("content-desc") or "").strip()
                    interactions = node.get("interactions") or []
                    label = text or desc
                    if label and ONBOARDING_ACTION_PATTERNS.match(label) and (
                        "CLICKABLE" in interactions
                        or "button" in (node.get("class") or "").lower()
                    ):
                        c = _parse_center(node)
                        if c:
                            return f"onboarding:{label}", c[0], c[1]

                # 2c. Icon-only confirm button in top-right header (e.g. Language checkmark)
                for node in nodes:
                    interactions = node.get("interactions") or []
                    if "CLICKABLE" not in interactions:
                        continue
                    c = _parse_center(node)
                    b = _parse_bounds(node.get("bounds"))
                    if not c or not b:
                        continue
                    w, h = b[2] - b[0], b[3] - b[1]
                    if (
                        c[0] >= wb[0] + int(win_w * 0.72)
                        and c[1] <= wb[1] + int(win_h * 0.16)
                        and w <= int(win_w * 0.25)
                        and h <= int(win_h * 0.15)
                    ):
                        return "onboarding:top_right_action", c[0], c[1]

        return None

    def bootstrap(self, max_steps=6, wait_sec=1.2):
        """Tự động bấm qua các blocker đầu app (Permission / Consent / Onboarding)."""
        actions = []
        if not self.android_cli:
            return actions

        for _ in range(max_steps):
            windows = self.fetch_layout()
            if not windows:
                break
            hit = self._find_blocker_tap(windows)
            if not hit:
                break
            reason, x, y = hit
            self._adb_tap(x, y)
            actions.append({"reason": reason, "x": x, "y": y})
            time.sleep(wait_sec)
        return actions

    def resolve_targets(self, from_file=None):
        """
        Phân tích cây `android layout` hiện tại để tìm tọa độ thực tế cho:
        - scrollable: vùng cuộn lớn nhất (dùng cho fling / scroll stress)
        - tabs: nhóm nút CLICKABLE dàn ngang ở bottom bar hoặc top bar
        - seek_area: vùng kéo ngang (SeekBar hoặc nửa dưới màn hình trong bounds app)
        - primary_clickable: item chính để tap mở chi tiết
        """
        windows = self.fetch_layout(from_file=from_file)
        _, app_wins = self._select_windows(windows)
        if not app_wins:
            return {"found": False}

        win = app_wins[0]
        wb = _parse_bounds(win.get("bounds")) or (0, 0, 1080, 2400)
        win_w = max(1, wb[2] - wb[0])
        win_h = max(1, wb[3] - wb[1])
        nodes = list(_iter_nodes(win.get("content")))

        # 1. Largest SCROLLABLE container
        best_scroll = None
        best_scroll_area = 0
        for node in nodes:
            if "SCROLLABLE" not in (node.get("interactions") or []):
                continue
            b = _parse_bounds(node.get("bounds"))
            if not b:
                continue
            area = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
            if area > best_scroll_area and (b[3] - b[1]) > int(win_h * 0.15):
                best_scroll_area = area
                best_scroll = b

        scroll_target = None
        if best_scroll:
            cx = (best_scroll[0] + best_scroll[2]) // 2
            pad_y = max(40, int((best_scroll[3] - best_scroll[1]) * 0.15))
            scroll_target = {
                "x": cx,
                "y_top": best_scroll[1] + pad_y,
                "y_bottom": best_scroll[3] - pad_y,
                "bounds": best_scroll,
            }

        # 2. Tab bar candidates (bottom bar preferred, else top bar)
        bottom_candidates = []
        top_candidates = []
        for node in nodes:
            if "CLICKABLE" not in (node.get("interactions") or []):
                continue
            b = _parse_bounds(node.get("bounds"))
            c = _parse_center(node)
            if not b or not c:
                continue
            w, h = b[2] - b[0], b[3] - b[1]
            # Tab items are reasonably compact horizontally and near bottom or top
            if w > int(win_w * 0.45) or h > int(win_h * 0.18):
                continue
            if c[1] >= wb[1] + int(win_h * 0.85):
                bottom_candidates.append((c[0], c[1], b))
            elif wb[1] + int(win_h * 0.04) <= c[1] <= wb[1] + int(win_h * 0.18):
                top_candidates.append((c[0], c[1], b))

        tab_points = []
        chosen = bottom_candidates if len(bottom_candidates) >= 2 else top_candidates
        if len(chosen) >= 2:
            chosen.sort(key=lambda item: item[0])
            # Deduplicate close X centers (nested clickable wrappers)
            for cx, cy, _ in chosen:
                if not tab_points or abs(cx - tab_points[-1][0]) > int(win_w * 0.08):
                    tab_points.append([cx, cy])

        # 3. Seekbar or horizontal swipe region
        seek_target = None
        for node in nodes:
            cls = (node.get("class") or "").lower()
            if "seekbar" in cls or "slider" in cls:
                b = _parse_bounds(node.get("bounds"))
                if b and (b[2] - b[0]) > int(win_w * 0.25):
                    cy = (b[1] + b[3]) // 2
                    pad_x = max(20, int((b[2] - b[0]) * 0.1))
                    seek_target = {
                        "x_left": b[0] + pad_x,
                        "x_right": b[2] - pad_x,
                        "y": cy,
                    }
                    break

        # 4. Primary clickable item in content region
        primary_clickable = None
        best_click_area = 0
        for node in nodes:
            if "CLICKABLE" not in (node.get("interactions") or []):
                continue
            if "WebView" in (node.get("class") or ""):
                continue
            b = _parse_bounds(node.get("bounds"))
            c = _parse_center(node)
            if not b or not c:
                continue
            if not (wb[1] + int(win_h * 0.18) <= c[1] <= wb[1] + int(win_h * 0.84)):
                continue
            w, h = b[2] - b[0], b[3] - b[1]
            if w > int(win_w * 0.95) and h > int(win_h * 0.75):
                continue
            area = w * h
            if area > best_click_area:
                best_click_area = area
                primary_clickable = [c[0], c[1]]

        return {
            "found": True,
            "package": win.get("package"),
            "screen_width": win_w,
            "screen_height": win_h,
            "scrollable": scroll_target,
            "tabs": tab_points[:5],
            "seek_area": seek_target,
            "primary_clickable": primary_clickable,
        }

    def draft_maestro(self, output_dir, package_id, from_file=None):
        """
        Sinh khung `.maestro/` YAML từ cấu trúc `android layout` thật của app
        (gồm `subflows/bootstrap.yaml` + `01_auto_smoke.yaml`).
        """
        pkg = package_id or "com.example.app"
        targets = self.resolve_targets(from_file=from_file)
        subflows_dir = os.path.join(output_dir, "subflows")
        os.makedirs(subflows_dir, exist_ok=True)

        bootstrap_yaml = f"""appId: {pkg}
---
# Auto-generated bootstrap flow (Runtime Permissions, Consent, Onboarding)
- runFlow:
    when:
      visible: "While using the app|Only this time|Allow|Trong khi dùng ứng dụng|Cho phép"
    commands:
      - tapOn:
          text: "While using the app|Only this time|Allow|Trong khi dùng ứng dụng|Cho phép"

- runFlow:
    when:
      visible: "Consent|Accept|Accept all|I agree|Đồng ý|Chấp nhận"
    commands:
      - tapOn:
          text: "Consent|Accept|Accept all|I agree|Đồng ý|Chấp nhận"

- runFlow:
    when:
      visible: "Skip|Get Started|Continue|Next|Done|Bỏ qua|Tiếp tục"
    commands:
      - tapOn:
          text: "Skip|Get Started|Continue|Next|Done|Bỏ qua|Tiếp tục"
"""
        bootstrap_path = os.path.join(subflows_dir, "bootstrap.yaml")
        with open(bootstrap_path, "w") as f:
            f.write(bootstrap_yaml)

        lines = [
            f"appId: {pkg}",
            "---",
            "# Auto-drafted Maestro smoke flow from `android layout`",
            "- launchApp:",
            "    stopApp: false",
            "- runFlow: subflows/bootstrap.yaml",
            "- waitForAnimationToEnd",
        ]

        if targets.get("tabs"):
            lines.append("# Bottom/Top tabs discovered via `android layout`")
            w = max(1, targets.get("screen_width", 1080))
            h = max(1, targets.get("screen_height", 2400))
            for tx, ty in targets["tabs"]:
                px = round(tx * 100 / w)
                py = round(ty * 100 / h)
                lines.append("- tapOn:")
                lines.append(f'    point: "{px}%,{py}%"')
                lines.append("- waitForAnimationToEnd")

        if targets.get("scrollable"):
            lines.extend(["- scroll", "- waitForAnimationToEnd", "- scroll"])
        else:
            lines.extend(
                [
                    "- swipe:",
                    "    direction: UP",
                    "    duration: 500",
                ]
            )

        lines.extend(["- assertVisible:", '    text: ".*"'])

        smoke_path = os.path.join(output_dir, "01_auto_smoke.yaml")
        with open(smoke_path, "w") as f:
            f.write("\n".join(lines) + "\n")

        return {"bootstrap": bootstrap_path, "smoke": smoke_path, "targets": targets}


def main():
    parser = argparse.ArgumentParser(description="Crash Hunter 3.0 Android Layout Helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_boot = sub.add_parser("bootstrap", help="Dismiss permissions/consent/onboarding via android layout")
    p_boot.add_argument("--device", default=None)
    p_boot.add_argument("--package", default=None)
    p_boot.add_argument("--max-steps", type=int, default=6)

    p_res = sub.add_parser("resolve", help="Resolve scrollable/tabs/seek coordinates from android layout")
    p_res.add_argument("--device", default=None)
    p_res.add_argument("--package", default=None)
    p_res.add_argument("--from-file", default=None, help="Read layout JSON from file (for offline/test)")
    p_res.add_argument("--shell", action="store_true", help="Print bash variable assignments")

    p_draft = sub.add_parser("draft-maestro", help="Generate starter .maestro YAML from android layout")
    p_draft.add_argument("--output-dir", default=".maestro")
    p_draft.add_argument("--package", required=True)
    p_draft.add_argument("--device", default=None)
    p_draft.add_argument("--from-file", default=None)

    args = parser.parse_args()

    if args.cmd == "bootstrap":
        helper = LayoutHelper(device_id=args.device, package_id=args.package)
        actions = helper.bootstrap(max_steps=args.max_steps)
        print(json.dumps({"actions": actions}))
    elif args.cmd == "resolve":
        helper = LayoutHelper(device_id=args.device, package_id=args.package)
        res = helper.resolve_targets(from_file=args.from_file)
        if args.shell:
            sc = res.get("scrollable") or {}
            sk = res.get("seek_area") or {}
            pc = res.get("primary_clickable") or []
            tabs = res.get("tabs") or []
            print(f"LH_SCROLL_X={sc.get('x', '')}")
            print(f"LH_SCROLL_TOP={sc.get('y_top', '')}")
            print(f"LH_SCROLL_BOTTOM={sc.get('y_bottom', '')}")
            print(f"LH_SEEK_LEFT={sk.get('x_left', '')}")
            print(f"LH_SEEK_RIGHT={sk.get('x_right', '')}")
            print(f"LH_SEEK_Y={sk.get('y', '')}")
            print(f"LH_PRIMARY_X={pc[0] if len(pc) == 2 else ''}")
            print(f"LH_PRIMARY_Y={pc[1] if len(pc) == 2 else ''}")
            tab_str = " ".join(f"{t[0]},{t[1]}" for t in tabs)
            print(f'LH_TABS="{tab_str}"')
        else:
            print(json.dumps(res, indent=2))
    elif args.cmd == "draft-maestro":
        helper = LayoutHelper(device_id=args.device, package_id=args.package)
        out = helper.draft_maestro(args.output_dir, args.package, from_file=args.from_file)
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
