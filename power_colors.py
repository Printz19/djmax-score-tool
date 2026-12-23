"""Shared DJ POWER text colors and soft glow for the UI and B100."""

from bisect import bisect_right
from functools import lru_cache
from math import ceil, cos, radians, sin

from PIL import Image, ImageChops, ImageDraw, ImageFilter

POWER_LIMITS = (0, 50, 70, 80, 85, 90, 95, 100)
MIN_CONTRAST = 4.5


def rgb_hex(rgb):
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _srgb(linear):
    value = 12.92 * linear if linear <= .0031308 else 1.055 * linear ** (1 / 2.4) - .055
    return round(255 * min(1.0, max(0.0, value)))


@lru_cache(maxsize=2048)
def power_color(power):
    power = min(100, max(0, power))
    index = min(len(POWER_LIMITS) - 2, bisect_right(POWER_LIMITS, power) - 1)
    low, high = POWER_LIMITS[index:index + 2]
    hue = radians(310 - 50 * index - 25 * (power - low) / (high - low))
    lightness = .8 + .0005 * power
    chroma = .05 if index == 0 else .079
    a, b = chroma * cos(hue), chroma * sin(hue)

    # OKLab to linear sRGB, then encode as eight-bit sRGB for Tk and PNG.
    l = (lightness + .3963377774 * a + .2158037573 * b) ** 3
    m = (lightness - .1055613458 * a - .0638541728 * b) ** 3
    s = (lightness - .0894841775 * a - 1.291485548 * b) ** 3
    return (
        _srgb(4.0767416621 * l - 3.3077115913 * m + .2309699292 * s),
        _srgb(-1.2684380046 * l + 2.6097574011 * m - .3413193965 * s),
        _srgb(-.0041960863 * l - .7034186147 * m + 1.707614701 * s),
    )


@lru_cache(maxsize=8192)
def relative_luminance(rgb):
    linear = []
    for channel in rgb:
        value = channel / 255
        linear.append(value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4)
    return .2126 * linear[0] + .7152 * linear[1] + .0722 * linear[2]


def _blend(base, color, opacity):
    return tuple(round(a + (b - a) * opacity) for a, b in zip(base, color))


@lru_cache(maxsize=2048)
def power_style(power, background, glow=True):
    color = power_color(power)
    opacity = .015 * max(0, min(100, power) - 80) if glow else 0
    base = relative_luminance(background)
    foreground = relative_luminance(color)
    if (foreground + .05) / (base + .05) < MIN_CONTRAST:
        # An unusually bright selection color may require lighter text on its own.
        # Leave the full selection background intact.
        low, high = 0.0, 1.0
        for _ in range(10):
            mid = (low + high) / 2
            lighter = _blend(color, (255, 255, 255), mid)
            if (relative_luminance(lighter) + .05) / (base + .05) >= MIN_CONTRAST:
                high = mid
            else:
                low = mid
        return _blend(color, (255, 255, 255), high), 0
    if opacity and (foreground + .05) / (relative_luminance(_blend(background, color, opacity)) + .05) < MIN_CONTRAST:
        low, high = 0.0, opacity
        for _ in range(10):
            mid = (low + high) / 2
            if (foreground + .05) / (relative_luminance(_blend(background, color, mid)) + .05) >= MIN_CONTRAST:
                low = mid
            else:
                high = mid
        opacity = low
    return color, opacity


def power_glow(text, font, color, opacity, anchor="lm"):
    """Render the score and its glow, with an offset from the text anchor."""
    radius = max(1.0, font.size * .085)
    dilation = 5 if font.size >= 25 else 3
    pad = ceil(3 * radius) + dilation // 2
    left, top, right, bottom = font.getbbox(text, anchor=anchor)
    offset = (left - pad, top - pad)
    size = (right - left + pad * 2, bottom - top + pad * 2)

    glyphs = Image.new("L", size)
    ImageDraw.Draw(glyphs).text((-offset[0], -offset[1]), text, font=font, fill=255, anchor=anchor)
    halo = glyphs.filter(ImageFilter.MaxFilter(dilation)).filter(ImageFilter.GaussianBlur(radius))
    halo = halo.point([int(value * opacity) for value in range(256)])
    image = Image.new("RGBA", size, color)
    image.putalpha(ImageChops.screen(glyphs, halo))
    return image, offset
