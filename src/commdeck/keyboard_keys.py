"""Translate configured key names into Windows virtual keys.

Liftoff and action injection share the same key-name translation, including
ABNT2 punctuation. These are Windows protocol codes, not configured actions.
Action chords contain up to five keys: optional Ctrl/Alt/Shift modifiers then
one primary key. System launch, sleep, and Windows keys are excluded from
injection. No keyboard state is observed, recorded, or persisted here.
"""

from __future__ import annotations

from collections.abc import Sequence

_MAX_LIFTOFF_KEYS = 5
_NAMED_VIRTUAL_KEYS = {
    "BACKSPACE": 0x08,
    "TAB": 0x09,
    "CLEAR": 0x0C,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "SHIFT": 0x10,
    "CTRL": 0x11,
    "CONTROL": 0x11,
    "ALT": 0x12,
    "PAUSE": 0x13,
    "CAPS LOCK": 0x14,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "PAGE UP": 0x21,
    "PAGE DOWN": 0x22,
    "END": 0x23,
    "HOME": 0x24,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    "PRINT SCREEN": 0x2C,
    "PRTSC": 0x2C,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HELP": 0x2F,
    "WIN": 0x5B,
    "WINDOWS": 0x5B,
    "LEFT WIN": 0x5B,
    "LEFT WINDOWS": 0x5B,
    "RIGHT WIN": 0x5C,
    "RIGHT WINDOWS": 0x5C,
    "APPLICATIONS": 0x5D,
    "MENU": 0x5D,
    "SLEEP": 0x5F,
    **{f"NUMPAD {number}": 0x60 + number for number in range(10)},
    **{f"NUMPAD{number}": 0x60 + number for number in range(10)},
    "NUMPAD MULTIPLY": 0x6A,
    "NUMPAD ADD": 0x6B,
    "NUMPAD SEPARATOR": 0x6C,
    "NUMPAD SUBTRACT": 0x6D,
    "NUMPAD DECIMAL": 0x6E,
    "NUMPAD DIVIDE": 0x6F,
    "NUM LOCK": 0x90,
    "SCROLL LOCK": 0x91,
    "LEFT SHIFT": 0xA0,
    "RIGHT SHIFT": 0xA1,
    "LEFT CTRL": 0xA2,
    "RIGHT CTRL": 0xA3,
    "LEFT ALT": 0xA4,
    "RIGHT ALT": 0xA5,
    "BROWSER BACK": 0xA6,
    "BROWSER FORWARD": 0xA7,
    "BROWSER REFRESH": 0xA8,
    "BROWSER STOP": 0xA9,
    "BROWSER SEARCH": 0xAA,
    "BROWSER FAVORITES": 0xAB,
    "BROWSER HOME": 0xAC,
    "VOLUME MUTE": 0xAD,
    "VOLUME DOWN": 0xAE,
    "VOLUME UP": 0xAF,
    "MEDIA NEXT": 0xB0,
    "MEDIA PREVIOUS": 0xB1,
    "MEDIA STOP": 0xB2,
    "MEDIA PLAY PAUSE": 0xB3,
    "LAUNCH MAIL": 0xB4,
    "LAUNCH MEDIA": 0xB5,
    "LAUNCH APP 1": 0xB6,
    "LAUNCH APP 2": 0xB7,
}

_ABNT2_CHARACTER_CHORDS = {
    "!": (0x10, ord("1")),
    '"': (0x10, 0xC0),
    "#": (0x10, ord("3")),
    "$": (0x10, ord("4")),
    "%": (0x10, ord("5")),
    "&": (0x10, ord("7")),
    "'": (0xC0,),
    "(": (0x10, ord("9")),
    ")": (0x10, ord("0")),
    "*": (0x10, ord("8")),
    "+": (0x10, 0xBB),
    ",": (0xBC,),
    "-": (0xBD,),
    ".": (0xBE,),
    "/": (0xC1,),
    ":": (0x10, 0xBF),
    ";": (0xBF,),
    "<": (0x10, 0xBC),
    "=": (0xBB,),
    ">": (0x10, 0xBE),
    "?": (0x10, 0xC1),
    "@": (0x10, ord("2")),
    "[": (0xDD,),
    "\\": (0xE2,),
    "]": (0xDC,),
    "^": (0x10, 0xDE),
    "_": (0x10, 0xBD),
    "`": (0x10, 0xDB),
    "{": (0x10, 0xDD),
    "|": (0x10, 0xE2),
    "}": (0x10, 0xDC),
    "~": (0xDE,),
    "´": (0xDB,),
    "¨": (0x10, ord("6")),
    "Ç": (0xBA,),
}

_PUNCTUATION_NAMES = {
    "SEMICOLON": 0xBF,
    "EQUALS": 0xBB,
    "PLUS": 0xBB,
    "COMMA": 0xBC,
    "MINUS": 0xBD,
    "PERIOD": 0xBE,
    "SLASH": 0xC1,
    "BACKTICK": 0xDB,
    "LEFT BRACKET": 0xDD,
    "BACKSLASH": 0xE2,
    "RIGHT BRACKET": 0xDC,
    "APOSTROPHE": 0xC0,
    "OEM 102": 0xE2,
    "ABNT C1": 0xC1,
    "ABNT C2": 0xC2,
}


def _normalize_key_name(key: str) -> str:
    stripped = key.strip()
    if stripped in _ABNT2_CHARACTER_CHORDS:
        return stripped
    return " ".join(stripped.upper().replace("_", " ").split())


def virtual_key_for_shortcut(shortcut: str) -> int | None:
    """Return a Windows virtual-key code for one configured physical key."""

    normalized = _normalize_key_name(shortcut)
    character_chord = _ABNT2_CHARACTER_CHORDS.get(normalized)
    if character_chord is not None:
        return character_chord[-1]
    if len(normalized) == 1 and normalized.isascii() and normalized.isalnum():
        return ord(normalized)
    if normalized.startswith("F") and normalized[1:].isdigit():
        function_number = int(normalized[1:])
        if 1 <= function_number <= 24:
            return 0x6F + function_number
    return (
        _NAMED_VIRTUAL_KEYS.get(normalized)
        or _PUNCTUATION_NAMES.get(normalized)
    )


def virtual_keys_for_shortcut(shortcut: str) -> tuple[int, ...] | None:
    """Return the unique virtual keys in one bounded Liftoff key chord."""

    parts = [shortcut] if shortcut.strip() == "+" else shortcut.split("+")
    if not 1 <= len(parts) <= _MAX_LIFTOFF_KEYS:
        return None
    virtual_keys: list[int] = []
    primary_keys: set[int] = set()
    for part in parts:
        normalized = _normalize_key_name(part)
        character_chord = _ABNT2_CHARACTER_CHORDS.get(normalized)
        if character_chord is None:
            virtual_key = virtual_key_for_shortcut(part)
            if virtual_key is None:
                return None
            character_chord = (virtual_key,)
        primary_key = character_chord[-1]
        if primary_key in primary_keys:
            return None
        primary_keys.add(primary_key)
        for virtual_key in character_chord:
            if virtual_key not in virtual_keys:
                virtual_keys.append(virtual_key)
    if len(virtual_keys) > _MAX_LIFTOFF_KEYS:
        return None
    return tuple(virtual_keys)


def virtual_keys_for_action(keys: Sequence[str]) -> tuple[int, ...] | None:
    """Resolve a bounded action chord using the shared Windows key mapping."""

    if not 1 <= len(keys) <= 5:
        return None
    result: list[int] = []
    for index, key in enumerate(keys):
        normalized = _normalize_key_name(key)
        codes = _ABNT2_CHARACTER_CHORDS.get(normalized)
        if codes is None:
            code = virtual_key_for_shortcut(key)
            if code is None:
                return None
            codes = (code,)
        for code in codes:
            if code in {0x5B, 0x5C, 0x5D, 0x5F} or 0xB4 <= code <= 0xB7:
                return None
            modifier = code in {
                0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5,
            }
            if index < len(keys) - 1 and not modifier:
                return None
            if index == len(keys) - 1 and code == codes[-1] and modifier:
                return None
            if code in result:
                # An implicit Shift for punctuation may already be explicit.
                if len(codes) > 1 and modifier:
                    continue
                return None
            result.append(code)
    if len(result) > 5:
        return None
    return tuple(result)
