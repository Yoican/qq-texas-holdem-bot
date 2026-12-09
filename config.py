import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _parse_groups(raw: str) -> set[int]:
    groups: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            groups.add(int(part))
    return groups


def _parse_bool(raw: str, default: bool = True) -> bool:
    val = raw.strip().lower()
    if not val:
        return default
    return val in ("1", "true", "yes", "on")


@dataclass
class Settings:
    onebot_ws_url: str
    onebot_ws_token: str
    allowed_groups: set[int]
    auto_accept_friend: bool
    starting_chips: int
    hands_per_blind_level: int
    action_timeout_seconds: int
    action_warn_seconds: int
    runout_delay_seconds: float
    assets_dir: Path
    data_dir: Path
    stats_db_path: Path


def load_settings() -> Settings:
    data_dir = BASE_DIR / "data"
    return Settings(
        onebot_ws_url=os.getenv("ONEBOT_WS_URL", "ws://127.0.0.1:3001").strip(),
        onebot_ws_token=os.getenv("ONEBOT_WS_TOKEN", "").strip(),
        allowed_groups=_parse_groups(os.getenv("ALLOWED_GROUPS", "")),
        auto_accept_friend=_parse_bool(os.getenv("AUTO_ACCEPT_FRIEND", "true"), True),
        starting_chips=max(500, int(os.getenv("STARTING_CHIPS", "10000"))),
        hands_per_blind_level=max(1, int(os.getenv("HANDS_PER_BLIND_LEVEL", "3"))),
        action_timeout_seconds=max(15, int(os.getenv("ACTION_TIMEOUT_SECONDS", "60"))),
        action_warn_seconds=max(5, int(os.getenv("ACTION_WARN_SECONDS", "15"))),
        runout_delay_seconds=max(0.5, float(os.getenv("RUNOUT_DELAY_SECONDS", "2.5"))),
        assets_dir=BASE_DIR / "assets",
        data_dir=data_dir,
        stats_db_path=data_dir / "poker_stats.db",
    )
