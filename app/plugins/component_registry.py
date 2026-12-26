"""Trusted card families and data-only meter contributions, scoped to one window."""
from app.ui.localization import tr
from app.plugins.extension_store import verify


def families():
    return {
        ":readings": (("value",), tr("数值读数", "Readings"), tr("单通道实时数值、单位和断流提示。", "Live values, units and stale-data warnings.")),
        ":motion": (("imu", "accel"), tr("空间姿态", "Motion"), tr("IMU 姿态、六轴融合和加速度轨迹。", "IMU orientation, sensor fusion and acceleration trails.")),
        ":controls": (("button", "slider"), tr("交互控制", "Controls"), tr("按钮与滑条。发送命令前需在图卡上单独授权。", "Buttons and sliders. Sending requires separate arming.")),
    }


class ComponentRegistry:
    def __init__(self, store, config):
        self.store = store
        self.groups = families()
        self.builtins = {k: dict(id=k, kind="component", version="1.0.0", name=v[1],
                                 description=v[2], bundled=True) for k, v in self.groups.items()}
        self.builtins[":can-load"] = dict(id=":can-load", kind="analysis", version="1.0.0", bundled=True,
            name=tr("CAN 负载趋势", "CAN load chart"),
            description=tr("在 INFINICAN 中查看最近 60 秒估算负载。停用不影响帧接收和统计。", "Plot the last 60 seconds of estimated bus load without changing reception."))
        from app.plugins.can_workbench import contributions
        self.builtins.update(contributions())
        saved = config.get("disabled_plugins", [])
        self.disabled = {key for key in saved if isinstance(key, str)} if isinstance(saved, list) else set()
        self.reload()

    def reload(self):
        self.owners = {kind: key for key, (kinds, _, _) in self.groups.items() for kind in kinds}
        self.meters = {}
        for key, item in self.store.installed.items():
            if item["kind"] == "component":
                kind = "meter:" + key
                self.owners[kind] = key
                self.meters[kind] = verify(item, self.store.payload(item))

    def available(self, kind):
        return kind == "plot" or (kind in self.owners and self.owners[kind] not in self.disabled)

    def kinds(self):
        return ["plot", *(kind for kind in self.owners if self.available(kind))]

    def change(self, main, key, enabled):
        if key in (":can", ":dm-can"):
            main.can_workbench.check(key, enabled)
        if enabled:
            self.disabled.discard(key)
        else:
            self.disabled.add(key)
        if key in (":can", ":dm-can", ":can-load", ":motor-dm", ":motor-dji"):
            main.can_workbench.sync()
            main._schedule_save()
            return
        self.reload()
        for ws in main.workspaces:
            changed = False
            for index, old in enumerate(list(ws["panels"])):
                kind = getattr(old, "kind", "")
                if self.owners.get(kind) != key and kind != "meter:" + key:
                    continue
                cfg = dict(old.to_dict(), id=old.card_id)
                if old.arm:
                    old.arm.setChecked(False)
                old.permission.clear()
                old.hide()
                replacement = main._create_panel(cfg, ws)
                ws["panels"].pop()
                ws["panels"][index] = replacement
                if ws["maximized"] is old:
                    ws["maximized"] = replacement
                old.deleteLater()
                changed = True
            if changed:
                main._reflow_workspace(ws)
        main.refresh_library()
        main._schedule_save()
