"""状态栏的 16 周热力图和天视图。日期、色阶和命中检测均可独立于 AppKit 使用。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import ceil
from typing import Mapping

WEEKS = 16
DAYS = 7
WEEKDAYS = "一二三四五六日"
WIDTH, HEIGHT = 336, 232
GRID_X, GRID_Y = 46, 82
CELL_SIZE, PITCH, RADIUS = 13, 17, 3.25
BAR_X, BAR_TOP, BAR_BASE, BAR_PITCH = 50, 76, 173, 11
SWITCH_X, SWITCH_Y, SEGMENT_WIDTH, SWITCH_HEIGHT = 206, 11, 54, 22
NAV_TOP, NAV_BOTTOM, ARROW_WIDTH = 34, 56, 26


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


@dataclass(frozen=True)
class HourBar:
    hour: int
    count: int
    level: int
    is_peak: bool
    is_current: bool
    is_future: bool
    share: float

    @property
    def interval(self):
        return f"{self.hour:02d}:00–{self.hour:02d}:59"

    @property
    def rect(self):
        """命中范围包括整列空白与柱间留白。"""
        return ((BAR_X + self.hour * BAR_PITCH, BAR_TOP), (BAR_PITCH, BAR_BASE - BAR_TOP))


@dataclass(frozen=True)
class DayHourlySnapshot:
    day: date
    today: date
    bars: tuple[HourBar, ...]
    total: int
    active_hours: int
    peak_hour: int | None
    peak_count: int
    active_average: float

    @property
    def has_hourly_data(self):
        return self.active_hours > 0

    @property
    def legacy_message(self):
        if self.total and not self.has_hourly_data:
            return f"当日暂无分时记录（总计 {self.total:,} 字）"
        return ""

    @property
    def axis_max(self):
        # 上限取两段等长的整刻度，小字数也能显示整数中线。
        step = 10 ** (len(str(self.peak_count)) - 1)
        unit = 2 if step < 100 else step
        if step >= 100 and self.peak_count <= step * 4:
            unit //= 2
        return unit * max(1, ceil(self.peak_count / unit))

    def bar_at(self, x: float, y: float) -> HourBar | None:
        if BAR_TOP <= y < BAR_BASE and BAR_X <= x < BAR_X + 24 * BAR_PITCH:
            return self.bars[int((x - BAR_X) // BAR_PITCH)]
        return None


def build_day_snapshot(daily: Mapping[str, int], hourly: Mapping[str, Mapping[str, int]],
                       target_day: date | None = None, today: date | None = None,
                       current_hour: int | None = None) -> DayHourlySnapshot:
    now = datetime.now()
    today = today or now.date()
    day = min(target_day or today, today)
    if current_hour is None:
        current_hour = now.hour
    key = day.isoformat()
    hours = hourly.get(key, {})
    counts = [max(0, int(hours.get(f"{h:02d}", 0) or 0)) for h in range(24)]
    recorded = sum(counts)
    # 升级前可能清理过 CSV，分时只覆盖当日一部分。占比用全天，时均用可定位的记录。
    total = max(int(daily.get(key, 0) or 0), recorded)
    active = sum(count > 0 for count in counts)
    peak = max(counts)
    peak_hour = counts.index(peak) if peak else None
    bars = tuple(
        HourBar(hour=h, count=count, level=_level(count, peak), is_peak=h == peak_hour,
                is_current=day == today and h == current_hour,
                is_future=day == today and h > current_hour,
                share=count / total if total else 0.0)
        for h, count in enumerate(counts)
    )
    return DayHourlySnapshot(day, today, bars, total, active, peak_hour, peak,
                             recorded / active if active else 0.0)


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

    def _draw_switch(day_mode, palette):
        rect = ((SWITCH_X, SWITCH_Y), (SEGMENT_WIDTH * 2, SWITCH_HEIGHT))
        _rounded(rect, 11, palette.badge, palette.badge_border)
        left = SWITCH_X + int(day_mode) * SEGMENT_WIDTH
        shadow = palette.accent.colorWithAlphaComponent_(0.18)
        _rounded(((left + 1.5, SWITCH_Y + 2), (SEGMENT_WIDTH - 3, 19)), 9.5, shadow)
        colors = (0x295A91, 0x204574) if palette is _DARK else (0xFFFFFF, 0xF5FAFF)
        slider = NS.NSGradient.alloc().initWithStartingColor_endingColor_(*map(_color, colors))
        _rounded(((left + 1.5, SWITCH_Y + 1.5), (SEGMENT_WIDTH - 3, 18.5)), 9.25,
                 slider, palette.badge_border)
        for index, title in enumerate(("热力", "天视图")):
            selected = index == int(day_mode)
            _label(title, SWITCH_X + (index + 0.5) * SEGMENT_WIDTH, 22, 10.5,
                   palette.accent if selected else palette.secondary, align="center",
                   weight=_SEMIBOLD if selected else _REGULAR)

    def _draw_header(data, palette):
        day_mode = isinstance(data, DayHourlySnapshot)
        _draw_switch(day_mode, palette)
        if day_mode:
            day = data.day
            today = day == data.today
            title = (f"今日 · {day.month}月{day.day}日" if today
                     else f"{day} 周{WEEKDAYS[day.weekday()]}")
            count = data.total
            _label("‹", SWITCH_X + ARROW_WIDTH / 2, 43, 17, palette.accent, align="center")
            _label("今天" if today else day.strftime("%m-%d"), SWITCH_X + SEGMENT_WIDTH,
                   44, 11, palette.secondary, weight=_SEMIBOLD, align="center")
            next_color = palette.secondary.colorWithAlphaComponent_(0.35) if today else palette.accent
            _label("›", _RIGHT - ARROW_WIDTH / 2, 43, 17, next_color, align="center")
        else:
            title = "今日字数"
            count = data.today_count
            text = f"连续 {data.streak} 天 · 近 {WEEKS} 周 {data.total:,} 字"
            _label(text, _RIGHT, 44, 10.5, palette.secondary, align="right", limit=167)
        _label(title, _LEFT, 20, 11, palette.secondary)
        end = _label(f"{count:,}", _LEFT - 1, 40, 24, palette.primary, weight=_SEMIBOLD,
                     limit=148 if day_mode else 104)
        _label("字", end + 4, 44, 12, palette.secondary)
        palette.accent.colorWithAlphaComponent_(0.14).setFill()
        NS.NSRectFillUsingOperation(((_LEFT, 58), (_RIGHT - _LEFT, 0.5)),
                                    NS.NSCompositingOperationSourceOver)

    def _tick_label(value):
        for divisor, unit in ((1_000_000, "m"), (1000, "k")):
            if value >= divisor:
                return f"{value / divisor:g}{unit}"
        return str(value)

    def _draw_day(data, focus, palette):
        height = BAR_BASE - BAR_TOP
        if data.legacy_message:
            _label(data.legacy_message, WIDTH / 2, BAR_TOP + height / 2, 12,
                   palette.secondary, align="center", limit=280)
            return
        maximum = data.axis_max
        for tick in (0, maximum // 2, maximum):
            y = round(BAR_BASE - height * tick / maximum)
            _label(_tick_label(tick), BAR_X - 7, y, 9.5, palette.secondary, align="right", limit=26)
            palette.accent.colorWithAlphaComponent_(0.17 if tick == 0 else 0.11).setFill()
            NS.NSRectFillUsingOperation(((BAR_X, y), (_RIGHT - BAR_X, 0.5)),
                                        NS.NSCompositingOperationSourceOver)
        for bar in data.bars:
            x = BAR_X + (bar.hour + 0.5) * BAR_PITCH
            selected = bar == focus
            if selected:
                _rounded(((x - 5.5, BAR_TOP - 4), (11, height + 6)), 4,
                         palette.accent.colorWithAlphaComponent_(0.12))
            if bar.count:
                h = max(3, round(2 * height * bar.count / maximum) / 2)
                color = palette.levels[min(bar.level, 3)]
                if bar.is_peak or selected:
                    color = _color(0x96DEFF if palette is _DARK else 0x0064E8)
                top = color.blendedColorWithFraction_ofColor_(0.29, NS.NSColor.whiteColor())
                bottom = color.blendedColorWithFraction_ofColor_(0.22, palette.levels[2])
                gradient = NS.NSGradient.alloc().initWithStartingColor_endingColor_(top, bottom)
                width = 9 if selected else 8
                # 将下圆角裁到基线，保留平底和圆顶。
                NS.NSGraphicsContext.saveGraphicsState()
                NS.NSRectClip(((BAR_X, BAR_TOP), (_RIGHT - BAR_X, height)))
                _rounded(((x - width / 2, BAR_BASE - h), (width, h + 3)), 3,
                         gradient, palette.accent if selected else None, 1)
                NS.NSGraphicsContext.restoreGraphicsState()
            else:
                alpha = 0.09 if bar.is_future else 0.23
                tick = palette.accent if selected else palette.accent.colorWithAlphaComponent_(alpha)
                _rounded(((x - 3.5, BAR_BASE - 2), (7, 2)), 1, tick)
            if bar.is_current:
                _rounded(((x - 1.75, BAR_BASE + 4), (3.5, 3.5)), 1.75, palette.accent)
            if bar.hour in (0, 6, 12, 18, 23):
                _label(f"{bar.hour:02d}", x, 189, 10, palette.secondary, align="center")

        if focus is None:
            peak = (f"{data.peak_hour:02d}时 ({data.peak_count:,} 字)"
                    if data.has_hourly_data else "—")
            text = f"活跃 {data.active_hours} 时段 · 峰值 {peak}"
            _label(text, _LEFT, 211, 10.5, palette.secondary, limit=200)
            right = f"时均 {data.active_average:,.0f} 字"
        else:
            _swatch(((_LEFT, 207), (8, 8)), 2, focus.level, palette)
            _label(f"{focus.interval} · {focus.count:,} 字", _LEFT + 13, 211, 10.5,
                   palette.primary, limit=185)
            right = f"占当日 {focus.share:.1%}"
        _label(right, _RIGHT, 211, 10.5, palette.accent, align="right", limit=88)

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
            self.daily = {}
            self.hourly = {}
            self.day_snapshot = build_day_snapshot({}, {})
            self.day_mode = False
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
        def set_snapshot(self, snapshot, daily=None, hourly=None):
            self.daily = daily if daily is not None else {
                cell.day.isoformat(): cell.count for cell in snapshot.cells if cell.visible
            }
            self.hourly = hourly or {}
            rollover = self.snapshot.today != snapshot.today
            self.snapshot = snapshot
            if rollover:
                self.reset_selection()
                return
            self._load_day(self.day_snapshot.day)
            if self.focus is not None:
                if self.day_mode:
                    self.focus = self.day_snapshot.bars[self.focus.hour]
                else:
                    self.focus = snapshot.cells[self.focus.column * DAYS + self.focus.row]
            self.setNeedsDisplay_(True)

        @objc.python_method
        def _load_day(self, day):
            self.day_snapshot = build_day_snapshot(self.daily, self.hourly, day, self.snapshot.today)

        @objc.python_method
        def reset_selection(self):
            self._load_day(self.snapshot.today)
            self._clear_focus()

        @objc.python_method
        def _clear_focus(self):
            self.focus = None
            self.pinned = False
            self.setNeedsDisplay_(True)

        @objc.python_method
        def _hit(self, x, y):
            if self.day_mode:
                if self.day_snapshot.legacy_message:
                    return None
                return self.day_snapshot.bar_at(x, y)
            return self.snapshot.cell_at(x, y)

        def mouseEntered_(self, event):
            self.mouseMoved_(event)

        def mouseMoved_(self, event):
            if self.pinned:
                return
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            focus = self._hit(point.x, point.y)
            if focus != self.focus:
                self.focus = focus
                self.setNeedsDisplay_(True)

        def mouseExited_(self, event):
            if not self.pinned:
                self._clear_focus()

        def mouseDown_(self, event):
            x, y = self.convertPoint_fromView_(event.locationInWindow(), None)
            if SWITCH_X <= x < _RIGHT:
                if SWITCH_Y <= y < SWITCH_Y + SWITCH_HEIGHT:
                    day_mode = x >= SWITCH_X + SEGMENT_WIDTH
                    if self.day_mode != day_mode:
                        if day_mode:
                            self._load_day(self.focus.day if self.pinned else self.snapshot.today)
                        self.day_mode = day_mode
                        self._clear_focus()
                    return
                if self.day_mode and NAV_TOP <= y < NAV_BOTTOM:
                    day = self.day_snapshot.day
                    if x < SWITCH_X + ARROW_WIDTH:
                        if day == date.min:
                            return
                        day -= timedelta(days=1)
                    elif x >= _RIGHT - ARROW_WIDTH:
                        if day >= self.snapshot.today:
                            return
                        day += timedelta(days=1)
                    else:
                        day = self.snapshot.today
                    self._load_day(day)
                    self._clear_focus()
                    return
            focus = self._hit(x, y)
            self.pinned = focus is not None and not (self.pinned and focus == self.focus)
            self.focus = focus
            self.setNeedsDisplay_(True)

        def drawRect_(self, rect):
            dark = NS.NSAppearanceNameDarkAqua
            match = self.effectiveAppearance().bestMatchFromAppearancesWithNames_(
                [NS.NSAppearanceNameAqua, dark]
            )
            palette = _DARK if match == dark else _LIGHT
            _rounded(((8, 6), (WIDTH - 16, HEIGHT - 12)), 12, palette.card, palette.border)
            if self.day_mode:
                _draw_header(self.day_snapshot, palette)
                _draw_day(self.day_snapshot, self.focus, palette)
            else:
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
