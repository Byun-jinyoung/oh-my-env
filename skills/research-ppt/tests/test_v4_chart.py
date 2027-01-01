"""Check the plotted coordinates against the source values, including missing data."""

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from v4.chart import CHART_TYPES, ChartError, render_chart  # noqa: E402
from v4.theme import load_tokens  # noqa: E402

COMPLEXES = ("Antibody", "Protein pair", "DNA")
# Names and displayed values of three real result slides.
ABLATION = {"DynaHelix": ("0.143", "0.308", "0.576"), "Without expansion": ("0.103", "0.316", "0.568"),
            "Random hot spots": ("0.105", "0.310", "0.516"), "Base model": ("0.031", "0.246", "0.574")}
BENCHMARK = {"Backbone with DynaHelix": ("0.377", "0.529", "0.566"),
             "Backbone with base constraint": ("0.313", "0.514", "0.565"),
             "Backbone alone": ("0.320", "0.486", "0.545"), "Second predictor alone": ("0.257", "0.510", "0.526")}
SELECTION = {"DockQ": ("0.679", "0.541", "0.510", "0.453")}
RULES = ("Oracle over all candidates", "Top 5 with IfaceRanking", "Top 5 without clustering", "Top 1")


def chart(kind="dot", **fields):
    return {"chart_type": kind, "title": 'A < B & "C"', "series": [
        {"name": "A&B", "color": "#23457a", "points": [
            {"label": "Low", "key": "a"}, {"label": "Mid", "value": 0},
            {"label": "High", "key": "b"}]}], **fields}


def table_chart(kind, rows, labels):
    """A keyed chart from {series name: values}, and the values it needs."""
    values = {f"{name}/{label}": shown for name, row in rows.items() for label, shown in zip(labels, row)}
    series = [{"name": name, "points": [{"label": label, "key": f"{name}/{label}"} for label in labels]}
              for name in rows]
    return {"chart_type": kind, "title": "Top 1 DockQ", "series": series}, values


# Helvetica's real advance widths, so a layout that only trusts its own estimate still fails here.
def advance(text, size):
    narrow = {" ": .278, ".": .278, ",": .278, "i": .222, "l": .222, "t": .278, "f": .278, "r": .333, "-": .333,
              "I": .278, "m": .833, "w": .722, "k": .5, "c": .5, "s": .5, "■": .76}
    return size * sum(narrow.get(c, .722 if c.isupper() else .556) for c in text)


def text_boxes(root):
    boxes = []
    for node in root.findall(".//{*}text"):
        size, x, y = (float(node.get(name)) for name in ("font-size", "x", "y"))
        width = advance(node.text, size)
        left = x - width * {"start": 0, "middle": .5, "end": 1}[node.get("text-anchor")]
        boxes.append((node.text, left, y - .72 * size, left + width, y))
    return boxes


def plot_dots(root, series_count=1):
    # Each series contributes one legend circle before the data marks.
    return root.findall(".//{*}circle")[series_count:]


class ChartTests(unittest.TestCase):
    def assert_readable(self, root):
        """No text leaves the picture, and no text touches other text or a mark."""
        _, _, width, height = map(float, root.get("viewBox").split())
        boxes = text_boxes(root)
        for text, x0, y0, x1, y1 in boxes:
            self.assertTrue(0 <= x0 and x1 <= width and 0 <= y0 and y1 <= height, text)
        marks = [("dot", x - 5, y - 5, x + 5, y + 5) for x, y in (
            (float(c.get("cx")), float(c.get("cy"))) for c in root.findall(".//{*}circle"))]
        marks += [("bar", x, y, x + w, y + h) for x, y, w, h in (
            [float(r.get(name)) for name in ("x", "y", "width", "height")] for r in root.findall(".//{*}rect"))]
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:] + marks:
                apart = a[3] <= b[1] or b[3] <= a[1] or a[4] <= b[2] or b[4] <= a[2]
                self.assertTrue(apart, (a, b))
        return [text for text, *_ in boxes]

    def test_standalone_svg_inherits_the_theme_font_stack(self):
        fonts = load_tokens()["type"]
        for kind in CHART_TYPES:
            svg, _ = render_chart(*table_chart(kind, SELECTION, RULES))
            root = ET.fromstring(svg)
            self.assertEqual(root.get("font-family"), ", ".join([fonts["font_main"], *fonts["font_fallback"]]))

    def test_real_labels_neither_collide_nor_leave_the_picture(self):
        cases = ((ABLATION, COMPLEXES), (BENCHMARK, COMPLEXES), (SELECTION, RULES))
        for rows, labels in cases:
            for kind in CHART_TYPES:
                with self.subTest(kind=kind, first=next(iter(rows))):
                    spec, values = table_chart(kind, rows, labels)
                    spec.update(y_label="Mean DockQ", x_label="Complex", note="n = 5 seeds")
                    root = ET.fromstring(render_chart(spec, values)[0])
                    texts = self.assert_readable(root)
                    for name in rows:
                        self.assertIn("■ " + name if kind == "bar" else name, texts)
                    self.assertTrue(set(" ".join(labels).split()) <= set(" ".join(texts).split()))

    def test_labels_that_cannot_fit_are_refused_not_shrunk(self):
        for rows, labels, title in (
                ({"S" * 90: ("1",)}, ("A",), "T"), ({"S": ("1", "2")}, ("Antibodyantigen" * 3, "B"), "T"),
                ({"S": ("1",) * 5}, [f"{i} extraordinarily long category name" for i in range(5)], "T"),
                ({"S": ("1",)}, ("A",), "word " * 60)):
            spec, values = table_chart("bar", rows, labels)
            with self.subTest(title=title, labels=labels[0]), self.assertRaisesRegex(ChartError, "shorten label"):
                render_chart(dict(spec, title=title), values)

    def test_series_use_the_same_non_color_cues_in_the_key_and_plot(self):
        colors = ["#1F5FBF", "#00695E", "#A8480A", "#14294B", "#5B6472"]
        for kind in ("dot", "line"):
            spec, values = table_chart(kind, {f"S{i}": (str(i), str(i + 1)) for i in range(5)}, "AB")
            root = ET.fromstring(render_chart(spec, values)[0])
            circles = root.findall(".//{*}circle")
            self.assertEqual([c.get("fill") for c in circles], colors + [c for c in colors for _ in range(2)])
            self.assertNotIn("■", "".join(root.itertext()))
            for previous, node in zip(root, list(root)[1:]):
                if node.tag.endswith("}path"):
                    self.assertTrue(previous.tag.endswith("}circle"))
                    centre = node.get("transform").removeprefix("translate(").removesuffix(")").split()
                    self.assertEqual(list(map(float, centre)), [float(previous.get(k)) for k in ("cx", "cy")])
            symbols = [p.get("d") for p in root.findall(".//{*}path")]
            self.assertEqual(len(set(symbols)), 4)  # first series is solid
            self.assertEqual(symbols[4:], [symbol for symbol in symbols[:4] for _ in range(2)])
            if kind == "line":
                lines = [e for e in root.findall(".//{*}line") if e.get("stroke-width") == "3"]
                self.assertEqual(len({e.get("stroke-dasharray") for e in lines}), 5)

    def test_dots_of_one_category_never_overlap(self):
        spec, values = table_chart("dot", ABLATION, COMPLEXES)
        dots = [(float(c.get("cx")), float(c.get("cy")))
                for c in plot_dots(ET.fromstring(render_chart(spec, values)[0]), len(ABLATION))]
        self.assertEqual(len(dots), 12)
        for i, (x, y) in enumerate(dots):
            for other_x, other_y in dots[i + 1:]:
                self.assertGreaterEqual((x - other_x) ** 2 + (y - other_y) ** 2, 100)
        crowded = table_chart("dot", {f"S{i}": ("1",) * 12 for i in range(5)}, [f"C{i}" for i in range(12)])
        with self.assertRaisesRegex(ChartError, "width"):
            render_chart(*crowded)

    def test_values_are_shown_as_written_or_not_at_all(self):
        for kind in ("bar", "dot"):
            for rows, labels in ((ABLATION, COMPLEXES), (BENCHMARK, COMPLEXES), (SELECTION, RULES)):
                with self.subTest(kind=kind, first=next(iter(rows))):
                    spec, values = table_chart(kind, rows, labels)
                    shown = self.assert_readable(ET.fromstring(render_chart(spec, values)[0]))
                    for value in {v for row in rows.values() for v in row}:
                        self.assertGreaterEqual(shown.count(value), sum(row.count(value) for row in rows.values()))
        peak = ET.fromstring(render_chart(*table_chart("dot", SELECTION, RULES))[0])
        above, = [float(t.get("y")) for t in peak.findall(".//{*}text")
                  if t.text == "0.679" and t.get("text-anchor") == "middle"]
        self.assertLess(above, min(float(c.get("cy")) for c in plot_dots(peak)))
        spec, values = table_chart("bar", SELECTION, RULES)
        self.assertNotIn(b">0.541<", render_chart(spec, values, show_values=False)[0])
        dense, values = table_chart("bar", {f"S{i}": ("0.12345",) * 6 for i in range(5)}, [f"C{i}" for i in range(6)])
        self.assertNotIn(b">0.12345<", render_chart(dense, values)[0].replace(b"text-anchor=\"end\">0.12345<", b""))
        signed, values = table_chart("bar", {"S": ("-2.5 %", "0 %", "3.1 %")}, "ABC")
        texts = self.assert_readable(ET.fromstring(render_chart(dict(signed, unit="%"), values)[0]))
        self.assertTrue({"-2.5 %", "0 %", "3.1 %"} <= set(texts))

    def test_an_unknown_key_is_an_error_not_a_missing_value(self):
        for kind in CHART_TYPES:
            with self.subTest(kind=kind), self.assertRaisesRegex(ChartError, "unknown value key: 'b'"):
                render_chart(chart(kind), {"a": "1"}, allow_literals=True)

    def test_a_number_without_a_key_needs_permission(self):
        values = {"a": "1", "b": "2"}
        with self.assertRaisesRegex(ChartError, "value key"):
            render_chart(chart(), values)
        for missing in (None, "", "not reported"):
            spec = chart()
            spec["series"][0]["points"][1]["value"] = missing
            self.assertIn(b"not reported", render_chart(spec, values)[0])

    def test_a_chart_of_nothing_is_refused(self):
        for kind in CHART_TYPES:
            spec, values = table_chart(kind, {"S": (None, "")}, "AB")
            with self.subTest(kind=kind), self.assertRaisesRegex(ChartError, "all values missing"):
                render_chart(spec, values)

    def test_missing_notes_do_not_collide(self):
        spec, values = table_chart("bar", {"A": (None,) * 6 + ("1",), "B": ("",) * 6 + ("2",)}, "abcdefg")
        texts = self.assert_readable(ET.fromstring(render_chart(spec, values)[0]))
        self.assertEqual(texts.count("not") + texts.count("not reported"), 12)

    def test_ticks_stay_inside_and_read_as_plain_numbers(self):
        for row, expected in ((("-1.2345e-05", "2e-06"), "-1.2345e-05"), (("0", "1234567"), "1,234,567"),
                              (("-1234567", "5"), "-1,234,567"), (("-0.0", "5"), "0")):
            for kind in CHART_TYPES:
                with self.subTest(row=row, kind=kind):
                    spec, values = table_chart(kind, {"S": row}, "AB")
                    root = ET.fromstring(render_chart(spec, values)[0])
                    self.assert_readable(root)
                    ticks = [t.text for t in root.findall(".//{*}text") if t.get("text-anchor") == "end"]
                    self.assertIn(expected, ticks)
                    self.assertNotIn("-0", ticks)

    def test_determinism_escape_and_scale(self):
        self.assertEqual(CHART_TYPES, ("dot", "bar", "line"))
        for kind in CHART_TYPES:
            spec = chart(kind, x_label="Dose", y_label="Score", unit="%", note="<script/>")
            raw, keys = render_chart(spec, {"b": "6.0 %", "a": "-2 %"}, allow_literals=True)
            self.assertEqual((raw, keys), render_chart(spec, {"a": "-2 %", "b": "6.0 %"},
                                                             allow_literals=True))
            self.assertEqual(keys, ("a", "b"))
            root = ET.fromstring(raw)
            self.assertEqual(root.get("viewBox"), "0 0 640 360")
            self.assertIsNone(root.find(".//{*}script"))
            texts = root.findall(".//{*}text")
            self.assertTrue(all(float(t.get("font-size").removesuffix("px")) >= 15 for t in texts))
            for label in (spec["title"], "A&B", "Dose", "Score", "%", "<script/>"):
                self.assertIn(label, " ".join(root.itertext()))
            if kind == "bar":
                bars = root.findall(".//{*}rect")
                self.assertEqual(len(bars), 3)
                self.assertTrue(all("stroke" not in r.attrib for r in bars))
                negative, zero, positive = bars
                self.assertEqual(float(zero.get("height")), 0)
                self.assertAlmostEqual(float(negative.get("y")), float(positive.get("y")) +
                                       float(positive.get("height")), places=2)
                self.assertAlmostEqual(float(negative.get("height")) * 3, float(positive.get("height")), places=2)
            else:
                ys = [float(c.get("cy")) for c in plot_dots(root)]
                self.assertEqual(len(ys), 3)
                self.assertGreater(ys[0], ys[1])
                self.assertAlmostEqual((ys[0] - ys[1]) / (ys[0] - ys[2]), 0.25, places=3)

    def test_line_rejects_series_that_disagree_with_the_shared_axis(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                labels = ("k1", "k10") if reverse else ("k1", "k5", "k10")
                rows = {"A": ("1", "10"), "B": ("11", "2")} if reverse else {
                    "A": ("1", "not reported", "10"), "B": ("2", "6", "11")}
                spec, values = table_chart("line", rows, labels)
                if reverse:
                    spec["series"][1]["points"].reverse()
                else:
                    del spec["series"][0]["points"][1]
                with self.assertRaisesRegex(ChartError, "x-axis order"):
                    render_chart(spec, values)

    def test_explicit_gap_preserves_axis_order_and_other_series_trend(self):
        labels = ["k1", "k5", "k10"]
        spec, values = table_chart("line", {"A": ("1", "not reported", "10"), "B": ("2", "6", "11")}, labels)
        root = ET.fromstring(render_chart(spec, values)[0])
        self.assertEqual([t.text for t in root.findall(".//{*}text") if t.text in labels], labels)
        a, _, b, mid, end = plot_dots(root, 2)
        lines = root.findall(".//{*}line")
        self.assertFalse([line for line in lines if line.get("stroke") == a.get("fill")])
        self.assertEqual(sum(line.get("stroke") == b.get("fill") for line in lines), 2)
        self.assertTrue(float(b.get("cx")) < float(mid.get("cx")) < float(end.get("cx")))
        self.assertTrue(float(b.get("cy")) > float(mid.get("cy")) > float(end.get("cy")))

    def test_missing_values_are_gaps(self):
        for missing in (None, "not reported", ""):
            spec = chart("line")
            spec["series"][0]["points"][1] = {"key": "m", "label": "Mid"}
            raw, keys = render_chart(spec, {"a": "-1e-2", "m": missing, "b": "3"})
            root = ET.fromstring(raw)
            self.assertIn("m", keys)
            self.assertIn("not reported", "".join(root.itertext()))
            self.assertEqual(len(plot_dots(root)), 2)
            self.assertFalse(root.findall(".//{*}polyline"))
            self.assertFalse([line for line in root.findall(".//{*}line") if line.get("stroke") == "#23457a"])
        raw, _ = render_chart(chart("bar"), {"a": None, "b": ""}, allow_literals=True)
        self.assertEqual(raw.count(b"not reported"), 2)
        self.assertEqual(raw.count(b"<rect "), 1)

    def test_grouped_bars_and_connected_lines(self):
        spec = chart("bar")
        spec["series"].append({"name": "Second", "points": [{"label": "Low", "value": 1}]})
        root = ET.fromstring(render_chart(spec, {"a": "1", "b": "2"}, allow_literals=True)[0])
        bars = root.findall(".//{*}rect")
        self.assertEqual(len(set(r.get("x") for r in bars)), 4)
        self.assertEqual(len(set(r.get("fill") for r in bars)), 2)
        line = ET.fromstring(render_chart(chart("line"), {"a": "1", "b": "2"}, allow_literals=True)[0])
        self.assertTrue(line.findall(".//{*}polyline") or
                        [e for e in line.findall(".//{*}line") if e.get("stroke") == "#23457a"])

    def test_invalid_inputs_fail_closed(self):
        for spec in (None, chart("pie"), chart(dual_axis=True), chart(y2_label="other"),
                     chart(series=[]), chart(series=[{}]), chart(series=[{"name": "x", "points": []}]),
                     chart(title="\x00"), chart(unit=3)):
            with self.subTest(spec=spec), self.assertRaises(ChartError):
                render_chart(spec, {"a": "1", "b": "2"}, allow_literals=True)
        for update in ({"axis": "right"}, {"color": "#ffffff"}, {"color": 'red" onload="x'},
                       {"points": [{"label": "x", "key": "a", "value": 2}]}):
            spec = chart()
            spec["series"][0].update(update)
            with self.subTest(update=update), self.assertRaises(ChartError):
                render_chart(spec, {"a": "1", "b": "2"}, allow_literals=True)
        for value in ("NaN", "Inf", "-Infinity", "1e999", "1e-999", "1.2.3", True, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ChartError):
                render_chart(chart(), {"a": value, "b": "2"}, allow_literals=True)
