from copy import deepcopy

from PySide6 import QtCore, QtWidgets

import app.ui.card_layout as tree
from app.ui.components import CARD_MIME, Component
from app.ui.localization import tr


class LayoutMixin:
    def _workspace_state(self, ws):
        cards = [dict(p.to_dict(), id=p.card_id) for p in ws["panels"]]
        return {"name":ws["name"], "id":ws["id"], "layout_locked":ws["locked"],
                "layout":deepcopy(ws["tree"]), "panels":cards}

    def _active_ws(self):
        return self.workspaces[self.current_workspace] if self.workspaces else None

    def _remember(self, ws):
        ws["undo"] = (ws["undo"] + [self._workspace_state(ws)])[-12:]

    def _undo_layout(self):
        ws = self._active_ws()
        if not ws or ws["locked"] or not ws["undo"]:
            return
        ws["maximized"] = None
        state = ws["undo"].pop()
        for panel in ws["panels"]:
            if isinstance(panel, Component):
                panel.release()
            panel.hide()
            panel.deleteLater()
        ws["panels"].clear()
        for card in state["panels"]:
            self._create_panel(card,ws)
        ws["tree"] = state["layout"]
        self._reflow_workspace(ws)
        self._schedule_save()

    def _lock_workspace(self, locked):
        ws = self._active_ws()
        if not ws:
            return
        ws["locked"] = locked
        self._sync_lock(ws)
        self._refresh_tab_buttons()
        self._schedule_save()

    def _sync_lock(self, ws):
        if ws is self._active_ws():
            with QtCore.QSignalBlocker(self.lock_btn):
                self.lock_btn.setChecked(ws["locked"])
            self.lock_btn.setToolTip(tr("解锁当前工作区布局","Unlock layout") if ws["locked"] else tr("锁定当前工作区布局","Lock layout"))
        for card in ws["panels"]:
            card.grip.setEnabled(not ws["locked"])
            card.close_btn.setEnabled(not ws["locked"])
            if hasattr(card,"new_btn"):
                card.new_btn.setEnabled(not ws["locked"])
        for splitter in [ws["splitter"], *ws["splitter"].findChildren(QtWidgets.QSplitter)]:
            for i in range(1, splitter.count()):
                splitter.handle(i).setEnabled(not ws["locked"])
        ws["bottom_handle"].setEnabled(not ws["locked"])

    def _add_component(self, kind, target=None, side="right"):
        ws = self._active_ws()
        if not ws or ws["locked"] or not self.components.available(kind) or len(ws["panels"])>=32 or self.workbench_tabs.currentIndex():
            return
        self._remember(ws)
        target = target or ws["maximized"] or ws["panels"][-1]
        cfg = {"type": kind}
        if kind == "plot":
            cfg["channels"] = list(range(min(4,self.channel_count)))
        card = self._create_panel(cfg,ws)
        if not self._split_card(ws, target, card, side):
            ws["tree"] = tree.insert(ws["tree"],target.card_id,card.card_id,side)
            ws["maximized"] = None
            self._reflow_workspace(ws)
        self._schedule_save()
        return card

    def _split_card(self, ws, target, card, side):
        # Keep sibling plots mounted. Existing splitter callbacks reference their
        # layout nodes, so mutate only the target leaf in the current tree.
        if ws["maximized"] or not isinstance(ws["tree"], dict):
            return False
        parent = target.parentWidget()
        if not isinstance(parent, QtWidgets.QSplitter):
            return False
        index = parent.indexOf(target)
        stack = [ws["tree"]]
        while stack:
            children = stack.pop()["children"]
            if target.card_id in children:
                break
            stack.extend(node for node in children if isinstance(node, dict))
        else:
            return False
        if index < 0 or children.index(target.card_id) != index:
            return False
        node = tree.insert(target.card_id, target.card_id, card.card_id, side)
        axis = QtCore.Qt.Orientation
        split = QtWidgets.QSplitter(axis.Horizontal if node["axis"] == "h" else axis.Vertical)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(8)
        if parent.replaceWidget(index, split) is None:
            split.deleteLater()
            return False
        children[index] = node
        card.set_maximized(False)
        card.set_closable(True)
        for key in node["children"]:
            widget = target if key == target.card_id else card
            split.addWidget(widget)
            widget.show()
        split.setSizes([5000, 5000])

        def moved():
            if not ws["locked"]:
                node["sizes"] = [max(1, size) for size in split.sizes()]
                self._schedule_save()

        split.splitterMoved.connect(moved)
        self._sync_lock(ws)
        return True

    def _card_event(self, target, event):
        ws = self._active_ws()
        if ws and target is ws["host"]:
            if event.type() == QtCore.QEvent.Type.DragLeave:
                self.drop_hint.hide()
                return False
            if not ws["locked"] and event.mimeData().hasFormat(CARD_MIME):
                if event.type() == QtCore.QEvent.Type.Drop:
                    self.drop_hint.hide()
                    self._add_component(bytes(event.mimeData().data(CARD_MIME)).decode("ascii","ignore"))
                event.acceptProposedAction()
                return True
            return False
        if not ws or target not in ws["panels"]:
            return False
        kind = event.type()
        events = QtCore.QEvent.Type
        if kind == events.DragLeave:
            self.drop_hint.hide()
            return False
        mime = event.mimeData()
        channel = "application/x-infinilog-channel"
        if isinstance(target, Component) and target.available and mime.hasFormat(channel):
            try:
                index = int(bytes(mime.data(channel)))
            except ValueError:
                return False
            if 0 <= index < len(self.channel_names):
                event.acceptProposedAction()
                if kind == events.Drop:
                    QtCore.QTimer.singleShot(0, target, lambda: target.configure(dropped=index))
                return True
        new = mime.hasFormat(CARD_MIME)
        source = event.source()
        if not new and source not in ws["panels"]:
            return False
        self.drop_hint.hide()
        if ws["locked"] or source is target:
            event.ignore()
            return True
        pos = event.position()
        w,h = target.width(),target.height()
        margins = {"left":pos.x()/w,"right":1-pos.x()/w,"top":pos.y()/h,"bottom":1-pos.y()/h}
        side = min(margins,key=margins.get)
        if not new and margins[side]>.23:
            side="center"
        if kind == events.Drop:
            if new:
                self._add_component(bytes(mime.data(CARD_MIME)).decode("ascii","ignore"),target,side)
            elif side=="center":
                self._swap_panels(source,target)
            else:
                self._remember(ws)
                remaining = tree.replace(ws["tree"],{source.card_id:None})
                ws["tree"] = tree.insert(remaining,target.card_id,source.card_id,side)
                self._reflow_workspace(ws)
                self._schedule_save()
        else:
            rect = target.rect()
            if side=="left":
                rect.setRight(w//2)
            elif side=="right":
                rect.setLeft(w//2)
            elif side=="top":
                rect.setBottom(h//2)
            elif side=="bottom":
                rect.setTop(h//2)
            rect.moveTopLeft(target.mapTo(self.centralWidget(),rect.topLeft()))
            self.drop_hint.setGeometry(rect)
            self.drop_hint.show()
            self.drop_hint.raise_()
        event.acceptProposedAction()
        return True

    def _reflow_workspace(self, ws):
        cards = ws["panels"]
        mapping = {p.card_id:p for p in cards}
        if ws["tree"] is None:
            ws["tree"] = tree.grid(list(mapping))
        focus = ws["maximized"]
        if focus not in cards:
            focus = ws["maximized"] = None
        old = ws["splitter"]
        for p in cards:
            p.hide()
            p.setParent(ws["host"])
            p.set_maximized(p is focus)
            p.set_closable(len(cards)>1)
        ws["layout"].removeWidget(old)
        old.hide()
        old.deleteLater()

        def build(node):
            if isinstance(node,str):
                return mapping[node]
            orientation = QtCore.Qt.Orientation
            splitter = QtWidgets.QSplitter(orientation.Horizontal if node["axis"]=="h" else orientation.Vertical)
            splitter.setChildrenCollapsible(False)
            splitter.setHandleWidth(8)
            for child in node["children"]:
                splitter.addWidget(build(child))
            splitter.setSizes([max(1, round(size*10000/sum(node["sizes"]))) for size in node["sizes"]])
            def moved():
                if not ws["locked"] and focus is None:
                    node["sizes"] = [max(1,s) for s in splitter.sizes()]
                    self._schedule_save()
            splitter.splitterMoved.connect(moved)
            return splitter

        root = focus.card_id if focus else ws["tree"]
        if isinstance(root,str):
            root = {"axis":"v","children":[root],"sizes":[1]}
        ws["splitter"] = build(root)
        ws["layout"].insertWidget(0,ws["splitter"],1)
        ws["host"].setMinimumHeight(0)
        for p in cards:
            p.setVisible(focus is None or p is focus)
        self._sync_lock(ws)

