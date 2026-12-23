"""Render B100 and four-mode TOP 10 score cards as a shareable PNG."""

import base64
import os
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from djpower import FAVORITE_LIMIT, MODES, QUOTAS, Record, power_summary, ranked
from power_colors import power_glow, power_style

WIDTH, MARGIN, GAP = 2700, 60, 16
COLUMNS, CARD_HEIGHT = 5, 118
CARD_WIDTH = (WIDTH - 2 * MARGIN - (COLUMNS - 1) * GAP) // COLUMNS
MODE_HEADER_HEIGHT, GROUP_HEADER_HEIGHT = 96, 44
TOP10_TITLE, TOP100_TITLE = "全键位 TOP 10", "单键位 TOP 100"
BG = "#101820"
CARD_FILL = (20, 33, 45, 237)
INK, MUTED, ACCENT = "#f4f8f9", "#abc0cd", "#adedd7"


@lru_cache(maxsize=48)
def font(size, bold=False, ui=False):
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    preferred = "msyhbd.ttc" if bold else "msyh.ttc"
    for candidate in (fonts / preferred, "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"):
        try:
            if ui and isinstance(candidate, Path):
                return ImageFont.truetype(str(candidate), size, index=1)
            return ImageFont.truetype(str(candidate), size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def fit_line(draw, text, width, size, minimum, bold=False):
    for point in range(size, minimum - 1, -1):
        chosen = font(point, bold)
        if draw.textlength(text, font=chosen) <= width:
            return text, chosen
    chosen = font(minimum, bold)
    while text and draw.textlength(text + "…", font=chosen) > width:
        text = text[:-1]
    return text.rstrip() + "…", chosen


def thumbnail(image, bounds, data, fallback):
    x, y, size, radius = bounds
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((x, y, x + size - 1, y + size - 1), radius, fill="#293d4b")
    if data:
        try:
            with Image.open(BytesIO(data)) as original:
                cropped = ImageOps.fit(ImageOps.exif_transpose(original).convert("RGB"), (size, size))
            mask = Image.new("L", (size, size))
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius, fill=255)
            image.paste(cropped, (x, y), mask)
            return
        except (OSError, ValueError):
            pass
    draw.text((x + size / 2, y + size / 2), fallback, font=font(size // 4, True),
              fill=MUTED, anchor="mm")


def canvas_background(height, background, strength):
    gradient = Image.linear_gradient("L").resize((WIDTH, height), Image.Resampling.BILINEAR)
    canvas = ImageOps.colorize(gradient, "#253a4a", BG)
    if background:
        with Image.open(background) as original:
            photo = ImageOps.fit(ImageOps.exif_transpose(original).convert("RGB"),
                                 (WIDTH, height), Image.Resampling.LANCZOS)
        canvas = Image.blend(canvas, photo, min(1.0, max(0.0, strength)))
    return canvas


@dataclass(frozen=True)
class ScoreSection:
    name: str
    entries: tuple[Record, ...]
    limit: int
    accent: str
    show_empty: bool
    totals: tuple[str, str, str] | None = None

    @property
    def slots(self):
        return self.limit if self.show_empty else len(self.entries)

    @property
    def header_height(self):
        return MODE_HEADER_HEIGHT if self.totals is not None else GROUP_HEADER_HEIGHT

    @property
    def height(self):
        rows = (self.slots + COLUMNS - 1) // COLUMNS
        if self.totals is None:
            empty_notice_height = 0 if rows else 28
            return 70 + rows * (CARD_HEIGHT + GAP) + empty_notice_height
        cards_height = rows * (CARD_HEIGHT + GAP) - GAP if rows else 28
        return self.header_height + 8 + cards_height + 25


def b100_sections(basic, new, favorites, accent, show_empty):
    return (
        ScoreSection(f"BASIC {QUOTAS['BASIC']}", tuple(basic[:QUOTAS["BASIC"]]),
                     QUOTAS["BASIC"], accent, show_empty),
        ScoreSection(f"NEW {QUOTAS['NEW']}", tuple(new[:QUOTAS["NEW"]]),
                     QUOTAS["NEW"], accent, show_empty),
        ScoreSection("收藏", tuple(favorites[:FAVORITE_LIMIT]), FAVORITE_LIMIT, accent, False),
    )


def top10_sections(boards, accents, limits, primary_score):
    sections = []
    for mode in MODES:
        basic, new = boards[mode]
        entries = tuple(ranked((*basic, *new), mode)[:10])
        limit = limits.get(mode)
        show_breakdown = primary_score == "raw" or limit is None
        totals = power_summary(basic, new, limit, primary_score, show_breakdown=show_breakdown) if entries else None
        sections.append(ScoreSection(mode, entries, 10, accents[mode], bool(entries), totals))
    return sections


def draw_power_summary(draw, summary, accent, baseline, size, small_size):
    headline, prefix, secondary = summary
    right = WIDTH - 86
    small_font = font(small_size)
    prefix_width = draw.textlength(prefix, font=small_font)
    headline, headline_font = fit_line(draw, headline, 1350 - prefix_width, size, 26, True)
    if prefix:
        draw.text((right - draw.textlength(headline, font=headline_font), baseline),
                  prefix, font=small_font, fill=MUTED, anchor="rs")
    draw.text((right, baseline), headline, font=headline_font, fill=accent, anchor="rs")
    draw.text((right, baseline + small_size + 10), secondary, font=small_font, fill=MUTED, anchor="rs")


def draw_section_header(draw, name, accent, top, totals=None):
    height = MODE_HEADER_HEIGHT if totals is not None else GROUP_HEADER_HEIGHT
    bottom = top + height
    draw.rounded_rectangle((MARGIN, top, WIDTH - MARGIN, bottom), radius=10, fill=(14, 26, 36, 212))
    draw.rounded_rectangle((MARGIN + 9, top + 10, MARGIN + 14, bottom - 10), radius=2, fill=accent)
    if totals is not None:
        draw.text((MARGIN + 30, top + height / 2), name, font=font(45, True), fill=accent, anchor="lm")
        draw_power_summary(draw, totals, accent, baseline=top + 48, size=42, small_size=23)
    else:
        fill = accent if name in MODES else INK
        draw.text((MARGIN + 25, top + height / 2), name, font=font(36, True), fill=fill, anchor="lm")
    return bottom


def render_score_image(title, sections, nickname="", avatar="", covers=None,
                       background=None, background_strength=0.4, accent=ACCENT, totals=None):
    cover_data = covers or {}
    top = 232 if totals is not None else 235
    height = top + sum(section.height for section in sections) + 35
    image = canvas_background(height, background, background_strength)
    # Bound the brightest card color using this export's actual backdrop.
    # The card attenuates even the lightest parts of a custom image.
    card_opacity = CARD_FILL[3] / 255
    lightest_card = tuple(round(channel * card_opacity + peak * (1 - card_opacity))
                          for channel, (_, peak) in zip(CARD_FILL[:3], image.getextrema()))
    draw = ImageDraw.Draw(image, "RGBA")
    draw.rounded_rectangle((MARGIN, 44, WIDTH - MARGIN, 212), radius=20,
                           fill=(18, 38, 49, 225), outline=(169, 237, 215, 72), width=2)
    draw.rounded_rectangle((MARGIN + 1, 68, MARGIN + 6, 188), radius=3, fill=accent)
    try:
        avatar_data = base64.b64decode(avatar) if avatar else None
    except ValueError:
        avatar_data = None
    name = nickname.strip() or "DJMAX 玩家"
    thumbnail(image, (80, 68, 120, 17), avatar_data, name[:2])
    draw.text((225, 77), f"DJMAX RESPECT V   ·   {title}", font=font(24, True), fill=accent)
    name_text, name_font = fit_line(draw, name, 940, 54, 25, True)
    draw.text((223, 114), name_text, font=name_font, fill=INK)
    if totals is not None:
        draw_power_summary(draw, totals, accent, baseline=144, size=54, small_size=26)

    for section in sections:
        header_bottom = draw_section_header(draw, section.name, section.accent, top, section.totals)
        cards_top = header_bottom + 8
        count = section.slots
        if not count:
            draw.text((MARGIN + 12, cards_top), "暂无成绩", font=font(22), fill=INK,
                      stroke_width=2, stroke_fill="#142330")
        for index in range(count):
            record = section.entries[index] if index < len(section.entries) else None
            x = MARGIN + (index % COLUMNS) * (CARD_WIDTH + GAP)
            y = cards_top + (index // COLUMNS) * (CARD_HEIGHT + GAP)
            box = (x, y, x + CARD_WIDTH, y + CARD_HEIGHT)
            draw.rounded_rectangle(box, radius=14, fill=CARD_FILL,
                                   outline=(125, 165, 187, 80), width=1)
            if record is None:
                continue
            cover = cover_data.get(record.key)
            thumbnail(image, (x + 13, y + 13, 92, 12), cover, record.title[:2])
            left = x + 120
            right = x + CARD_WIDTH - 14
            song_title, title_font = fit_line(draw, record.title, right - left, 28, 17, True)
            draw.text((left, y + 10), song_title, font=title_font, fill=INK)
            if record.artist:
                artist, artist_font = fit_line(draw, record.artist, right - left, 22, 16)
                draw.text((left, y + 47), artist, font=artist_font, fill=MUTED)
            score = f"{record.score:,}" if record.score is not None else "—"
            draw.text((left, y + 87), f"{record.kind}{record.level}   {score}",
                      font=font(21), fill=MUTED, anchor="lm")
            value = record.power
            power = "待核" if value is None else (
                ("" if record.uses_measured_power else "≈ ") + f"{value:.4f}")
            power_font = font(28, True)
            color, opacity = (MUTED, 0) if value is None else power_style(round(value, 4), lightest_card)
            score_y = y + 87
            if opacity:
                glow, (dx, dy) = power_glow(power, power_font, color, opacity, anchor="rm")
                image.paste(glow, (right + dx, score_y + dy), glow)
            else:
                draw.text((right, score_y), power, font=power_font, fill=color, anchor="rm")
        top += section.height
    draw.text((WIDTH - MARGIN, height - 19), "工具作者 Printz", font=font(19), anchor="rs",
              fill=(202, 217, 230, 196), stroke_width=1, stroke_fill=(16, 24, 32, 132))
    return image
