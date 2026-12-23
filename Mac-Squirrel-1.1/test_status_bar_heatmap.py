"""热力图的纯数据测试，以及在 macOS 上运行的原生菜单测试。"""

import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import status_bar_heatmap as hm

TODAY = date(2026, 12, 16)
SPARSE = {"2026-12-15": 129, "2026-12-16": 1092}
HOURS = {TODAY.isoformat(): {"00": 80, "12": 100, "20": 912}}


class DaySnapshotTests(unittest.TestCase):
    def test_stats_and_current_hour(self):
        data = hm.build_day_snapshot(SPARSE, HOURS, today=TODAY, current_hour=21)
        self.assertEqual(len(data.bars), 24)
        self.assertEqual((data.total, data.active_hours, data.active_average), (1092, 3, 364))
        self.assertEqual((data.peak_hour, data.peak_count), (20, 912))
        self.assertTrue(data.has_hourly_data)
        self.assertEqual([b.hour for b in data.bars if b.is_peak], [20])
        self.assertEqual([b.hour for b in data.bars if b.is_current], [21])
        self.assertEqual([b.hour for b in data.bars if b.is_future], [22, 23])
        self.assertEqual([b.level for b in data.bars if b.count], [1, 1, 4])
        self.assertAlmostEqual(data.bars[20].share, 912 / 1092)

    def test_legacy_empty_and_partial_days(self):
        legacy = hm.build_day_snapshot(SPARSE, {}, TODAY - timedelta(days=1), TODAY)
        self.assertFalse(legacy.has_hourly_data)
        self.assertEqual(legacy.legacy_message, "当日暂无分时记录（总计 129 字）")
        self.assertFalse(any(b.is_current or b.is_future for b in legacy.bars))
        empty = hm.build_day_snapshot({}, {}, today=TODAY, current_hour=0)
        self.assertEqual((empty.peak_hour, empty.active_average, empty.legacy_message), (None, 0, ""))
        self.assertTrue(empty.bars[0].is_current)
        self.assertEqual(hm.build_day_snapshot({}, HOURS, today=TODAY).total, 1092)
        partial = hm.build_day_snapshot(SPARSE, {str(TODAY): {"00": 273}}, today=TODAY)
        self.assertEqual((partial.total, partial.active_average, partial.bars[0].share), (1092, 273, .25))

    def test_full_column_hit_testing(self):
        data = hm.build_day_snapshot(SPARSE, HOURS, today=TODAY)
        for bar in data.bars:
            (x, y), (w, h) = bar.rect
            self.assertIs(data.bar_at(x, y), bar)
            self.assertIs(data.bar_at(x + w - .01, y + h - .01), bar)
            self.assertIsNone(data.bar_at(x, y - 1))
            self.assertIsNone(data.bar_at(x, y + h))
        self.assertIsNone(data.bar_at(hm.BAR_X - 1, y))
        self.assertIsNone(data.bar_at(x + w, y))


class HistoryDayTests(unittest.TestCase):
    """用模拟画布测试 Tk 事件处理，不启动第二套 macOS 事件循环。"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        with patch.object(Path, "home", return_value=Path(directory.name)):
            import words_counter
        self.history = words_counter.HistoryWindow
        self.window = Mock()

    def test_year_drilldown_and_future_guard(self):
        today = date.today()
        yesterday = today - timedelta(days=1)
        window = self.window
        window._cell_lookup = {1: (str(yesterday), 0), 2: (str(today + timedelta(days=1)), None)}
        window.canvas.find_overlapping.side_effect = [(), (2,), (1,)]
        for _ in range(3):
            self.history._on_year_click(window, Mock(x=12, y=12))
        window._show_day.assert_called_once_with(yesterday)
        self.history._show_day(window, yesterday)
        self.history._show_day(window, today + timedelta(days=1))
        window._switch_tab.assert_called_once_with("day")
        self.assertEqual(window._day, yesterday)

    def test_month_cells_drill_down_only_for_past_and_present(self):
        today = date.today()
        for day, count in ((today, 0), (today - timedelta(days=1), 12), (today + timedelta(days=1), None)):
            with self.subTest(day=day), patch("tkinter.Frame") as frame, patch("tkinter.Label"):
                outer, inner, label = Mock(), Mock(), Mock()
                frame.side_effect = [outer, inner]
                inner.winfo_children.return_value = [label]
                self.history._make_day_cell(self.window, Mock(), day, count, 0, 0, 0)
                if count is None:
                    outer.bind.assert_not_called()
                    label.bind.assert_not_called()
                else:
                    event, callback = label.bind.call_args.args
                    self.assertEqual(event, "<Button-1>")
                    callback(Mock())
                    self.window._show_day.assert_called_with(day)

    def test_read_only_poll_refreshes_visible_day(self):
        import words_counter as gui

        app = Mock()
        history = Mock(spec=self.history)
        history._current_tab = "day"
        app.winfo_children.return_value = [history]
        app._stat_values = {key: Mock() for key in ("daily", "monthly", "yearly", "total")}
        app._refresh_display.side_effect = lambda: gui.Application._refresh_display(app)
        aggregate = {"daily": SPARSE, "hourly": HOURS, "monthly": {}, "yearly": {}, "total": 1221}
        with patch.object(gui, "processor") as processor:
            processor.aggregate.return_value = aggregate
            gui.Application._poll_display(app)
            history._render_day.assert_called_once_with(aggregate)
            app.after.assert_called_once_with(1500, app._poll_display)
            processor.process_data.assert_not_called()
            processor.clear_csv.assert_not_called()

    def test_summary_hover_and_legacy_message(self):
        window = self.window
        window._day = date.today() - timedelta(days=1)
        key = str(window._day)
        agg = {"daily": {key: 4723}, "hourly": {key: {"20": 912}}}
        self.history._render_day(window, agg)
        summary = window.lbl_day_summary.config.call_args.kwargs["text"]
        self.assertIn("20:00–20:59（912 字）", summary)
        window._day_plot = (68, 42, 388, 40)
        window.day_canvas.bbox.return_value = (880, 70, 910, 388)
        self.history._on_day_motion(window, Mock(x=888, y=66, x_root=900, y_root=100))
        window._show_tooltip.assert_called_once_with(914, 114, "20:00–20:59\n912 字（占当日 19.3%）")
        self.history._render_day(window, {"daily": agg["daily"]})
        window.day_canvas.winfo_width.return_value = 1000
        window.day_canvas.winfo_height.return_value = 450
        self.history._draw_day_chart(window)
        message = window.day_canvas.create_text.call_args.kwargs["text"]
        self.assertEqual(message, "当日暂无分时记录（总计 4,723 字）")
        self.assertIsNone(window._day_plot)


class SnapshotTests(unittest.TestCase):
    def test_monday_across_new_year_and_future_days(self):
        data = hm.build_snapshot({"2023-09-17": 312, "2024-01-01": 8, "2024-01-02": 9999},
                                 date(2024, 1, 1))
        self.assertEqual(len(data.cells), 112)
        self.assertEqual(data.cells[0].day, date(2023, 9, 18))
        for i, cell in enumerate(data.cells):
            self.assertEqual((cell.column, cell.row), divmod(i, 7))
            self.assertEqual(cell.day, data.cells[0].day + timedelta(days=i))
            self.assertEqual(cell.row, cell.day.weekday())
            self.assertEqual(cell.visible, i <= 105)
        self.assertTrue(all(c.count == c.level == 0 for c in data.cells[-6:]))
        self.assertEqual((data.total, data.active_days, data.peak), (8, 1, 8))

    def test_leap_day_and_sunday(self):
        data = hm.build_snapshot({"2024-02-29": 8}, date(2024, 3, 3))
        self.assertTrue(all(c.visible for c in data.cells))
        self.assertEqual(data.cells[-4].day, date(2024, 2, 29))
        self.assertEqual(data.cells[-4].count, 8)
        self.assertEqual(data.cells[-1].day, data.today)

    def test_empty_and_non_positive(self):
        for daily in ({}, {"2026-12-15": -1, "2026-12-16": 0}):
            data = hm.build_snapshot(daily, TODAY)
            self.assertEqual({c.level for c in data.cells}, {0})
            self.assertEqual((data.today_count, data.total, data.active_days, data.active_average,
                              data.peak, data.streak), (0, 0, 0, 0, 0, 0))

    def test_sparse_distribution_and_floor(self):
        data = hm.build_snapshot(SPARSE, TODAY)
        self.assertEqual([c.level for c in data.cells if c.count], [1, 4])
        self.assertEqual((data.today_count, data.streak, data.total), (1092, 2, 1221))
        self.assertEqual((data.active_days, data.active_average, data.peak), (2, 610.5, 1092))
        tiny = hm.build_snapshot({"2026-12-16": 1}, TODAY)
        self.assertEqual(max(c.level for c in tiny.cells), 1)

    def test_outlier_does_not_compress_ordinary_days(self):
        counts = [200, 700, 1100, 1600] * 25
        daily = {(TODAY - timedelta(days=i)).isoformat(): n for i, n in enumerate(counts)}
        daily[TODAY.isoformat()] = 10_000_000
        data = hm.build_snapshot(daily, TODAY)
        self.assertEqual({c.count: c.level for c in data.cells if c.count},
                         {200: 1, 700: 2, 1100: 3, 1600: 4, 10_000_000: 4})
        self.assertEqual(data.peak, 10_000_000)

    def test_streak_can_end_yesterday_and_extend_before_grid(self):
        daily = {(TODAY - timedelta(days=i)).isoformat(): 1 for i in range(1, 130)}
        data = hm.build_snapshot(daily, TODAY)
        self.assertEqual((data.streak, data.active_days), (129, 107))
        daily["2026-12-15"] = 0
        self.assertEqual(hm.build_snapshot(daily, TODAY).streak, 0)
        daily[TODAY.isoformat()] = 4
        self.assertEqual(hm.build_snapshot(daily, TODAY).streak, 1)

    def test_months_skip_short_leading_fragment_and_future_month(self):
        self.assertEqual(hm.build_snapshot({}, TODAY).month_labels,
                         ((0, "9月"), (4, "10月"), (8, "11月"), (13, "12月")))
        self.assertNotIn((15, "12月"), hm.build_snapshot({}, date(2026, 11, 30)).month_labels)
        for i in range(366):
            data = hm.build_snapshot({}, date(2024, 1, 1) + timedelta(days=i))
            previous = -2
            for column, label in data.month_labels:
                self.assertGreaterEqual(column - previous, 2)
                first = next(c for c in data.cells if c.visible and f"{c.day.month}月" == label)
                self.assertEqual(first.column, column)
                previous = column

    def test_hit_testing_skips_corners_gaps_outside_and_future(self):
        data = hm.build_snapshot(SPARSE, TODAY)
        self.assertEqual(data.cells[0].rect, ((46, 82), (13, 13)))
        self.assertEqual(data.cells[-1].rect, ((301, 184), (13, 13)))
        for cell in data.cells:
            (x, y), (w, h) = cell.rect
            self.assertEqual(data.cell_at(x + w / 2, y + h / 2), cell if cell.visible else None)
            self.assertIsNone(data.cell_at(x, y))
            self.assertIsNone(data.cell_at(x + w, y + 2))
            self.assertIsNone(data.cell_at(x + 2, y + h + 1))
        for point in [(0, 0), (hm.GRID_X - 1, hm.GRID_Y), (52, 70), (52, 197),
                      (52, 211), (hm.WIDTH, hm.HEIGHT)]:
            self.assertIsNone(data.cell_at(*point))


@unittest.skipIf(hm.NS is None, "需要 macOS AppKit")
class NativeMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        hm.NS.NSApplication.sharedApplication()

    def setUp(self):
        self.view = hm.HeatmapMenuView.alloc().init()
        self.view.set_snapshot(hm.build_snapshot(SPARSE, TODAY))

    def event(self, cell, kind):
        (x, y), (w, h) = cell.rect
        return self.point_event(x + w / 2, y + h / 2, kind)

    def point_event(self, x, y, kind):
        point = self.view.convertPoint_toView_((x, y), None)
        return hm.NS.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
            kind, point, 0, 0, 0, None, 1, 1, 0
        )

    def click(self, x, y):
        self.view.mouseDown_(self.point_event(x, y, hm.NS.NSEventTypeLeftMouseDown))

    def test_toggle_navigation_and_close(self):
        view = self.view
        self.click(285, 22)
        self.assertTrue(view.day_mode)
        self.click(301, 43)
        self.assertEqual(view.day_snapshot.day, TODAY)
        self.click(219, 43)
        self.assertEqual(view.day_snapshot.day, TODAY - timedelta(days=1))
        self.assertTrue(view.day_snapshot.legacy_message)
        self.click(301, 43)
        self.assertEqual(view.day_snapshot.day, TODAY)
        self.click(219, 43)
        self.click(260, 43)
        self.assertEqual(view.day_snapshot.day, TODAY)
        self.click(219, 43)
        hm.StatusMenuDelegate.alloc().initWithView_refresh_(view, Mock()).menuDidClose_(None)
        self.assertTrue(view.day_mode)
        self.assertEqual(view.day_snapshot.day, TODAY)
        self.click(233, 22)
        self.assertFalse(view.day_mode)

    def test_pinned_day_drilldown_and_hour_pin_refresh(self):
        view = self.view
        cell = view.snapshot.cells[-6]
        view.mouseDown_(self.event(cell, hm.NS.NSEventTypeLeftMouseDown))
        self.click(285, 22)
        self.assertEqual(view.day_snapshot.day, cell.day)
        self.assertFalse(view.pinned)
        self.click(301, 43)
        view.set_snapshot(view.snapshot, SPARSE, HOURS)
        bar = view.day_snapshot.bars[20]
        click = self.event(bar, hm.NS.NSEventTypeLeftMouseDown)
        view.mouseDown_(click)
        view.mouseExited_(click)
        view.mouseMoved_(self.event(view.day_snapshot.bars[0], hm.NS.NSEventTypeMouseMoved))
        self.assertEqual(view.focus, bar)
        view.set_snapshot(view.snapshot, SPARSE, {str(TODAY): {"20": 999}})
        self.assertEqual(view.focus.count, 999)
        view.mouseDown_(click)
        self.assertFalse(view.pinned)
        view.mouseExited_(click)
        self.assertIsNone(view.focus)

    def test_day_retina_render_both_appearances(self):
        ns = hm.NS
        view = self.view
        view.set_snapshot(view.snapshot, SPARSE, HOURS)
        self.click(285, 22)
        bar = view.day_snapshot.bars[20]
        view.mouseMoved_(self.event(bar, ns.NSEventTypeMouseMoved))
        self.assertEqual(view.focus, bar)
        for name in (ns.NSAppearanceNameAqua, ns.NSAppearanceNameDarkAqua):
            view.setAppearance_(ns.NSAppearance.appearanceNamed_(name))
            rep = ns.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
                None, 2 * hm.WIDTH, 2 * hm.HEIGHT, 8, 4, True, False, ns.NSCalibratedRGBColorSpace, 0, 0
            )
            rep.setSize_(view.bounds().size)
            view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
            x = 2 * bar.rect[0][0] + hm.BAR_PITCH
            peak = rep.colorAtX_y_(x, 210)
            self.assertGreater(peak.blueComponent(), peak.redComponent() + .3)
            self.assertNotEqual(peak, rep.colorAtX_y_(x, 320))
            self.assertEqual(rep.colorAtX_y_(32, 40).redComponent() > .5, name == ns.NSAppearanceNameAqua)

    def test_hover_pin_refresh_and_close(self):
        ns = hm.NS
        menu = ns.NSMenu.alloc().init()
        item = ns.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("", None, "")
        item.setView_(self.view)
        menu.addItem_(item)
        refresh = Mock()
        delegate = hm.StatusMenuDelegate.alloc().initWithView_refresh_(self.view, refresh)
        menu.setDelegate_(delegate)
        menu.delegate().menuWillOpen_(menu)
        refresh.assert_called_once_with()
        self.assertIs(menu.itemAtIndex_(0).view(), self.view)
        self.assertTrue(self.view.trackingAreas()[0].options() & ns.NSTrackingMouseMoved)

        today = self.view.snapshot.cells[-5]
        move = self.event(today, ns.NSEventTypeMouseMoved)
        click = self.event(today, ns.NSEventTypeLeftMouseDown)
        self.view.mouseMoved_(move)
        self.assertEqual(self.view.focus.count, 1092)
        self.view.mouseExited_(move)
        self.assertIsNone(self.view.focus)
        self.view.mouseDown_(click)
        self.view.mouseMoved_(self.event(self.view.snapshot.cells[0], ns.NSEventTypeMouseMoved))
        self.view.mouseExited_(move)
        self.assertTrue(self.view.pinned)
        self.assertEqual(self.view.focus, today)
        self.view.set_snapshot(hm.build_snapshot({TODAY.isoformat(): 1500}, TODAY))
        self.assertEqual(self.view.focus.count, 1500)
        self.view.mouseDown_(click)
        self.assertFalse(self.view.pinned)
        self.view.mouseDown_(click)
        delegate.menuDidClose_(menu)
        self.assertIsNone(self.view.focus)
        self.assertFalse(self.view.pinned)

    def test_retina_render_in_both_appearances(self):
        ns = hm.NS
        view = self.view
        self.assertEqual(tuple(view.bounds().size), (336, 232))
        view.mouseMoved_(self.event(view.snapshot.cells[-6], ns.NSEventTypeMouseMoved))
        for name in (ns.NSAppearanceNameAqua, ns.NSAppearanceNameDarkAqua):
            view.setAppearance_(ns.NSAppearance.appearanceNamed_(name))
            rep = ns.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
                None, 2 * hm.WIDTH, 2 * hm.HEIGHT, 8, 4, True, False, ns.NSCalibratedRGBColorSpace, 0, 0
            )
            rep.setSize_(view.bounds().size)
            view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
            top = rep.colorAtX_y_(32, 40)
            bottom = rep.colorAtX_y_(32, 420)
            self.assertEqual(top.redComponent() > 0.5, name == ns.NSAppearanceNameAqua)
            self.assertGreater(top.greenComponent(), bottom.greenComponent())
            self.assertEqual(rep.colorAtX_y_(16, 12).alphaComponent(), 0)
            # 0.5 pt 分割线应叠在卡片上，不可用半透明像素替换卡片。
            divider = rep.colorAtX_y_(80, 116)
            self.assertGreater(divider.alphaComponent(), 0.9)
            self.assertNotEqual(divider, rep.colorAtX_y_(80, 115))
            # 上下相邻的悬停格、今日格左侧，焦点环实色，今日细环半透明。
            hovered, today = view.snapshot.cells[-6:-4]
            (x, y), (_, h) = hovered.rect
            focus_ring = rep.colorAtX_y_(2 * x - 2, 2 * y + h)
            today_ring = rep.colorAtX_y_(2 * x - 2, 2 * today.rect[0][1] + h)
            self.assertGreater(focus_ring.alphaComponent(), today_ring.alphaComponent())
            for cell in view.snapshot.cells[-7:]:
                (x, y), (w, h) = cell.rect
                color = rep.colorAtX_y_(2 * x + w, 2 * y + h)
                # 纵向渐变在同一行对比，未来日期应透出卡片底色。
                background = rep.colorAtX_y_(32, 2 * y + h)
                self.assertEqual(color.alphaComponent() > 0.99, cell.visible)
                if not cell.visible:
                    self.assertAlmostEqual(color.greenComponent(), background.greenComponent(), delta=0.01)
                self.assertGreater(color.blueComponent(), color.redComponent())

    def test_rumps_menu_and_main_thread_refresh(self):
        import rumps
        import wc_core

        # status_bar_app 导入时就会加载配置。所有文件和后台服务都在导入前隔离。
        with tempfile.TemporaryDirectory() as root, \
                patch.object(Path, "home", return_value=Path(root)), \
                patch("rumps.rumps.application_support", return_value=root), \
                patch.object(wc_core, "bus", Mock()):
            import status_bar_app as sb

            source = Mock()
            source.aggregate.return_value = {"daily": {}}
            with patch.object(sb, "processor", source), patch.object(sb, "ENABLE_POLLER", False), \
                    patch.object(sb.StatusBarApp, "_setup_observer"), \
                    patch.object(sb.StatusBarApp, "_start_auto_clear_scheduler"):
                app = sb.StatusBarApp()
                # 和 rumps.App.run 一样绑定所有按钮，保持测试进程在事件循环外。
                for register in getattr(rumps.clicked, "*buttons", []):
                    register(app)
                menu = app._menu._menu
                menu.update()
                self.assertEqual(app.title, "📝 0")
                self.assertIs(menu.delegate(), app._menu_delegate)
                self.assertIs(menu.itemAtIndex_(0), app._heatmap_item)
                self.assertIs(app._heatmap_item.view(), app._heatmap_view)
                self.assertTrue(app._heatmap_item.isEnabled())
                self.assertEqual([i for i, item in enumerate(menu.itemArray()) if item.isSeparatorItem()],
                                 [1, 6])
                commands = [item for item in menu.itemArray()[2:] if not item.isSeparatorItem()]
                self.assertEqual([item.title() for item in commands],
                                 ["打开详细数据", "配置文件夹与日志", "手动清除CSV", "设置…", "GitHub", "退出"])
                for item in commands:
                    self.assertTrue(item.isEnabled())
                    self.assertIsNotNone(app.menu[item.title()].callback)
                for n in (129, 1092):
                    source.aggregate.return_value = {"daily": {date.today().isoformat(): n}}
                    menu.delegate().menuWillOpen_(menu)
                    self.assertEqual((app.title, app._heatmap_view.snapshot.today_count), (f"📝 {n:,}", n))
                    self.assertEqual(menu.numberOfItems(), 9)
                    menu.delegate().menuDidClose_(menu)

                source.aggregate.return_value = {"daily": {date.today().isoformat(): 1700},
                                                 "hourly": {str(date.today()): {"13": 1700}}}
                thread = threading.Thread(target=app.update_title)
                thread.start()
                thread.join()
                self.assertEqual(app.title, "📝 1,092")
                self.assertFalse(app._heatmap_view.day_snapshot.has_hourly_data)
                hm.NS.NSRunLoop.currentRunLoop().runUntilDate_(hm.NS.NSDate.dateWithTimeIntervalSinceNow_(0.05))
                self.assertEqual((app.title, app._heatmap_view.snapshot.today_count), ("📝 1,700", 1700))
                self.assertEqual(app._heatmap_view.day_snapshot.bars[13].count, 1700)


if __name__ == "__main__":
    unittest.main()
