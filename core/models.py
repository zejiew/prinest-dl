from dataclasses import dataclass, field


@dataclass
class PinItem:
    pin_id: str
    title: str
    thumb_url: str
    preview_url: str
    original_url: str
    width: int = 0
    height: int = 0
    board_name: str = ""
    pin_url: str = ""

    @property
    def resolution_text(self) -> str:
        if self.width > 0 and self.height > 0:
            return f"{self.width}×{self.height}"
        return "高清"


@dataclass
class BoardItem:
    board_id: str
    name: str
    url: str
    pin_count: int = 0
    cover_url: str = ""
    privacy: str = "public"
    description: str = ""


@dataclass
class UserProfile:
    username: str = ""
    full_name: str = ""
    avatar_url: str = ""
    is_logged_in: bool = False


@dataclass
class FetchResult:
    pins: list[PinItem] = field(default_factory=list)
    bookmark: str | None = None
    source_title: str = ""
    needs_login: bool = False
    use_web_fallback: bool = False
    error: str = ""
