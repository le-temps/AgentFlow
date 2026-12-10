"""Windows desktop automation for the computer-use feature (foreground style).

Plumbing only: screenshot via Pillow ImageGrab, mouse/keyboard via pywin32,
clipboard paste via win32clipboard. This is FOREGROUND input (like pyautogui):
it moves the real cursor and needs the target window focused. The background
no-steal-cursor + accessibility-tree semantics of cua-driver are NOT provided.

The caller (tools.py) gates every input tool behind ``effect="write"`` so each
action requires user approval; this module only does the OS plumbing. Opt-in is
enforced by the caller via AGENTFLOW_COMPUTER_USE.
"""

import re
import time
from pathlib import Path

# Pywin32 / Pillow are imported lazily so this module is importable on non-Windows.
try:
    import win32api
    import win32con
    import win32clipboard
    import win32gui
    import win32process
    from PIL import ImageGrab
    _WINDOWS = True
except Exception:  # pragma: no cover - non-Windows fallback
    _WINDOWS = False

_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")
_BLOCKED_COMBOS = {
    ("ctrl", "alt", "delete"),  # ctrl+alt+del
    ("win", "l"), ("cmd", "l"),  # lock screen
    ("alt", "f4"),               # close app
    ("ctrl", "shift", "escape"),  # task manager
}

_KEY_ALIASES = {
    "enter": win32con.VK_RETURN, "return": win32con.VK_RETURN,
    "escape": win32con.VK_ESCAPE, "esc": win32con.VK_ESCAPE,
    "tab": win32con.VK_TAB, "space": win32con.VK_SPACE,
    "backspace": win32con.VK_BACK, "delete": win32con.VK_DELETE,
    "up": win32con.VK_UP, "down": win32con.VK_DOWN,
    "left": win32con.VK_LEFT, "right": win32con.VK_RIGHT,
    "home": win32con.VK_HOME, "end": win32con.VK_END,
    "pageup": win32con.VK_PRIOR, "pagedown": win32con.VK_NEXT,
    "ctrl": win32con.VK_CONTROL, "control": win32con.VK_CONTROL,
    "alt": win32con.VK_MENU, "shift": win32con.VK_SHIFT,
    "win": win32con.VK_LWIN, "cmd": win32con.VK_LWIN, "meta": win32con.VK_LWIN,
}


def enabled() -> bool:
    return _WINDOWS


def _screenshot_dir() -> Path:
    from agentflow.infra import workspace
    return workspace.ROOT / "data" / "screenshots"


def screenshot() -> dict:
    if not _WINDOWS:
        raise RuntimeError("Computer use is only available on Windows")
    img = ImageGrab.grab(all_screens=False)
    _screenshot_dir().mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = _screenshot_dir() / f"screen-{stamp}.png"
    img.save(path, "PNG")
    return {"path": str(path), "width": img.width, "height": img.height,
            "size_bytes": path.stat().st_size}


def screenshot_window(title: str) -> dict:
    """Focus a window by title and capture only its region."""
    info = focus_window(title)
    rect = win32gui.GetWindowRect(info["hwnd"])
    img = ImageGrab.grab(bbox=rect)
    _screenshot_dir().mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = _screenshot_dir() / f"window-{stamp}.png"
    img.save(path, "PNG")
    return {"path": str(path), "hwnd": info["hwnd"], "rect": list(rect),
            "width": img.width, "height": img.height}


def ocr_text(image_path: str) -> str:
    """OCR an image (RapidOCR first for speed, PaddleOCR fallback), returning the text."""
    from functools import lru_cache

    @lru_cache(maxsize=1)
    def rapid_engine():
        from rapidocr_onnxruntime import RapidOCR
        return RapidOCR()

    try:
        from PIL import Image
        img = Image.open(image_path)
        if img.width > 1280:
            ratio = 1280 / img.width
            img = img.resize((1280, int(img.height * ratio)))
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            scaled = Path(directory) / "scaled.png"
            img.save(scaled, "PNG")
            try:
                result, _ = rapid_engine()(str(scaled))
                if result:
                    return "\n".join(item[1] for item in result if item[1] and item[1].strip())
            except Exception:
                pass
            return _paddle_ocr(str(scaled))
    except Exception as exc:
        return f"(OCR 失败: {exc})"


def _paddle_ocr(image_path: str) -> str:
    """PaddleOCR fallback for text recognition (slower, always available)."""
    import json
    import tempfile
    try:
        from agentflow.retrieval import knowledge
        pipeline = knowledge._ocr_pipeline()
    except Exception as exc:
        return f"(OCR 不可用: {exc})"
    lines = []
    try:
        with tempfile.TemporaryDirectory() as directory:
            result_path = Path(directory) / "result.json"
            for result in pipeline.predict(image_path):
                result.save_to_json(str(result_path))
                payload = json.loads(result_path.read_text(encoding="utf-8"))
                lines.extend(payload.get("res", payload).get("rec_texts", []))
    except Exception as exc:
        return f"(OCR 失败: {exc})"
    return "\n".join(line for line in lines if line.strip())


def read_window_text(title: str) -> str:
    """Read a window's text via Windows UI Automation (accessibility tree).

    Focuses the target window, then walks the UIA tree of the foreground control.
    Electron/Chromium apps often expose only the window title unless their
    renderer accessibility is enabled, so callers should fall back to OCR.
    """
    try:
        import uiautomation as auto
    except ImportError as exc:
        raise RuntimeError("uiautomation 未安装：uv pip install uiautomation") from exc
    focus_window(title)
    time.sleep(0.5)
    control = auto.GetForegroundControl()
    if not control or title.lower() not in control.Name.lower():
        raise RuntimeError(f"Foreground window is {control.Name if control else None!r}, not {title!r}")
    lines: list[str] = []

    def walk(c, depth: int) -> None:
        if depth > 12:
            return
        try:
            name = c.Name.strip()
            if name:
                lines.append(name)
        except Exception:
            pass
        try:
            children = c.GetChildren()
        except Exception:
            return
        for child in children:
            walk(child, depth + 1)

    walk(control, 0)
    seen: set[str] = set()
    unique: list[str] = []
    for line in lines:
        if line not in seen:
            seen.add(line)
            unique.append(line)
    return "\n".join(unique)


def _click_input_box(title: str) -> None:
    """Click the chat input box (bottom-center of the window) to give it keyboard focus.

    Focusing the window alone often leaves the in-app input unfocused for Electron
    apps; a click on the input area fixes that before pasting.
    """
    info = focus_window(title, raise_window=False)
    rect = win32gui.GetWindowRect(info["hwnd"])
    cx = (rect[0] + rect[2]) // 2
    cy = rect[3] - 80  # chat input is usually near the window bottom
    _click_at(cx, cy, "left", double=False)
    time.sleep(0.3)


def send_to_window(title: str, text: str) -> dict:
    """Focus a window, click its input box, type text, and submit."""
    focus_window(title)
    _click_input_box(title)
    type_text(text)
    return press_key("enter")


def read_window_reply(title: str, wait_seconds: int = 5) -> str:
    """Wait briefly, capture the window, and read its reply text (UIA + OCR fallback).

    Verifies the target window is actually foreground before reading, so a failed
    focus returns a clear error instead of the wrong window's text.
    """
    time.sleep(wait_seconds)
    if _WINDOWS:
        try:
            fg_title = win32gui.GetWindowText(win32gui.GetForegroundWindow())
            if title.lower() not in fg_title.lower():
                return f"(未能聚焦到窗口「{title}」，当前前台窗口是「{fg_title}」)"
        except Exception:
            pass
    shot = screenshot_window(title)
    try:
        reply = read_window_text(title)
        if len(reply.strip()) <= len(title):  # UIA only saw the title -> OCR
            reply = ocr_text(shot["path"])
    except Exception:
        reply = ocr_text(shot["path"])
    return reply


def cursor_position() -> dict:
    if not _WINDOWS:
        raise RuntimeError("Computer use is only available on Windows")
    x, y = win32gui.GetCursorPos()
    return {"x": x, "y": y}


def _mouse(flags: int, x: int, y: int) -> None:
    win32api.SetCursorPos((int(x), int(y)))
    win32api.mouse_event(flags, 0, 0, 0, 0)


def _click_at(x: int, y: int, button: str, double: bool) -> dict:
    if button not in {"left", "right", "middle"}:
        raise ValueError("button must be left|right|middle")
    down = {"left": win32con.MOUSEEVENTF_LEFTDOWN,
            "right": win32con.MOUSEEVENTF_RIGHTDOWN,
            "middle": win32con.MOUSEEVENTF_MIDDLEDOWN}[button]
    up = {"left": win32con.MOUSEEVENTF_LEFTUP,
          "right": win32con.MOUSEEVENTF_RIGHTUP,
          "middle": win32con.MOUSEEVENTF_MIDDLEUP}[button]
    _mouse(0, x, y)
    for _ in range(2 if double else 1):
        win32api.mouse_event(down, 0, 0, 0, 0)
        win32api.mouse_event(up, 0, 0, 0, 0)
    return {"x": x, "y": y, "button": button, "double": double}


def move(x: int, y: int) -> dict:
    _mouse(0, x, y)
    return {"x": x, "y": y}


def click(x: int, y: int, button: str = "left") -> dict:
    return _click_at(x, y, button, double=False)


def double_click(x: int, y: int) -> dict:
    return _click_at(x, y, "left", double=True)


def drag(x1: int, y1: int, x2: int, y2: int) -> dict:
    win32api.SetCursorPos((int(x1), int(y1)))
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    win32api.SetCursorPos((int(x2), int(y2)))
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    return {"from": [x1, y1], "to": [x2, y2]}


def scroll(clicks: int, x: int | None = None, y: int | None = None) -> dict:
    if x is not None and y is not None:
        win32api.SetCursorPos((int(x), int(y)))
    delta = int(clicks) * 120
    win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
    return {"clicks": clicks}


def _vk(name: str) -> int:
    n = name.strip().lower()
    if n in _KEY_ALIASES:
        return _KEY_ALIASES[n]
    if n.startswith("f") and n[1:].isdigit() and 1 <= int(n[1:]) <= 24:
        return win32con.VK_F1 + int(n[1:]) - 1
    if len(n) == 1:
        return ord(n.upper())
    raise ValueError(f"Unknown key: {name}")


def _tap(vk: int) -> None:
    win32api.keybd_event(vk, 0, 0, 0)
    win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)


def press_key(keys: str) -> dict:
    """Press a key or combo, e.g. 'enter', 'escape', 'ctrl+s', 'ctrl+shift+t'."""
    parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
    if not parts:
        raise ValueError("keys must name at least one key")
    if tuple(sorted(parts)) in _BLOCKED_COMBOS or any(
            set(p) <= set(parts) for p in _BLOCKED_COMBOS if len(p) <= len(parts)):
        raise ValueError("This key combo is blocked for safety")
    vks = [_vk(p) for p in parts]
    for mod in vks[:-1]:
        win32api.keybd_event(mod, 0, 0, 0)
    _tap(vks[-1])
    for mod in reversed(vks[:-1]):
        win32api.keybd_event(mod, 0, win32con.KEYEVENTF_KEYUP, 0)
    return {"keys": keys}


def type_text(text: str) -> dict:
    """Type text via clipboard + ctrl+v (reliable for Unicode / CJK)."""
    if not text:
        raise ValueError("text must not be empty")
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()
    press_key("ctrl+v")
    return {"typed": len(text)}


def list_windows() -> list:
    if not _WINDOWS:
        raise RuntimeError("Computer use is only available on Windows")
    result = []
    def each(hwnd, _extra):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd)
        if title.strip():
            result.append({"hwnd": hwnd, "title": title})
    win32gui.EnumWindows(each, None)
    return result


def _force_foreground(hwnd: int) -> None:
    """Bring a window to the foreground reliably despite Windows foreground lock.

    The ALT-key trick first (simulates keyboard activity so the system unblocks a
    background process), then AttachThreadInput + SetForegroundWindow + BringWindowToTop.
    SetForegroundWindow/BringWindowToTop may raise access-denied when Windows still
    refuses; swallow those and let focus_window's foreground verification decide.
    """
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    this_thread = win32api.GetCurrentThreadId()
    foreground = win32gui.GetForegroundWindow()
    fg_thread = win32process.GetWindowThreadProcessId(foreground)[0] if foreground else 0
    attached = False
    if fg_thread and fg_thread != this_thread:
        try:
            attached = bool(win32process.AttachThreadInput(this_thread, fg_thread, True))
        except Exception:
            attached = False
    try:
        # ALT trick BEFORE the switch: a brief key press makes the system see
        # keyboard activity, unblocking foreground switching from a background thread.
        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        try:
            win32gui.BringWindowToTop(hwnd)
        except Exception:
            pass
    finally:
        if attached:
            try:
                win32process.AttachThreadInput(this_thread, fg_thread, False)
            except Exception:
                pass


def focus_window(title: str, raise_window: bool = True) -> dict:
    if not _WINDOWS:
        raise RuntimeError("Computer use is only available on Windows")
    needle = title.lower()
    match = None
    def each(hwnd, _extra):
        nonlocal match
        if match:
            return
        if not win32gui.IsWindowVisible(hwnd):
            return
        if needle in win32gui.GetWindowText(hwnd).lower():
            match = hwnd
    win32gui.EnumWindows(each, None)
    if not match:
        raise ValueError(f"No visible window matches: {title}")
    if raise_window:
        _force_foreground(match)
        if win32gui.GetForegroundWindow() != match:
            fg_title = win32gui.GetWindowText(win32gui.GetForegroundWindow())
            raise RuntimeError(
                f"Failed to focus window '{win32gui.GetWindowText(match)}' "
                f"(foreground is '{fg_title}'). Please click the target window and retry.")
    return {"hwnd": match, "title": win32gui.GetWindowText(match)}
