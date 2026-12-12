"""100% Procedural Pillow deck, card, table, sideshow, showdown & career image engine.

Zero external card PNG packs required. Uses 2x supersampling + LANCZOS downsampling
for crisp vector-like suits, pips, royal crests, and casino felt tables, encoding
final Telegram uploads as lightweight RGB JPEGs in io.BytesIO.
"""

from __future__ import annotations

import asyncio
import io
import math
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Sequence

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from game_engine.cards import Card, RANK_LABELS
from game_engine.hand_evaluator import EvaluatedHand, Variation, evaluate_hand, is_wild_card
from game_engine.table_engine import Seat, ShowdownResult, TableState

# Thread pool bounded to 2 workers for low-RAM Render 512MB safety
_RENDER_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pillow-render")

# Bounded caches
_CARD_SPRITE_CACHE: OrderedDict[tuple[str, bool], Image.Image] = OrderedDict()
_MAX_CARD_CACHE = 54

_FONT_CACHE: dict[tuple[bool, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
_TABLE_BG_CACHE: dict[bool, Image.Image] = {}
_TABLE_BG_PATH = Path(__file__).resolve().parent.parent / "assets" / "table_bg.jpg"
_TABLE_BG_XMAS_PATH = Path(__file__).resolve().parent.parent / "assets" / "table_bg_christmas.jpg"
_ELEMENTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "elements"
_ELEMENT_CACHE: dict[tuple[str, int], Image.Image] = {}
_LAST_RENDER_TS = 0.0

CARD_W, CARD_H = 160, 232
SUPERSAMPLE = 2


def _find_font_path(bold: bool = False) -> str | None:
    candidates = (
        [
            "assets/fonts/Inter-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
        if bold
        else [
            "assets/fonts/Inter-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    )
    for p in candidates:
        if Path(p).exists():
            return p
    return None


def get_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    key = (bold, size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    path = _find_font_path(bold=bold)
    if path:
        try:
            font = ImageFont.truetype(path, size=size)
            _FONT_CACHE[key] = font
            return font
        except Exception:
            pass
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def clear_idle_render_caches(max_idle_seconds: float = 45.0) -> int:
    """Free font, table background, and card sprite caches if idle longer than max_idle_seconds."""
    global _LAST_RENDER_TS
    if _LAST_RENDER_TS == 0.0 or (time.monotonic() - _LAST_RENDER_TS) < max_idle_seconds:
        return 0
    cleared = len(_CARD_SPRITE_CACHE) + len(_FONT_CACHE) + len(_ELEMENT_CACHE) + len(_TABLE_BG_CACHE)
    _CARD_SPRITE_CACHE.clear()
    _FONT_CACHE.clear()
    _ELEMENT_CACHE.clear()
    _TABLE_BG_CACHE.clear()
    return cleared


def _get_element_sprite(name: str, max_dim: int) -> Image.Image | None:
    key = (name, max_dim)
    if key in _ELEMENT_CACHE:
        return _ELEMENT_CACHE[key]
    path = _ELEMENTS_DIR / f"{name}.png"
    if not path.exists():
        return None
    try:
        sp = Image.open(path).convert("RGBA")
        sp.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        _ELEMENT_CACHE[key] = sp
        return sp
    except Exception:
        return None


def _clean_name(display_name: str, username: str = "", user_id: int = 0) -> str:
    """Strip unsupported emojis/symbols so TTF fonts never render tofu or blank names."""
    cleaned = "".join(ch for ch in (display_name or "") if 32 <= ord(ch) < 0x2600).strip()
    if not cleaned and username:
        cleaned = f"@{username.lstrip('@')}"
    if not cleaned:
        cleaned = f"Player {abs(user_id) % 1000}" if user_id else "Player"
    return cleaned


def _fit_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: int,
    start_size: int,
    min_size: int = 14,
    bold: bool = True,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size = start_size
    while size > min_size:
        f = get_font(size, bold=bold)
        if draw.textlength(text, font=f) <= max_width:
            return f
        size -= 2
    return get_font(min_size, bold=bold)


def _touch_render() -> None:
    global _LAST_RENDER_TS
    _LAST_RENDER_TS = time.monotonic()


def _suit_color(suit: str) -> str:
    return "#DC2626" if suit in ("H", "D") else "#111827"


def _draw_suit(draw: ImageDraw.ImageDraw, suit: str, cx: float, cy: float, size: float, color: str) -> None:
    """Draw crisp vector suit shapes using Pillow polygons, ellipses, and arcs."""
    r = size / 2.0
    if suit == "D":
        pts = [(cx, cy - r), (cx + r * 0.78, cy), (cx, cy + r), (cx - r * 0.78, cy)]
        draw.polygon(pts, fill=color)
    elif suit == "H":
        # Two top lobes + bottom triangle
        lobe_r = r * 0.48
        lx = cx - lobe_r * 0.85
        rx = cx + lobe_r * 0.85
        ty = cy - r * 0.25
        draw.ellipse((lx - lobe_r, ty - lobe_r, lx + lobe_r, ty + lobe_r), fill=color)
        draw.ellipse((rx - lobe_r, ty - lobe_r, rx + lobe_r, ty + lobe_r), fill=color)
        pts = [(cx - r * 0.92, ty + lobe_r * 0.22), (cx + r * 0.92, ty + lobe_r * 0.22), (cx, cy + r * 0.95)]
        draw.polygon(pts, fill=color)
    elif suit == "S":
        # Inverted heart + stem
        lobe_r = r * 0.42
        by = cy + r * 0.16
        lx = cx - lobe_r * 0.82
        rx = cx + lobe_r * 0.82
        draw.ellipse((lx - lobe_r, by - lobe_r, lx + lobe_r, by + lobe_r), fill=color)
        draw.ellipse((rx - lobe_r, by - lobe_r, rx + lobe_r, by + lobe_r), fill=color)
        pts = [(cx, cy - r * 0.96), (cx - r * 0.90, by + lobe_r * 0.05), (cx + r * 0.90, by + lobe_r * 0.05)]
        draw.polygon(pts, fill=color)
        stem = [(cx - r * 0.14, by), (cx + r * 0.14, by), (cx + r * 0.28, cy + r * 0.95), (cx - r * 0.28, cy + r * 0.95)]
        draw.polygon(stem, fill=color)
    elif suit == "C":
        # Three trefoil lobes + stem
        cr = r * 0.40
        draw.ellipse((cx - cr, cy - r * 0.88, cx + cr, cy - r * 0.88 + 2 * cr), fill=color)
        draw.ellipse((cx - r * 0.85, cy - cr * 0.15, cx - r * 0.85 + 2 * cr, cy + cr * 1.85), fill=color)
        draw.ellipse((cx + r * 0.85 - 2 * cr, cy - cr * 0.15, cx + r * 0.85, cy + cr * 1.85), fill=color)
        draw.ellipse((cx - cr * 0.4, cy - cr * 0.2, cx + cr * 0.4, cy + cr * 0.6), fill=color)
        stem = [(cx - r * 0.12, cy + r * 0.2), (cx + r * 0.12, cy + r * 0.2), (cx + r * 0.26, cy + r * 0.96), (cx - r * 0.26, cy + r * 0.96)]
        draw.polygon(stem, fill=color)


# Normalized pip coordinates (x in 0..1, y in 0..1) inside the card pip area
_PIP_LAYOUTS: dict[int, list[tuple[float, float, bool]]] = {
    2: [(0.5, 0.22, False), (0.5, 0.78, True)],
    3: [(0.5, 0.20, False), (0.5, 0.50, False), (0.5, 0.80, True)],
    4: [(0.30, 0.22, False), (0.70, 0.22, False), (0.30, 0.78, True), (0.70, 0.78, True)],
    5: [(0.30, 0.22, False), (0.70, 0.22, False), (0.50, 0.50, False), (0.30, 0.78, True), (0.70, 0.78, True)],
    6: [(0.30, 0.20, False), (0.70, 0.20, False), (0.30, 0.50, False), (0.70, 0.50, False), (0.30, 0.80, True), (0.70, 0.80, True)],
    7: [(0.30, 0.20, False), (0.70, 0.20, False), (0.50, 0.35, False), (0.30, 0.50, False), (0.70, 0.50, False), (0.30, 0.80, True), (0.70, 0.80, True)],
    8: [(0.30, 0.20, False), (0.70, 0.20, False), (0.50, 0.35, False), (0.30, 0.50, False), (0.70, 0.50, False), (0.50, 0.65, True), (0.30, 0.80, True), (0.70, 0.80, True)],
    9: [(0.30, 0.18, False), (0.70, 0.18, False), (0.30, 0.39, False), (0.70, 0.39, False), (0.50, 0.50, False), (0.30, 0.61, True), (0.70, 0.61, True), (0.30, 0.82, True), (0.70, 0.82, True)],
    10: [(0.30, 0.18, False), (0.70, 0.18, False), (0.50, 0.29, False), (0.30, 0.39, False), (0.70, 0.39, False), (0.30, 0.61, True), (0.70, 0.61, True), (0.50, 0.71, True), (0.30, 0.82, True), (0.70, 0.82, True)],
}


def _build_card_back_sprite() -> Image.Image:
    s = SUPERSAMPLE
    w, h = CARD_W * s, CARD_H * s
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer ivory margin + deep navy card back
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=16 * s, fill="#FAF8F2", outline="#D4AF37", width=2 * s)
    pad = 10 * s
    draw.rounded_rectangle((pad, pad, w - pad - 1, h - pad - 1), radius=10 * s, fill="#0F172A", outline="#D4AF37", width=2 * s)

    # Diamond lattice pattern
    step = 18 * s
    for y in range(pad + 8 * s, h - pad - 8 * s, step):
        for x in range(pad + 8 * s, w - pad - 8 * s, step):
            d = 5 * s
            draw.polygon([(x, y - d), (x + d, y), (x, y + d), (x - d, y)], outline="#1E293B")

    # Inner gold filigree frame
    ipad = 18 * s
    draw.rounded_rectangle((ipad, ipad, w - ipad - 1, h - ipad - 1), radius=6 * s, outline="#D4AF37", width=1 * s)

    # Center medallion
    cx, cy = w // 2, h // 2
    mr = 34 * s
    draw.ellipse((cx - mr, cy - mr, cx + mr, cy + mr), fill="#1E1B4B", outline="#D4AF37", width=2 * s)
    font = get_font(22 * s, bold=True)
    draw.text((cx, cy), "TP", fill="#FDE68A", font=font, anchor="mm")

    return img.resize((CARD_W, CARD_H), Image.Resampling.LANCZOS)


def _build_card_front_sprite(card: Card, wild: bool = False) -> Image.Image:
    s = SUPERSAMPLE
    w, h = CARD_W * s, CARD_H * s
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    border_col = "#F59E0B" if wild else "#E2DCCB"
    border_w = 4 * s if wild else 2 * s
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=16 * s, fill="#FAF8F2", outline=border_col, width=border_w)

    color = _suit_color(card.suit)
    rank_lbl = card.rank_label
    corner_font = get_font(24 * s if len(rank_lbl) == 1 else 20 * s, bold=True)

    # Top-left corner index
    draw.text((18 * s, 20 * s), rank_lbl, fill=color, font=corner_font, anchor="mm")
    _draw_suit(draw, card.suit, 18 * s, 42 * s, 16 * s, color)

    # Bottom-right inverted corner index
    corner_layer = Image.new("RGBA", (44 * s, 60 * s), (0, 0, 0, 0))
    cd = ImageDraw.Draw(corner_layer)
    cd.text((22 * s, 20 * s), rank_lbl, fill=color, font=corner_font, anchor="mm")
    _draw_suit(cd, card.suit, 22 * s, 42 * s, 16 * s, color)
    corner_rot = corner_layer.rotate(180)
    img.alpha_composite(corner_rot, (w - 44 * s, h - 60 * s))

    # Center Art
    cx, cy = w // 2, h // 2
    if card.rank == 14:
        # Ace: oversized ornate central suit emblem with subtle glow
        glow_col = "#FEF3C7" if wild else ("#FEE2E2" if card.suit in ("H", "D") else "#E5E7EB")
        draw.ellipse((cx - 42 * s, cy - 42 * s, cx + 42 * s, cy + 42 * s), fill=glow_col)
        _draw_suit(draw, card.suit, cx, cy, 68 * s, color)
    elif card.rank in (11, 12, 13):
        # Court card: framed royal inner badge + crown crest + monogram
        box = (32 * s, 42 * s, w - 32 * s, h - 42 * s)
        draw.rounded_rectangle(box, radius=10 * s, fill="#F3EFE4", outline="#D4AF37", width=2 * s)
        # Crown vector
        crown_y = cy - 28 * s
        crown_pts = [
            (cx - 24 * s, crown_y + 14 * s),
            (cx - 28 * s, crown_y - 10 * s),
            (cx - 12 * s, crown_y + 2 * s),
            (cx, crown_y - 16 * s),
            (cx + 12 * s, crown_y + 2 * s),
            (cx + 28 * s, crown_y - 10 * s),
            (cx + 24 * s, crown_y + 14 * s),
        ]
        draw.polygon(crown_pts, fill="#D4AF37", outline="#92400E")
        mono_font = get_font(46 * s, bold=True)
        draw.text((cx, cy + 16 * s), rank_lbl, fill=color, font=mono_font, anchor="mm")
        _draw_suit(draw, card.suit, cx, cy + 52 * s, 20 * s, color)
    else:
        # Pip grid for 2..10
        pip_box_x0, pip_box_y0 = 32 * s, 32 * s
        pip_box_w, pip_box_h = w - 64 * s, h - 64 * s
        for px, py, _inv in _PIP_LAYOUTS[card.rank]:
            _draw_suit(
                draw,
                card.suit,
                pip_box_x0 + px * pip_box_w,
                pip_box_y0 + py * pip_box_h,
                26 * s,
                color,
            )

    if wild:
        pill_font = get_font(12 * s, bold=True)
        draw.rounded_rectangle((w - 68 * s, 8 * s, w - 8 * s, 28 * s), radius=8 * s, fill="#F59E0B")
        draw.text((w - 38 * s, 18 * s), "WILD", fill="#111827", font=pill_font, anchor="mm")

    return img.resize((CARD_W, CARD_H), Image.Resampling.LANCZOS)


def get_card_sprite(card: Card | None, wild: bool = False) -> Image.Image:
    """Return cached 160x232 RGBA sprite for a Card (or card back when card is None)."""
    _touch_render()
    key = ("BACK" if card is None else card.code, bool(wild and card is not None))
    if key in _CARD_SPRITE_CACHE:
        _CARD_SPRITE_CACHE.move_to_end(key)
        return _CARD_SPRITE_CACHE[key]

    sprite = _build_card_back_sprite() if card is None else _build_card_front_sprite(card, wild=wild)
    _CARD_SPRITE_CACHE[key] = sprite
    while len(_CARD_SPRITE_CACHE) > _MAX_CARD_CACHE:
        _CARD_SPRITE_CACHE.popitem(last=False)
    return sprite


def _paste_card_with_shadow(
    canvas: Image.Image,
    sprite: Image.Image,
    center_xy: tuple[int, int],
    angle: float = 0.0,
    scale: float = 1.0,
) -> None:
    if scale != 1.0:
        sprite = sprite.resize((int(sprite.width * scale), int(sprite.height * scale)), Image.Resampling.LANCZOS)
    if angle != 0.0:
        sprite = sprite.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)

    # Soft drop shadow
    alpha = sprite.getchannel("A")
    shadow = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
    shadow_fill = Image.new("RGBA", sprite.size, (0, 0, 0, 110))
    shadow.paste(shadow_fill, (0, 0), mask=alpha)
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6))

    x = center_xy[0] - sprite.width // 2
    y = center_xy[1] - sprite.height // 2
    canvas.alpha_composite(shadow, (x + 4, y + 7))
    canvas.alpha_composite(sprite, (x, y))


def _encode_jpeg(img: Image.Image, quality: int = 88) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=min(quality, 80))
    return buf.getvalue()


def _radial_bg(width: int, height: int, inner_rgb: tuple[int, int, int], outer_rgb: tuple[int, int, int]) -> Image.Image:
    # Fast low-res gradient upscaled smoothly
    gw, gh = 160, 90
    grad = Image.new("RGBA", (gw, gh))
    px = grad.load()
    cx, cy = gw / 2.0, gh / 2.0
    max_d = math.hypot(cx, cy)
    for y in range(gh):
        for x in range(gw):
            t = min(1.0, math.hypot(x - cx, y - cy) / max_d)
            r = int(inner_rgb[0] + (outer_rgb[0] - inner_rgb[0]) * t)
            g = int(inner_rgb[1] + (outer_rgb[1] - inner_rgb[1]) * t)
            b = int(inner_rgb[2] + (outer_rgb[2] - inner_rgb[2]) * t)
            px[x, y] = (r, g, b, 255)
    return grad.resize((width, height), Image.Resampling.BILINEAR)


def _draw_suit_watermarks(canvas: Image.Image) -> None:
    """Draw subtle faint suit emblems across dark backdrops."""
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    suits = ("S", "H", "D", "C")
    w, h = canvas.size
    idx = 0
    for y in range(60, h, 140):
        for x in range(70, w, 160):
            _draw_suit(od, suits[idx % 4], x + ((y // 140) % 2) * 40, y, 28, (255, 255, 255, 10))
            idx += 1
    canvas.alpha_composite(overlay)


# ---------------------------------------------------------------------------
# 1. Private DM Hand Card (800 x 440)
# ---------------------------------------------------------------------------
def render_player_hand_card(
    cards: Sequence[Card],
    variation: Variation = "classic",
    pot: int = 0,
    chaal_cost: int = 0,
    hukam_card: Card | None = None,
    player_name: str = "Player",
    quality: int = 88,
) -> bytes:
    _touch_render()
    w, h = 800, 440
    canvas = _radial_bg(w, h, (20, 35, 62), (11, 18, 32))
    _draw_suit_watermarks(canvas)
    draw = ImageDraw.Draw(canvas)

    hukam_rank = hukam_card.rank if hukam_card else None
    ev = evaluate_hand(cards, variation=variation, hukam_rank=hukam_rank)

    # Header
    title_font = get_font(20, bold=True)
    sub_font = get_font(15, bold=False)
    draw.text((28, 22), f"{_clean_name(player_name)}'s Secret Hand", fill="#F8FAFC", font=title_font)
    draw.rounded_rectangle((w - 170, 18, w - 24, 48), radius=14, fill="#1E293B", outline="#D4AF37", width=1)
    draw.text((w - 97, 33), variation.upper(), fill="#FDE68A", font=get_font(14, bold=True), anchor="mm")

    # 3 fanned cards at -10, 0, +10 degrees
    angles = (10, 0, -10)
    positions = ((265, 195), (400, 182), (535, 195))
    for card, ang, pos in zip(cards, angles, positions):
        wild = is_wild_card(card, variation, hukam_rank)
        sprite = get_card_sprite(card, wild=wild)
        _paste_card_with_shadow(canvas, sprite, pos, angle=ang, scale=0.95)

    # Bottom glassmorphic HUD pill + 5-segment Hand Strength Meter
    draw.rounded_rectangle((28, 336, w - 28, 418), radius=18, fill=(15, 23, 42, 225), outline="#334155", width=2)
    draw.text((50, 358), f"{ev.label}", fill="#38BDF8", font=get_font(22, bold=True))
    draw.text(
        (50, 390),
        f"Pot: {pot:,}   •   Min Chaal: {chaal_cost:,}" + (f"   •   Hukam: {hukam_card.code}" if hukam_card else ""),
        fill="#CBD5E1",
        font=sub_font,
    )

    # 5-segment strength bar on right side of HUD
    cat_val = int(ev.category)  # 1..6
    segs = min(5, max(1, cat_val - (1 if variation == "classic" and cat_val > 1 else 0)))
    if variation == "muflis":
        segs = max(1, 6 - min(5, cat_val))
    seg_colors = ("#EF4444", "#F97316", "#EAB308", "#10B981", "#38BDF8")
    draw.text((w - 190, 352), "STRENGTH", fill="#94A3B8", font=get_font(12, bold=True))
    for si in range(5):
        sx0 = w - 190 + si * 28
        fill_c = seg_colors[segs - 1] if si < segs else "#1E293B"
        draw.rounded_rectangle((sx0, 372, sx0 + 22, 386), radius=4, fill=fill_c)
    return _encode_jpeg(canvas, quality=quality)


# ---------------------------------------------------------------------------
# 2. Live Group Casino Table (1280 x 720) & 4. Showdown Card (1280 x 720)
# ---------------------------------------------------------------------------
def _make_circular_avatar(avatar_bytes: bytes | None, initials: str, size: int = 64) -> Image.Image:
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if avatar_bytes:
        try:
            src = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
            mask = Image.new("L", (size, size), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
            out.paste(src, (0, 0), mask)
            return out
        except Exception:
            pass
    d = ImageDraw.Draw(out)
    d.ellipse((0, 0, size - 1, size - 1), fill="#1E293B", outline="#64748B", width=2)
    abbr = (initials.lstrip("@").strip() or "PL")[:2].upper()
    d.text((size // 2, size // 2), abbr, fill="#F8FAFC", font=get_font(22, bold=True), anchor="mm")
    return out


def _seat_positions_for_count(count: int) -> list[tuple[int, int]]:
    """Return balanced, symmetric (x, y) seat positions around the 900x1200 vertical table."""
    bottom_c = (450, 1075)
    bottom_l = (158, 1005)
    bottom_r = (742, 1005)
    mid_l = (156, 855)
    mid_r = (744, 855)
    upper_l = (158, 600)
    upper_r = (742, 600)
    top_l = (158, 435)

    layouts: dict[int, list[tuple[int, int]]] = {
        1: [bottom_c],
        2: [mid_l, mid_r],
        3: [bottom_c, upper_l, upper_r],
        4: [bottom_l, upper_l, upper_r, bottom_r],
        5: [bottom_c, mid_l, upper_l, upper_r, mid_r],
        6: [bottom_l, mid_l, upper_l, upper_r, mid_r, bottom_r],
        7: [bottom_c, bottom_l, mid_l, upper_l, upper_r, mid_r, bottom_r],
        8: [bottom_c, bottom_l, mid_l, upper_l, top_l, upper_r, mid_r, bottom_r],
    }
    return layouts.get(max(1, min(8, count)), layouts[8])


def _draw_chip_cluster(draw: ImageDraw.ImageDraw, cx: int, cy: int) -> None:
    colors = (("#DC2626", "#FCA5A5"), ("#2563EB", "#93C5FD"), ("#D97706", "#FDE68A"))
    offsets = ((-16, 4), (16, 4), (0, -6))
    for (ox, oy), (fill, rim) in zip(offsets, colors):
        for stack_i in range(3):
            x, y = cx + ox, cy + oy - stack_i * 4
            draw.ellipse((x - 13, y - 9, x + 13, y + 9), fill=fill, outline=rim, width=2)


def _get_table_bg(christmas_theme: bool = True) -> Image.Image | None:
    if christmas_theme in _TABLE_BG_CACHE:
        return _TABLE_BG_CACHE[christmas_theme].copy()
    path = _TABLE_BG_XMAS_PATH if (christmas_theme and _TABLE_BG_XMAS_PATH.exists()) else _TABLE_BG_PATH
    if path.exists():
        try:
            bg = Image.open(path).convert("RGBA")
            if bg.size != (900, 1200):
                bg = bg.resize((900, 1200), Image.Resampling.LANCZOS)
            _TABLE_BG_CACHE[christmas_theme] = bg
            return bg.copy()
        except Exception:
            return None
    return None


def _draw_shadow_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    fill: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    anchor: str = "mm",
) -> None:
    draw.text((xy[0] + 2, xy[1] + 2), text, fill="#000000", font=font, anchor=anchor)
    draw.text(xy, text, fill=fill, font=font, anchor=anchor)


def _draw_winter_snow(canvas: Image.Image) -> None:
    """Subtle festive snow bokeh dots in the upper room backdrop."""
    snow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(snow)
    flakes = (
        (65, 95, 3), (140, 210, 2), (215, 130, 4), (310, 75, 2),
        (590, 90, 3), (685, 175, 4), (760, 110, 2), (835, 230, 3),
        (105, 310, 3), (260, 280, 2), (645, 290, 3), (805, 330, 2),
    )
    for fx, fy, fr in flakes:
        sd.ellipse((fx - fr, fy - fr, fx + fr, fy + fr), fill=(255, 255, 255, 150))
    canvas.alpha_composite(snow.filter(ImageFilter.GaussianBlur(radius=1)))


def _draw_table_base(table: TableState, show_ticker: bool = True, christmas_theme: bool = True) -> Image.Image:
    w, h = 900, 1200
    canvas = _get_table_bg(christmas_theme=christmas_theme)
    if canvas is None:
        canvas = _radial_bg(w, h, (15, 23, 42), (5, 9, 18))
        draw = ImageDraw.Draw(canvas)
        draw.ellipse((70, 380, w - 70, h - 60), fill="#5C2810", outline="#D4AF37", width=6)
        draw.ellipse((98, 408, w - 98, h - 88), fill="#0B4F3A", outline="#92400E", width=4)
        draw.ellipse((128, 438, w - 128, h - 118), fill="#094532", outline="#115E46", width=2)
    else:
        if christmas_theme:
            _draw_winter_snow(canvas)
        draw = ImageDraw.Draw(canvas)

    # Top-left Mode & Boot ribbon (shown during active play, omitted on Showdown)
    if show_ticker:
        mode_lbl = f"{table.config.variation.upper()}  •  BOOT {table.config.boot_amount:,}"
        ribbon_bg = (69, 10, 10, 235) if christmas_theme else (15, 23, 42, 225)
        draw.rounded_rectangle((20, 18, 310, 60), radius=14, fill=ribbon_bg, outline="#FDE68A", width=2)
        draw.text((165, 39), mode_lbl, fill="#FEF3C7", font=get_font(18, bold=True), anchor="mm")

    # Floating 3D Pot (NO box background, NO overlay — floats cleanly over the felt)
    cx, cy = w // 2, 725
    red_stack = _get_element_sprite("chip_red", 60)
    blue_stack = _get_element_sprite("chip_blue", 54)
    vip_stack = _get_element_sprite("chip_vip", 34)
    if red_stack and blue_stack:
        chip_sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(chip_sh).ellipse((cx - 172, cy - 16, cx - 84, cy + 10), fill=(0, 0, 0, 140))
        canvas.alpha_composite(chip_sh.filter(ImageFilter.GaussianBlur(radius=6)))
        draw = ImageDraw.Draw(canvas)
        canvas.alpha_composite(blue_stack, (cx - 170, cy - 62))
        canvas.alpha_composite(red_stack, (cx - 144, cy - 56))
        if vip_stack:
            canvas.alpha_composite(vip_stack, (cx - 122, cy - 32))
    else:
        _draw_chip_cluster(draw, cx - 120, cy - 34)

    _draw_shadow_text(draw, (cx + 28, cy - 34), f"POT: {table.pot:,}", "#FDE68A", get_font(44, bold=True), anchor="mm")
    _draw_shadow_text(
        draw,
        (cx, cy + 12),
        f"Boot: {table.config.boot_amount:,}  •  Chaal: {table.current_stake * 2:,}  •  Rd #{table.round_number}",
        "#FFFFFF",
        get_font(19, bold=True),
        anchor="mm",
    )

    # Floating Pot Limit bar
    if table.config.pot_limit > 0:
        ratio = min(1.0, table.pot / max(1, table.config.pot_limit))
        bx0, by0, bx1, by1 = cx - 135, cy + 34, cx + 135, cy + 48
        draw.rounded_rectangle((bx0, by0, bx1, by1), radius=7, fill=(10, 20, 18, 225), outline="#94A3B8", width=2)
        fill_w = max(10, int((bx1 - bx0) * ratio))
        bar_col = "#EF4444" if ratio >= 0.85 else "#10B981"
        draw.rounded_rectangle((bx0, by0, bx0 + fill_w, by1), radius=7, fill=bar_col)
        _draw_shadow_text(draw, (cx, cy + 68), f"Limit: {table.pot:,} / {table.config.pot_limit:,}", "#F8FAFC", get_font(17, bold=True), anchor="mm")
    else:
        _draw_shadow_text(draw, (cx, cy + 48), f"Mode: {table.config.variation.upper()}  •  No Limit", "#F8FAFC", get_font(18, bold=True), anchor="mm")

    # Hukam Wild Card on the upper felt below dealer's hands
    if table.hukam_card is not None:
        sprite = get_card_sprite(table.hukam_card, wild=True)
        _paste_card_with_shadow(canvas, sprite, (cx, 575), angle=0, scale=0.36)
        h_bg = (69, 10, 10, 235) if christmas_theme else (15, 23, 42, 225)
        draw.rounded_rectangle((cx - 42, 616, cx + 42, 638), radius=8, fill=h_bg, outline="#FDE68A", width=2)
        draw.text((cx, 627), "HUKAM", fill="#FEF3C7", font=get_font(14, bold=True), anchor="mm")

    # BIG Recent Action + Turn Callout in the open lower felt space
    if show_ticker:
        clean_status = "".join(ch for ch in table.last_action_text if 32 <= ord(ch) < 0x2600).strip()
        if clean_status:
            _draw_shadow_text(draw, (cx, 912), clean_status[:48], "#FEF3C7", get_font(28, bold=True), anchor="mm")
        cur = table.current_seat
        if cur is not None:
            rem_s = max(0, int(table.config.turn_timeout_seconds - (time.monotonic() - table.turn_started_at)))
            turn_name = _clean_name(cur.display_name, cur.username, cur.user_id)[:18]
            _draw_shadow_text(draw, (cx, 948), f"Turn: {turn_name} ({rem_s}s)", "#38BDF8", get_font(22, bold=True), anchor="mm")
    return canvas


def _draw_floating_seat_box(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    radius: int,
    bg_col: tuple[int, int, int, int],
    outline_col: str,
    outline_w: int,
    glow_col: tuple[int, int, int, int] | None = None,
) -> ImageDraw.ImageDraw:
    """Draw a 3D floating seat card with blurred drop shadow beneath it."""
    bx0, by0, bx1, by1 = box
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    if glow_col is not None:
        sd.rounded_rectangle((bx0 - 14, by0 - 14, bx1 + 14, by1 + 14), radius=radius + 6, fill=glow_col)
    sd.rounded_rectangle((bx0 + 2, by0 + 12, bx1 + 2, by1 + 14), radius=radius, fill=(0, 0, 0, 145))
    canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(radius=9)))
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(box, radius=radius, fill=bg_col, outline=outline_col, width=outline_w)
    return draw


def render_table_state(
    table: TableState,
    avatars: dict[int, bytes | None] | None = None,
    quality: int = 92,
    christmas_theme: bool = True,
) -> bytes:
    _touch_render()
    canvas = _draw_table_base(table, christmas_theme=christmas_theme)
    draw = ImageDraw.Draw(canvas)
    avatars = avatars or {}
    cur_seat = table.current_seat

    status_colors = {
        "BLIND": ("#F59E0B", "#111827"),
        "SEEN": ("#06B6D4", "#0F172A"),
        "PACKED": ("#475569", "#CBD5E1"),
        "ALL_IN": ("#EF4444", "#FFFFFF"),
    }

    seats_to_draw = table.seats[:8]
    positions = _seat_positions_for_count(len(seats_to_draw))
    pot_cx, pot_cy = 450, 725

    for idx, seat in enumerate(seats_to_draw):
        sx, sy = positions[idx]
        is_turn = cur_seat is not None and cur_seat.user_id == seat.user_id
        is_packed = seat.status == "PACKED"

        box_w, box_h = 294, 140
        bx0, by0, bx1, by1 = sx - box_w // 2, sy - box_h // 2, sx + box_w // 2, sy + box_h // 2
        outline_col = "#38BDF8" if is_turn else ("#64748B" if is_packed else "#FDE68A")

        # Soft blurred shadow halo behind seat (no hard box/overlay)
        halo = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        hd = ImageDraw.Draw(halo)
        hd.rounded_rectangle((bx0, by0 + 6, bx1, by1), radius=48, fill=(5, 10, 18, 120 if is_packed else 190))
        if is_turn:
            hd.ellipse((bx0, by0 + 16, bx0 + 100, by0 + 116), fill=(56, 189, 248, 150))
        canvas.alpha_composite(halo.filter(ImageFilter.GaussianBlur(radius=14)))
        draw = ImageDraw.Draw(canvas)

        # Chips thrown onto the felt between seat and Pot
        if seat.current_round_bet > 0 and not is_packed:
            if sy > 1020:
                fx, fy = 450, 845
            else:
                fx = int(sx + (pot_cx - sx) * 0.42)
                fy = int(sy + (pot_cy - sy) * 0.42)
            felt_chip = _get_element_sprite("chip_vip", 26)
            if felt_chip:
                canvas.alpha_composite(felt_chip, (fx - 13, fy - 13))

        clean = _clean_name(seat.display_name, seat.username, seat.user_id)
        av = _make_circular_avatar(avatars.get(seat.user_id), clean, size=82)
        if is_packed:
            av.putalpha(av.getchannel("A").point(lambda a: int(a * 0.45)))
        canvas.alpha_composite(av, (bx0 + 10, by0 + 28))
        if not is_packed:
            draw.ellipse((bx0 + 10, by0 + 28, bx0 + 92, by0 + 110), outline=outline_col, width=4 if is_turn else 3)

        if seat.is_bot and not is_packed:
            draw.rounded_rectangle((bx0 + 24, by0 + 98, bx0 + 78, by0 + 120), radius=7, fill="#7C3AED")
            draw.text((bx0 + 51, by0 + 109), "BOT", fill="#FFFFFF", font=get_font(14, bold=True), anchor="mm")

        back = get_card_sprite(None)
        if is_packed:
            back = back.copy()
            back.putalpha(back.getchannel("A").point(lambda a: int(a * 0.40)))
        for ci, ang in enumerate((12, 0, -12)):
            _paste_card_with_shadow(canvas, back, (bx1 - 38 + ci * 10, by0 + 40), angle=ang, scale=0.23)

        if is_packed:
            draw.rounded_rectangle((bx0 + 102, by0 + 54, bx0 + 200, by0 + 86), radius=9, fill=(71, 85, 105, 180))
            draw.text((bx0 + 151, by0 + 70), "PACKED", fill="#CBD5E1", font=get_font(15, bold=True), anchor="mm")
            continue

        name = clean[:13]
        name_font = _fit_font(draw, name, max_width=132, start_size=26, min_size=18, bold=True)
        _draw_shadow_text(draw, (bx0 + 102, by0 + 26), name, "#FFFFFF", name_font, anchor="lm")
        _draw_shadow_text(draw, (bx0 + 102, by0 + 58), f"{seat.chips:,}", "#FDE68A", get_font(25, bold=True), anchor="lm")

        pill_bg, pill_fg = status_colors.get(seat.status, ("#334155", "#FFFFFF"))
        pill_txt = (
            f"BLIND {seat.blind_rounds_played}/{table.config.max_blind_rounds}"
            if seat.status == "BLIND" and table.config.max_blind_rounds > 0
            else seat.status
        )
        draw.rounded_rectangle((bx0 + 102, by0 + 88, bx0 + 200, by0 + 120), radius=9, fill=pill_bg)
        draw.text((bx0 + 151, by0 + 104), pill_txt, fill=pill_fg, font=get_font(16, bold=True), anchor="mm")

        if seat.current_round_bet > 0:
            _draw_shadow_text(draw, (bx1 - 6, by0 + 104), f"+{seat.current_round_bet:,}", "#6EE7B7", get_font(20, bold=True), anchor="rm")

        if is_turn:
            total_t = max(1, table.config.turn_timeout_seconds)
            rem_s = max(0, int(total_t - (time.monotonic() - table.turn_started_at)))
            ratio_t = max(0.0, min(1.0, rem_s / total_t))
            badge_col = "#EF4444" if rem_s <= 15 else ("#F59E0B" if rem_s <= 25 else "#38BDF8")
            badge_fg = "#FFFFFF" if rem_s <= 15 else "#0F172A"
            draw.rounded_rectangle((sx - 84, by0 - 16, sx + 84, by0 + 14), radius=10, fill=badge_col)
            draw.text((sx, by0 - 1), f"TURN • {rem_s}s", fill=badge_fg, font=get_font(18, bold=True), anchor="mm")
            bar_w = max(8, int((box_w - 136) * ratio_t))
            draw.rounded_rectangle((bx0 + 102, by0 + 128, bx0 + 102 + bar_w, by0 + 134), radius=3, fill=badge_col)

    return _encode_jpeg(canvas, quality=quality)


def render_showdown_card(
    table: TableState,
    result: ShowdownResult,
    avatars: dict[int, bytes | None] | None = None,
    quality: int = 92,
    christmas_theme: bool = True,
) -> bytes:
    _touch_render()
    canvas = _draw_table_base(table, show_ticker=False, christmas_theme=christmas_theme)
    draw = ImageDraw.Draw(canvas)
    avatars = avatars or {}
    hukam_rank = table.hukam_card.rank if table.hukam_card else None

    seats_to_draw = table.seats[:8]
    positions = _seat_positions_for_count(len(seats_to_draw))
    for idx, seat in enumerate(seats_to_draw):
        sx, sy = positions[idx]
        is_winner = seat.user_id in result.winners
        box_w, box_h = 282, 156
        bx0, by0, bx1, by1 = sx - box_w // 2, sy - box_h // 2, sx + box_w // 2, sy + box_h // 2

        glow = (245, 158, 11, 95) if is_winner else None
        outline_col = "#F59E0B" if is_winner else "#64748B"
        draw = _draw_floating_seat_box(
            canvas,
            (bx0, by0, bx1, by1),
            20,
            (15, 23, 42, 245),
            outline_col,
            5 if is_winner else 2,
            glow_col=glow,
        )

        clean_sd = _clean_name(seat.display_name, seat.username, seat.user_id)[:14]
        av = _make_circular_avatar(avatars.get(seat.user_id), clean_sd, size=58)
        canvas.alpha_composite(av, (bx0 + 12, by0 + 12))
        if is_winner:
            mini_crown = _get_element_sprite("crown", 30)
            if mini_crown:
                canvas.alpha_composite(mini_crown, (bx0 + 46, by0 + 2))
        sd_font = _fit_font(draw, clean_sd, max_width=205, start_size=23, min_size=15, bold=True)
        draw.text((bx0 + 82, by0 + 12), clean_sd, fill="#FFFFFF", font=sd_font)

        if seat.user_id in result.payouts:
            draw.text((bx0 + 82, by0 + 40), f"+{result.payouts[seat.user_id]:,} chips", fill="#FDE68A", font=get_font(19, bold=True))
        elif seat.status == "PACKED":
            draw.text((bx0 + 82, by0 + 40), "PACKED", fill="#94A3B8", font=get_font(18, bold=True))
        elif seat.user_id in result.hand_evals:
            cat_short = result.hand_evals[seat.user_id].category_name.split(" ")[0].upper()
            draw.text((bx0 + 82, by0 + 40), cat_short, fill="#38BDF8", font=get_font(17, bold=True))

        # Show face-up cards for ALL seated players (dimmed slightly if PACKED)
        if len(seat.cards) == 3:
            for ci, c in enumerate(seat.cards):
                wild = is_wild_card(c, table.config.variation, hukam_rank)
                sp = get_card_sprite(c, wild=wild)
                if seat.status == "PACKED":
                    sp = sp.copy()
                    sp.putalpha(sp.getchannel("A").point(lambda a: int(a * 0.60)))
                _paste_card_with_shadow(canvas, sp, (bx0 + 70 + ci * 68, by0 + 115), angle=0, scale=0.36)

    # Royal Gold Winner Banner at top
    winner_names = ", ".join(
        s.display_name for s in table.seats if s.user_id in result.winners
    )
    top_ev = next((result.hand_evals[uid].label for uid in result.winners if uid in result.hand_evals), "")
    draw.rounded_rectangle((70, 14, 830, 86), radius=18, fill="#78350F", outline="#FDE68A", width=3)
    trophy_sp = _get_element_sprite("trophy", 54)
    crown_sp = _get_element_sprite("crown", 54)
    if trophy_sp:
        canvas.alpha_composite(trophy_sp, (90, 22))
    if crown_sp:
        canvas.alpha_composite(crown_sp, (756, 27))
    draw.text(
        (450, 36),
        f"WINNER: {winner_names} (+{result.total_pot:,} chips)",
        fill="#FEF3C7",
        font=get_font(25, bold=True),
        anchor="mm",
    )
    draw.text((450, 64), f"{top_ev}  •  {result.reason}", fill="#FDE68A", font=get_font(17, bold=True), anchor="mm")

    return _encode_jpeg(canvas, quality=quality)


# ---------------------------------------------------------------------------
# 3. Private Sideshow Comparison Card (960 x 460)
# ---------------------------------------------------------------------------
def render_sideshow_card(
    requester_name: str,
    requester_cards: Sequence[Card],
    requester_eval: EvaluatedHand,
    target_name: str,
    target_cards: Sequence[Card],
    target_eval: EvaluatedHand,
    winner_side: str,  # "requester" or "target"
    variation: Variation = "classic",
    hukam_card: Card | None = None,
    quality: int = 88,
    requester_avatar: bytes | None = None,
    target_avatar: bytes | None = None,
) -> bytes:
    _touch_render()
    w, h = 960, 460
    canvas = _radial_bg(w, h, (30, 27, 75), (11, 18, 32))
    _draw_suit_watermarks(canvas)
    draw = ImageDraw.Draw(canvas)
    hukam_rank = hukam_card.rank if hukam_card else None

    draw.text((w // 2, 30), f"SIDESHOW DUEL ({variation.upper()})", fill="#FDE68A", font=get_font(24, bold=True), anchor="mm")
    draw.line((w // 2, 66, w // 2, h - 30), fill="#334155", width=2)
    # Glowing gold VS medallion in center
    draw.ellipse((w // 2 - 28, 200, w // 2 + 28, 256), fill="#78350F", outline="#FDE68A", width=3)
    draw.text((w // 2, 228), "VS", fill="#FEF3C7", font=get_font(20, bold=True), anchor="mm")

    sides = (
        ("requester", _clean_name(requester_name), requester_cards, requester_eval, 240, requester_avatar),
        ("target", _clean_name(target_name), target_cards, target_eval, 720, target_avatar),
    )
    for side_key, name, cards, ev, cx, av_bytes in sides:
        is_win = winner_side == side_key
        av = _make_circular_avatar(av_bytes, name, size=44)
        canvas.alpha_composite(av, (cx - 120, 56))
        draw.text((cx + 16, 78), name[:16], fill="#F8FAFC", font=get_font(20, bold=True), anchor="mm")
        for ci, c in enumerate(cards):
            sp = get_card_sprite(c, wild=is_wild_card(c, variation, hukam_rank))
            _paste_card_with_shadow(canvas, sp, (cx - 78 + ci * 78, 215), angle=(ci - 1) * -6, scale=0.72)
        draw.text((cx, 345), ev.label, fill="#38BDF8" if is_win else "#94A3B8", font=get_font(16, bold=True), anchor="mm")

        stamp_bg = "#10B981" if is_win else "#EF4444"
        stamp_txt = "WON SIDESHOW" if is_win else "AUTO-PACKED"
        draw.rounded_rectangle((cx - 115, 376, cx + 115, 418), radius=12, fill=stamp_bg)
        draw.text((cx, 397), stamp_txt, fill="#FFFFFF", font=get_font(15, bold=True), anchor="mm")

    return _encode_jpeg(canvas, quality=quality)


# ---------------------------------------------------------------------------
# 5. Player Career Card & Global Leaderboard
# ---------------------------------------------------------------------------
def _chip_rank_tier(chips: int) -> str:
    if chips >= 1_000_000:
        return "Royal Ace"
    if chips >= 250_000:
        return "Diamond"
    if chips >= 50_000:
        return "Gold"
    if chips >= 15_000:
        return "Silver"
    return "Bronze"


def render_player_card(
    display_name: str,
    username: str,
    chips: int,
    stats: dict[str, Any],
    avatar_bytes: bytes | None = None,
    quality: int = 88,
) -> bytes:
    _touch_render()
    w, h = 840, 560
    canvas = _radial_bg(w, h, (22, 33, 62), (9, 13, 24))
    _draw_suit_watermarks(canvas)
    draw = ImageDraw.Draw(canvas)

    tier = _chip_rank_tier(chips)
    tier_colors = {
        "Royal Ace": "#FDE68A",
        "Diamond": "#38BDF8",
        "Gold": "#F59E0B",
        "Silver": "#CBD5E1",
        "Bronze": "#CD7F32",
    }
    frame_col = tier_colors.get(tier, "#D4AF37")
    draw.rounded_rectangle((24, 24, w - 24, h - 24), radius=24, fill=(15, 23, 42, 225), outline=frame_col, width=4)
    clean_player = _clean_name(display_name, username)
    av = _make_circular_avatar(avatar_bytes, clean_player, size=110)
    canvas.alpha_composite(av, (56, 56))
    draw.ellipse((56, 56, 166, 166), outline=frame_col, width=3)

    draw.text((190, 68), clean_player[:22], fill="#F8FAFC", font=get_font(28, bold=True))
    draw.text((190, 106), f"@{username}" if username else "Player", fill="#94A3B8", font=get_font(16))
    draw.rounded_rectangle((190, 138, 370, 170), radius=12, fill="#1E293B", outline=frame_col, width=2)
    draw.text((280, 154), tier, fill=frame_col, font=get_font(15, bold=True), anchor="mm")

    games = int(stats.get("games_played", 0))
    wins = int(stats.get("games_won", 0))
    win_pct = (wins / games * 100.0) if games > 0 else 0.0
    biggest_pot = int(stats.get("biggest_pot", 0))
    trails = int(stats.get("trails_hit", 0))
    best_streak = int(stats.get("best_win_streak", 0))
    net_profit = int(stats.get("net_profit", 0))
    sign = "+" if net_profit >= 0 else ""

    metrics = [
        ("CHIP STACK", f"{chips:,}"),
        ("GAMES / WINS", f"{games} / {wins} ({win_pct:.1f}%)"),
        ("BIGGEST POT", f"{biggest_pot:,}"),
        ("TRAILS / BEST STREAK", f"{trails}  •  {best_streak}W"),
        ("NET PROFIT", f"{sign}{net_profit:,}"),
        ("TOURNAMENTS WON", f"{int(stats.get('tournaments_won', 0))}"),
    ]
    for i, (lbl, val) in enumerate(metrics):
        col = i % 2
        row = i // 2
        mx0 = 56 + col * 375
        my0 = 200 + row * 94
        draw.rounded_rectangle((mx0, my0, mx0 + 350, my0 + 80), radius=14, fill="#1E293B", outline="#334155", width=1)
        draw.text((mx0 + 20, my0 + 18), lbl, fill="#94A3B8", font=get_font(13, bold=True))
        draw.text((mx0 + 20, my0 + 46), val, fill="#F8FAFC", font=get_font(21, bold=True))

    ach = list(stats.get("achievements", []))
    ach_txt = "  •  ".join(ach[:4]) if ach else "No badges unlocked yet"
    medal_sp = _get_element_sprite("medal", 34)
    if medal_sp:
        canvas.alpha_composite(medal_sp, (56, 488))
        draw.text((98, 496), f"BADGES: {ach_txt}", fill="#FDE68A", font=get_font(15, bold=True))
    else:
        draw.text((56, 496), f"BADGES: {ach_txt}", fill="#FDE68A", font=get_font(15, bold=True))

    return _encode_jpeg(canvas, quality=quality)


def render_leaderboard_card(
    entries: Sequence[dict[str, Any]],
    quality: int = 88,
    avatars: dict[int, bytes | None] | None = None,
) -> bytes:
    _touch_render()
    avatars = avatars or {}
    w, h = 960, 920
    canvas = _radial_bg(w, h, (26, 40, 74), (7, 11, 20))
    draw = ImageDraw.Draw(canvas)

    # Outer luxury gold frame + inner subtle border
    draw.rounded_rectangle((18, 18, w - 18, h - 18), radius=26, outline="#D4AF37", width=3)
    draw.rounded_rectangle((28, 28, w - 28, h - 28), radius=20, outline="#334155", width=1)

    # Decorative corner suits in header
    _draw_suit(draw, "S", 76, 62, 26, "#D4AF37")
    _draw_suit(draw, "H", 112, 62, 26, "#DC2626")
    _draw_suit(draw, "D", w - 112, 62, 26, "#DC2626")
    _draw_suit(draw, "C", w - 76, 62, 26, "#D4AF37")

    # Header Banner
    draw.text((w // 2, 54), "TEEN PATTI HALL OF FAME", fill="#FDE68A", font=get_font(32, bold=True), anchor="mm")
    total_chips = sum(int(r.get("chips", 0)) for r in entries[:10])
    draw.text(
        (w // 2, 88),
        f"TOP {min(10, len(entries))} HIGH ROLLERS  •  COMBINED STACK: {total_chips:,} CHIPS",
        fill="#94A3B8",
        font=get_font(14, bold=True),
        anchor="mm",
    )
    draw.line((60, 110, w - 60, 110), fill="#334155", width=2)

    # Top-3 Podium Cards (#2 left, #1 center elevated, #3 right)
    podium_specs = [
        (0, 480, 132, 270, 224, "#F59E0B", "#78350F", "#1 CHAMPION"),
        (1, 185, 160, 248, 196, "#CBD5E1", "#334155", "#2 SILVER"),
        (2, 775, 160, 248, 196, "#D97706", "#451A03", "#3 BRONZE"),
    ]
    for idx, cx, top_y, pw, ph, rim_col, badge_bg, rank_lbl in podium_specs:
        if idx >= len(entries):
            continue
        row = entries[idx]
        px0, py0, px1, py1 = cx - pw // 2, top_y, cx + pw // 2, top_y + ph
        draw.rounded_rectangle((px0, py0, px1, py1), radius=18, fill=(15, 23, 42, 235), outline=rim_col, width=3 if idx == 0 else 2)

        # Rank pill at top of podium card
        draw.rounded_rectangle((cx - 72, py0 - 14, cx + 72, py0 + 14), radius=10, fill=rim_col)
        draw.text((cx, py0), rank_lbl, fill="#0F172A", font=get_font(13, bold=True), anchor="mm")

        # Draw 3D gold crown above #1 champion
        if idx == 0:
            crown_sp = _get_element_sprite("crown", 36)
            if crown_sp:
                canvas.alpha_composite(crown_sp, (cx - crown_sp.width // 2, py0 + 12))
            else:
                crown_pts = [
                    (cx - 18, py0 + 36),
                    (cx - 22, py0 + 20),
                    (cx - 9, py0 + 28),
                    (cx, py0 + 16),
                    (cx + 9, py0 + 28),
                    (cx + 22, py0 + 20),
                    (cx + 18, py0 + 36),
                ]
                draw.polygon(crown_pts, fill="#FDE68A", outline="#D4AF37")

        clean = _clean_name(
            str(row.get("display_name", "")),
            str(row.get("username", "")),
            int(row.get("user_id", 0)),
        )
        uid = int(row.get("user_id", 0))
        av_y = py0 + (44 if idx == 0 else 26)
        av = _make_circular_avatar(avatars.get(uid), clean, size=58)
        canvas.alpha_composite(av, (cx - 29, av_y))
        draw.ellipse((cx - 29, av_y, cx + 29, av_y + 58), outline=rim_col, width=3)

        name_y = av_y + 72
        n_font = _fit_font(draw, clean[:16], max_width=pw - 24, start_size=21, min_size=14, bold=True)
        draw.text((cx, name_y), clean[:16], fill="#FFFFFF", font=n_font, anchor="mm")

        chips = int(row.get("chips", 0))
        wins = int(row.get("games_won", 0))
        played = int(row.get("games_played", 0))
        wr = f" ({wins * 100 // played}%)" if played > 0 else ""
        # Stepped 3D podium riser at bottom of each top-3 card
        riser_h = 18 if idx == 0 else (12 if idx == 1 else 8)
        draw.rounded_rectangle((px0 + 12, py1 - riser_h, px1 - 12, py1), radius=6, fill=badge_bg)
        draw.text((cx, name_y + 28), f"{chips:,} chips", fill="#FDE68A", font=get_font(19, bold=True), anchor="mm")
        draw.text((cx, name_y + 52), f"{wins} wins{wr}", fill="#94A3B8", font=get_font(14, bold=True), anchor="mm")

    # Ranks #4..#10 Ledger Rows
    start_y = 382
    for idx, row in enumerate(entries[3:10], start=4):
        y0 = start_y + (idx - 4) * 72
        draw.rounded_rectangle(
            (46, y0, w - 46, y0 + 60),
            radius=14,
            fill=(15, 23, 42, 225) if idx % 2 == 0 else (22, 33, 58, 225),
            outline="#334155",
            width=1,
        )
        # Rank pill
        draw.rounded_rectangle((62, y0 + 13, 114, y0 + 47), radius=10, fill="#1E293B", outline="#475569", width=1)
        draw.text((88, y0 + 30), f"#{idx}", fill="#FDE68A", font=get_font(18, bold=True), anchor="mm")

        clean = _clean_name(
            str(row.get("display_name", "")),
            str(row.get("username", "")),
            int(row.get("user_id", 0)),
        )
        n_font = _fit_font(draw, clean[:20], max_width=310, start_size=21, min_size=14, bold=True)
        draw.text((134, y0 + 21), clean[:20], fill="#F8FAFC", font=n_font, anchor="lm")

        chips = int(row.get("chips", 0))
        tier = _chip_rank_tier(chips)
        wins = int(row.get("games_won", 0))
        played = int(row.get("games_played", 0))
        wr = f" • {wins * 100 // played}% WR" if played > 0 else ""
        draw.text((134, y0 + 44), f"{tier}  •  {wins} wins{wr}", fill="#94A3B8", font=get_font(13, bold=True), anchor="lm")

        # Mini win-rate bar
        wr_ratio = min(1.0, (wins / played)) if played > 0 else 0.0
        draw.rounded_rectangle((460, y0 + 25, 570, y0 + 35), radius=5, fill="#1E293B")
        if wr_ratio > 0:
            draw.rounded_rectangle((460, y0 + 25, 460 + max(8, int(110 * wr_ratio)), y0 + 35), radius=5, fill="#10B981")

        # Mini chip icon + chip stack on right
        vip_chip = _get_element_sprite("chip_vip", 26)
        if vip_chip:
            canvas.alpha_composite(vip_chip, (w - 274, y0 + 17))
        else:
            draw.ellipse((w - 270, y0 + 20, w - 250, y0 + 40), fill="#D97706", outline="#FDE68A", width=2)
        draw.text((w - 66, y0 + 30), f"{chips:,}", fill="#FDE68A", font=get_font(22, bold=True), anchor="rm")

    if not entries:
        draw.text((w // 2, h // 2), "No players ranked yet.", fill="#94A3B8", font=get_font(22, bold=True), anchor="mm")

    return _encode_jpeg(canvas, quality=quality)


def render_rivalry_card(
    name_a: str,
    name_b: str,
    a_wins: int,
    b_wins: int,
    games: int,
    avatar_a: bytes | None = None,
    avatar_b: bytes | None = None,
    quality: int = 88,
    christmas_theme: bool = True,
) -> bytes:
    """Head-to-head 'VS' card for /vs."""
    _touch_render()
    w, h = 960, 520
    inner, outer = ((120, 18, 30), (24, 6, 12)) if christmas_theme else ((26, 40, 74), (7, 11, 20))
    canvas = _radial_bg(w, h, inner, outer)
    draw = ImageDraw.Draw(canvas)
    if christmas_theme:
        import random as _rnd

        _r = _rnd.Random(11)
        for _ in range(60):
            fx, fy, fr = _r.randint(30, w - 30), _r.randint(30, h - 30), _r.choice((2, 2, 3, 4))
            draw.ellipse((fx - fr, fy - fr, fx + fr, fy + fr), fill=(255, 255, 255))
    draw.rounded_rectangle((18, 18, w - 18, h - 18), radius=26, outline="#D4AF37", width=3)

    title = "CHRISTMAS RIVALRY" if christmas_theme else "HEAD TO HEAD"
    draw.text((w // 2, 52), title, fill="#FDE68A", font=get_font(30, bold=True), anchor="mm")

    cy = 215
    for cx, nm, av in ((200, name_a, avatar_a), (w - 200, name_b, avatar_b)):
        clean = _clean_name(nm)
        circ = _make_circular_avatar(av, clean, 150)
        draw.ellipse((cx - 80, cy - 80, cx + 80, cy + 80), outline="#D4AF37", width=4)
        canvas.paste(circ, (cx - 75, cy - 75), circ)
        font = _fit_font(draw, clean, 260, 26, bold=True)
        draw.text((cx, cy + 112), clean, fill="#F8FAFC", font=font, anchor="mm")

    draw.text((w // 2, cy - 10), "VS", fill="#FDE68A", font=get_font(64, bold=True), anchor="mm")
    draw.text((w // 2, cy + 50), f"{games} rounds", fill="#CBD5E1", font=get_font(18, bold=True), anchor="mm")

    # Win counts + share bar
    draw.text((200, 372), str(a_wins), fill="#34D399", font=get_font(54, bold=True), anchor="mm")
    draw.text((w - 200, 372), str(b_wins), fill="#34D399", font=get_font(54, bold=True), anchor="mm")
    draw.text((200, 410), "WINS", fill="#94A3B8", font=get_font(14, bold=True), anchor="mm")
    draw.text((w - 200, 410), "WINS", fill="#94A3B8", font=get_font(14, bold=True), anchor="mm")

    bx0, bx1, by0, by1 = 120, w - 120, 440, 466
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=13, fill="#1E293B")
    total = a_wins + b_wins
    if total > 0:
        split = bx0 + int((bx1 - bx0) * a_wins / total)
        if a_wins:
            draw.rounded_rectangle((bx0, by0, max(bx0 + 14, split), by1), radius=13, fill="#10B981")
        if b_wins:
            draw.rounded_rectangle((min(bx1 - 14, split), by0, bx1, by1), radius=13, fill="#EF4444")
    draw.text(
        (w // 2, 490),
        f"Draws / split pots: {max(0, games - a_wins - b_wins)}",
        fill="#94A3B8",
        font=get_font(14, bold=False),
        anchor="mm",
    )
    return _encode_jpeg(canvas, quality=quality)


def render_santa_card(name: str, amount: int, quality: int = 88) -> bytes:
    """Festive 'Santa dropped a gift' card."""
    import random as _random

    _touch_render()
    w, h = 900, 480
    canvas = _radial_bg(w, h, (170, 22, 34), (52, 5, 12))
    draw = ImageDraw.Draw(canvas)

    rnd = _random.Random(amount * 7 + len(name))
    for _ in range(70):
        x, y, r = rnd.randint(0, w), rnd.randint(0, h), rnd.choice((2, 2, 3, 4))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255))
    draw.rounded_rectangle((18, 18, w - 18, h - 18), radius=26, outline="#D4AF37", width=3)

    # Gift box
    bx, by, bw, bh = 120, 190, 220, 190
    draw.rectangle((bx, by + 40, bx + bw, by + bh), fill="#15803D", outline="#BBF7D0", width=3)
    draw.rectangle((bx - 14, by + 10, bx + bw + 14, by + 52), fill="#16A34A", outline="#BBF7D0", width=3)
    draw.rectangle((bx + bw // 2 - 16, by + 10, bx + bw // 2 + 16, by + bh), fill="#FACC15")
    draw.polygon([(bx + bw // 2, by + 10), (bx + bw // 2 - 62, by - 38), (bx + bw // 2 - 8, by - 8)], fill="#FACC15")
    draw.polygon([(bx + bw // 2, by + 10), (bx + bw // 2 + 62, by - 38), (bx + bw // 2 + 8, by - 8)], fill="#EAB308")

    clean = _clean_name(name)
    draw.text((w - 60, 78), "HO HO HO!", fill="#FDE68A", font=get_font(48, bold=True), anchor="rm")
    draw.text((w - 60, 135), "SANTA DROPPED A GIFT FOR", fill="#FECACA", font=get_font(20, bold=True), anchor="rm")
    draw.text((w - 60, 185), clean, fill="#FFFFFF", font=get_font(34, bold=True), anchor="rm")
    draw.rounded_rectangle((w - 420, 245, w - 60, 335), radius=22, fill=(15, 23, 42, 230), outline="#D4AF37", width=3)
    draw.text((w - 240, 290), f"+{amount:,}", fill="#FACC15", font=get_font(44, bold=True), anchor="mm")
    draw.text((w - 60, 372), "FREE CHIPS  -  MERRY CHRISTMAS!", fill="#FDE68A", font=get_font(18, bold=True), anchor="rm")
    return _encode_jpeg(canvas, quality=quality)


async def render_async(fn: Callable[..., bytes], *args: Any, **kwargs: Any) -> bytes:
    """Run any Pillow render function on the bounded 2-worker ThreadPoolExecutor."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_RENDER_EXECUTOR, lambda: fn(*args, **kwargs))
