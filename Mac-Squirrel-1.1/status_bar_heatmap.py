"""状态栏菜单的 16 周输入热力图。日期、色阶和命中检测均可独立于 AppKit 使用。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil
from typing import Mapping

WEEKS = 16
DAYS = 7
WEEKDAYS = "一二三四五六日"
WIDTH, HEIGHT = 336, 232
GRID_X, GRID_Y = 46, 82
CELL_SIZE, PITCH, RADIUS = 13, 17, 3.25


@dataclass(frozen=True)
class HeatmapCell:
    day: date
    column: int
    row: int
    count: int
    level: int
    visible: bool

    @property
    def rect(self):
        """左上角为原点，单位为 pt，与翻转坐标系下的 NSView 一致。"""
        return ((GRID_X + self.column * PITCH, GRID_Y + self.row * PITCH),
                (CELL_SIZE, CELL_SIZE))


@dataclass(frozen=True)
class HeatmapSnapshot:
    today: date
    cells: tuple[HeatmapCell, ...]  # 按列排列，周一到周日
    month_labels: tuple[tuple[int, str], ...]
    today_count: int
    streak: int
    total: int
    active_days: int
    peak: int

    @property
    def active_average(self) -> float:
        return self.total / self.active_days if self.active_days else 0.0

    def cell_at(self, x: float, y: float) -> HeatmapCell | None:
        column, dx = divmod(x - GRID_X, PITCH)
        row, dy = divmod(y - GRID_Y, PITCH)
        if not (0 <= column < WEEKS and 0 <= row < DAYS):
            return None
        if dx >= CELL_SIZE or dy >= CELL_SIZE:
            return None
        # 圆角处只响应有颜色的部分，格子之间的留白不属于任意一天。
        corner_x = max(0, RADIUS - min(dx, CELL_SIZE - dx))
        corner_y = max(0, RADIUS - min(dy, CELL_SIZE - dy))
        if corner_x ** 2 + corner_y ** 2 > RADIUS ** 2:
            return None
        cell = self.cells[int(column) * DAYS + int(row)]
        return cell if cell.visible else None


def _scale_ceiling(active: list[int]) -> int:
    """仅有一两天时用最大值。之后取下侧 90 分位，避免单日极值主导色阶。"""
    if len(active) <= 2:
        return max(700, max(active, default=0))
    return max(700, sorted(active)[(len(active) - 1) * 9 // 10])


def _level(count: int, ceiling: int) -> int:
    if count <= 0:
        return 0
    return min(4, ceil(4 * count / ceiling))


def build_snapshot(daily: Mapping[str, int], today: date | None = None) -> HeatmapSnapshot:
    """从聚合后的 ISO 日期字典生成快照。今日未输入时，连续天数从昨天算起，
    并允许连续记录早于图表左端。其余指标只统计图内可见日期。
    """
    today = today or date.today()
    start = today - timedelta(days=(WEEKS - 1) * DAYS + today.weekday())

    def count_on(day):
        return max(0, int(daily.get(day.isoformat(), 0) or 0))

    dates = [start + timedelta(days=i) for i in range(WEEKS * DAYS)]
    counts = [count_on(day) if day <= today else 0 for day in dates]
    active = [value for value in counts if value > 0]
    ceiling = _scale_ceiling(active)
    cells = []
    labels = []
    for index, (day, count) in enumerate(zip(dates, counts)):
        column, row = divmod(index, DAYS)
        cells.append(HeatmapCell(day, column, row, count, _level(count, ceiling), day <= today))
        if day <= today and (day == start or day.day == 1):
            # 开头不足两列的残月让位给下一个月。
            if labels and column - labels[-1][0] < 2:
                labels.pop()
            labels.append((column, f"{day.month}月"))

    today_count = count_on(today)
    cursor = today if today_count else today - timedelta(days=1)
    streak = 0
    while count_on(cursor):
        streak += 1
        cursor -= timedelta(days=1)
    return HeatmapSnapshot(
        today=today, cells=tuple(cells), month_labels=tuple(labels),
        today_count=today_count, streak=streak, total=sum(active),
        active_days=len(active), peak=max(active, default=0),
    )


try:
    import AppKit as NS
    import objc
except ImportError:
    NS = None


if NS is not None:
    def _color(rgb, alpha=1.0):
        return NS.NSColor.colorWithSRGBRed_green_blue_alpha_(
            (rgb >> 16) / 255, ((rgb >> 8) & 255) / 255, (rgb & 255) / 255, alpha
        )

    @dataclass(frozen=True)
    class _Palette:
        card: NS.NSGradient
        border: NS.NSColor
        primary: NS.NSColor
        secondary: NS.NSColor
        accent: NS.NSColor
        badge: NS.NSColor
        badge_border: NS.NSColor
        empty_border: NS.NSColor
        levels: tuple[NS.NSColor, ...]

    _LIGHT = _Palette(
        card=NS.NSGradient.alloc().initWithStartingColor_endingColor_(
            _color(0xF8FBFF, 0.95), _color(0xEDF5FF, 0.94)
        ),
        border=_color(0x8EB8E8, 0.42),
        primary=_color(0x102E54), secondary=_color(0x49698E),
        accent=_color(0x0060CE), badge=_color(0xD9EBFF),
        badge_border=_color(0x0060CE, 0.18), empty_border=_color(0x92B6DC, 0.28),
        levels=tuple(map(_color, (0xE6F0FC, 0xAFD6FF, 0x64ADFF, 0x247FF0, 0x0855C4))),
    )
    _DARK = _Palette(
        card=NS.NSGradient.alloc().initWithStartingColor_endingColor_(
            _color(0x142844, 0.93), _color(0x0D1B30, 0.93)
        ),
        border=_color(0x7EC0FF, 0.30),
        primary=_color(0xF1F8FF), secondary=_color(0xA6C4E6),
        accent=_color(0x85CEFF), badge=_color(0x193F69),
        badge_border=_color(0x85CEFF, 0.24), empty_border=_color(0x74ADE3, 0.18),
        levels=tuple(map(_color, (0x213852, 0x205A9F, 0x167EE5, 0x42ADFF, 0x96DEFF))),
    )
    _LEFT, _RIGHT = 22, WIDTH - 22
    _REGULAR = NS.NSFontWeightRegular
    _SEMIBOLD = NS.NSFontWeightSemibold

    def _rounded(rect, radius, fill, border=None, width=0.5):
        # 卡片和空格使用内描边，让 0.5 pt 细线在 Retina 上恰好占一个像素。
        if fill is not None and border is not None:
            rect = NS.NSInsetRect(rect, width / 2, width / 2)
            radius -= width / 2
        path = NS.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)
        if isinstance(fill, NS.NSGradient):
            # 翻转坐标系中，90° 沿圆角路径从上向下渐变。
            fill.drawInBezierPath_angle_(path, 90)
        elif fill is not None:
            fill.setFill()
            path.fill()
        if border is not None:
            border.setStroke()
            path.setLineWidth_(width)
            path.stroke()

    def _label(text, x, center_y, size, color, *, weight=_REGULAR, align="left", limit=None):
        """按文字实际尺寸对齐。长数字缩小字号，避免挤占另一侧读数。"""
        string = NS.NSString.stringWithString_(text)
        attrs = {
            NS.NSFontAttributeName: NS.NSFont.monospacedDigitSystemFontOfSize_weight_(size, weight),
            NS.NSForegroundColorAttributeName: color,
        }
        width, height = string.sizeWithAttributes_(attrs)
        if limit and width > limit:
            size *= limit / width
            attrs[NS.NSFontAttributeName] = NS.NSFont.monospacedDigitSystemFontOfSize_weight_(size, weight)
            width, height = string.sizeWithAttributes_(attrs)
        if align == "right":
            x -= width
        elif align == "center":
            x -= width / 2
        string.drawAtPoint_withAttributes_((round(x * 2) / 2, round(center_y * 2 - height) / 2), attrs)
        return x + width

    def _draw_header(data, palette):
        _label("今日字数", _LEFT, 20, 11, palette.secondary)
        end = _label(f"{data.today_count:,}", _LEFT - 1, 40, 24, palette.primary,
                     weight=_SEMIBOLD, limit=124)
        _label("字", end + 4, 44, 12, palette.secondary)
        badge = f"连续 {data.streak} 天" if data.streak else "今日待开启"
        badge_width = 72 + max(0, len(str(data.streak)) - 2) * 7
        _rounded(((_RIGHT - badge_width, 15), (badge_width, 19)), 9.5,
                 palette.badge, palette.badge_border)
        _label(badge, _RIGHT - badge_width / 2, 24, 11, palette.accent,
               weight=_SEMIBOLD, align="center")
        _label(f"近 {WEEKS} 周 · {data.total:,} 字", _RIGHT, 44, 11, palette.secondary,
               align="right", limit=143)
        palette.accent.colorWithAlphaComponent_(0.14).setFill()
        NS.NSRectFillUsingOperation(((_LEFT, 58), (_RIGHT - _LEFT, 0.5)),
                                    NS.NSCompositingOperationSourceOver)

    def _swatch(rect, radius, level, palette):
        border = palette.empty_border if level == 0 else None
        _rounded(rect, radius, palette.levels[level], border)

    def _draw_grid(data, focus, palette):
        for column, text in data.month_labels:
            x = min(GRID_X + column * PITCH, _RIGHT - 23)
            _label(text, x, GRID_Y - 12, 10, palette.secondary)
        for row in range(0, DAYS, 2):
            y = GRID_Y + row * PITCH + CELL_SIZE / 2
            _label(WEEKDAYS[row], _LEFT + 6, y, 10, palette.secondary, align="center")
        for cell in data.cells:
            if not cell.visible:
                continue
            _swatch(cell.rect, RADIUS, cell.level, palette)
            if cell == focus:
                ring = NS.NSInsetRect(cell.rect, -1.25, -1.25)
                _rounded(ring, RADIUS + 1.25, None, palette.accent.colorWithAlphaComponent_(0.22), 3)
                _rounded(ring, RADIUS + 1.25, None, palette.accent, 1.5)
            elif cell.day == data.today:
                _rounded(NS.NSInsetRect(cell.rect, -1, -1), RADIUS + 1,
                         None, palette.accent.colorWithAlphaComponent_(0.55), 1)

    def _draw_footer(data, focus, palette):
        y = 211
        if focus is None:
            text = f"活跃 {data.active_days} 天 · 峰值 {data.peak:,} 字"
            _label(text, _LEFT, y, 10.5, palette.secondary, limit=198)
        else:
            _swatch(((_LEFT, y - 4), (8, 8)), 2, focus.level, palette)
            text = f"{focus.day} 周{WEEKDAYS[focus.row]} · {focus.count:,} 字"
            _label(text, _LEFT + 13, y, 10.5, palette.primary, limit=185)
        _label("少", _RIGHT - 83, y, 10, palette.secondary)
        for level in range(5):
            _swatch(((_RIGHT - 68 + level * 11, y - 4), (8, 8)), 2, level, palette)
        _label("多", _RIGHT, y, 10, palette.secondary, align="right")

    class HeatmapMenuView(NS.NSView):
        def init(self):
            return self.initWithFrame_(((0, 0), (WIDTH, HEIGHT)))

        def initWithFrame_(self, frame):
            self = objc.super(HeatmapMenuView, self).initWithFrame_(frame)
            if self is None:
                return None
            self.snapshot = build_snapshot({})
            self.focus = None
            self.pinned = False
            options = (NS.NSTrackingMouseEnteredAndExited | NS.NSTrackingMouseMoved
                       | NS.NSTrackingActiveAlways | NS.NSTrackingInVisibleRect
                       | NS.NSTrackingEnabledDuringMouseDrag)
            tracking = NS.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                NS.NSZeroRect, options, self, None
            )
            self.addTrackingArea_(tracking)
            return self

        def isFlipped(self):
            return True

        def viewDidChangeEffectiveAppearance(self):
            objc.super(HeatmapMenuView, self).viewDidChangeEffectiveAppearance()
            self.setNeedsDisplay_(True)

        @objc.python_method
        def set_snapshot(self, snapshot):
            if self.focus is not None:
                if self.snapshot.today == snapshot.today:
                    self.focus = snapshot.cells[self.focus.column * DAYS + self.focus.row]
                else:
                    self.reset_selection()
            self.snapshot = snapshot
            self.setNeedsDisplay_(True)

        @objc.python_method
        def reset_selection(self):
            self.focus = None
            self.pinned = False
            self.setNeedsDisplay_(True)

        @objc.python_method
        def _event_cell(self, event):
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            return self.snapshot.cell_at(point.x, point.y)

        def mouseEntered_(self, event):
            self.mouseMoved_(event)

        def mouseMoved_(self, event):
            if self.pinned:
                return
            cell = self._event_cell(event)
            if cell != self.focus:
                self.focus = cell
                self.setNeedsDisplay_(True)

        def mouseExited_(self, event):
            if not self.pinned:
                self.reset_selection()

        def mouseDown_(self, event):
            cell = self._event_cell(event)
            self.pinned = cell is not None and not (self.pinned and cell == self.focus)
            self.focus = cell
            self.setNeedsDisplay_(True)

        def drawRect_(self, rect):
            dark = NS.NSAppearanceNameDarkAqua
            match = self.effectiveAppearance().bestMatchFromAppearancesWithNames_(
                [NS.NSAppearanceNameAqua, dark]
            )
            palette = _DARK if match == dark else _LIGHT
            _rounded(((8, 6), (WIDTH - 16, HEIGHT - 12)), 12, palette.card, palette.border)
            _draw_header(self.snapshot, palette)
            _draw_grid(self.snapshot, self.focus, palette)
            _draw_footer(self.snapshot, self.focus, palette)

    class StatusMenuDelegate(NS.NSObject, protocols=[objc.protocolNamed("NSMenuDelegate")]):
        def initWithView_refresh_(self, view, refresh):
            self = objc.super(StatusMenuDelegate, self).init()
            if self is not None:
                self.view = view
                self.refresh = refresh
            return self

        def menuWillOpen_(self, menu):
            self.refresh()

        def menuDidClose_(self, menu):
            self.view.reset_selection()
