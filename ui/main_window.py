from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.models import BoardItem, FetchResult, PinItem, UserProfile
from core.pinterest_client import PinterestClient, sanitize_filename
from core.web_extractor import (
    PinterestLoginDialog,
    WebPagePinExtractor,
    create_shared_profile,
)
from ui.theme import MAIN_STYLESHEET, resource_path
from ui.widgets import (
    AsyncImageCache,
    BoardCardWidget,
    FlowLayout,
    ImagePreviewDialog,
    PinCardWidget,
)


class FetchPinsWorker(QThread):
    completed = Signal(object)  # FetchResult

    def __init__(
        self,
        client: PinterestClient,
        mode: str,
        target: str,
        bookmark: str | None = None,
        board_id: str = "",
        board_url: str = "",
    ) -> None:
        super().__init__()
        self.client = client
        self.mode = mode
        self.target = target
        self.bookmark = bookmark
        self.board_id = board_id
        self.board_url = board_url

    def run(self) -> None:
        try:
            if self.mode == "board":
                res = self.client.get_board_pins(
                    self.board_id, self.board_url, bookmark=self.bookmark
                )
                res.source_title = f"收藏夹: {self.target}"
            else:
                res = self.client.fetch_from_url(self.target, bookmark=self.bookmark)
            self.completed.emit(res)
        except Exception as e:
            self.completed.emit(FetchResult(error=str(e)))


class AccountBoardsWorker(QThread):
    completed = Signal(object, list, str)  # UserProfile, list[BoardItem], error

    def __init__(self, client: PinterestClient) -> None:
        super().__init__()
        self.client = client

    def run(self) -> None:
        try:
            user = self.client.get_current_user()
            boards = self.client.get_user_boards(user.username) if user.is_logged_in else []
            self.completed.emit(user, boards, "")
        except Exception as e:
            fallback_user = (
                UserProfile(username="Pinterest User", full_name="已登录用户", is_logged_in=True)
                if self.client.is_logged_in()
                else UserProfile(is_logged_in=False)
            )
            self.completed.emit(fallback_user, [], str(e))


class DownloadPinsWorker(QThread):
    progress = Signal(int, int, str)
    finished_all = Signal(int, int, str)

    def __init__(
        self,
        client: PinterestClient,
        pins: list[PinItem],
        save_dir: str,
        prefer_original: bool = True,
    ) -> None:
        super().__init__()
        self.client = client
        self.pins = pins
        self.save_dir = save_dir
        self.prefer_original = prefer_original
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        total = len(self.pins)
        ok_count = 0
        fail_count = 0
        done = 0

        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {
                pool.submit(
                    self.client.download_image, pin, self.save_dir, self.prefer_original
                ): pin
                for pin in self.pins
            }
            for fut in as_completed(futures):
                if self._cancelled:
                    break
                done += 1
                try:
                    ok, info = fut.result()
                    if ok:
                        ok_count += 1
                    else:
                        fail_count += 1
                except Exception as e:
                    fail_count += 1
                    info = str(e)
                self.progress.emit(done, total, f"已处理 {done}/{total}")

        self.finished_all.emit(ok_count, fail_count, self.save_dir)


class BoardBatchDownloadWorker(QThread):
    progress = Signal(int, int, str)
    finished_all = Signal(int, int, str)

    def __init__(
        self,
        client: PinterestClient,
        board: BoardItem,
        base_dir: str,
        prefer_original: bool = True,
    ) -> None:
        super().__init__()
        self.client = client
        self.board = board
        self.base_dir = base_dir
        self.prefer_original = prefer_original

    def run(self) -> None:
        all_pins: list[PinItem] = []
        seen_ids: set[str] = set()
        bookmark: str | None = None

        for _ in range(30):
            try:
                res = self.client.get_board_pins(
                    self.board.board_id, self.board.url, bookmark=bookmark, page_size=50
                )
            except Exception:
                break
            for p in res.pins:
                if p.pin_id not in seen_ids:
                    seen_ids.add(p.pin_id)
                    all_pins.append(p)
            self.progress.emit(0, max(len(all_pins), 1), f"已获取收藏夹图片 {len(all_pins)} 张...")
            if not res.bookmark:
                break
            bookmark = res.bookmark

        if not all_pins:
            self.finished_all.emit(0, 0, self.base_dir)
            return

        folder_name = sanitize_filename(self.board.name) or self.board.board_id
        save_dir = str(Path(self.base_dir) / folder_name)
        ok_count = 0
        fail_count = 0
        total = len(all_pins)
        done = 0

        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = [
                pool.submit(self.client.download_image, pin, save_dir, self.prefer_original)
                for pin in all_pins
            ]
            for fut in as_completed(futures):
                done += 1
                try:
                    ok, _ = fut.result()
                    if ok:
                        ok_count += 1
                    else:
                        fail_count += 1
                except Exception:
                    fail_count += 1
                self.progress.emit(done, total, f"下载中 {done}/{total}")

        self.finished_all.emit(ok_count, fail_count, save_dir)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Prinest-DL ✦ 天蓝次元 Pinterest 画集下载器")
        self.resize(1180, 820)
        self.setMinimumSize(960, 680)
        self.setStyleSheet(MAIN_STYLESHEET)

        icon_path = resource_path("assets/app_icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self.client = PinterestClient()
        self.image_cache = AsyncImageCache(self)
        self.profile, self.cookie_bridge = create_shared_profile(self)
        self.web_extractor = WebPagePinExtractor(self.profile, self)

        self.cookie_bridge.auth_changed.connect(self._on_auth_changed)
        self.web_extractor.extracted.connect(self._on_web_extracted)
        self.web_extractor.failed.connect(self._on_web_failed)

        self._current_user = UserProfile()
        self._pin_cards: list[PinCardWidget] = []
        self._loaded_pin_ids: set[str] = set()
        self._current_bookmark: str | None = None
        self._current_mode: str = "url"
        self._current_target: str = ""
        self._current_board: BoardItem | None = None
        self._pending_retry_url: str = ""
        self._download_dir: str = str(Path.home() / "Downloads" / "Prinest-DL")

        self._build_ui()

        # Sync initial persisted cookies if user logged in previously
        QThread.msleep(50)
        self._sync_cookies_and_refresh_account()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        # 1. Sky-blue gradient header with anime mascot
        header = QFrame()
        header.setObjectName("HeaderBanner")
        header.setFixedHeight(84)
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(18, 10, 18, 10)
        h_layout.setSpacing(14)

        icon_path = resource_path("assets/app_icon.png")
        if os.path.exists(icon_path):
            mascot = QLabel()
            mascot.setFixedSize(62, 62)
            mascot.setStyleSheet(
                "background: #FFFFFF; border-radius: 14px; border: 2px solid rgba(255,255,255,0.9);"
            )
            pix = QPixmap(icon_path).scaled(
                58, 58,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            mascot.setPixmap(pix)
            mascot.setAlignment(Qt.AlignmentFlag.AlignCenter)
            h_layout.addWidget(mascot)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("Prinest-DL ✦ 天蓝次元画集")
        title_lbl.setObjectName("AppTitle")
        sub_lbl = QLabel("Pinterest 美图预览 · 自由勾选下载 · 账号收藏夹一键保存 (｡•̀ᴗ-)✧")
        sub_lbl.setObjectName("AppSubtitle")
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        h_layout.addLayout(title_col, 1)

        # Account status & login button
        self.account_lbl = QLabel("未登录账号")
        self.account_lbl.setStyleSheet(
            "background: rgba(255,255,255,0.22); color: #FFFFFF; "
            "border-radius: 12px; padding: 5px 12px; font-weight: 700; font-size: 12px;"
        )
        h_layout.addWidget(self.account_lbl)

        self.btn_login = QPushButton("登录 Pinterest ✦")
        self.btn_login.setObjectName("HeaderBtn")
        self.btn_login.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_login.clicked.connect(self._open_login_dialog)
        h_layout.addWidget(self.btn_login)

        self.btn_logout = QPushButton("退出登录")
        self.btn_logout.setObjectName("HeaderBtn")
        self.btn_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_logout.setVisible(False)
        self.btn_logout.clicked.connect(self._logout)
        h_layout.addWidget(self.btn_logout)

        root.addWidget(header)

        # 2. Navigation Tabs
        nav_row = QHBoxLayout()
        nav_row.setSpacing(10)
        self.tab_preview_btn = QPushButton("🔍 链接预览 & 勾选下载")
        self.tab_preview_btn.setObjectName("TabPill")
        self.tab_preview_btn.setCheckable(True)
        self.tab_preview_btn.setChecked(True)
        self.tab_preview_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tab_preview_btn.clicked.connect(lambda: self._switch_tab(0))

        self.tab_boards_btn = QPushButton("💖 我的收藏夹")
        self.tab_boards_btn.setObjectName("TabPill")
        self.tab_boards_btn.setCheckable(True)
        self.tab_boards_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tab_boards_btn.clicked.connect(lambda: self._switch_tab(1))

        nav_row.addWidget(self.tab_preview_btn)
        nav_row.addWidget(self.tab_boards_btn)
        nav_row.addStretch()

        self.dir_lbl = QLabel(f"📁 保存位置: {self._download_dir}")
        self.dir_lbl.setStyleSheet("color: #0369A1; font-size: 12px; font-weight: 600;")
        nav_row.addWidget(self.dir_lbl)

        btn_choose_dir = QPushButton("更改目录")
        btn_choose_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_choose_dir.clicked.connect(self._choose_download_dir)
        nav_row.addWidget(btn_choose_dir)
        root.addLayout(nav_row)

        # 3. Stacked Pages
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_preview_page())
        self.stack.addWidget(self._build_boards_page())
        root.addWidget(self.stack, 1)

        # 4. Bottom Progress & Status Bar
        bottom = QFrame()
        bottom.setObjectName("GlassPanel")
        bottom.setFixedHeight(50)
        b_layout = QHBoxLayout(bottom)
        b_layout.setContentsMargins(14, 6, 14, 6)
        b_layout.setSpacing(12)

        self.status_lbl = QLabel("✨ 准备就绪 — 粘贴 Pinterest 链接或登录账号即可开始")
        self.status_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #0369A1;")
        b_layout.addWidget(self.status_lbl, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(220)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        b_layout.addWidget(self.progress_bar)

        btn_open_dir = QPushButton("打开下载文件夹")
        btn_open_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open_dir.clicked.connect(self._open_download_dir)
        b_layout.addWidget(btn_open_dir)
        root.addWidget(bottom)

    def _build_preview_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Search / URL Bar Panel
        search_panel = QFrame()
        search_panel.setObjectName("GlassPanel")
        s_layout = QHBoxLayout(search_panel)
        s_layout.setContentsMargins(12, 10, 12, 10)
        s_layout.setSpacing(8)

        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText(
            "粘贴 Pinterest 链接（如 news_hub / pin / 画板 / 搜索页）或直接输入关键词..."
        )
        self.url_input.returnPressed.connect(self._start_fetch_from_input)
        s_layout.addWidget(self.url_input, 1)

        btn_paste = QPushButton("粘贴")
        btn_paste.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_paste.clicked.connect(self._paste_url)
        s_layout.addWidget(btn_paste)

        self.btn_fetch = QPushButton("✨ 解析预览")
        self.btn_fetch.setObjectName("PrimaryBtn")
        self.btn_fetch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fetch.clicked.connect(self._start_fetch_from_input)
        s_layout.addWidget(self.btn_fetch)
        layout.addWidget(search_panel)

        # Selection & Batch Download Toolbar
        tool_panel = QFrame()
        tool_panel.setObjectName("GlassPanel")
        t_layout = QHBoxLayout(tool_panel)
        t_layout.setContentsMargins(12, 8, 12, 8)
        t_layout.setSpacing(8)

        self.source_title_lbl = QLabel("🖼️ 预览画廊")
        self.source_title_lbl.setStyleSheet("font-weight: 700; color: #0C4A6E;")
        t_layout.addWidget(self.source_title_lbl)
        t_layout.addStretch()

        btn_all = QPushButton("全选")
        btn_all.clicked.connect(lambda: self._set_all_selected(True))
        btn_none = QPushButton("取消全选")
        btn_none.clicked.connect(lambda: self._set_all_selected(False))
        btn_inv = QPushButton("反选")
        btn_inv.clicked.connect(self._invert_selection)

        self.btn_load_more = QPushButton("加载更多 ✦")
        self.btn_load_more.setEnabled(False)
        self.btn_load_more.clicked.connect(self._load_more_pins)

        self.chk_original = QCheckBox("原图画质优先")
        self.chk_original.setChecked(True)

        self.btn_download = QPushButton("下载选中 (0) ✦")
        self.btn_download.setObjectName("PrimaryBtn")
        self.btn_download.setEnabled(False)
        self.btn_download.clicked.connect(self._download_selected)

        for w in (
            btn_all,
            btn_none,
            btn_inv,
            self.btn_load_more,
            self.chk_original,
            self.btn_download,
        ):
            t_layout.addWidget(w)
        layout.addWidget(tool_panel)

        # Gallery Container (Empty / Login Prompt / Flow Grid)
        self.gallery_panel = QFrame()
        self.gallery_panel.setObjectName("GlassPanel")
        g_layout = QVBoxLayout(self.gallery_panel)
        g_layout.setContentsMargins(8, 8, 8, 8)

        self.gallery_stack = QStackedWidget()

        # 0: Empty state
        empty_w = QWidget()
        e_layout = QVBoxLayout(empty_w)
        e_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_layout.setSpacing(10)
        e_lbl = QLabel("✦ 在上方粘贴 Pinterest 链接或输入关键词，即可预览美图并勾选下载 ✦")
        e_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #0284C7;")
        e_sub = QLabel("提示：news_hub 精选推送链接需要先登录 Pinterest 账号哦 (｡•̀ᴗ-)✧")
        e_sub.setStyleSheet("font-size: 12px; color: #38BDF8;")
        e_layout.addWidget(e_lbl, alignment=Qt.AlignmentFlag.AlignCenter)
        e_layout.addWidget(e_sub, alignment=Qt.AlignmentFlag.AlignCenter)
        self.gallery_stack.addWidget(empty_w)

        # 1: Login required prompt
        login_w = QWidget()
        l_layout = QVBoxLayout(login_w)
        l_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        l_layout.setSpacing(12)
        l_lbl = QLabel("🔒 该页面（如 News Hub 精选推送）需要登录 Pinterest 账号后才能预览")
        l_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #0C4A6E;")
        btn_prompt_login = QPushButton("立即登录并自动重新解析 ✦")
        btn_prompt_login.setObjectName("PrimaryBtn")
        btn_prompt_login.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_prompt_login.clicked.connect(self._login_and_retry)
        l_layout.addWidget(l_lbl, alignment=Qt.AlignmentFlag.AlignCenter)
        l_layout.addWidget(btn_prompt_login, alignment=Qt.AlignmentFlag.AlignCenter)
        self.gallery_stack.addWidget(login_w)

        # 2: Scrollable Flow Gallery
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.pins_container = QWidget()
        self.pins_flow = FlowLayout(self.pins_container, margin=10, spacing=14)
        scroll.setWidget(self.pins_container)
        self.gallery_stack.addWidget(scroll)

        g_layout.addWidget(self.gallery_stack)
        layout.addWidget(self.gallery_panel, 1)
        return page

    def _build_boards_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        bar = QFrame()
        bar.setObjectName("GlassPanel")
        b_layout = QHBoxLayout(bar)
        b_layout.setContentsMargins(14, 10, 14, 10)
        self.boards_info_lbl = QLabel("💖 我的 Pinterest 收藏夹")
        self.boards_info_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #0C4A6E;")
        b_layout.addWidget(self.boards_info_lbl, 1)

        btn_refresh = QPushButton("🔄 刷新收藏夹")
        btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_refresh.clicked.connect(self._refresh_account_boards)
        b_layout.addWidget(btn_refresh)
        layout.addWidget(bar)

        panel = QFrame()
        panel.setObjectName("GlassPanel")
        p_layout = QVBoxLayout(panel)
        p_layout.setContentsMargins(8, 8, 8, 8)

        self.boards_stack = QStackedWidget()

        # 0: Not logged in
        unauthed = QWidget()
        u_layout = QVBoxLayout(unauthed)
        u_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        u_layout.setSpacing(12)
        u_lbl = QLabel("✨ 登录后即可同步你的所有 Pinterest 收藏夹（支持公开与私密画板）")
        u_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #0284C7;")
        btn_go_login = QPushButton("登录 Pinterest 账号 ✦")
        btn_go_login.setObjectName("PrimaryBtn")
        btn_go_login.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_go_login.clicked.connect(self._open_login_dialog)
        u_layout.addWidget(u_lbl, alignment=Qt.AlignmentFlag.AlignCenter)
        u_layout.addWidget(btn_go_login, alignment=Qt.AlignmentFlag.AlignCenter)
        self.boards_stack.addWidget(unauthed)

        # 1: Boards Flow Grid
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.boards_container = QWidget()
        self.boards_flow = FlowLayout(self.boards_container, margin=10, spacing=16)
        scroll.setWidget(self.boards_container)
        self.boards_stack.addWidget(scroll)

        p_layout.addWidget(self.boards_stack)
        layout.addWidget(panel, 1)
        return page

    def _switch_tab(self, idx: int) -> None:
        self.tab_preview_btn.setChecked(idx == 0)
        self.tab_boards_btn.setChecked(idx == 1)
        self.stack.setCurrentIndex(idx)

    def _paste_url(self) -> None:
        clip = QApplication.clipboard().text().strip()
        if clip:
            self.url_input.setText(clip)

    def _choose_download_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择图片保存目录", self._download_dir)
        if chosen:
            self._download_dir = chosen
            self.dir_lbl.setText(f"📁 保存位置: {self._download_dir}")

    def _open_download_dir(self) -> None:
        Path(self._download_dir).mkdir(parents=True, exist_ok=True)
        os.startfile(self._download_dir)

    # --- Account & Login ---

    def _open_login_dialog(self) -> None:
        dlg = PinterestLoginDialog(self.profile, self.cookie_bridge, self)
        dlg.login_completed.connect(self._sync_cookies_and_refresh_account)
        dlg.exec()

    def _login_and_retry(self) -> None:
        self._pending_retry_url = self.url_input.text().strip()
        self._open_login_dialog()

    def _on_auth_changed(self, authed: bool) -> None:
        if authed:
            self._sync_cookies_and_refresh_account()

    def _sync_cookies_and_refresh_account(self) -> None:
        cookies = self.cookie_bridge.export_list()
        self.client.set_cookies(cookies)
        if self.client.is_logged_in():
            self.account_lbl.setText("✦ 已登录（同步中...）")
            self.btn_login.setText("切换账号")
            self.btn_logout.setVisible(True)
            self._refresh_account_boards()
            if self._pending_retry_url:
                url = self._pending_retry_url
                self._pending_retry_url = ""
                self.url_input.setText(url)
                self._start_fetch_from_input()
        else:
            self._update_account_ui(UserProfile(is_logged_in=False), [])

    def _refresh_account_boards(self) -> None:
        self.client.set_cookies(self.cookie_bridge.export_list())
        if not self.client.is_logged_in():
            self._update_account_ui(UserProfile(is_logged_in=False), [])
            return
        self.status_lbl.setText("✨ 正在同步账号信息与收藏夹...")
        self._boards_worker = AccountBoardsWorker(self.client)
        self._boards_worker.completed.connect(self._on_account_boards_loaded)
        self._boards_worker.start()

    def _on_account_boards_loaded(
        self, user: UserProfile, boards: list[BoardItem], err: str
    ) -> None:
        if err:
            self.status_lbl.setText(f"⚠️ 同步收藏夹出错: {err}")
        self._update_account_ui(user, boards)

    def _update_account_ui(self, user: UserProfile, boards: list[BoardItem]) -> None:
        self._current_user = user
        if user.is_logged_in:
            display = user.full_name or user.username or "已登录"
            self.account_lbl.setText(f"✦ {display}")
            self.btn_login.setText("切换账号")
            self.btn_logout.setVisible(True)
            self.boards_info_lbl.setText(f"💖 {display} 的收藏夹（共 {len(boards)} 个）")
            self.boards_stack.setCurrentIndex(1)
            self._populate_boards(boards)
            self.status_lbl.setText(f"✨ 欢迎回来 {display}！已同步 {len(boards)} 个收藏夹")
        else:
            self.account_lbl.setText("未登录账号")
            self.btn_login.setText("登录 Pinterest ✦")
            self.btn_logout.setVisible(False)
            self.boards_stack.setCurrentIndex(0)

    def _logout(self) -> None:
        self.cookie_bridge.clear_all()
        self.client.set_cookies([])
        self._update_account_ui(UserProfile(is_logged_in=False), [])
        self.status_lbl.setText("已退出 Pinterest 登录")

    def _populate_boards(self, boards: list[BoardItem]) -> None:
        while self.boards_flow.count():
            item = self.boards_flow.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()
        for b in boards:
            card = BoardCardWidget(b, self.image_cache, self.boards_container)
            card.open_board.connect(self._preview_board)
            card.download_board.connect(self._download_whole_board)
            self.boards_flow.addWidget(card)

    def _preview_board(self, board: BoardItem) -> None:
        self._switch_tab(0)
        self._clear_pins()
        self._current_mode = "board"
        self._current_target = board.name
        self._current_board = board
        self._current_bookmark = None
        self.source_title_lbl.setText(f"💖 收藏夹: {board.name}")
        self.status_lbl.setText(f"✨ 正在加载收藏夹「{board.name}」的图片...")
        self.btn_fetch.setEnabled(False)
        self._fetch_worker = FetchPinsWorker(
            self.client,
            mode="board",
            target=board.name,
            board_id=board.board_id,
            board_url=board.url,
        )
        self._fetch_worker.completed.connect(self._on_pins_fetched)
        self._fetch_worker.start()

    def _download_whole_board(self, board: BoardItem) -> None:
        self.status_lbl.setText(f"✨ 准备下载收藏夹「{board.name}」...")
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self._board_dl_worker = BoardBatchDownloadWorker(
            self.client,
            board,
            self._download_dir,
            prefer_original=self.chk_original.isChecked(),
        )
        self._board_dl_worker.progress.connect(self._on_download_progress)
        self._board_dl_worker.finished_all.connect(self._on_download_finished)
        self._board_dl_worker.start()

    # --- Fetching & Previewing Pins ---

    def _start_fetch_from_input(self) -> None:
        text = self.url_input.text().strip()
        if not text:
            QMessageBox.information(self, "提示", "请输入 Pinterest 链接或搜索关键词 ✦")
            return
        self._clear_pins()
        self._current_mode = "url"
        self._current_target = text
        self._current_board = None
        self._current_bookmark = None
        self.btn_fetch.setEnabled(False)
        self.status_lbl.setText("✨ 魔法解析中，请稍候...")

        self.client.set_cookies(self.cookie_bridge.export_list())
        self._fetch_worker = FetchPinsWorker(self.client, mode="url", target=text)
        self._fetch_worker.completed.connect(self._on_pins_fetched)
        self._fetch_worker.start()

    def _load_more_pins(self) -> None:
        if not self._current_bookmark:
            return
        self.btn_load_more.setEnabled(False)
        self.status_lbl.setText("✨ 正在加载更多美图...")
        if self._current_mode == "board" and self._current_board:
            self._fetch_worker = FetchPinsWorker(
                self.client,
                mode="board",
                target=self._current_board.name,
                bookmark=self._current_bookmark,
                board_id=self._current_board.board_id,
                board_url=self._current_board.url,
            )
        else:
            self._fetch_worker = FetchPinsWorker(
                self.client,
                mode="url",
                target=self._current_target,
                bookmark=self._current_bookmark,
            )
        self._fetch_worker.completed.connect(self._on_pins_fetched)
        self._fetch_worker.start()

    def _on_pins_fetched(self, res: FetchResult) -> None:
        self.btn_fetch.setEnabled(True)
        if res.needs_login:
            self.gallery_stack.setCurrentIndex(1)
            self.status_lbl.setText("🔒 该链接需要登录 Pinterest 后才能预览")
            return
        if res.use_web_fallback:
            self.status_lbl.setText("✨ 正在使用内置浏览器渲染页面并提取图片...")
            self.web_extractor.extract_url(self._current_target, scroll_rounds=3)
            return
        if res.error:
            self.status_lbl.setText(f"⚠️ {res.error}")
            QMessageBox.warning(self, "解析提示", res.error)
            return

        self._append_pins(res.pins, res.source_title, res.bookmark)

    def _on_web_extracted(self, pins: list[PinItem], title: str, needs_login: bool) -> None:
        self.btn_fetch.setEnabled(True)
        if needs_login:
            self.gallery_stack.setCurrentIndex(1)
            self.status_lbl.setText("🔒 该页面需要登录 Pinterest 账号后才能访问")
            return
        if not pins:
            self.status_lbl.setText("⚠️ 未在页面中发现可下载的图片，请确认已登录或链接有效")
            return
        self._append_pins(pins, title, None)

    def _on_web_failed(self, err: str) -> None:
        self.btn_fetch.setEnabled(True)
        self.status_lbl.setText(f"⚠️ {err}")

    def _clear_pins(self) -> None:
        while self.pins_flow.count():
            item = self.pins_flow.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()
        self._pin_cards.clear()
        self._loaded_pin_ids.clear()
        self._update_selected_count()

    def _append_pins(
        self, pins: list[PinItem], source_title: str, bookmark: str | None
    ) -> None:
        added = 0
        for p in pins:
            if p.pin_id in self._loaded_pin_ids:
                continue
            self._loaded_pin_ids.add(p.pin_id)
            card = PinCardWidget(p, self.image_cache, self.pins_container)
            card.selection_changed.connect(lambda _: self._update_selected_count())
            card.preview_requested.connect(self._open_single_preview)
            self.pins_flow.addWidget(card)
            self._pin_cards.append(card)
            added += 1

        if source_title:
            self.source_title_lbl.setText(f"🖼️ {source_title}（共 {len(self._pin_cards)} 张）")
        self._current_bookmark = bookmark
        self.btn_load_more.setEnabled(bool(bookmark))

        if self._pin_cards:
            self.gallery_stack.setCurrentIndex(2)
        else:
            self.gallery_stack.setCurrentIndex(0)

        self._update_selected_count()
        self.status_lbl.setText(
            f"✨ 解析完成！本次新增 {added} 张图片，共 {len(self._pin_cards)} 张可勾选下载"
        )

    def _open_single_preview(self, pin: PinItem) -> None:
        dlg = ImagePreviewDialog(pin, self.image_cache, self)
        dlg.download_single.connect(lambda p: self._download_pins_list([p]))
        dlg.exec()

    def _set_all_selected(self, selected: bool) -> None:
        for c in self._pin_cards:
            c.set_selected(selected)
        self._update_selected_count()

    def _invert_selection(self) -> None:
        for c in self._pin_cards:
            c.set_selected(not c.is_selected())
        self._update_selected_count()

    def _update_selected_count(self) -> None:
        count = sum(1 for c in self._pin_cards if c.is_selected())
        self.btn_download.setText(f"下载选中 ({count}) ✦")
        self.btn_download.setEnabled(count > 0)

    def _download_selected(self) -> None:
        selected = [c.pin for c in self._pin_cards if c.is_selected()]
        if not selected:
            return
        self._download_pins_list(selected)

    def _download_pins_list(self, pins: list[PinItem]) -> None:
        self.btn_download.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setMaximum(len(pins))
        self.progress_bar.setValue(0)
        self.status_lbl.setText(f"✨ 开始下载 {len(pins)} 张图片...")

        self._dl_worker = DownloadPinsWorker(
            self.client,
            pins,
            self._download_dir,
            prefer_original=self.chk_original.isChecked(),
        )
        self._dl_worker.progress.connect(self._on_download_progress)
        self._dl_worker.finished_all.connect(self._on_download_finished)
        self._dl_worker.start()

    def _on_download_progress(self, done: int, total: int, msg: str) -> None:
        self.progress_bar.setMaximum(max(total, 1))
        self.progress_bar.setValue(done)
        self.status_lbl.setText(f"✨ {msg}")

    def _on_download_finished(self, ok_count: int, fail_count: int, save_dir: str) -> None:
        self.progress_bar.setVisible(False)
        self._update_selected_count()
        msg = f"🎉 下载完成！成功 {ok_count} 张"
        if fail_count:
            msg += f"，失败 {fail_count} 张"
        self.status_lbl.setText(msg)
        QMessageBox.information(
            self,
            "下载完成 ✦",
            f"{msg}\n\n保存位置：\n{save_dir}",
        )
