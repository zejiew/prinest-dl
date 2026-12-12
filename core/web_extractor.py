import json
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import requests
import websocket
from PySide6.QtCore import QByteArray, QObject, QThread, QTimer, QUrl, Signal, Qt
from PySide6.QtGui import QColor
from PySide6.QtNetwork import QNetworkCookie
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.models import PinItem
from core.pinterest_client import upgrade_pinimg_url


def get_profile_storage_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    target = base / "PrinestDL" / "web_profile"
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_cookies_file_path() -> Path:
    return get_profile_storage_dir().parent / "cookies.json"


class CookieBridge(QObject):
    """Tracks cookies from QWebEngineProfile and persists them for requests.Session."""

    auth_changed = Signal(bool)

    def __init__(self, profile: QWebEngineProfile, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cookies: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._store = profile.cookieStore()
        self._store.cookieAdded.connect(self._on_cookie_added)
        self._store.cookieRemoved.connect(self._on_cookie_removed)
        self._load_persisted_cookies()
        self._store.loadAllCookies()

    def _load_persisted_cookies(self) -> None:
        path = get_cookies_file_path()
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("name"):
                        domain = str(item.get("domain") or ".pinterest.com")
                        cpath = str(item.get("path") or "/")
                        name = str(item["name"])
                        self._cookies[(domain, cpath, name)] = {
                            "name": name,
                            "value": str(item.get("value") or ""),
                            "domain": domain,
                            "path": cpath,
                        }
        except Exception:
            pass

    def _save_persisted_cookies(self) -> None:
        path = get_cookies_file_path()
        try:
            path.write_text(
                json.dumps(list(self._cookies.values()), ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _on_cookie_added(self, cookie: QNetworkCookie) -> None:
        domain = cookie.domain()
        if "pinterest." not in domain:
            return
        name = bytes(cookie.name()).decode("utf-8", errors="ignore")
        value = bytes(cookie.value()).decode("utf-8", errors="ignore")
        # Never let an unauthenticated WebView response overwrite an active _auth=1 session
        if name == "_auth" and value != "1" and self.is_authenticated():
            return
        path = cookie.path() or "/"
        key = (domain, path, name)
        was_auth = self.is_authenticated()
        self._cookies[key] = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": path,
        }
        now_auth = self.is_authenticated()
        if now_auth:
            self._save_persisted_cookies()
        if name == "_auth" and now_auth != was_auth:
            self.auth_changed.emit(now_auth)

    def _on_cookie_removed(self, cookie: QNetworkCookie) -> None:
        domain = cookie.domain()
        name = bytes(cookie.name()).decode("utf-8", errors="ignore")
        if name == "_auth" and self.is_authenticated():
            return
        path = cookie.path() or "/"
        key = (domain, path, name)
        was_auth = self.is_authenticated()
        self._cookies.pop(key, None)
        now_auth = self.is_authenticated()
        if name == "_auth" and now_auth != was_auth:
            self.auth_changed.emit(now_auth)

    def is_authenticated(self) -> bool:
        for (_, _, name), data in self._cookies.items():
            if name == "_auth" and data.get("value") == "1":
                return True
        return False

    def export_list(self) -> list[dict[str, Any]]:
        return list(self._cookies.values())

    def clear_all(self) -> None:
        self._store.deleteAllCookies()
        self._cookies.clear()
        path = get_cookies_file_path()
        if path.exists():
            try:
                path.unlink()
            except Exception:
                pass
        self.auth_changed.emit(False)

    def import_cookie_text(self, raw_text: str) -> int:
        """Import cookies from JSON array (Cookie-Editor) or raw 'k=v; k2=v2' header."""
        text = (raw_text or "").strip()
        if not text:
            return 0

        parsed: list[dict[str, str]] = []
        if text.startswith("[") or text.startswith("{"):
            try:
                data = json.loads(text)
                if isinstance(data, dict):
                    parsed = [
                        {"name": str(k), "value": str(v), "domain": ".pinterest.com", "path": "/"}
                        for k, v in data.items()
                    ]
                elif isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and item.get("name"):
                            parsed.append(
                                {
                                    "name": str(item["name"]),
                                    "value": str(item.get("value", "")),
                                    "domain": str(item.get("domain") or ".pinterest.com"),
                                    "path": str(item.get("path") or "/"),
                                }
                            )
            except json.JSONDecodeError:
                return 0
        else:
            # Parse raw Cookie header string: "a=1; b=2"
            for part in text.split(";"):
                part = part.strip()
                if "=" in part:
                    k, v = part.split("=", 1)
                    parsed.append(
                        {
                            "name": k.strip(),
                            "value": v.strip(),
                            "domain": ".pinterest.com",
                            "path": "/",
                        }
                    )

        count = self.import_cookies_list(parsed)
        return count

    def import_cookies_list(self, parsed: list[dict[str, Any]]) -> int:
        count = 0
        for item in parsed:
            name = str(item.get("name") or "")
            value = str(item.get("value") or "")
            if not name:
                continue
            domain = str(item.get("domain") or ".pinterest.com")
            path = str(item.get("path") or "/")
            c = QNetworkCookie(
                QByteArray(name.encode("utf-8")),
                QByteArray(value.encode("utf-8")),
            )
            c.setDomain(domain)
            c.setPath(path)
            c.setSecure(True)
            self._store.setCookie(c, QUrl("https://www.pinterest.com/"))
            self._cookies[(domain, path, name)] = {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path,
            }
            count += 1

        if self.is_authenticated():
            self._save_persisted_cookies()
            self.auth_changed.emit(True)
        return count


def create_shared_profile(parent: QObject | None = None) -> tuple[QWebEngineProfile, CookieBridge]:
    storage = get_profile_storage_dir()
    profile = QWebEngineProfile("PrinestDLProfile", parent)
    profile.setPersistentStoragePath(str(storage))
    profile.setCachePath(str(storage / "cache"))
    profile.setPersistentCookiesPolicy(
        QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
    )
    profile.setHttpUserAgent(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
    settings = profile.settings()
    settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
    settings.setAttribute(
        QWebEngineSettings.WebAttribute.AllowWindowActivationFromJavaScript, True
    )
    bridge = CookieBridge(profile, parent)
    return profile, bridge


class PopupFriendlyWebView(QWebEngineView):
    """QWebEngineView that supports OAuth popups (e.g., Continue with Google)."""

    def __init__(
        self, profile: QWebEngineProfile, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._profile = profile
        self._popups: list[QDialog] = []
        self.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True
        )
        self.settings().setAttribute(
            QWebEngineSettings.WebAttribute.AllowWindowActivationFromJavaScript, True
        )

    def createWindow(self, win_type: QWebEnginePage.WebWindowType) -> QWebEngineView:
        popup_dlg = QDialog(self)
        popup_dlg.setWindowTitle("账号授权登录 ✦ Prinest-DL")
        popup_dlg.setModal(True)
        popup_dlg.resize(540, 680)
        v_layout = QVBoxLayout(popup_dlg)
        v_layout.setContentsMargins(0, 0, 0, 0)

        popup_view = PopupFriendlyWebView(self._profile, popup_dlg)
        popup_page = QWebEnginePage(self._profile, popup_view)
        popup_view.setPage(popup_page)
        v_layout.addWidget(popup_view)

        popup_page.windowCloseRequested.connect(popup_dlg.close)
        popup_dlg.finished.connect(
            lambda _=0, d=popup_dlg: self._popups.remove(d)
            if d in self._popups
            else None
        )
        self._popups.append(popup_dlg)
        popup_dlg.show()
        popup_dlg.raise_()
        popup_dlg.activateWindow()
        return popup_view


def find_system_chromium() -> str | None:
    """Find installed Google Chrome or Microsoft Edge executable."""
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome") or "",
        shutil.which("msedge") or "",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


class SystemBrowserLoginWorker(QThread):
    """Launches system Chrome/Edge with CDP to support Google OAuth login."""

    cookies_captured = Signal(list)
    failed = Signal(str)

    def __init__(self, browser_exe: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.browser_exe = browser_exe
        self._stop_flag = False

    def stop(self) -> None:
        self._stop_flag = True

    def run(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        profile_dir = get_profile_storage_dir().parent / "browser_login_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)

        proc = subprocess.Popen(
            [
                self.browser_exe,
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "https://www.pinterest.com/login/",
            ]
        )
        try:
            ws_url = None
            for _ in range(30):
                if self._stop_flag or proc.poll() is not None:
                    return
                try:
                    r = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=1)
                    tabs = r.json()
                    if tabs:
                        ws_url = tabs[0].get("webSocketDebuggerUrl")
                        if ws_url:
                            break
                except Exception:
                    pass
                time.sleep(0.3)

            if not ws_url:
                self.failed.emit("未能连接到系统浏览器调试端口，请关闭所有已打开的独立登录窗口后重试。")
                return

            while not self._stop_flag and proc.poll() is None:
                try:
                    ws = websocket.create_connection(ws_url, timeout=3)
                    ws.send(json.dumps({"id": 1, "method": "Network.getAllCookies"}))
                    res = json.loads(ws.recv())
                    ws.close()
                    cookies = res.get("result", {}).get("cookies", [])
                    pin_cookies = [
                        {
                            "name": c.get("name", ""),
                            "value": c.get("value", ""),
                            "domain": c.get("domain", ".pinterest.com"),
                            "path": c.get("path", "/"),
                        }
                        for c in cookies
                        if "pinterest." in (c.get("domain") or "")
                    ]
                    has_auth = any(
                        c["name"] == "_auth" and c["value"] == "1" for c in pin_cookies
                    )
                    has_sess = any(
                        c["name"] == "_pinterest_sess" and c["value"] for c in pin_cookies
                    )
                    if has_auth and has_sess:
                        self.cookies_captured.emit(pin_cookies)
                        return
                except Exception:
                    # Tab might have navigated/closed; refresh ws_url
                    try:
                        r = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=1)
                        tabs = r.json()
                        if tabs:
                            ws_url = tabs[0].get("webSocketDebuggerUrl") or ws_url
                    except Exception:
                        pass
                time.sleep(1.2)

            if not self._stop_flag:
                self.failed.emit("登录窗口已关闭，未检测到登录状态。")
        finally:
            if proc.poll() is None:
                proc.terminate()


class PinterestLoginDialog(QDialog):
    """Embedded Chromium login dialog for Pinterest."""

    login_completed = Signal()

    def __init__(
        self,
        profile: QWebEngineProfile,
        cookie_bridge: CookieBridge,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("登录 Pinterest 账号 ✦ Prinest-DL")
        self.resize(980, 720)
        self.cookie_bridge = cookie_bridge
        self._finished_notified = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget()
        header.setFixedHeight(52)
        header.setStyleSheet(
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
            "stop:0 #38BDF8, stop:1 #0EA5E9);"
        )
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(16, 8, 16, 8)
        lbl = QLabel("✨ 邮箱/扫码可直接登录；Google 账号请点右侧「用 Chrome/Edge 登录」")
        lbl.setStyleSheet("color: white; font-size: 12px; font-weight: bold;")
        h_layout.addWidget(lbl)
        h_layout.addStretch()

        self.btn_sys_browser = QPushButton("🌐 用 Chrome/Edge 登录")
        self.btn_sys_browser.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sys_browser.setStyleSheet(
            "QPushButton { background: #FEF08A; color: #0C4A6E; border-radius: 14px; "
            "padding: 6px 12px; font-weight: bold; font-size: 12px; }"
            "QPushButton:hover { background: #FDE047; }"
        )
        self.btn_sys_browser.clicked.connect(self._start_system_browser_login)
        h_layout.addWidget(self.btn_sys_browser)

        btn_cookie = QPushButton("📥 导入 Cookie")
        btn_cookie.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cookie.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.25); color: white; border: 1px solid white; "
            "border-radius: 14px; padding: 6px 12px; font-weight: bold; font-size: 12px; }"
            "QPushButton:hover { background: rgba(255,255,255,0.4); }"
        )
        btn_cookie.clicked.connect(self._open_cookie_import)
        h_layout.addWidget(btn_cookie)

        btn_done = QPushButton("已完成登录 ✦")
        btn_done.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_done.setStyleSheet(
            "QPushButton { background: white; color: #0284C7; border-radius: 14px; "
            "padding: 6px 14px; font-weight: bold; font-size: 12px; }"
            "QPushButton:hover { background: #E0F2FE; }"
        )
        btn_done.clicked.connect(self._manual_confirm)
        h_layout.addWidget(btn_done)
        layout.addWidget(header)

        self.web = PopupFriendlyWebView(profile, self)
        page = QWebEnginePage(profile, self.web)
        self.web.setPage(page)
        self.web.load(QUrl("https://www.pinterest.com/login/"))
        layout.addWidget(self.web, 1)

        self.cookie_bridge.auth_changed.connect(self._on_auth_changed)
        self._sys_worker: SystemBrowserLoginWorker | None = None

    def _start_system_browser_login(self) -> None:
        exe = find_system_chromium()
        if not exe:
            QMessageBox.warning(
                self,
                "未找到浏览器",
                "未检测到 Chrome 或 Microsoft Edge，请使用左侧邮箱/扫码登录或「导入 Cookie」。",
            )
            return
        self.btn_sys_browser.setEnabled(False)
        self.btn_sys_browser.setText("⏳ 等待浏览器登录...")
        self._sys_worker = SystemBrowserLoginWorker(exe, self)
        self._sys_worker.cookies_captured.connect(self._on_sys_cookies_captured)
        self._sys_worker.failed.connect(self._on_sys_login_failed)
        self._sys_worker.start()

    def _on_sys_cookies_captured(self, cookies: list[dict[str, Any]]) -> None:
        self.cookie_bridge.import_cookies_list(cookies)
        if not self._finished_notified:
            self._finished_notified = True
            self._finish_login()

    def _on_sys_login_failed(self, msg: str) -> None:
        self.btn_sys_browser.setEnabled(True)
        self.btn_sys_browser.setText("🌐 用 Chrome/Edge 登录")
        QMessageBox.information(self, "登录提示", msg)

    def closeEvent(self, event) -> None:
        if self._sys_worker and self._sys_worker.isRunning():
            self._sys_worker.stop()
            self._sys_worker.wait(1500)
        super().closeEvent(event)

    def _open_cookie_import(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("导入 Pinterest Cookie ✦")
        dlg.resize(520, 340)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(10)

        tip = QLabel(
            "如果第三方 Google 弹窗受限，可在 Chrome/Edge 登录 pinterest.com 后，\n"
            "使用 Cookie-Editor 导出 JSON，或从开发者工具复制 Cookie 字符串粘贴到下方："
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #0C4A6E; font-size: 12px; font-weight: 600;")
        v.addWidget(tip)

        edit = QPlainTextEdit()
        edit.setPlaceholderText('粘贴 JSON 数组（Cookie-Editor 导出）或 "csrftoken=...; _pinterest_sess=...; _auth=1"')
        v.addWidget(edit, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_ok = QPushButton("导入并登录 ✦")
        btn_ok.setStyleSheet(
            "QPushButton { background: #0EA5E9; color: white; border-radius: 12px; "
            "padding: 8px 18px; font-weight: bold; }"
        )
        btn_row.addWidget(btn_ok)
        v.addLayout(btn_row)

        def do_import() -> None:
            cnt = self.cookie_bridge.import_cookie_text(edit.toPlainText())
            if cnt == 0:
                QMessageBox.warning(dlg, "格式提示", "未能识别 Cookie 内容，请检查粘贴格式。")
                return
            dlg.accept()
            if self.cookie_bridge.is_authenticated():
                self._finish_login()
            else:
                QMessageBox.information(
                    self, "已导入", f"已导入 {cnt} 条 Cookie，如已包含登录态请点击右上角「已完成登录」。"
                )

        btn_ok.clicked.connect(do_import)
        dlg.exec()

    def _on_auth_changed(self, authed: bool) -> None:
        if authed and not self._finished_notified:
            self._finished_notified = True
            QTimer.singleShot(800, self._finish_login)

    def _manual_confirm(self) -> None:
        self._finish_login()

    def _finish_login(self) -> None:
        self.login_completed.emit()
        self.accept()


EXTRACT_PINS_JS = r"""
(() => {
    const results = [];
    const seen = new Set();
    const imgs = document.querySelectorAll('img');
    for (const img of imgs) {
        let src = img.getAttribute('src') || '';
        const srcset = img.getAttribute('srcset') || '';
        if (srcset) {
            const parts = srcset.split(',').map(s => s.trim().split(' ')[0]).filter(Boolean);
            if (parts.length > 0) src = parts[parts.length - 1];
        }
        if (!src || !src.includes('i.pinimg.com')) continue;
        if (src.includes('75x75') || src.includes('30x30') || src.includes('60x60') || src.includes('avatars')) continue;
        const anchor = img.closest('a[href*="/pin/"]');
        let pinId = '';
        if (anchor) {
            const m = anchor.getAttribute('href').match(/\/pin\/(\d+)/);
            if (m) pinId = m[1];
        }
        const key = pinId || src;
        if (seen.has(key)) continue;
        seen.add(key);
        results.push({
            pin_id: pinId,
            src: src,
            alt: img.getAttribute('alt') || '',
            w: img.naturalWidth || 0,
            h: img.naturalHeight || 0
        });
    }
    return {
        url: window.location.href,
        title: document.title || '',
        pins: results
    };
})();
"""


class WebPagePinExtractor(QObject):
    """Offscreen QWebEngineView extractor for JS-rendered / news_hub Pinterest pages."""

    extracted = Signal(list, str, bool)  # pins, title, needs_login
    failed = Signal(str)

    def __init__(self, profile: QWebEngineProfile, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.profile = profile
        self.web = QWebEngineView()
        self.web.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.web.resize(1366, 900)
        self.page = QWebEnginePage(profile, self.web)
        self.web.setPage(self.page)
        self.web.settings().setAttribute(
            QWebEngineSettings.WebAttribute.AutoLoadImages, True
        )
        self.web.loadFinished.connect(self._on_load_finished)
        self._active = False
        self._scroll_count = 0
        self._max_scrolls = 3
        self._target_url = ""

    def extract_url(self, url: str, scroll_rounds: int = 3) -> None:
        self._active = True
        self._scroll_count = 0
        self._max_scrolls = scroll_rounds
        self._target_url = url
        self.web.load(QUrl(url))

    def _on_load_finished(self, ok: bool) -> None:
        if not self._active:
            return
        if not ok:
            self._active = False
            self.failed.emit("页面加载失败，请检查网络连接。")
            return
        QTimer.singleShot(1400, self._scroll_or_collect)

    def _scroll_or_collect(self) -> None:
        if not self._active:
            return
        if self._scroll_count < self._max_scrolls:
            self._scroll_count += 1
            self.page.runJavaScript("window.scrollBy(0, 1200);")
            QTimer.singleShot(900, self._scroll_or_collect)
        else:
            self.page.runJavaScript(EXTRACT_PINS_JS, self._on_js_result)

    def _on_js_result(self, data: Any) -> None:
        if not self._active:
            return
        self._active = False
        if not isinstance(data, dict):
            self.failed.emit("未能从页面解析到图片。")
            return

        current_url = data.get("url", "")
        if "/news_hub/" in self._target_url and current_url.rstrip("/") == "https://www.pinterest.com":
            self.extracted.emit([], "Pinterest 精选推送", True)
            return

        pins: list[PinItem] = []
        for idx, item in enumerate(data.get("pins") or []):
            src = item.get("src") or ""
            pin_id = item.get("pin_id") or f"web_{idx}_{abs(hash(src)) % 1000000}"
            orig = upgrade_pinimg_url(src, "originals")
            prev = upgrade_pinimg_url(src, "736x")
            thumb = upgrade_pinimg_url(src, "474x")
            pins.append(
                PinItem(
                    pin_id=pin_id,
                    title=(item.get("alt") or "").strip(),
                    thumb_url=thumb or src,
                    preview_url=prev or src,
                    original_url=orig or src,
                    width=int(item.get("w") or 0),
                    height=int(item.get("h") or 0),
                    pin_url=f"https://www.pinterest.com/pin/{pin_id}/"
                    if item.get("pin_id")
                    else "",
                )
            )
        title = (data.get("title") or "Pinterest 页面").replace(" | Pinterest", "")
        self.extracted.emit(pins, title, False)
