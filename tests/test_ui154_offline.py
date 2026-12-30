"""Offline-only workbench checks. No discovery or external writes."""
import time
import json
import struct
import threading
import unittest
from unittest.mock import Mock, patch

from tests import test_v154 as ui
from app.can.dm_can_native import Frame, decode_frame, DMCan
from app.plugins.motor_protocol import dji_group
from app.plugins.motor_sidebar import query, REGISTERS


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ui.ChannelSettingsTests()
        self.fixture.setUpClass()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.window = self.fixture.w
        self.panel = self.window.can_panel
        with patch.object(self.panel, "discover"):
            self.window.workbench_tabs.setCurrentIndex(1)
            ui.QtTest.QTest.qWait(180)

    def test_motor_tools_do_not_depend_on_serial_templates(self):
        page = self.panel.motor_pages[":motor-dji"]
        self.assertFalse(hasattr(page, "templates"))
        self.assertFalse(hasattr(page, "prepare"))
        self.assertFalse(hasattr(page, "rename"))
        self.assertEqual(page.model.count(), 3)

    def test_details_and_analysis(self):
        p = self.panel
        p._handle_message({"devices": 1})
        self.assertEqual(p.devices.currentData(), 0)
        start = time.monotonic() - 2
        for i in range(8):
            p.add_frame(dict(decode_frame(Frame()), id=42, ts=start+i*.01, data="01" if i else "01 02"))
        p._refresh()
        p.table.clicked.emit(p.model.index(0,0))
        self.assertIn("0x2A", p.detail.toPlainText())
        self.assertTrue(p.detail.isVisible())
        report = self.window.data_bus.read("can","/can/analysis",{})
        self.assertEqual(report["groups"][0]["count"], 8)
        self.assertIn("variable_length",report["groups"][0]["flags"])
        p._clear()
        self.assertFalse(p.detail.toPlainText())

    def test_extended_readback_types(self):
        page = self.panel.motor_pages[":motor-dm"]
        self.panel.pages.setCurrentWidget(page)
        for rid, fmt, expected in [(11, "<f", .25), (36, "<I", 123456), (60, "<f", 24.5)]:
            i = tuple(REGISTERS).index(rid)
            page.registers.selectRow(i)
            with patch.object(self.panel.composer, "confirm", return_value=True):
                query(page)
            data = page.request[0] + struct.pack(fmt, expected)
            self.panel.add_frame(dict(decode_frame(Frame()), id=page.address.value(), data=data.hex(" ")))
            self.assertEqual(float(page.registers.item(i, 2).text()), expected)

    def test_matching_only(self):
        p = self.panel
        page = p.motor_pages[":motor-dm"]
        p.pages.setCurrentWidget(page)
        i = tuple(REGISTERS).index(21)
        page.registers.selectRow(i)
        with patch.object(p.composer, "confirm", return_value=True):
            query(page)
        base = dict(decode_frame(Frame()), data=(page.request[0]+struct.pack("<f", 10.25)).hex(" "))
        p.add_frame(dict(base, id=999))
        self.assertIsNotNone(page.request)
        p.add_frame(dict(base, id=page.address.value()))
        self.assertEqual(page.registers.item(i, 2).text(), "10.25")
        self.assertIsNone(page.request)
        self.assertTrue(p.frames[-1]["parameter_reply"])
        page.motor.setValue(2)
        self.assertIsNone(page.registers.item(i,2))

    def test_editor_isolation(self):
        p = self.panel
        p.opened = True
        self.addCleanup(setattr, p, "opened", False)
        worker = Mock(stopping=False,operation="capture")
        worker.process.write.side_effect = len
        buttons = ui.W.QMessageBox.StandardButton
        with patch.object(p, "adapter", worker), patch.object(ui.W.QMessageBox, "question", side_effect=[buttons.No,buttons.Yes]):
            self.assertFalse(p.composer.confirm(42,b""))
            worker.process.write.assert_not_called()
            self.assertTrue(p.composer.confirm(42,b""))
            packet = json.loads(worker.process.write.call_args.args[0])
            self.assertEqual(packet["id"],42)
            p._handle_message({"tx":packet["tx"],"ok":True})
            self.assertIsNone(p.composer.pending)

    def test_slot_validation(self):
        for model, motor, expected in ((0,1,0x200),(1,8,0x1ff),(2,7,0x2ff)):
            ident, data = dji_group(model,motor,-1)
            self.assertEqual(ident,expected)
            self.assertEqual(struct.unpack(">hhhh",data)[(motor-1)%4], -1)
            self.assertEqual(data.count(0),6)
        for args in [(0,0,1),(2,8,1),(1,2,101)]:
            with self.assertRaises(ValueError):
                dji_group(*args)
        fake = Mock()
        fake.send_once.return_value = True
        packet = dict(tx=1,id=0x200,pulse=True,extended=False,data="0001000000000000",expiry=time.monotonic()+.14)
        self.assertTrue(DMCan.dispatch(fake,packet,threading.Event())["zero"])
        self.assertEqual(fake.send_once.call_args.args[0]["data"],"00"*8)
        self.assertEqual(fake.send_once.call_count,2)
        self.assertFalse(DMCan.dispatch(fake,dict(packet,expiry=0),threading.Event())["ok"])
        self.assertEqual(fake.send_once.call_count,2)

    def test_models_formats_and_ranges(self):
        from app.plugins.motor_protocol import DM_NAMES, DM_DOCUMENTED_READ
        page = self.panel.motor_pages[":motor-dm"]
        self.panel.pages.setCurrentWidget(page)
        for model in range(4, len(DM_NAMES)):
            page.model.setCurrentIndex(model)
            self.assertEqual(page.model.currentText(), DM_NAMES[model])
            page.registers.selectRow(0)
            with patch.object(self.panel.composer, "confirm", return_value=False) as confirm:
                query(page)
                raw = confirm.call_args.args[1]
                self.assertEqual(len(raw), 4 if model in DM_DOCUMENTED_READ else 8)
            self.assertTrue(all(spin.isEnabled() for spin in page.limits))
        page.model.setCurrentIndex(4)
        page.limits[1].setValue(31.125)
        page.model.setCurrentIndex(7)
        self.assertEqual(page.limits[1].value(), 45)
        page.model.setCurrentIndex(4)
        self.assertEqual(page.limits[1].value(), 31.125)
        for button in page.controls.findChildren(ui.W.QPushButton):
            self.assertNotIn("…", button.text())

    def test_diagnostic_evidence(self):
        from app.can.analysis import analyze
        config = dict(model="DM4310", motor_id=1, rx_id=0, display_ranges=[12.5,30,10],
                      registers={"VMAX":"50"})
        status = dict(connected=True, profiles=[config, dict(model="M3508",motor_id=1,rx_id=0)],load=.85)
        frame = dict(id=0,extended=False,fd=False,length=8,seq=42,ts=time.monotonic()-2,
                     data="B1 01 00 00 00 00 00 00")
        report = analyze(status,[frame])
        codes = {f["code"] for f in report["findings"]}
        self.assertTrue({"dm_status","shared_configured_rx","range_mismatch","stale_feedback",
                         "format_or_id_mismatch"} <= codes)
        self.assertIn("high_estimated_load",report["warnings"])
        self.assertEqual(next(f for f in report["findings"] if f["code"]=="dm_status")["seq"],42)
        self.assertNotIn("dm_status", [f["code"] for f in analyze(status,[dict(frame,parameter_reply=True)])["findings"]])
