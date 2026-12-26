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
class QuickAccessItem:
    """Descriptor for an action/toggle available on the floating quick-access panel."""

    id: str
    icon: str
    label: str
    description: str
    category: str
    checkable: bool = False


QUICK_ACCESS_ITEMS: tuple[QuickAccessItem, ...] = (
    QuickAccessItem("wave", "👋", "Помахать рукой", "Разовое приветствие", "Анимации"),
    QuickAccessItem("cheer", "✨", "Подбодрить", "Анимация «Ура!» со звёздочками", "Анимации"),
    QuickAccessItem("jump", "⭐", "Подпрыгнуть", "Весёлый прыжок с сердечками", "Анимации"),
    QuickAccessItem("twirl", "🌀", "Покружиться 360°", "Полный оборот вокруг себя", "Анимации"),
    QuickAccessItem("dance_loop", "💃", "Постоянный танец", "Вкл/выкл бесконечный танец", "Анимации", checkable=True),
    QuickAccessItem("vrma_peace", "✌", "Знак мира (VRMA)", "Поза из VRMA пака", "Анимации"),
    QuickAccessItem("notes", "📝", "Быстрые заметки", "Открыть блокнот со списком дел", "Инструменты"),
    QuickAccessItem("timer_custom", "⏱", "Свой таймер", "Напоминание на нужное время", "Инструменты"),
    QuickAccessItem("timer_25", "🍅", "Pomodoro (25 мин)", "Быстрый запуск 25-минутного таймера", "Инструменты"),
    QuickAccessItem("music", "🎵", "Реакция на музыку", "Вкл/выкл реакцию на звук ПК", "Инструменты", checkable=True),
    QuickAccessItem("mood_cycle", "😊", "Сменить настроение", "Переключать Авто / Радость / Подмиг. / Сон", "Поведение и вид"),
    QuickAccessItem("bubbles", "💬", "Облачка с фразами", "Вкл/выкл реплики персонажа", "Поведение и вид", checkable=True),
    QuickAccessItem("track_cursor", "👀", "Следить за курсором", "Вкл/выкл движение глаз за мышкой", "Поведение и вид", checkable=True),
    QuickAccessItem("always_on_top", "📌", "Поверх всех окон", "Держать Roxy поверх других окон", "Поведение и вид", checkable=True),
    QuickAccessItem("lock_position", "🔒", "Закрепить позицию", "Запретить случайное перетаскивание", "Поведение и вид", checkable=True),
    QuickAccessItem("mode_switch", "🎭", "Переключить 2D / 3D", "Сменить 2D-арт на 3D-модель и обратно", "Поведение и вид"),
    QuickAccessItem("auto_spin_3d", "🔄", "Авто-вращение 3D", "Плавный поворот 3D-модели 360°", "Поведение и вид", checkable=True),
    QuickAccessItem("reset_pos", "📍", "Вернуть в угол экрана", "Сбросить позицию в правый нижний угол", "Поведение и вид"),
    QuickAccessItem("hide_to_tray", "🔽", "Скрыть в трей", "Свернуть персонажа в системный трей", "Поведение и вид"),
)

QUICK_ACCESS_BY_ID: dict[str, QuickAccessItem] = {item.id: item for item in QUICK_ACCESS_ITEMS}

DEFAULT_QUICK_ACCESS_IDS: list[str] = [
    "wave",
    "dance_loop",
    "notes",
    "timer_custom",
    "music",
]


def normalize_quick_access_items(raw_items: object) -> list[str]:
    """Filter and deduplicate persisted quick-access item IDs while preserving order."""
    if not isinstance(raw_items, list):
        return list(DEFAULT_QUICK_ACCESS_IDS)
    seen: set[str] = set()
    cleaned: list[str] = []
    for entry in raw_items:
        if isinstance(entry, str) and entry in QUICK_ACCESS_BY_ID and entry not in seen:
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
    show_quick_panel: bool = True
    quick_access_items: list[str] = field(default_factory=lambda: list(DEFAULT_QUICK_ACCESS_IDS))


def load_settings() -> CompanionSettings:
    """Load persisted settings or fall back to defaults."""
    if not SETTINGS_PATH.exists():
        return CompanionSettings()
    try:
        raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        valid_fields = {f for f in CompanionSettings.__dataclass_fields__}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        if "quick_access_items" in filtered:
            filtered["quick_access_items"] = normalize_quick_access_items(filtered["quick_access_items"])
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
