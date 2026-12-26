"""Configuration and persistent settings management."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

if getattr(sys, "frozen", False):
    BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    APP_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    APP_DIR = BASE_DIR

ASSETS_DIR = BASE_DIR / "assets"
LAYERS_DIR = ASSETS_DIR / "layers"
RIG_CONFIG_PATH = ASSETS_DIR / "rig.json"
_FBX_NEW_ANIME = ASSETS_DIR / "models" / "anime_girl_3d_model" / "tripo_convert_48a421d9-bdbf-4188-816a-b83a6b414f69.fbx"
_FBX_IN_ASSETS = ASSETS_DIR / "models" / "Roxy_Rigged2.fbx"
_FBX_IN_MODEL = BASE_DIR / "model-scrap-v2" / "Roxy_Rigged2.fbx"
MODEL_3D_PATH = (
    _FBX_NEW_ANIME
    if _FBX_NEW_ANIME.exists()
    else (_FBX_IN_MODEL if _FBX_IN_MODEL.exists() else _FBX_IN_ASSETS)
)
SETTINGS_PATH = APP_DIR / "settings.json"


@dataclass(frozen=True)
class MenuItemSpec:
    """Descriptor for a customizable section/action in Roxy's context & tray menu."""

    id: str
    label: str
    description: str
    category: str


MENU_CUSTOM_ITEMS: tuple[MenuItemSpec, ...] = (
    MenuItemSpec("character_mode", "Модель 2D / 3D", "Переключение между 2D-артом и 3D-моделью", "Персонаж"),
    MenuItemSpec("camera_3d", "3D-ракурс", "Сброс угла, авто-вращение и кости", "Персонаж"),
    MenuItemSpec("animations", "Анимации", "Действия, VRMA пак и постоянный танец", "Персонаж"),
    MenuItemSpec("mood", "Настроение", "Авто, спокойная, радостная, подмигивает, сонная", "Персонаж"),
    MenuItemSpec("music", "Реакция на музыку", "Ритм и чувствительность к звуку ПК", "Функции и вид"),
    MenuItemSpec("timer", "Таймер", "5 / 25 / 45 мин и свой таймер", "Функции и вид"),
    MenuItemSpec("notes", "Быстрые заметки", "Открыть блокнот со списком дел", "Функции и вид"),
    MenuItemSpec("size", "Размер", "Масштаб персонажа (34% – 76%)", "Функции и вид"),
    MenuItemSpec("behavior", "Поведение", "Курсор, облачка, сон, поверх окон, клик-сквозь", "Окно и экран"),
    MenuItemSpec("reset_pos", "Вернуть в угол", "Сбросить позицию в правый нижний угол", "Окно и экран"),
    MenuItemSpec("hide_to_tray", "Скрыть в трей", "Свернуть или показать персонажа на экране", "Окно и экран"),
)

MENU_CUSTOM_BY_ID: dict[str, MenuItemSpec] = {item.id: item for item in MENU_CUSTOM_ITEMS}

DEFAULT_MENU_ITEM_IDS: list[str] = [item.id for item in MENU_CUSTOM_ITEMS]


def normalize_menu_items(raw_items: object) -> list[str]:
    """Filter and deduplicate persisted menu item IDs while preserving order."""
    if not isinstance(raw_items, list):
        return list(DEFAULT_MENU_ITEM_IDS)
    seen: set[str] = set()
    cleaned: list[str] = []
    for entry in raw_items:
        if isinstance(entry, str) and entry in MENU_CUSTOM_BY_ID and entry not in seen:
            seen.add(entry)
            cleaned.append(entry)
    return cleaned


@dataclass
class CompanionSettings:
    """User preferences persisted across restarts."""

    character_mode: str = "2d"  # "2d" | "3d"
    model_yaw_deg: float = -10.5
    scale: float = 0.0  # 0.0 means auto-pick based on screen height on first run
    pos_x: int | None = None
    pos_y: int | None = None
    always_on_top: bool = True
    click_through: bool = False
    lock_position: bool = False
    track_cursor: bool = True
    enable_bubbles: bool = True
    enable_idle_sleep: bool = True
    idle_sleep_seconds: int = 180
    enable_sounds: bool = True
    enable_music_reaction: bool = True
    music_style: str = "auto"  # "auto" | "nod" | "dance"
    music_sensitivity: float = 1.0
    forced_mood: str = "auto"
    notes: str = ""
    menu_items: list[str] = field(default_factory=lambda: list(DEFAULT_MENU_ITEM_IDS))


def load_settings() -> CompanionSettings:
    """Load persisted settings or fall back to defaults."""
    if not SETTINGS_PATH.exists():
        return CompanionSettings()
    try:
        raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        valid_fields = {f for f in CompanionSettings.__dataclass_fields__}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        if "menu_items" in filtered:
            filtered["menu_items"] = normalize_menu_items(filtered["menu_items"])
        return CompanionSettings(**filtered)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return CompanionSettings()


def save_settings(settings: CompanionSettings) -> None:
    """Persist settings safely to disk."""
    try:
        SETTINGS_PATH.write_text(
            json.dumps(asdict(settings), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass
