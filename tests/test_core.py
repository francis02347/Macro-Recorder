from __future__ import annotations

import os
import json
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.models import MacroAction, MacroDocument, base64_to_image, image_to_base64
from core.mrf_importer import import_mrf
from core.player import (
    MacroPlayer,
    build_label_map,
    build_loop_table,
    resolve_jump_target,
    resolve_variables,
)
from core.vision import (
    colors_match,
    compute_image_change_percent,
    get_pixel_color,
    hex_to_rgb,
    match_template_in_image,
    rgb_to_hex,
    wait_for_pixel_color,
)
from core.win32_utils import list_visible_windows


class TestMacroRecorderCore(unittest.TestCase):
    def test_document_roundtrip_with_smartclick_image(self) -> None:
        img = Image.new("RGB", (40, 40), (200, 40, 40))
        b64 = image_to_base64(img)
        doc = MacroDocument(
            name="Test Macro",
            repeat_count=2,
            speed=1.5,
            actions=[
                MacroAction("smart_click", {"button": "left", "x": 120, "y": 240, "image_b64": b64}, "Click logo"),
                MacroAction("type_text", {"text": "Hola {name}"}),
            ],
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample.mrec.json"
            doc.save(p)
            loaded = MacroDocument.load(p)
            self.assertEqual(loaded.name, "Test Macro")
            self.assertEqual(loaded.repeat_count, 2)
            self.assertAlmostEqual(loaded.speed, 1.5)
            self.assertEqual(len(loaded.actions), 2)
            decoded = base64_to_image(loaded.actions[0].params["image_b64"])
            self.assertEqual(decoded.size, (40, 40))

    def test_smartclick_matching_1080p_speed_and_color_discrimination(self) -> None:
        # Create a 1920x1080 synthetic desktop with two identical shapes in different colors
        rng = np.random.default_rng(42)
        bg = rng.integers(220, 245, size=(1080, 1920, 3), dtype=np.uint8)
        screen = Image.fromarray(bg, mode="RGB")
        draw = ImageDraw.Draw(screen)

        # Decoy blue button at (300, 250)
        draw.rounded_rectangle([300, 250, 352, 302], radius=8, fill=(30, 100, 220), outline=(255, 255, 255), width=2)
        draw.polygon([(318, 264), (340, 276), (318, 288)], fill=(255, 255, 255))

        # Target red button at (1320, 640)
        draw.rounded_rectangle([1320, 640, 1372, 692], radius=8, fill=(220, 40, 40), outline=(255, 255, 255), width=2)
        draw.polygon([(1338, 654), (1360, 666), (1338, 678)], fill=(255, 255, 255))

        template = screen.crop((1320, 640, 1372, 692))

        t0 = time.perf_counter()
        res = match_template_in_image(screen, template, origin_x=0, origin_y=0, min_confidence=0.90)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertTrue(res.found, f"Expected match, got conf={res.confidence:.3f}")
        self.assertAlmostEqual(res.x, 1346, delta=2)
        self.assertAlmostEqual(res.y, 666, delta=2)
        self.assertLess(elapsed_ms, 800.0, f"Matching took too long: {elapsed_ms:.1f}ms")

    def test_screen_change_detection(self) -> None:
        a = Image.new("RGB", (200, 200), (240, 240, 240))
        b = Image.new("RGB", (200, 200), (240, 240, 240))
        self.assertEqual(compute_image_change_percent(a, b), 0.0)

        draw = ImageDraw.Draw(b)
        draw.rectangle([0, 0, 99, 99], fill=(20, 20, 20))  # 25% of pixels changed
        pct = compute_image_change_percent(a, b)
        self.assertAlmostEqual(pct, 25.0, delta=0.5)

    def test_variables_and_nested_loops_playback(self) -> None:
        self.assertEqual(resolve_variables("Hi {a} {missing}", {"a": "World"}), "Hi World {missing}")

        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "loop_out.txt"
            doc = MacroDocument(
                actions=[
                    MacroAction("set_variable", {"name": "prefix", "value": "Item"}),
                    MacroAction("loop_start", {"count": 3}),
                    MacroAction("set_variable", {"name": "line", "value": "{prefix}-{loop_index}"}),
                    MacroAction("save_variable", {"name": "line", "path": str(out_file), "append": True}),
                    MacroAction("loop_end", {}),
                ]
            )
            player = MacroPlayer(doc)
            ok, msg = player.run()
            self.assertTrue(ok, msg)
            lines = out_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(lines, ["Item-1", "Item-2", "Item-3"])

    def test_unclosed_loop_raises(self) -> None:
        with self.assertRaises(ValueError):
            build_loop_table([MacroAction("loop_start", {"count": 2})])

    def test_pixel_color_helpers_and_wait_playback(self) -> None:
        from unittest.mock import patch

        self.assertEqual(hex_to_rgb("#1A2B3C"), (0x1A, 0x2B, 0x3C))
        self.assertEqual(rgb_to_hex((26, 43, 60)), "#1A2B3C")
        self.assertTrue(colors_match((100, 150, 200), (108, 145, 205), tolerance=10))
        self.assertFalse(colors_match((100, 150, 200), (120, 150, 200), tolerance=10))

        # Simulate pixel changing from gray to green on 3rd poll (mode='appear')
        frames = iter([(50, 50, 50), (55, 55, 55), (34, 197, 94)])
        matched, seen = wait_for_pixel_color(
            120,
            340,
            (34, 197, 94),
            tolerance=5,
            mode="appear",
            timeout=1.0,
            poll_interval=0.01,
            pixel_reader=lambda _x, _y: next(frames, (34, 197, 94)),
        )
        self.assertTrue(matched)
        self.assertEqual(seen, (34, 197, 94))

        # Simulate pixel disappearing (mode='disappear')
        frames2 = iter([(34, 197, 94), (30, 195, 92), (255, 255, 255)])
        matched2, seen2 = wait_for_pixel_color(
            120,
            340,
            (34, 197, 94),
            tolerance=10,
            mode="disappear",
            timeout=1.0,
            poll_interval=0.01,
            pixel_reader=lambda _x, _y: next(frames2, (255, 255, 255)),
        )
        self.assertTrue(matched2)
        self.assertEqual(seen2, (255, 255, 255))

        # Verify timeout when color never matches
        matched_to, _ = wait_for_pixel_color(
            10,
            10,
            (255, 0, 0),
            tolerance=5,
            mode="appear",
            timeout=0.08,
            poll_interval=0.01,
            pixel_reader=lambda _x, _y: (0, 0, 255),
        )
        self.assertFalse(matched_to)

        # Verify MacroPlayer executes wait_pixel_color cleanly
        doc = MacroDocument(
            actions=[
                MacroAction(
                    "wait_pixel_color",
                    {
                        "x": 120,
                        "y": 340,
                        "color": "#22C55E",
                        "mode": "appear",
                        "tolerance": 5,
                        "timeout": 1.0,
                    },
                )
            ]
        )
        with patch("core.player.wait_for_pixel_color", return_value=(True, (34, 197, 94))):
            ok, msg = MacroPlayer(doc).run()
            self.assertTrue(ok, msg)

    def test_pixel_conditions_or_matches_either_location(self) -> None:
        from core.vision import wait_for_pixel_conditions

        conditions = [
            {
                "x": 10,
                "y": 20,
                "target_rgb": (0, 0, 255),
                "tolerance": 0,
                "mode": "appear",
            },
            {
                "x": 30,
                "y": 40,
                "target_rgb": (255, 0, 0),
                "tolerance": 0,
                "mode": "appear",
            },
        ]
        screen = {(10, 20): (0, 0, 0), (30, 40): (255, 0, 0)}
        matched, indexes, seen = wait_for_pixel_conditions(
            conditions,
            match_mode="any",
            timeout=0.2,
            pixel_reader=lambda x, y: screen[(x, y)],
        )

        self.assertTrue(matched)
        self.assertEqual(indexes, [1])
        self.assertEqual(seen[1], (255, 0, 0))

    def test_mrf_import_real_file_and_jump_integrity(self) -> None:
        mrf_path = ROOT / "CARGA FACTURAS ELECTRONICAS ALIMENTOS.mrf"
        if not mrf_path.exists():
            self.skipTest("The real .mrf fixture is kept local because it may contain private data.")
        doc, stats = import_mrf(mrf_path)

        self.assertEqual(stats["raw_records"], 89)
        self.assertEqual(stats["unknown_records"], 0)
        self.assertEqual(stats["coalesced_hotkeys"], 5)

        # Verify coalesced hotkeys
        key_actions = [a.params.get("keys") for a in doc.actions if a.action_type == "key_press"]
        self.assertIn("ctrl+c", key_actions)
        self.assertIn("ctrl+v", key_actions)
        self.assertIn("shift+tab", key_actions)
        self.assertIn("alt+g", key_actions)
        self.assertIn("down", key_actions)

        # Verify pixel colors
        pixel_colors = [a.params.get("color") for a in doc.actions if a.action_type == "wait_pixel_color"]
        self.assertEqual(pixel_colors, ["#292929", "#D5EAFA", "#75B9F0", "#FEEFD1"])

        # Verify every single GOTO / on_match / on_timeout resolves cleanly
        label_map = build_label_map(doc.actions)
        for expected_lbl in ("PONER SOBRE CDC EXCEL", "OPERA", "COLOR AZUL", "CC", "PINTAR"):
            self.assertIn(expected_lbl, label_map)

        for idx, act in enumerate(doc.actions):
            if act.action_type == "goto":
                resolved = resolve_jump_target(act.params["target"], idx, len(doc.actions), label_map)
                self.assertGreaterEqual(resolved, 0)
            for key in ("on_match", "on_timeout"):
                if key in act.params:
                    resolved = resolve_jump_target(act.params[key], idx, len(doc.actions), label_map)
                    self.assertGreaterEqual(resolved, 0)

    def test_mrf_import_compact_binary_variant(self) -> None:
        data = bytearray(60)
        data[:8] = b"\xD0\xC6\x2D\x00\xD0\xC6\x2D\x00"
        struct.pack_into("<I", data, 8, 1)
        struct.pack_into("<IIII", data, 20, 1920, 1080, 1920, 1080)
        struct.pack_into("<f", data, 36, 1.0)
        struct.pack_into("<I", data, 40, 3)

        records = [
            (8, [120, 0, 0, 0, 0, 0, 0], ["EXCEL.EXE|*|XLMAIN", "START", "$NEXT", "$END", "", ""]),
            (7, [250, 0, 0, 0, 0, 0, 0], ["", "", "", "$END", "", ""]),
            (14, [262264, 9, 0, 0, 0, 0, 1], ["", "", "$NEXT", "$END", "", ""]),
        ]
        for atype, params, strings in records:
            data.extend(struct.pack("<III7i", 0, 0, atype, *params))
            data.extend(bytes(11))
            for value in strings:
                encoded = value.encode("utf-16-le")
                data.extend(struct.pack("<I", len(encoded)))
                data.extend(encoded)

        with tempfile.TemporaryDirectory() as td:
            mrf_path = Path(td) / "compact.mrf"
            mrf_path.write_bytes(data)
            doc, stats = import_mrf(mrf_path)

        self.assertEqual(stats["raw_records"], 3)
        self.assertEqual(stats["unknown_records"], 0)
        self.assertEqual([action.action_type for action in doc.actions], ["window_change", "wait", "wait_hotkey"])
        self.assertEqual(doc.actions[0].params["process"], "EXCEL.EXE")
        self.assertEqual(doc.actions[0].label, "START")
        self.assertEqual(doc.actions[0].params["on_match"], "$NEXT")
        self.assertEqual(doc.actions[1].params["ms"], 250)
        self.assertEqual(doc.actions[2].params["keys"], "alt")
        self.assertEqual(doc.actions[2].params["timeout"], 120)
        self.assertEqual(doc.actions[2].params["on_timeout"], "$END")

    def test_wait_hotkey_playback_routes(self) -> None:
        from unittest.mock import patch

        action = MacroAction(
            "wait_hotkey",
            {
                "keys": "alt",
                "timeout": 120,
                "on_match": "MATCHED",
                "on_timeout": "TIMED_OUT",
            },
        )
        player = MacroPlayer(MacroDocument(actions=[action]))
        with patch("core.player.wait_for_hotkey", return_value=True) as wait_mock:
            result = player._execute_action(action, {}, 1.0)
        self.assertEqual(result, "MATCHED")
        wait_mock.assert_called_once_with("alt", 120.0, player.is_stopped)

        with patch("core.player.wait_for_hotkey", return_value=False):
            result = player._execute_action(action, {}, 1.0)
        self.assertEqual(result, "TIMED_OUT")

    def test_wait_key_routes_to_matching_label(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "key_choice.txt"
            doc = MacroDocument(
                actions=[
                    MacroAction(
                        "wait_key",
                        {
                            "routes": {"x": "ROUTE_X", "y": "ROUTE_Y"},
                            "timeout": 5,
                            "on_timeout": "$ERROR",
                        },
                    ),
                    MacroAction(
                        "set_variable",
                        {"name": "choice", "value": "X"},
                        label="ROUTE_X",
                    ),
                    MacroAction("goto", {"target": "DONE"}),
                    MacroAction(
                        "set_variable",
                        {"name": "choice", "value": "Y"},
                        label="ROUTE_Y",
                    ),
                    MacroAction(
                        "save_variable",
                        {"name": "choice", "path": str(out_file)},
                        label="DONE",
                    ),
                ]
            )
            with patch("core.player.wait_for_key_choice", return_value="y") as wait_mock:
                ok, msg = MacroPlayer(doc).run()

            self.assertTrue(ok, msg)
            self.assertEqual(out_file.read_text(encoding="utf-8"), "Y")
            wait_mock.assert_called_once()
            self.assertEqual(wait_mock.call_args.args[:2], (["x", "y"], 5.0))

    def test_wait_key_editor_dialog_saves_routes(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QComboBox
        from ui.dialogs import ActionEditorDialog

        app = QApplication.instance() or QApplication([])
        action = MacroAction(
            "wait_key",
            {
                "routes": {"x": "ROUTE_X", "y": "ROUTE_Y"},
                "timeout": 20,
                "on_timeout": "$END",
            },
        )
        dialog = ActionEditorDialog(action, available_labels=["ROUTE_X", "ROUTE_Y"])
        route_table = dialog._widgets["routes_table"]

        self.assertEqual(route_table.rowCount(), 2)
        self.assertIsInstance(route_table.cellWidget(0, 1), QComboBox)
        dialog._on_accept()

        self.assertEqual(dialog.action.params["routes"], {"x": "ROUTE_X", "y": "ROUTE_Y"})
        self.assertEqual(dialog.action.params["timeout"], 20)
        self.assertEqual(dialog.action.params["on_timeout"], "$END")
        dialog.close()
        app.processEvents()

    def test_pixel_editor_saves_or_condition(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.dialogs import ActionEditorDialog

        app = QApplication.instance() or QApplication([])
        dialog = ActionEditorDialog(
            MacroAction(
                "wait_pixel_color",
                {
                    "x": 10,
                    "y": 20,
                    "color": "#0000FF",
                    "mode": "appear",
                    "tolerance": 5,
                    "or_condition": {
                        "x": 30,
                        "y": 40,
                        "color": "#FF0000",
                        "mode": "appear",
                        "tolerance": 8,
                    },
                },
            )
        )
        dialog._on_accept()

        self.assertEqual(
            dialog.action.params["or_condition"],
            {
                "x": 30,
                "y": 40,
                "color": "#FF0000",
                "mode": "appear",
                "tolerance": 8,
            },
        )
        self.assertIn(" OR (30, 40) == #FF0000", dialog.action.display_value)
        dialog.close()
        app.processEvents()

    def test_choice_dialog_routes_to_selected_branch(self) -> None:
        from core.player import PlaybackCallbacks

        choices_seen: list[dict[str, object]] = []
        doc = MacroDocument(
            actions=[
                MacroAction(
                    "choice_dialog",
                    {
                        "title": "Select",
                        "question": "¿Productos o servicios?",
                        "choices": [
                            {"text": "Productos", "target": "PRODUCTOS"},
                            {"text": "Servicios", "target": "SERVICIOS"},
                        ],
                        "on_cancel": "$END",
                    },
                ),
                MacroAction(
                    "set_variable",
                    {"name": "tipo", "value": "producto"},
                    label="PRODUCTOS",
                ),
                MacroAction("goto", {"target": "FIN"}),
                MacroAction(
                    "set_variable",
                    {"name": "tipo", "value": "servicio"},
                    label="SERVICIOS",
                ),
                MacroAction(
                    "set_variable",
                    {"name": "resultado", "value": "{tipo}"},
                    label="FIN",
                ),
            ]
        )
        callbacks = PlaybackCallbacks(
            on_choice=lambda prompt: (
                choices_seen.append(prompt) or "SERVICIOS"
            )
        )
        ok, msg = MacroPlayer(doc, callbacks=callbacks).run()

        self.assertTrue(ok, msg)
        self.assertEqual(choices_seen[0]["question"], "¿Productos o servicios?")
        self.assertEqual(choices_seen[0]["choices"][1]["text"], "Servicios")
        self.assertEqual(choices_seen[0]["choices"][1]["target"], "SERVICIOS")

    def test_choice_dialog_runs_inline_actions(self) -> None:
        from core.player import PlaybackCallbacks

        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "inline_choice.txt"
            inline_actions = [
                MacroAction("loop_start", {"count": 2}).to_dict(),
                MacroAction(
                    "set_variable",
                    {"name": "picked", "value": "service-{loop_index}"},
                ).to_dict(),
                MacroAction("loop_end", {}).to_dict(),
            ]
            doc = MacroDocument(
                actions=[
                    MacroAction(
                        "choice_dialog",
                        {
                            "title": "",
                            "question": "Select",
                            "choices": [
                                {
                                    "text": "Services",
                                    "mode": "inline",
                                    "actions": inline_actions,
                                },
                                {"text": "Products", "target": "$NEXT"},
                            ],
                        },
                    ),
                    MacroAction(
                        "save_variable",
                        {"name": "picked", "path": str(out_file)},
                    ),
                ]
            )
            callbacks = PlaybackCallbacks(
                on_choice=lambda prompt: prompt["choices"][0]
            )
            ok, msg = MacroPlayer(doc, callbacks=callbacks).run()
            self.assertTrue(ok, msg)
            self.assertEqual(out_file.read_text(encoding="utf-8"), "service-2")

    def test_choice_dialog_editor_saves_editable_content(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.dialogs import ActionEditorDialog, ChoicePromptDialog

        app = QApplication.instance() or QApplication([])
        action = MacroAction(
            "choice_dialog",
            {
                "title": "Tipo de operación",
                "question": "¿Productos o servicios?",
                "choices": [
                    {"text": "Productos", "target": "PRODUCTOS"},
                    {"text": "Servicios", "target": "SERVICIOS"},
                ],
                "on_cancel": "$END",
            },
        )
        dialog = ActionEditorDialog(
            action,
            available_labels=["PRODUCTOS", "SERVICIOS"],
        )
        dialog._on_accept()

        self.assertEqual(dialog.action.params["title"], "Tipo de operación")
        self.assertEqual(dialog.action.params["question"], "¿Productos o servicios?")
        self.assertEqual(
            dialog.action.params["choices"],
            [
                {"text": "Productos", "mode": "jump", "target": "PRODUCTOS"},
                {"text": "Servicios", "mode": "jump", "target": "SERVICIOS"},
            ],
        )
        self.assertEqual(dialog.action.params["on_cancel"], "$END")
        dialog.close()

        popup = ChoicePromptDialog(
            title="Tipo de operación",
            question="¿Productos o servicios?",
            choices=[
                {"text": "Productos", "target": "PRODUCTOS"},
                {"text": "Servicios", "target": "SERVICIOS"},
            ],
        )
        popup._choose({"text": "Productos", "target": "PRODUCTOS", "mode": "jump"})
        self.assertEqual(popup.selected_choice["target"], "PRODUCTOS")
        self.assertEqual(int(popup.result()), int(popup.DialogCode.Accepted))
        popup.close()
        app.processEvents()

    def test_inline_actions_editor_adds_steps(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest.mock import patch

        from PySide6.QtWidgets import QApplication
        from ui.dialogs import ActionEditorDialog, InlineActionsDialog

        app = QApplication.instance() or QApplication([])
        dialog = InlineActionsDialog([])
        with patch.object(
            ActionEditorDialog,
            "exec",
            return_value=int(ActionEditorDialog.DialogCode.Accepted),
        ):
            dialog._add_action("wait")

        self.assertEqual(len(dialog.actions), 1)
        self.assertEqual(dialog.actions[0].action_type, "wait")
        self.assertEqual(dialog.table.rowCount(), 1)
        dialog.close()
        app.processEvents()

    def test_inline_actions_save_button_accepts_sequence(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QDialogButtonBox
        from ui.dialogs import InlineActionsDialog

        app = QApplication.instance() or QApplication([])
        sequence = [
            MacroAction(
                "wait_pixel_color",
                {
                    "x": 10,
                    "y": 20,
                    "color": "#112233",
                    "mode": "appear",
                    "tolerance": 10,
                    "timeout": 5.0,
                    "on_match": "$NEXT",
                    "on_timeout": "$ERROR",
                },
            ).to_dict(),
            MacroAction(
                "key_press",
                {"keys": "enter", "repeat": 1, "repeat_delay_ms": 40},
            ).to_dict(),
            MacroAction(
                "type_text", {"text": "Hello", "char_delay_ms": 12}
            ).to_dict(),
        ]
        dialog = InlineActionsDialog(
            sequence
        )
        dialog.show()
        app.processEvents()
        save_button = dialog.findChild(QDialogButtonBox).button(
            QDialogButtonBox.StandardButton.Ok
        )
        save_button.click()
        app.processEvents()

        self.assertEqual(dialog.result(), int(dialog.DialogCode.Accepted))
        self.assertEqual(len(dialog.actions), 3)
        self.assertEqual(
            [action.action_type for action in dialog.actions],
            ["wait_pixel_color", "key_press", "type_text"],
        )
        self.assertEqual(dialog.actions[2].params["text"], "Hello")
        dialog.close()
        app.processEvents()

    def test_inline_actions_context_menu_selection_and_clipboard(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QApplication
        from ui.dialogs import InlineActionsDialog

        app = QApplication.instance() or QApplication([])
        original = [
            MacroAction("wait", {"ms": 100}).to_dict(),
            MacroAction("wait", {"ms": 200}).to_dict(),
        ]
        dialog = InlineActionsDialog(original)
        dialog.show()
        app.processEvents()

        click_pos = QPoint(8, dialog.table.rowViewportPosition(1) + 4)
        dialog._select_context_target(click_pos)
        self.assertEqual(dialog._selected_rows(), [1])

        dialog._copy_selected()
        dialog._cut_selected()
        self.assertEqual(len(dialog.actions), 1)
        dialog._paste_actions()
        self.assertEqual(len(dialog.actions), 2)
        self.assertEqual(dialog.actions[1].params["ms"], 200)

        empty_pos = QPoint(4, dialog.table.viewport().height() - 2)
        dialog._select_context_target(empty_pos)
        self.assertEqual(dialog._selected_rows(), [])
        dialog.close()
        app.processEvents()

    def test_builtin_themes_can_be_applied(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.styles import apply_theme

        app = QApplication.instance() or QApplication([])
        self.assertEqual(apply_theme(app, "dark"), "dark")
        self.assertIn("#111827", app.styleSheet())
        self.assertEqual(apply_theme(app, "light"), "light")
        self.assertIn("#f4f7fb", app.styleSheet())

    def test_native_hotkey_parser(self) -> None:
        from ui.native_hotkeys import (
            MOD_ALT,
            MOD_CONTROL,
            MOD_NOREPEAT,
            parse_hotkey,
        )

        self.assertEqual(
            parse_hotkey("ctrl+alt+p"),
            (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("P")),
        )
        self.assertEqual(
            parse_hotkey("F8"),
            (MOD_NOREPEAT, 0x77),
        )
        with self.assertRaisesRegex(ValueError, "exactly one"):
            parse_hotkey("alt")

    def test_macro_recovery_autosave_and_restore(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest.mock import patch

        from PySide6.QtWidgets import QApplication, QMessageBox
        from ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            win = MainWindow()
            win._recovery_path = Path(temp_dir) / "macro-recovery.json"
            win.document.actions = [
                MacroAction("wait", {"ms": 100})
            ]
            draft = MacroAction(
                "choice_dialog",
                {
                    "question": "Choose",
                    "choices": [
                        {
                            "text": "Continue",
                            "mode": "inline",
                            "actions": [
                                MacroAction(
                                    "type_text", {"text": "Keep these inline steps"}
                                ).to_dict()
                            ],
                        },
                        {"text": "Skip", "target": "$NEXT"},
                    ],
                },
            )
            win.speed_spin.setValue(1.5)
            win.repeat_spin.setValue(3)
            win._set_pending_editor_draft(draft, 0, replace_existing=True)
            self.assertEqual(win._autosave_timer.interval(), 1200)
            win._write_recovery_file()

            recovery = json.loads(win._recovery_path.read_text(encoding="utf-8"))
            self.assertEqual(
                recovery["document"]["actions"][0]["params"]["choices"][0][
                    "actions"
                ][0]["params"]["text"],
                "Keep these inline steps",
            )
            win.document.actions.clear()
            with patch.object(
                QMessageBox,
                "question",
                return_value=QMessageBox.StandardButton.Yes,
            ):
                win._offer_recovery()
            self.assertEqual(len(win.document.actions), 1)
            self.assertEqual(
                win.document.actions[0].params["choices"][0]["actions"][0]["params"][
                    "text"
                ],
                "Keep these inline steps",
            )
            self.assertEqual(win.repeat_spin.value(), 3)
            win.close()
            app.processEvents()

    def test_choice_dialog_editor_preserves_inline_branch(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from ui.dialogs import ActionEditorDialog

        app = QApplication.instance() or QApplication([])
        steps = [
            MacroAction("type_text", {"text": "Inline branch"}).to_dict(),
            MacroAction("key_press", {"keys": "enter"}).to_dict(),
        ]
        action = MacroAction(
            "choice_dialog",
            {
                "question": "Choose",
                "choices": [
                    {"text": "Direct", "target": "DIRECT"},
                    {"text": "Inline", "mode": "inline", "actions": steps},
                ],
            },
        )
        drafts: list[MacroAction] = []
        dialog = ActionEditorDialog(
            action,
            available_labels=["DIRECT"],
            on_draft_changed=drafts.append,
        )
        self.assertEqual(dialog._widgets["choices_table"].columnCount(), 4)
        self.assertTrue(dialog._widgets["choices_table"].cellWidget(1, 3).isEnabled())
        choices_table = dialog._widgets["choices_table"]
        branch_id = str(
            choices_table.item(1, 0).data(Qt.ItemDataRole.UserRole)
        )
        edit_button = choices_table.cellWidget(1, 3)
        dialog._choice_branch_draft_changed(branch_id, steps, edit_button)
        self.assertEqual(drafts[-1].params["choices"][1]["actions"], steps)
        dialog._on_accept()

        self.assertEqual(
            dialog.action.params["choices"][1],
            {"text": "Inline", "mode": "inline", "actions": steps},
        )
        dialog.close()
        app.processEvents()

    def test_main_window_choice_prompt_returns_selected_route(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QPushButton
        from ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        prompt = {
            "title": "Tipo",
            "question": "¿Productos o servicios?",
            "choices": [
                {"text": "Productos", "target": "PRODUCTOS"},
                {"text": "Servicios", "target": "SERVICIOS"},
            ],
            "on_cancel": "$END",
        }
        result: list[str | None] = []
        worker = threading.Thread(
            target=lambda: result.append(win._request_choice_dialog(prompt)),
            daemon=True,
        )
        worker.start()
        deadline = time.monotonic() + 2.0
        while win._choice_dialog is None and worker.is_alive() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        self.assertIsNotNone(win._choice_dialog)
        self.assertIsNone(win._choice_dialog.parentWidget())
        self.assertTrue(win._choice_dialog.isWindow())
        self.assertTrue(
            win._choice_dialog.windowFlags()
            & Qt.WindowType.WindowStaysOnTopHint
        )
        self.assertEqual(
            win._choice_dialog.windowModality(),
            Qt.WindowModality.ApplicationModal,
        )
        buttons = win._choice_dialog.findChildren(QPushButton)
        self.assertEqual(len(buttons), 2)
        buttons[1].click()
        while worker.is_alive() and time.monotonic() < deadline + 2.0:
            app.processEvents()
            time.sleep(0.005)
        worker.join(timeout=0.2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(result[0]["target"], "SERVICIOS")
        self.assertIsNone(win._choice_dialog)
        win.close()
        app.processEvents()

    def test_coordinate_editors_show_desktop_marker(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest.mock import patch

        from PySide6.QtWidgets import QApplication
        from ui.dialogs import ActionEditorDialog, CoordinateMarkerOverlay

        app = QApplication.instance() or QApplication([])
        with patch(
            "ui.dialogs.get_virtual_screen_rect",
            return_value={"left": -200, "top": 0, "width": 400, "height": 300},
        ):
            click_dialog = ActionEditorDialog(
                MacroAction("mouse_click", {"x": 100, "y": 120})
            )
            click_dialog.show()
            app.processEvents()
            click_marker = click_dialog._coordinate_overlay
            self.assertIsInstance(click_marker, CoordinateMarkerOverlay)
            self.assertTrue(click_marker.isVisible())
            before = click_marker.marker_position()
            click_dialog._widgets["x"].setValue(150)
            after = click_marker.marker_position()
            self.assertGreater(after.x(), before.x())
            self.assertEqual((click_marker._x, click_marker._y), (150, 120))
            click_dialog.close()

            pixel_dialog = ActionEditorDialog(
                MacroAction("wait_pixel_color", {"x": 40, "y": 60})
            )
            pixel_dialog.show()
            app.processEvents()
            pixel_marker = pixel_dialog._coordinate_overlay
            self.assertIsInstance(pixel_marker, CoordinateMarkerOverlay)
            self.assertTrue(pixel_marker.isVisible())
            pixel_dialog._widgets["y"].setValue(80)
            self.assertEqual((pixel_marker._x, pixel_marker._y), (40, 80))
            pixel_dialog.close()
        app.processEvents()

    def test_welcome_page_lists_and_opens_recent_macro(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            settings_path = Path(td) / "settings.ini"
            macro_path = Path(td) / "recent.mrec.json"
            MacroDocument(
                name="Recent",
                actions=[MacroAction("wait", {"ms": 50})],
            ).save(macro_path)

            win = MainWindow()
            win._settings = QSettings(
                str(settings_path),
                QSettings.Format.IniFormat,
            )
            win._refresh_recent_menu()
            self.assertIs(win.workspace.currentWidget(), win.welcome_page)
            self.assertEqual(win.welcome_recent_list.count(), 0)

            win._add_recent_file(macro_path)
            self.assertEqual(win.welcome_recent_list.count(), 1)
            item = win.welcome_recent_list.item(0)
            self.assertEqual(item.text(), macro_path.name)
            self.assertEqual(
                item.foreground().color().name(),
                "#93c5fd" if win._theme == "dark" else "#2563eb",
            )
            win._open_welcome_recent_file(item)

            self.assertEqual(win.document.actions[0].action_type, "wait")
            self.assertIs(win.workspace.currentWidget(), win.table)
            win.close()
            app.processEvents()

    def test_playback_interrupt_options_and_mouse_restore(self) -> None:
        from pynput import keyboard
        from PySide6.QtWidgets import QApplication
        from ui.dialogs import PlaybackSettingsDialog

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        settings = PlaybackSettingsDialog()
        self.assertTrue(settings.abort_on_key_press.isChecked())
        self.assertFalse(settings.abort_on_mouse_move.isChecked())
        self.assertTrue(settings.restore_mouse_position.isChecked())
        self.assertEqual(settings.hotkey_values()["start_append_recording"], "f8")
        self.assertEqual(settings.hotkey_values()["start_new_recording"], "")
        self.assertEqual(settings.hotkey_values()["stop"], "esc")
        self.assertEqual(settings.hotkey_values()["capture_mouse_position"], "space")

        key_player = MacroPlayer(
            MacroDocument(actions=[MacroAction("wait", {"ms": 1000})]),
            abort_on_key_press=True,
        )
        key_player._on_abort_key_press(keyboard.KeyCode.from_char("x"), injected=True)
        self.assertFalse(key_player.is_stopped())
        key_player._on_abort_key_press(keyboard.KeyCode.from_char("x"), injected=False)
        self.assertTrue(key_player.is_stopped())

        mouse_player = MacroPlayer(
            MacroDocument(actions=[MacroAction("wait", {"ms": 1000})]),
            abort_on_mouse_move=True,
        )
        mouse_player._on_abort_mouse_move(20, 30, injected=True)
        self.assertFalse(mouse_player.is_stopped())
        mouse_player._on_abort_mouse_move(20, 30, injected=False)
        self.assertTrue(mouse_player.is_stopped())

        class FakeMouse:
            def __init__(self) -> None:
                self.position = (40, 50)

        restore_player = MacroPlayer(
            MacroDocument(actions=[MacroAction("mouse_move", {"x": 100, "y": 200, "duration_ms": 0})]),
            restore_mouse_position=True,
        )
        fake_mouse = FakeMouse()
        restore_player._mouse = fake_mouse
        ok, msg = restore_player.run()
        self.assertTrue(ok, msg)
        self.assertEqual(fake_mouse.position, (40, 50))
        settings.close()
        app.processEvents()

    def test_playback_from_cursor_and_selection(self) -> None:
        from core.player import PlaybackCallbacks

        doc = MacroDocument(
            actions=[
                MacroAction("set_variable", {"name": "step", "value": "one"}),
                MacroAction("set_variable", {"name": "step", "value": "two"}),
                MacroAction("set_variable", {"name": "step", "value": "three"}),
            ]
        )
        visited: list[int] = []
        callbacks = PlaybackCallbacks(on_step=lambda idx, _action: visited.append(idx))
        ok, msg = MacroPlayer(doc, callbacks=callbacks, start_index=1).run()
        self.assertTrue(ok, msg)
        self.assertEqual(visited, [1, 2])

        visited.clear()
        ok, msg = MacroPlayer(doc, callbacks=callbacks, action_indices=[0, 2]).run()
        self.assertTrue(ok, msg)
        self.assertEqual(visited, [0, 2])

    def test_conditional_pixel_jumps_and_goto_playback(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "branch.txt"
            doc = MacroDocument(
                actions=[
                    # Step 0: pixel fails -> jumps to BRANCH_B
                    MacroAction(
                        "wait_pixel_color",
                        {
                            "x": 10,
                            "y": 10,
                            "color": "#FF0000",
                            "mode": "appear",
                            "tolerance": 5,
                            "timeout": 0.1,
                            "on_match": "BRANCH_A",
                            "on_timeout": "BRANCH_B",
                        },
                    ),
                    MacroAction("set_variable", {"name": "res", "value": "A"}, label="BRANCH_A"),
                    MacroAction("goto", {"target": "DONE"}),
                    MacroAction("set_variable", {"name": "res", "value": "B"}, label="BRANCH_B"),
                    MacroAction(
                        "save_variable",
                        {"name": "res", "path": str(out_file), "append": False},
                        label="DONE",
                    ),
                ]
            )
            with patch("core.player.wait_for_pixel_color", return_value=(False, (0, 0, 0))):
                ok, msg = MacroPlayer(doc).run()
                self.assertTrue(ok, msg)
            self.assertEqual(out_file.read_text(encoding="utf-8"), "B")

    def test_wait_pixel_color_or_condition_matches_second_pixel(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "branch.txt"
            doc = MacroDocument(
                actions=[
                    MacroAction(
                        "wait_pixel_color",
                        {
                            "x": 10,
                            "y": 10,
                            "color": "#0000FF",
                            "mode": "appear",
                            "tolerance": 5,
                            "timeout": 2,
                            "or_condition": {
                                "x": 20,
                                "y": 30,
                                "color": "#FF0000",
                                "mode": "appear",
                                "tolerance": 7,
                            },
                            "on_match": "MATCHED",
                            "on_timeout": "$ERROR",
                        },
                    ),
                    MacroAction("set_variable", {"name": "result", "value": "yes"}, label="MATCHED"),
                    MacroAction(
                        "save_variable",
                        {"name": "result", "path": str(out_file), "append": False},
                    ),
                ]
            )
            with patch(
                "core.player.wait_for_pixel_conditions",
                return_value=(True, [1], [(0, 0, 0), (255, 0, 0)]),
            ) as wait_mock:
                ok, msg = MacroPlayer(doc).run()

            self.assertTrue(ok, msg)
            self.assertEqual(out_file.read_text(encoding="utf-8"), "yes")
            wait_mock.assert_called_once()
            self.assertEqual(wait_mock.call_args.kwargs["match_mode"], "any")
            self.assertEqual(
                wait_mock.call_args.args[0][1]["target_rgb"], (255, 0, 0)
            )

    def test_key_press_repeat_count(self) -> None:
        from unittest.mock import patch

        act = MacroAction("key_press", {"keys": "tab", "repeat": 4, "repeat_delay_ms": 0})
        self.assertEqual(act.display_value, "tab  ×4")

        doc = MacroDocument(actions=[act])
        player = MacroPlayer(doc)
        with patch.object(player, "_press_combo") as mock_press:
            ok, msg = player.run()
            self.assertTrue(ok, msg)
            self.assertEqual(mock_press.call_count, 4)
            mock_press.assert_called_with("tab")

    def test_win32_windows_list(self) -> None:
        wins = list_visible_windows()
        self.assertIsInstance(wins, list)

    def test_ui_smoke_and_clipboard_cut_copy_paste(self) -> None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        recent_dir = tempfile.TemporaryDirectory()
        self.addCleanup(recent_dir.cleanup)
        win._settings = QSettings(
            str(Path(recent_dir.name) / "settings.ini"),
            QSettings.Format.IniFormat,
        )
        win._recovery_path = Path(recent_dir.name) / "macro-recovery.json"
        win._refresh_recent_menu()
        win._global_hotkey_bindings = win._read_hotkey_bindings()
        self.assertEqual(win._global_hotkey_bindings["start_append_recording"], frozenset({"f8"}))
        self.assertEqual(win._global_hotkey_bindings["stop"], frozenset({"esc"}))
        win._settings.setValue("hotkeys/playback", "ctrl+alt+p")
        win._global_hotkey_bindings = win._read_hotkey_bindings()
        self.assertEqual(
            win._global_hotkey_bindings["playback"],
            frozenset({"ctrl", "alt", "p"}),
        )
        from ui.pixel_picker import _hotkey_virtual_keys

        self.assertEqual(_hotkey_virtual_keys("ctrl+f"), (0x11, 0x46))

        recent_one = Path(recent_dir.name) / "one.mrec.json"
        recent_two = Path(recent_dir.name) / "two.mrec.json"
        MacroDocument(name="One").save(recent_one)
        MacroDocument(name="Two").save(recent_two)
        win._add_recent_file(recent_one)
        win._add_recent_file(recent_two)
        win._add_recent_file(recent_one)
        self.assertEqual(
            [path.name for path in win._recent_file_paths()],
            ["one.mrec.json", "two.mrec.json"],
        )
        win._refresh_recent_menu()
        self.assertEqual(win._recent_menu.actions()[0].text(), "one.mrec.json")
        win._open_recent_file(recent_two)
        self.assertTrue(os.path.samefile(win.current_file, recent_two))
        self.assertEqual(
            [path.name for path in win._recent_file_paths()],
            ["two.mrec.json", "one.mrec.json"],
        )
        win._clear_recent_files()
        self.assertEqual(win._recent_file_paths(), [])

        win._load_demo_macro()
        self.assertEqual(win.table.rowCount(), 10)
        self.assertEqual(win.table.item(0, 2).foreground().color().name(), "#334155")

        # Copy rows 0 and 1, then paste below row 1
        win._select_rows([0, 1])
        orig_id_0 = win.document.actions[0].id
        win._copy_selected()
        win._paste_actions()
        self.assertEqual(len(win.document.actions), 12)
        self.assertEqual(win.document.actions[2].action_type, win.document.actions[0].action_type)
        self.assertNotEqual(win.document.actions[2].id, orig_id_0)
        self.assertEqual(win._selected_rows(), [2, 3])

        # Cut the pasted rows (2 and 3), verify count returns to 10, then paste at end
        win._cut_selected()
        self.assertEqual(len(win.document.actions), 10)
        win.table.clearSelection()
        win._paste_actions()
        self.assertEqual(len(win.document.actions), 12)
        self.assertEqual(win._selected_rows(), [10, 11])

        # Verify wait_pixel_color renders with swatch icon cleanly in table
        win.document.actions.append(
            MacroAction(
                "wait_pixel_color",
                {"x": 120, "y": 340, "color": "#22C55E", "mode": "appear", "tolerance": 10, "timeout": 15.0},
                label="CHECK_OK",
            )
        )
        win._refresh_table()
        self.assertEqual(win.table.rowCount(), 13)
        self.assertEqual(win.table.item(12, 1).text(), "CHECK_OK")
        self.assertIn("#22C55E", win.table.item(12, 3).text())

        # Verify importing real .mrf into MainWindow
        mrf_path = ROOT / "CARGA FACTURAS ELECTRONICAS ALIMENTOS.mrf"
        if mrf_path.exists():
            win._import_mrf_path(mrf_path)
            self.assertGreater(win.table.rowCount(), 70)

        win._on_playback_step(9)
        self.assertEqual(win._selected_rows(), [9])
        win._on_playback_finished(False, "Playback stopped by user.")
        self.assertEqual(win._active_row, 9)
        self.assertEqual(win._selected_rows(), [9])
        win._on_playback_finished(True, "Playback completed successfully.")
        self.assertEqual(win._active_row, -1)
        self.assertEqual(win._selected_rows(), [])

        # Regression test: modal ActionEditorDialog.exec() must stay alive & save after Spacebar capture!
        from unittest.mock import patch
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QDialog
        from pynput import keyboard
        from ui.dialogs import ActionEditorDialog, HotkeyCaptureDialog

        capture = HotkeyCaptureDialog(win)
        capture._on_key_press(keyboard.Key.alt_l)
        capture._on_key_release(keyboard.Key.alt_l)
        self.assertEqual(capture.hotkey, "alt")
        self.assertEqual(int(capture.result()), int(QDialog.DialogCode.Accepted))

        combo_capture = HotkeyCaptureDialog(win)
        combo_capture._on_key_press(keyboard.Key.ctrl_l)
        combo_capture._on_key_press(keyboard.KeyCode.from_char("f"))
        self.assertEqual(combo_capture.hotkey, "ctrl+f")

        click_act = MacroAction("mouse_click", {"button": "left", "clicks": 1, "x": 10, "y": 20})
        dlg = ActionEditorDialog(click_act, win)
        space_state = {"down": False}

        def fake_vk_down(vk: int) -> bool:
            return space_state["down"] if vk == 0x20 else False

        def drive_modal_capture() -> None:
            # Schedule Spacebar press while PixelPickerDialog is open
            QTimer.singleShot(80, lambda: space_state.__setitem__("down", True))
            dlg._capture_coords_with_space()
            space_state["down"] = False
            # Confirm dialog with OK after capture returns
            QTimer.singleShot(40, dlg._on_accept)

        with patch("ui.pixel_picker.get_cursor_pos", return_value=(812, 439)), patch(
            "ui.pixel_picker._is_vk_down", side_effect=fake_vk_down
        ):
            QTimer.singleShot(40, drive_modal_capture)
            res = dlg.exec()

        self.assertEqual(res, int(QDialog.DialogCode.Accepted))
        self.assertEqual(dlg.action.params["x"], 812)
        self.assertEqual(dlg.action.params["y"], 439)

        win.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
