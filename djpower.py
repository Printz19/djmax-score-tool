"""Unconverted DJ POWER, chart matching, and the local score archive."""

import base64
import bisect
import csv
import json
import os
import re
import tempfile
import unicodedata
import urllib.request
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, ROUND_DOWN, ROUND_FLOOR
from difflib import SequenceMatcher
from functools import cached_property
from pathlib import Path

MODES = ("4B", "5B", "6B", "8B")
KINDS = ("NM", "HD", "MX", "SC")
QUOTAS = {"BASIC": 70, "NEW": 30}
FAVORITE_LIMIT = 10
# V-ARCHIVE's button badge colors, from https://v-archive.net/djpower/4.
PREVIOUS_MODE_COLORS = {"4B": "#00ba59", "5B": "#2fa5c8", "6B": "#ffb000", "8B": "#8b5cf6"}
# Raise OKLCH lightness by 0.05, reducing chroma only where needed to fit sRGB.
DEFAULT_THEME = {
    "background": "#10141c", "4B": "#2dca68", "5B": "#44b5d8",
    "6B": "#ffc772", "8B": "#9871ff",
}
# DJ CLASS thresholds for converted DJ POWER, from IV through I.
# https://w.atwiki.jp/djmaxinfo/pages/190.html
DJ_CLASS_THRESHOLDS = (
    ("BEGINNER", (0,)),
    ("TRAINEE", (500, 1000, 1500, 2000)),
    ("AMATEUR", (2400, 2800, 3200, 3600)),
    ("ROOKIE", (4000, 4300, 4600, 4900)),
    ("STREET DJ", (5200, 5500, 5800, 6000)),
    ("MIDDLEMAN", (6200, 6400, 6600, 6800)),
    ("PRO DJ", (7000, 7200, 7400, 7600)),
    ("HIGH CLASS", (7800, 8000, 8200, 8400)),
    ("PROFESSIONAL", (8600, 8700, 8800, 8900)),
    ("TREND SETTER", (9000, 9100, 9200, 9300)),
    ("HEADLINER", (9400, 9500, 9600, 9650)),
    ("SHOWSTOPPER", (9700, 9750, 9800, 9850)),
    ("BEAT MAESTRO", (9900, 9930, 9950, 9970)),
    ("THE LORD OF DJMAX", (9980,)),
)
CATALOG_URL = "https://v-archive.net/db/v2/songs.json"
DLC_URL = "https://v-archive.net/db/dlcs.json"
# English names from the game, the publisher's DLC listings, and the track list
# at https://w.atwiki.jp/djmaxinfo/pages/169.html. Keys are V-ARCHIVE song IDs.
ENGLISH_TITLES = {
    "0": "Soar ~Stay With Me~",
    "48": "Heart Beat",
    "49": "Taekwonburi",
    "101": "Ask to Wind",
    "102": "Ask to Wind ~Live Mix~",
    "103": "Every Morning",
    "104": "Piano Concerto No.1",
    "117": "Eternal Memory",
    "146": "REVENGE",
    "202": "Memory of Wind",
    "226": "Proposed, Flower, Wolf part.2",
    "246": "Proposed, Flower, Wolf",
    "247": "Come to Me",
    "248": "To You",
    "249": "Forever",
    "274": "Comet",
    "297": "I want You ~Twinkle Twinkle Sunshine~",
    "298": "Heart Beat Part.2",
    "299": "Ghost",
    "335": "Eternal Fantasy",
    "385": "Karma",
    "412": "Pit-a-Pet",
    "417": "SOUL LADY",
    "419": "Flowering",
    "420": "The Siege warfare ~Pierre Blanche, Yonce Remix~",
    "421": "Lugh Lamhfada",
    "422": "Buyeo Fortress ~Blosso Remix~",
    "423": "Young Adventurer ~SiNA Remix~",
    "424": "An old story from Grandma",
    "425": "Alliance x Empire",
    "426": "Where Legend Begin ~VoidRover Remix~",
    "427": "Cromm Cruaich",
    "428": "The Final Dance",
    "429": "Kartrider Mashup ~Cosmograph Remix~",
    "430": "Kartrider Mashup ~Pure 100% Remix~",
    "431": "Kartrider, Crazyarcade, Bubblefighter Main theme ~CHUCK Remix~",
    "442": "Memories of dreams (feat. Jisun)",
    "462": "Flowering ~Original Ver.~",
    "464": "To Be With You",
    "484": "Starlight Garden",
    "504": "Mozart Symphony No.40 1st Mvt.",
    "505": "Bambi - DJMAX Edit -",
    "516": "NB RANGERS - Destiny",
    "527": "Feel",
    "547": "To Where You Are",
    "548": "Karma ~Original Ver.~",
    "587": "Over the Starlight",
    "594": "glory MAX -to the MAXimum-",
    "620": "TRAP",
    "621": "Follow Me",
    "622": "Cold Generation",
    "623": "Growing Pains [ScreaM Records]",
    "624": "Confession in Another World ~Pan Remix~",
    "666": "MADNESS (feat. U1)",
    "702": "kohiodoshi",
    "705": "DJ_Joseon (feat. E_Omong, Pandalang)",
    "706": "Fly with me (feat. Jungmihwang)",
    "781": "Brain Attack",
    "795": "Miraesonyeo (feat. Hyeji)",
    "796": "Black Death",
    "831": "Challenge - Moonlight Bar",
    "832": "For the times to come (feat. Hyunah Choi)",
    "833": "The Piper",
    "834": "Meister Laboratory Sortie Field",
    "835": "Wind of You (feat. Hyunah Choi)",
    "836": "Silver Night ~Kapoo Remix~",
    "837": "City of tragedy, Ellerinon",
    "838": "Shallow Keep Boss ~RVNBAEK Remix~",
    "839": "At the Dawn's Edge (feat. YOUHA)",
    "840": "Elvenguard ~chomin Remix~",
    "841": "West Coast ~eeu Remix~",
    "842": "The Nest of Sky (Prey-Isys)",
    "843": "Final Pursuit ~Wicked Frontier Remix~",
    "844": "Character Stage ~PahNic Remix~ (feat. Funtwo)",
    "845": "Hendon Myre ~ned Remix~",
}
# Some older caches already have English for these songs. Keep the original
# names searchable in those caches as well as the short English names.
SONG_ALIASES = {
    "226": ("고백, 꽃, 늑대 part.2",),
    "246": ("고백, 꽃, 늑대",),
    "420": ("The Siege warfare ~Pierre Blanche Remix~",),
    "442": ("Memories of dreams",),
    "621": ("따라와",),
    "623": ("Growing Pains",),
    "705": ("DJ_Joseon",),
    "706": ("Fly with me",),
}

# Indexed by displayed rate in hundredths of a percent. The lower-rate
# anchors come from the community wiki. High-rate anchors use sample captures,
# plus the independently reported 99.80% point. Interpolation is approximate.
CURVE = {
    9000: 0.0, 9400: .20, 9541: .3604, 9630: .5367, 9700: .6738,
    9800: .83, 9891: 92.8191 / 99.99, 9903: .9374,
    9911: 94.4059 / 99.99, 9924: 82.5777 / 86.67,
    9931: 95.8447 / 99.99, 9935: 95.9981 / 99.99,
    9949: .968, 9951: 92.8428 / 95.55, 9956: 93.0020 / 95.55,
    9964: .979, 9980: .990, 9981: .991, 10000: 1.0,
}
RATES = tuple(CURVE)


def power_total(records):
    """Truncate each chart's DJ POWER to three decimals before summing."""
    return sum((Decimal(str(record.power or 0)).quantize(Decimal("0.001"), rounding=ROUND_DOWN)
                for record in records), Decimal(0))


def converted_power(total, limit):
    """Apply the current mode's conversion and round down to four decimals."""
    value = total * 10000 / Decimal(str(limit))
    return value.quantize(Decimal("0.0001"), rounding=ROUND_FLOOR)


def dj_class_name(value):
    for name, thresholds in reversed(DJ_CLASS_THRESHOLDS):
        if value >= thresholds[0]:
            if len(thresholds) > 1:
                tier = bisect.bisect_right(thresholds, value) - 1
                name += f" {('IV', 'III', 'II', 'I')[tier]}"
            return name


def power_summary(basic, new, limit, primary="converted", *, show_breakdown=True):
    """Return the highlighted score, its inline prefix, and the second line."""
    basic_total, new_total = power_total(basic), power_total(new)
    total = basic_total + new_total
    estimated = any(not row.uses_measured_power for rows in (basic, new) for row in rows)
    raw_text = f"{'≈ ' if estimated else ''}{total:.4f}"
    breakdown = f"BASIC {basic_total:.4f} + NEW {new_total:.4f}"
    prefix = f"{breakdown} = " if show_breakdown else ""
    if limit is None:
        return raw_text, prefix, "同步曲库后可计算换算值"
    value = converted_power(total, limit)
    converted = f"{value:.4f} · {dj_class_name(value)}"
    if primary == "converted":
        original_line = f"原始 {raw_text}"
        if show_breakdown:
            original_line += f" = {breakdown}"
        return converted, "", original_line
    return raw_text, prefix, f"换算后 {converted}"


def chart_cap(kind, level):
    if kind not in KINDS or not 1 <= level <= 15:
        raise ValueError("请输入 NM / HD / MX / SC 和 1–15 星。")
    if kind != "SC":
        return round(2.31 + 4.44 * level, 2)
    if level <= 8:
        return round(51.15 + 2.22 * level, 2)
    return (73.35, 77.79, 82.23, 86.67, 91.11, 95.55, 99.99)[level - 9]


def estimate(kind, level, rate):
    cap = chart_cap(kind, level)
    if rate < 9000:
        return 0.0
    axis = min(10000, rate)
    right = bisect.bisect_left(RATES, axis)
    if RATES[right] == axis:
        return round(cap * CURVE[axis], 4)
    low, high = RATES[right - 1], RATES[right]
    fraction = (axis - low) / (high - low)
    return round(cap * (CURVE[low] + (CURVE[high] - CURVE[low]) * fraction), 4)


def minimum_rate(kind, level, target, starting_rate=9000):
    """Find the first displayed rate whose estimated power strictly beats target."""
    if chart_cap(kind, level) <= target:
        return None
    for rate in range(max(9000, starting_rate), 10001):
        if estimate(kind, level, rate) > target:
            return rate
    return None


def normal_title(title):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", title).casefold())


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(value, file, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Catalog:
    def __init__(self, rows=(), dlcs=()):
        self.source_rows = tuple(rows)
        self.dlcs = list(dlcs)
        self.by_id = {}
        self.by_name = {}
        for row in self.source_rows:
            song_id = str(row["title"])
            song = dict(row, name=ENGLISH_TITLES.get(song_id, row["name"]))
            self.by_id[song_id] = song
            names = (song["name"], row["name"], *SONG_ALIASES.get(song_id, ()))
            for name in {normal_title(alias) for alias in names}:
                self.by_name.setdefault(name, []).append(song)

    @classmethod
    def download(cls, fallback_dlcs=()):
        with urllib.request.urlopen(CATALOG_URL, timeout=15) as stream:
            rows = json.load(stream)
        if not isinstance(rows, list) or not rows or "patterns" not in rows[0]:
            raise ValueError("曲库格式已变化。")
        try:
            with urllib.request.urlopen(DLC_URL, timeout=10) as stream:
                dlcs = json.load(stream)
            if not isinstance(dlcs, list) or not dlcs or not all(
                    isinstance(item, dict) and isinstance(item.get("dlcCode"), str)
                    and isinstance(item.get("ymdt"), str) for item in dlcs):
                raise ValueError("曲包列表格式已变化。")
        except (OSError, ValueError):
            dlcs = fallback_dlcs
        return cls(rows, dlcs)

    def dlc_by_release(self):
        codes = {song["dlcCode"] for song in self.by_id.values()}
        dates = {}
        for index, row in enumerate(self.dlcs):
            day = row.get("ymdt", "")[:10]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                dates[row["dlcCode"]] = (day, index)
        known = sorted((code for code in codes if code in dates), key=dates.get)
        return [(code, dates[code][0]) for code in known] + [
            (code, "") for code in sorted(codes - dates.keys())
        ]

    def match(self, name, artist="", fuzzy=False):
        query = normal_title(name)
        if not query:
            return None
        candidates = self.by_name.get(query, [])
        if len(candidates) == 1:
            return candidates[0]
        if candidates:
            same_artist = [row for row in candidates
                           if normal_title(row["composer"]) == normal_title(artist)]
            return same_artist[0] if len(same_artist) == 1 else None
        if fuzzy and len(query) >= 3:
            artist_key = normal_title(artist)
            matches = {}
            for title, songs in self.by_name.items():
                ratio = SequenceMatcher(None, query, title).ratio()
                for song in songs:
                    same_artist = bool(artist_key) and artist_key == normal_title(song["composer"])
                    if not same_artist and (len(query) < 6 or min(len(title), len(query)) < 6):
                        continue
                    if ratio >= (.72 if same_artist else .88):
                        identity = str(song["title"])
                        score = ratio + (.12 if same_artist else 0)
                        matches[identity] = max(score, matches.get(identity, 0))
            ordered = sorted(matches, key=matches.get, reverse=True)
            if ordered and (len(ordered) == 1 or matches[ordered[0]] - matches[ordered[1]] >= .06):
                return self.by_id[ordered[0]]
        return None

    def changes_from(self, previous):
        added = self.by_id.keys() - previous.by_id.keys()
        adjusted = 0
        for song_id in self.by_id.keys() & previous.by_id.keys():
            earlier = previous.by_id[song_id]["patterns"]
            for mode, charts in self.by_id[song_id]["patterns"].items():
                for kind, chart in charts.items():
                    old_chart = earlier.get(mode, {}).get(kind)
                    if old_chart and chart["level"] != old_chart["level"]:
                        adjusted += 1
        return len(added), adjusted

    @cached_property
    def dj_class_limits(self):
        caps = {mode: {group: [] for group in QUOTAS} for mode in MODES}
        for song in self.by_id.values():
            group = "NEW" if song.get("newTab") else "BASIC"
            for mode in MODES:
                for kind, chart in song["patterns"].get(mode, {}).items():
                    level = chart.get("level")
                    if kind in KINDS and isinstance(level, int) and 1 <= level <= 15:
                        caps[mode][group].append(round(chart_cap(kind, level) * 100))
        limits = {}
        for mode, groups in caps.items():
            if all(len(groups[group]) >= quota for group, quota in QUOTAS.items()):
                cents = sum(sum(sorted(groups[group], reverse=True)[:quota])
                            for group, quota in QUOTAS.items())
                limits[mode] = cents / 100
        return limits

    def suggestions(self, name, artist="", limit=12):
        query = normal_title(name)
        artist_key = normal_title(artist)
        scores = {}
        for alias, songs in self.by_name.items():
            similarity = SequenceMatcher(None, query, alias).ratio() if query else 0
            for song in songs:
                composer = normal_title(song["composer"])
                same_artist = bool(artist_key) and artist_key == composer
                title_substring = bool(query) and query in alias
                artist_substring = len(query) >= 2 and query in composer
                if similarity < .40 and not (same_artist or title_substring or artist_substring):
                    continue
                relevance = similarity + .35 * same_artist + .30 * title_substring + .10 * artist_substring
                identity = str(song["title"])
                scores[identity] = max(relevance, scores.get(identity, 0))
        return [self.by_id[identity] for identity in sorted(scores, key=scores.get, reverse=True)[:limit]]


@dataclass
class Record:
    song_id: str = ""
    title: str = ""
    artist: str = ""
    mode: str = ""
    kind: str = ""
    level: int | None = None
    score: int | None = None
    rate: int | None = None
    measured: float | None = None
    measured_level: int | None = None
    group: str = ""
    original_group: str = ""
    dlc: str = ""
    cover: str = ""
    original_image: str = ""
    source: str = ""

    @property
    def key(self):
        return self.song_id, self.mode, self.kind

    @property
    def effective_rate(self):
        return self.rate if self.rate is not None else (
            self.score // 100 if self.score is not None else None
        )

    @property
    def power(self):
        if self.uses_measured_power:
            return self.measured
        if self.kind and self.level and self.effective_rate is not None:
            return estimate(self.kind, self.level, self.effective_rate)
        return None

    @property
    def uses_measured_power(self):
        return self.measured is not None and self.measured_level in (None, self.level)

    def with_english_title(self):
        title = ENGLISH_TITLES.get(self.song_id, self.title)
        return self if title == self.title else replace(self, title=title)

    def validate(self):
        if not self.title.strip() or self.mode not in MODES or self.kind not in KINDS:
            raise ValueError("请确认曲名、键型和谱面类型。")
        if self.level is None or not 1 <= self.level <= 15:
            raise ValueError("请确认谱面等级（1–15 星）。")
        if self.group not in QUOTAS:
            raise ValueError("请选择 BASIC 或 NEW。")
        for value, maximum, label in ((self.score, 1000000, "SCORE"),
                                       (self.rate, 10000, "RATE"),
                                       (self.measured, 100, "DJ POWER")):
            if value is not None and not 0 <= value <= maximum:
                raise ValueError(f"{label} 超出范围。")
        if self.measured is not None and self.measured_level is None:
            self.measured_level = self.level
        if self.power is None and self.measured is None:
            raise ValueError("请填写 SCORE、RATE 或游戏实测 DJ POWER。")
        if not self.song_id:
            self.song_id = "custom:" + normal_title(self.title) + ":" + normal_title(self.artist)
        if not self.original_group:
            self.original_group = self.group
        return self


def enrich(record, catalog, fuzzy=False, prefer_sc=False):
    song = (catalog.by_id.get(record.song_id)
            or catalog.match(record.title, record.artist, fuzzy))
    if not song:
        return record, ""
    group = record.group or ("NEW" if song.get("newTab") else "BASIC")
    record = replace(record, song_id=str(song["title"]), title=song["name"],
                     artist=song["composer"], dlc=song["dlcCode"], group=group)
    charts = song["patterns"].get(record.mode, {})
    if record.kind:
        chart = charts.get(record.kind)
        return (replace(record, level=record.level or chart["level"])
                if chart else record), ""
    if record.measured is None or record.effective_rate is None:
        return record, ""
    candidates = []
    for kind, chart in charts.items():
        level = chart["level"]
        if record.measured <= chart_cap(kind, level) + .002:
            gap = abs(estimate(kind, level, record.effective_rate) - record.measured)
            candidates.append((gap, kind, level))
    candidates.sort()
    if not candidates:
        return record, "候选谱面与实测值不符"
    gap, kind, level = candidates[0]
    if len(candidates) == 1 or (gap <= .65 and candidates[1][0] - gap >= .3):
        return replace(record, kind=kind, level=level), ""
    sc = next((entry for entry in candidates if entry[1] == "SC"), None)
    if prefer_sc and sc and sc[0] <= gap + .30 and sc[0] <= .65:
        return replace(record, kind="SC", level=sc[2]), "有多个候选，预选 SC"
    return record, "请确认谱面类型"


def ranked(records, mode, group=None):
    eligible = (r for r in records
                if r.mode == mode and (group is None or r.group == group) and (r.power or 0) > 0)
    return sorted(eligible, key=lambda r: (r.power, r.uses_measured_power,
                                          r.score or 0, r.title), reverse=True)


class Archive:
    def __init__(self, path):
        self.path = path
        self.records, self.undo_records = {}, None
        self.favorites, self.undo_favorites = {}, None
        self.undo_settings = None
        self.apply_settings({})
        if path.exists():
            self.load(path)

    def load(self, path):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("version") != 1:
            raise ValueError("无法读取此备份版本。")
        images = payload.get("images", [])

        def deserialize(data):
            fields = dict(data)
            reference = fields.get("original_image")
            if isinstance(reference, int):
                fields["original_image"] = images[reference]
            return Record(**fields).validate().with_english_title()

        records = [deserialize(data) for data in payload["records"]]
        undo = payload.get("undo")
        if undo is not None:
            undo = [deserialize(data) for data in undo]
        self.records = {r.key: r for r in records}
        self.undo_records = None if undo is None else {r.key: r for r in undo}
        favorites = [deserialize(data) for data in payload.get("favorites", [])]
        self.favorites = {r.key: r for r in favorites}
        undo_favorites = payload.get("undo_favorites")
        self.undo_favorites = (None if undo_favorites is None else
                               {r.key: r for r in map(deserialize, undo_favorites)})
        self.apply_settings({"primary_score": "raw", **payload})
        self.undo_settings = payload.get("undo_settings")

    def settings(self):
        return {
            "profile": {"nickname": self.nickname, "avatar": self.avatar},
            "keep_images": self.keep_images,
            "owned_dlc": list(self.owned_dlc),
            "theme": dict(self.theme),
            "theme_version": 2,
            "primary_score": self.primary_score,
        }

    def apply_settings(self, settings):
        profile = settings.get("profile", {})
        self.nickname, self.avatar = profile.get("nickname", ""), profile.get("avatar", "")
        self.keep_images = bool(settings.get("keep_images"))
        self.owned_dlc = list(settings.get("owned_dlc", []))
        self.primary_score = "raw" if settings.get("primary_score") == "raw" else "converted"
        theme = settings.get("theme")
        self.theme = DEFAULT_THEME.copy()
        if isinstance(theme, dict):
            previous_accent = theme.get("accent")
            if "4B" not in theme and previous_accent != "#b3f36a":
                theme = {**theme, "4B": previous_accent}
            for role in self.theme:
                color = theme.get(role)
                if isinstance(color, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", color):
                    color = color.lower()
                    if settings.get("theme_version", 1) == 1 and color == PREVIOUS_MODE_COLORS.get(role):
                        continue
                    self.theme[role] = color

    def save_settings(self, settings):
        previous = self.settings()
        self.apply_settings(settings)
        try:
            self.save()
        except OSError:
            self.apply_settings(previous)
            raise

    def save(self, path=None):
        image_ids = {}

        def serialize(record):
            fields = asdict(record)
            if record.original_image:
                fields["original_image"] = image_ids.setdefault(record.original_image, len(image_ids))
            return fields

        records = [serialize(r) for r in self.records.values()]
        undo = self.undo_records
        prior = None if undo is None else [serialize(r) for r in undo.values()]
        favorites = [serialize(r) for r in self.favorites.values()]
        undo_favorites = self.undo_favorites
        prior_favorites = (None if undo_favorites is None else
                           [serialize(r) for r in undo_favorites.values()])
        write_json(path or self.path, {
            "version": 1, **self.settings(),
            "records": records, "undo": prior, "favorites": favorites,
            "undo_favorites": prior_favorites, "undo_settings": self.undo_settings,
            "images": list(image_ids),
        })

    def apply(self, records, remove=None, overwrite=False, favorite=False):
        previous = self.favorites if favorite else self.records
        new = dict(previous)
        if remove is not None:
            new.pop(remove, None)
        for record in records:
            record = record.validate().with_english_title()
            old = new.get(record.key)
            if (overwrite or old is None or
                self.is_better(record, old)):
                new[record.key] = record if overwrite else self.retain_capture_details(record, old)
            elif old is not None:
                new[record.key] = self.retain_capture_details(old, record)
        if new != previous:
            if favorite:
                if any(sum(r.mode == mode for r in new.values()) > FAVORITE_LIMIT for mode in MODES):
                    raise ValueError(
                        f"每种键型最多收藏 {FAVORITE_LIMIT} 张谱面。"
                        "请取消勾选部分新谱面，或先移除已有收藏，腾出足够位置后再保存。"
                    )
                self.commit(self.records, self.records, favorites=new)
            else:
                self.commit(new, previous)

    def move_favorite(self, key, offset):
        if key not in self.favorites:
            return False
        order = list(self.favorites)
        slots = [index for index, candidate in enumerate(order) if candidate[1] == key[1]]
        position = slots.index(order.index(key))
        target = position + offset
        if target == position or not 0 <= target < len(slots):
            return False
        current, destination = slots[position], slots[target]
        order[current], order[destination] = order[destination], order[current]
        return self._save_favorite_order(order)

    def sort_favorites(self, mode):
        def sort_key(key):
            power = self.favorites[key].power
            return -1 if power is None else power

        mode_order = iter(sorted((key for key in self.favorites if key[1] == mode),
                                 key=sort_key, reverse=True))
        order = [next(mode_order) if key[1] == mode else key for key in self.favorites]
        return self._save_favorite_order(order)

    def _save_favorite_order(self, order):
        if order == list(self.favorites):
            return False
        favorites = {candidate: self.favorites[candidate] for candidate in order}
        self.commit(self.records, self.records, favorites=favorites)
        return True

    @staticmethod
    def is_better(record, old):
        record_power, old_power = record.power or 0, old.power or 0
        if record.score is not None and old.score is not None:
            return (record.score, record.uses_measured_power, record_power) > (
                old.score, old.uses_measured_power, old_power)
        if record.effective_rate is not None and old.effective_rate is not None:
            return (record.effective_rate, record.uses_measured_power, record_power) > (
                old.effective_rate, old.uses_measured_power, old_power)
        return (record_power, record.uses_measured_power) > (old_power, old.uses_measured_power)

    @staticmethod
    def retain_capture_details(record, other):
        if (other is None or record.score is None or record.score != other.score
                or record.measured is None or record.measured != other.measured
                or record.measured_level != other.measured_level):
            return record
        return replace(record, rate=record.rate if record.rate is not None else other.rate,
                       original_image=record.original_image or other.original_image,
                       cover=record.cover or other.cover)

    def commit(self, records, undo, favorites=None, settings=None):
        previous = self.records, self.undo_records, self.favorites, self.undo_favorites, self.undo_settings
        previous_settings = self.settings() if settings is not None else None
        self.undo_favorites = self.favorites if undo is not None else None
        self.undo_settings = previous_settings if undo is not None else None
        if favorites is not None:
            self.favorites = favorites
        self.records, self.undo_records = records, undo
        try:
            if settings is not None:
                self.apply_settings(settings)
            self.save()
        except Exception:
            self.records, self.undo_records, self.favorites, self.undo_favorites, self.undo_settings = previous
            if previous_settings is not None:
                self.apply_settings(previous_settings)
            raise

    def undo(self):
        if self.undo_records is None:
            return False
        self.commit(self.undo_records, None, favorites=self.undo_favorites, settings=self.undo_settings)
        return True

    def clear(self, groups, reset_settings=False):
        records = {key: row for key, row in self.records.items() if (row.mode, row.group) not in groups}
        favorites = {key: row for key, row in self.favorites.items() if (row.mode, "OUT") not in groups}
        removed = len(self.records) - len(records) + len(self.favorites) - len(favorites)
        if removed or reset_settings:
            self.commit(records, self.records, favorites=favorites,
                        settings={} if reset_settings else None)
        return removed

    def save_profile(self, nickname, avatar):
        self.save_settings({**self.settings(), "profile": {"nickname": nickname, "avatar": avatar}})

    def plan_catalog_repair(self, catalog, source=None):
        repaired, review = {}, []
        corrected = merged = 0

        def place(record):
            nonlocal merged
            previous = repaired.get(record.key)
            if previous is not None:
                merged += 1
                if not self.is_better(record, previous):
                    record, previous = previous, record
            repaired[record.key] = self.retain_capture_details(record, previous)

        def canonical(record, song):
            return replace(record, song_id=str(song["title"]), title=song["name"],
                           artist=song["composer"], dlc=song["dlcCode"])

        for record in (self.records if source is None else source).values():
            song = catalog.by_id.get(record.song_id)
            if song is None and record.song_id.startswith("custom:"):
                candidate = catalog.match(record.title, record.artist)
                chart = (candidate["patterns"].get(record.mode, {}).get(record.kind)
                         if candidate else None)
                if chart:
                    if normal_title(record.artist) == normal_title(candidate["composer"]):
                        song = candidate
                    else:
                        review.append((record, candidate))
                        continue
            updated = canonical(record, song) if song else record
            corrected += updated != record
            place(updated)

        for record, song in review:
            candidate = canonical(record, song)
            previous = repaired.get(candidate.key)
            artist = normal_title(song["composer"])
            if (previous is not None and record.level == previous.level
                    and len(artist) >= 4 and normal_title(record.artist).startswith(artist)
                    and record.score is not None and record.score == previous.score
                    and record.measured is not None and record.measured == previous.measured):
                place(candidate)
                corrected += 1
            else:
                place(record)
        return repaired, corrected, merged

    def sync_catalog(self, catalog):
        def update(record):
            song = catalog.by_id.get(record.song_id)
            if song:
                chart = song["patterns"].get(record.mode, {}).get(record.kind, {})
                return replace(record, title=song["name"], artist=song["composer"],
                               dlc=song["dlcCode"], level=chart.get("level", record.level),
                               group="NEW" if song.get("newTab") else "BASIC")
            return record

        new = {key: update(record) for key, record in self.records.items()}
        favorites = {key: update(record) for key, record in self.favorites.items()}
        changed = sum(row != self.records[key] for key, row in new.items())
        changed += sum(row != self.favorites[key] for key, row in favorites.items())
        if changed:
            self.commit(new, self.records, favorites=favorites)
        return changed

    def export_csv(self, path):
        with path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            writer.writerow(("歌曲", "作者", "键型", "类型", "等级", "类别", "截图类别",
                             "DLC", "SCORE", "RATE", "DJ POWER", "来源", "游戏实测", "实测星级"))
            for record in self.records.values():
                writer.writerow((record.title, record.artist, record.mode, record.kind,
                                 record.level, record.group, record.original_group, record.dlc,
                                 record.score, format_rate(record.effective_rate),
                                 record.power, "实测" if record.uses_measured_power else
                                 ("估算" if record.power is not None else "待核"),
                                 record.measured, record.measured_level))


def format_rate(rate):
    return "" if rate is None else f"{rate / 100:.2f}%"


def encode_asset(data):
    return base64.b64encode(data).decode("ascii")
