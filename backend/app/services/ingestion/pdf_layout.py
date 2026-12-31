"""Extract text and ruled tables without rasterizing embedded images."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LTChar, LTFigure, LTImage, LTLine, LTRect
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage

from app.core.errors import ValidationDomainError

type Rule = tuple[int, int, int]
type Table = list[list[str | None]]


@dataclass
class Layout:
    words: list[dict[str, Any]] = field(default_factory=list)
    images: int = 0
    horizontal: set[Rule] = field(default_factory=set)
    vertical: set[Rule] = field(default_factory=set)

    def tables(self) -> list[Table]:
        """Find separate grids from continuous borders, including adjacent boxed cells."""
        vertical = _joined(self.vertical)
        horizontal = _joined(self.horizontal)
        if len(vertical) * len(horizontal) > 1_000_000:
            raise ValidationDomainError("PDF page has too many intersecting rules.")
        rows: dict[tuple[int, int], list[int]] = defaultdict(list)
        for y, left, right in horizontal:
            rows[left, right].append(y)
        tables: list[Table] = []
        work = 0
        for (left, right), ys in sorted(rows.items(), key=lambda item: min(item[1])):
            ys.sort()
            group: list[int] = []
            previous: list[int] = []
            for top, bottom in pairwise(ys):
                xs = sorted(
                    {
                        x
                        for x, start, end in vertical
                        if left <= x <= right and start <= top and end >= bottom
                    }
                )
                if len(xs) < 2 or xs[0] != left or xs[-1] != right:
                    xs = []
                if group and (xs != previous or group[-1] != top):
                    work += len(self.words) + len(group) * len(previous)
                    if work > 2_000_000:
                        raise ValidationDomainError("PDF page exceeds table layout limit.")
                    tables.append(self._grid(previous, group))
                    group = []
                if xs:
                    if not group:
                        group.append(top)
                    group.append(bottom)
                previous = xs
            if group:
                work += len(self.words) + len(group) * len(previous)
                if work > 2_000_000:
                    raise ValidationDomainError("PDF page exceeds table layout limit.")
                tables.append(self._grid(previous, group))
        return tables

    def _grid(self, xs: list[int], ys: list[int]) -> Table:
        cells: Table = [[None] * (len(xs) - 1) for _ in pairwise(ys)]
        for word in self.words:
            x = (word["x0"] + word["x1"]) / 2
            y = (word["top"] + word["bottom"]) / 2
            if xs[0] <= x < xs[-1] and ys[0] <= y < ys[-1]:
                row = cells[bisect_right(ys, y) - 1]
                j = bisect_right(xs, x) - 1
                row[j] = f"{row[j] or ''} {word['text']}".strip()
        return cells


def _joined(rules: set[Rule]) -> list[Rule]:
    edges: list[Rule] = []
    for axis, start, end in sorted(rules):
        if edges and edges[-1][0] == axis and edges[-1][2] + 1 >= start:
            _, a, b = edges.pop()
            edges.append((axis, a, max(b, end)))
        else:
            edges.append((axis, start, end))
    return edges


def read_layout(page: PDFPage, max_chars: int, page_number: int) -> Layout:
    resources = PDFResourceManager(caching=False)
    device = PDFPageAggregator(resources)
    try:
        PDFPageInterpreter(resources, device).process_page(page)
        layout = device.get_result()
    finally:
        device.close()

    result = Layout()
    stack = list(layout)
    chars: list[LTChar] = []
    while stack:
        item = stack.pop()
        if isinstance(item, LTFigure):
            stack.extend(item)
        elif isinstance(item, LTImage):
            result.images += 1
        elif isinstance(item, LTChar):
            chars.append(item)
            if len(chars) > max_chars:
                raise ValidationDomainError(f"PDF page {page_number} extracted text exceeds limit.")
        elif isinstance(item, (LTLine, LTRect)):
            left, right = round(item.x0), round(item.x1)
            top, bottom = round(layout.y1 - item.y1), round(layout.y1 - item.y0)
            if isinstance(item, LTRect) or left == right:
                result.vertical.update((x, top, bottom) for x in {left, right} if top < bottom)
            if isinstance(item, LTRect) or top == bottom:
                result.horizontal.update((y, left, right) for y in {top, bottom} if left < right)

    # Build words in visual order, retaining font and size changes for code and headings.
    word: dict[str, Any] | None = None
    for char in sorted(reversed(chars), key=lambda c: (-round(c.y1, 1), c.x0)):
        text = char.get_text()
        if text.isspace():
            word = None
            continue
        y = layout.y1 - char.y1
        if (
            word is None
            or abs(y - word["top"]) > 3
            or char.x0 - word["x1"] > 3
            or char.fontname != word["fontname"]
            or char.size != word["size"]
        ):
            word = dict(
                text="",
                x0=char.x0,
                top=y,
                bottom=layout.y1 - char.y0,
                fontname=char.fontname,
                size=char.size,
            )
            result.words.append(word)
        word["text"] += text
        word["x1"] = char.x1
    return result
