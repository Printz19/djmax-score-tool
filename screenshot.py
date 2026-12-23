"""Local OCR for the three 16:9 DJMAX score layouts."""

import re
from dataclasses import dataclass
from io import BytesIO

import cv2
import numpy as np
from PIL import Image, ImageOps
from rapidocr_onnxruntime import RapidOCR

from djpower import Catalog, Record, encode_asset, enrich, normal_title


@dataclass
class Draft:
    record: Record
    note: str = ""
    chosen: bool = True
    needs_link: bool = False
    captured_kind: str = ""
    captured_level: int | None = None


def score_from(text):
    match = re.search(r"(?<!\d)[\d,. ]{6,}(?!\d)", text)
    if match:
        value = int(re.sub(r"\D", "", match.group()) or "0")
        if 0 < value <= 1000000:
            return value
    return None


def decimal_from(text, decimals):
    text = text.replace(",", ".").replace(" ", "")
    match = re.search(rf"(?<!\d)(\d{{1,3}}\.\d{{{decimals}}})(?!\d)", text)
    if match:
        value = float(match.group(1))
        if 0 <= value <= 100:
            return value
    return None


def mode_from(text):
    match = re.search(r"[4568]", text)
    return match.group() + "B" if match else ""


class ScreenshotReader:
    def __init__(self):
        self.ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        # The recognizer accepts dynamic widths. Most score fields need less
        # padding than the default 320-pixel recognition input.
        self.ocr.text_rec.rec_image_shape = [3, 48, 192]

    @staticmethod
    def crop(frame, rect):
        x, y, right, bottom = rect
        return frame[y:bottom, x:right]

    def lines(self, frame, rect, scale=1):
        crop = self.crop(frame, rect)
        if scale != 1:
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        result, _ = self.ocr(crop, use_cls=False)
        return [line[1] for line in (result or [])]

    def single(self, frame, rects, maximize=False):
        crops = []
        for rect in rects:
            crop = self.crop(frame, rect)
            if maximize:
                gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                gray = cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX)
                crop = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
            crops.append(crop)
        results, _ = self.ocr.text_rec(crops)
        return [row[0].strip() for row in results]

    @staticmethod
    def level(frame, x, y, step, size):
        # Filled SC stars are saturated magenta or blue. Unfilled stars are dark.
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        for index in range(15):
            left = round(x + index * step)
            patch = hsv[y:y + size, left:left + size]
            mask = (patch[:, :, 0] > 94) & (patch[:, :, 1] > 125) & (patch[:, :, 2] > 100)
            if np.count_nonzero(mask) < size * size * .09:
                return index or None
        return 15

    def read(self, image_bytes, catalog=None, keep_image=False, layout="auto", progress=None):
        catalog = catalog or Catalog()
        report = progress or (lambda _fraction, _stage: None)
        with Image.open(BytesIO(image_bytes)) as source:
            image = ImageOps.exif_transpose(source)
            if abs(image.width / image.height - 16 / 9) > .035:
                raise ValueError("请使用完整的 16:9 游戏截图。")
            image = image.convert("RGB").resize((1920, 1080), Image.Resampling.LANCZOS)
        frame = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
        report(.08, "判断截图类型")
        if layout == "auto":
            tab, header = self.single(frame, [(697, 134, 849, 167), (154, 19, 315, 60)])
            tab = normal_title(tab)
            if "djpower" in tab or "top100" in tab:
                layout = "top"
            else:
                right_power, right_score = self.single(frame, [(1694, 185, 1801, 216),
                                                               (1694, 218, 1795, 239)])
                if decimal_from(right_power, 4) and score_from(right_score):
                    layout = "top"
                elif "freestyle" in normal_title(header) or self.left_score(frame) is not None:
                    layout = "select"
                else:
                    layout = "result"
        if layout == "top":
            drafts = self.top(frame, catalog, report)
        elif layout == "select":
            report(.28, "读取当前谱面和成绩")
            drafts = [self.selection(frame)]
        else:
            report(.28, "读取结算成绩")
            drafts = [self.result(frame)]
        report(.93, "匹配曲库")
        if layout != "top":
            record = drafts[0].record
            if not catalog.match(record.title, record.artist):
                rect = (778, 541, 1508, 586) if layout == "select" else (776, 14, 1340, 47)
                likely = catalog.match(record.title, record.artist, fuzzy=True)
                x, y, _, bottom = rect
                refined = self.single(frame, [rect], maximize=True)
                refined.extend(self.single(frame, [(x, y, 1040, bottom)]))
                for title in refined:
                    exact = catalog.match(title, record.artist)
                    if exact and (likely is None or exact["title"] == likely["title"]):
                        record.title = title
                        break
        original = encode_asset(image_bytes) if keep_image else ""
        for draft in drafts:
            record = draft.record
            draft.captured_kind, draft.captured_level = record.kind, record.level
            record.original_image = original
            draft.record, draft.note = enrich(record, catalog, prefer_sc=True)
            if not draft.record.song_id:
                draft.needs_link = True
                candidate = catalog.match(record.title, record.artist, fuzzy=True)
                draft.note = (f"候选 {candidate['name']} · {candidate['composer']}" if candidate
                              else "请选择曲库歌曲")
            if not draft.record.title or not draft.record.mode or not draft.record.kind:
                missing = "、".join(name for value, name in ((draft.record.title, "曲名"),
                                      (draft.record.mode, "键型"), (draft.record.kind, "谱面"))
                                   if not value)
                if missing:
                    draft.note = " · ".join(filter(None, (draft.note, f"请补全 {missing}")))
            if record.measured is None:
                draft.note = ("缺少实测 DJ POWER" + (" · " + draft.note if draft.note else ""))
        return drafts

    def left_score(self, frame):
        text, = self.single(frame, [(175, 557, 296, 581)], True)
        return score_from(text)

    def selection(self, frame):
        power_rect = (175, 632, 305, 660)
        mode, title, artist, kind, score, rate, power = self.single(frame, [
            (87, 124, 169, 196), (778, 541, 1508, 586), (87, 369, 335, 399),
            (494, 487, 536, 515), (175, 557, 296, 581),
            (175, 582, 296, 608), power_rect,
        ])
        kind = kind.upper() if kind.upper() in ("SC", "NM", "HD", "MX") else ""
        rate = decimal_from(rate, 2)
        measured = decimal_from(power, 4)
        if measured is None:
            # Wider fields in the same OCR batch can add spurious characters to the number.
            power, = self.single(frame, [power_rect])
            measured = decimal_from(power, 4)
        return Draft(Record(title=title, artist=artist, mode=mode_from(mode), kind=kind,
                            level=self.level(frame, 103, 531, 24.3, 21) if kind == "SC" else None,
                            score=score_from(score), rate=None if rate is None else round(rate * 100),
                            measured=measured, source="曲库"))

    def top(self, frame, catalog, report):
        report(.22, "读取榜单分数")
        mode, = self.single(frame, [(698, 20, 752, 76)])
        draft = self.selection(frame).record
        positions = [183 + index * 70 for index in range(11)]
        numbers = self.single(frame, [
            rect for y in positions for rect in ((1694, y + 2, 1801, y + 33),
                                                  (1694, y + 35, 1795, y + 56),
                                                  (1545, y + 27, 1590, y + 47))
        ])
        rows = [(decimal_from(power, 4), score_from(score), group)
                for power, score, group in zip(numbers[::3], numbers[1::3], numbers[2::3])]
        matching = [i for i, (power, score, _) in enumerate(rows)
                    if draft.score is not None and score == draft.score
                    and draft.measured is not None and power == draft.measured]
        selected = matching[0] if len(matching) == 1 else None
        report(.55, "读取曲名和作者")
        texts = self.single(frame, [
            rect for i, y in enumerate(positions)
            for rect in ((777, y + 4, 1505, y + (44 if i == selected else 34)),
                         (777, y + 32, 1110, y + 54))
        ])
        unresolved = [i for i in range(len(rows))
                      if not catalog.match(*texts[i * 2:i * 2 + 2])]
        if unresolved:
            report(.78, "复核识别不清的曲名")
            retry_rects = [(777, positions[i] + 4, 1040,
                            positions[i] + (44 if i == selected else 34)) for i in unresolved]
            for index, narrow in zip(unresolved, self.single(frame, retry_rects)):
                offset = index * 2
                title, artist = texts[offset:offset + 2]
                exact = catalog.match(narrow, artist)
                likely = catalog.match(title, artist, fuzzy=True)
                if exact and (likely is None or likely["title"] == exact["title"]):
                    texts[offset] = narrow
        drafts = []
        for index, (measured, points, group) in enumerate(rows):
            title, artist = texts[index * 2:index * 2 + 2]
            if not catalog.match(title, artist):
                y = positions[index]
                detected = self.lines(frame, (777, y + 3, 1510,
                                              y + (45 if index == selected else 35)), 1.5)
                alternative = " ".join(detected)
                if alternative and (catalog.match(alternative, artist)
                                    or not catalog.match(title, artist, fuzzy=True)):
                    title = alternative
            if not title and points is None and measured is None:
                continue
            if "NEW" in group.upper():
                category = "NEW"
            elif "BAS" in group.upper():
                category = "BASIC"
            else:
                category = ""
            selected_row = (index == selected or
                            (index in matching and
                             normal_title(title) == normal_title(draft.title)))
            record = Record(title=title, artist=draft.artist if selected_row else artist,
                            mode=mode_from(mode) or draft.mode,
                            kind=draft.kind if selected_row else "",
                            level=draft.level if selected_row else None,
                            rate=draft.rate if selected_row else None,
                            score=points, measured=measured, group=category,
                            original_group=category, source="TOP 100")
            drafts.append(Draft(record))
        return drafts

    def result(self, frame):
        mode, title, artist, kind, score, rate, power = self.single(frame, [
            (73, 24, 132, 103), (776, 14, 1340, 47), (776, 44, 1130, 74),
            (724, 84, 791, 107), (781, 707, 1136, 799),
            (895, 598, 1026, 643), (912, 903, 1040, 945),
        ])
        kind = kind.upper() if kind.upper() in ("SC", "NM", "HD", "MX") else ""
        rate = decimal_from(rate, 2)
        return Draft(Record(title=title, artist=artist, mode=mode_from(mode), kind=kind,
                            level=self.level(frame, 812, 83, 27.1, 23) if kind == "SC" else None,
                            score=score_from(score), rate=None if rate is None else round(rate * 100),
                            measured=decimal_from(power, 4), source="结算"))
