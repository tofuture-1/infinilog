"""Built-in CAN contributions. Keep retained frames when unmounting the UI."""
from app.can.can_panel import CanPanel
from app.ui.localization import tr


def contributions():
    return {
        ":motor-dm": dict(id=":motor-dm", kind="analysis", version="1.0.0", bundled=True,
            name=tr("达妙电机调试", "DM motor"), description=tr("MIT 反馈、量程与温度曲线", "MIT readings, ranges and temperature trends")),
        ":motor-dji": dict(id=":motor-dji", kind="analysis", version="1.0.0", bundled=True,
            name=tr("DJI 电机调试", "DJI motor"), description=tr("M2006、M3508、GM6020 的 CAN 反馈与单次点动", "CAN feedback and single pulses for M2006, M3508 and GM6020")),
        ":can": dict(id=":can", kind="workbench", version="1.0.0", bundled=True,
                     name=tr("CAN 工作台", "CAN workbench"),
                     description=tr("帧列表、筛选、ID 聚合与导出。停用时保留本次会话数据。", "Frames, filters, ID summary and export. Session data survives deactivation.")),
        ":dm-can": dict(id=":dm-can", kind="adapter", version="1.0.0", bundled=True,
                        name=tr("达妙 USB2CANFD", "DM USB2CANFD"),
                        description=tr("通过独立进程接收 CAN 和 CAN FD 帧。停用后仍可分析已有帧。", "Receive CAN and CAN FD via a helper process. Retained frames remain available offline.")),
    }


class CanWorkbench:
    def __init__(self, main, root, settings, skin):
        self.main = main
        panel = self.panel = CanPanel(root, main.cfg.get("can_library", ""), main.center_pages)
        main.data_bus.register("can", panel.read_can)
        panel.session.stream = main.data_bus.streams["can"]
        rates = main.cfg.get("can_rates")
        if isinstance(rates, list) and len(rates) == 2 and all(type(v) is int and 10000 <= v <= 8000000 for v in rates):
            panel.rate_override = tuple(rates)
        panel.settings.clicked.connect(settings)
        panel.apply_skin(skin)
        panel.device_order.setChecked(main.cfg.get("can_device_order") is True)
        main.center_pages.addWidget(panel)
        main.workbench_tabs.currentChanged.connect(self._select)
        self.sync()

    def _select(self, index):
        if index == 1 and self.panel.adapter and not self.panel.devices.count():
            self.panel.discover()

    def check(self, key, enabled):
        if not enabled and key in (":can", ":dm-can") and self.panel.operation:
            raise ValueError(tr("请先停止 CAN 采集或等待设备操作结束。", "Stop CAN capture or wait for the device operation."))

    def sync(self):
        main, panel = self.main, self.panel
        enabled = main.extension_active(":can")
        if enabled != panel.mounted:
            panel.mounted = enabled
            if enabled:
                main.center_pages.addWidget(panel)
                main.workbench_tabs.addTab("INFINICAN" if main.workbench_tabs.tabText(0) == "INFINILOG" else "CAN")
                panel.timer.start()
            else:
                main.workbench_tabs.setCurrentIndex(0)
                main.workbench_tabs.removeTab(1)
                main.center_pages.removeWidget(panel)
                panel.hide()
                panel.timer.stop()
        panel.set_adapter(enabled and main.extension_active(":dm-can"))
        panel.enable_load_chart(enabled and main.extension_active(":can-load"))
        from app.plugins.motor_tools import MotorPage
        for key, title in ((":motor-dm", tr("达妙电机", "DM motor")), (":motor-dji", tr("DJI 电机", "DJI motor"))):
            active = enabled and main.extension_active(key)
            if active and key not in panel.motor_pages:
                page = MotorPage(main, panel, key == ":motor-dm")
                panel.motor_pages[key] = page
                panel.pages.addTab(page, title)
            elif not active and key in panel.motor_pages:
                page = panel.motor_pages.pop(key)
                page.timer.stop()
                panel.pages.removeTab(panel.pages.indexOf(page))
                page.controls.deleteLater()
                page.deleteLater()
        if not enabled or not panel.adapter:
            panel._refresh()
        if hasattr(main, "workspace_strip") and main.workbench_tabs.currentIndex() == 1:
            main.workspace_strip.sync_can()
