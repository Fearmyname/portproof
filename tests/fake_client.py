"""冒充嘉立创EDA 客户端：CI 里没有客户端，用原厂制造文件代替它的导出，读回的内容照工程文件给。"""

import base64
import functools
import io
import json
import re
import zipfile
from pathlib import Path

from shapely import STRtree
from shapely.affinity import translate
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union
from sheets import client_reading
from synthetic import gerber_text

from portproof import client as eda, eprj3, migrate
from portproof.artwork import Source, board_contours
from portproof.cases import default_data_dir, load_cases
from portproof.ir import UNITS_PER_MIL, from_mm, mm
from portproof.parts import _KINDS, _PREFIXES, _SHOP_ONLY, board_lands, marked
from portproof.pcbdoc import read_pcbdoc
from portproof.precheck import _iter_files, align, load_sources
from portproof.reference import read_fab
from portproof.verify import project_files

CASES = [c for c in ("C1", "C2", "C3") if load_cases()[c].pcbdoc_path(default_data_dir()).is_file()]


@functools.cache
def board_of(case_id):
    return read_pcbdoc(load_cases()[case_id].pcbdoc_path(default_data_dir()))


def fab_of(case_id):
    return load_cases()[case_id].local_path(default_data_dir(), "gerber")


def pack(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(f"gerber/{name}", data)
    return base64.b64encode(buffer.getvalue()).decode()


def _in_mil(lands):
    """客户端给的焊盘：编号、左、下、右、上（mil）、有没有孔。"""
    return [[n, *(round(v / 0.0254, 2) for v in (x - w / 2, y - h / 2, x + w / 2, y + h / 2)), hole] for n, x, y, w, h, hole in lands]


def as_drawn(board, design):
    """元件库里的料，正好都是图上标的、板上画的那样：{编号: client.look_up() 给的那几项，加上 lands}。"""
    found = {}
    for part in marked(design):
        kinds = _PREFIXES.get(re.match("[A-Z]*", part.designator)[0], ())
        text = next((f"{_KINDS[k][3]}:{t}" + ";常温频差:±10ppm" * (k == "Y") for k in kinds for _, t in part.labels if _KINDS[k][1](t, True)), "")
        lands = _in_mil(board_lands(board, part.component)) if part.component is not None else []
        found.setdefault(part.number, {"name": next((t for _, t in part.labels), ""), "size": "", "text": text, "lands": lands})
    return found


def shop_of(case_id):
    """C1 用的元件库：图上写着编号的都有，正好是图上标的那个。没有写编号的 7 个里，J1、J3、J4 和 P1、P2 找得到；J2 的型号有两种，一种装不上，一种后面多几个字；CB1 没有写型号。"""
    board = board_of(case_id)
    lands = lambda name: _in_mil(board_lands(board, next(k for k, c in enumerate(board.components) if c.designator == name)))
    more = {"C721": ("M22-2510205", "插件", lands("J1")), "C722": ("61300411121", "插件", lands("P1")), "C723": ("67503-1020", "SMD", [["1", 0, 0, 40, 40, False]]), "C724": ("675031020 ALT", "SMD", lands("J2"))}
    return as_drawn(board, migrate.nearby_schematic(Path(board.path), board).design) | {n: {"name": name, "size": size, "text": "", "lands": pads} for n, (name, size, pads) in more.items()}


def _suits(part, words, category, size, count, start, rounds):
    """这个料搜不搜得到：每个词都要在它的型号、尺寸、参数里，“基础库”只要基础库的。"""
    text = f"{part['name']} {part['size']} {part['text']}".lower()
    return all(part.get("basic") if word == "基础库" else word.lower() in text for word in words.split()) and size in ("", part["size"]) and start in re.sub(r"[^A-Z0-9]", "", part["name"].upper())


class FakeClient:
    """冒充客户端：读回的内容照工程文件给，导出的制造文件是给定的。change 可以在交出之前改动它们。

    library 是元件库里的料，见 as_drawn；不给时照板子自己的原理图编。asked 是查过的编号，一次一组。补料号时搜的是同一个库，words 是搜过的词。
    """

    version = "fake"

    def __init__(self, board, files, change=None, change_sheets=None):
        self.board, self.files, self.change, self.change_sheets = board, files, change or (lambda read: None), change_sheets or (lambda read: None)
        self.shown, self.problems, self.sheet_problems, self.library, self.asked, self.words = [], [], [], None, [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def validate(self, pcb):
        assert pcb.is_file()
        problems = self.problems if pcb.suffix == ".epcb2" else self.sheet_problems
        return {"summary": {"error": len(problems), "warning": 0}, "problems": problems}

    def show(self, index):
        self.shown.append(index)

    def ask(self, source, seconds):
        what, given = re.search(r"\bconst (numbers|questions|wanted) = (.*?), seconds = \d+;", source, re.DOTALL).groups()  # 经真的 Client 发来的，外面还包着一层
        if self.library is None:
            self.library = as_drawn(self.board, migrate.nearby_schematic(Path(self.board.path), self.board).design)
        about = lambda n, part: {"number": n, "maker": "", "basic": False, "footprint": n} | {k: v for k, v in part.items() if k != "lands"}
        if what == "wanted":
            return {"lands": {n: self.library[n]["lands"] for n in json.loads(given)}, "trouble": ""}
        if what == "questions":
            questions = json.loads(given)
            self.words += [words for words, *_ in questions]
            return {"found": [[about(n, p) for n, p in self.library.items() if _suits(p, *q)] for q in questions], "trouble": ""}
        numbers = json.loads(given)
        self.asked.append(numbers)
        known = {n: self.library.get(n, {"name": "", "size": "", "text": "", "lands": []}) for n in numbers if n in self.library or n in _SHOP_ONLY}
        return {"parts": {n: about(n, part) for n, part in known.items()}, "lands": {n: part["lands"] for n, part in known.items()}, "trouble": ""}

    def run(self, index, source):
        if "zoomToBoardOutline" in source:  # 打开给用户看的，只是翻到板子那一页
            return True
        _, pcb = project_files(index.parent)
        docs = eprj3.loads(pcb.read_text(encoding="utf-8"))
        board_doc = next(d for d in docs if d.doc_type == "PCB")
        attrs = {(r.body["parentId"], r.body["key"]): r.body["value"] for r in board_doc.records if r.type == "ATTR"}
        ids = {attrs[r.id, "Designator"]: r for r in board_doc.records if r.type == "COMPONENT"}
        mil = lambda v: round(v / UNITS_PER_MIL, 1)  # 客户端的接口只给到 0.1 mil
        comps = [[r.id, d, r.body["x"], r.body["y"], r.body["angle"], r.body["layerId"]] for d, r in ids.items()]
        owner = lambda p: ids[self.board.components[p.component].designator].id if p.component is not None else ""
        pads = [[f"{owner(p)}p{p.index}", p.name, mil(p.x), mil(p.y), self.board.net_name(p.net) or "", owner(p)] for p in self.board.pads]
        if "importChanges" in source:
            read = client_reading(index.parent, comps, pads)
            self.change_sheets(read)
            return read
        if "exportGerber" in source:
            from portproof.verify import _areas, _expected_counts, _length_groups

            read = {"count": _expected_counts(docs), "comps": comps, "pads": pads, "drc": [], "strings": [r.body["text"] for r in board_doc.records if r.type == "STRING"],
                    "descriptions": [[d, self._description(docs, r)] for d, r in ids.items()], "gerber": pack(self.files), "rebuilt": None}
            names = {n.index: n.name for n in self.board.nets}
            read["groups"] = {"classes": [{"name": c.name, "nets": list(c.members)} for c in self.board.classes_of("net")],
                              "pairs": [{"name": d.name, "positiveNet": names.get(d.positive), "negativeNet": names.get(d.negative)} for d in self.board.diff_pairs],
                              "lengths": [{"name": k, "nets": sorted(v)} for k, v in _length_groups(docs).items()], "areas": [list(k) for k in _areas(docs)]}
            if "rebuild = true" in source:
                read["rebuilt"] = {"drc": [], "gerber": read["gerber"]}
            self.change(read)
            return read
        moved = comps[0][0]
        if "modify(" in source:
            self.moved = True
            return {"moved": moved, "comps": comps, "pads": pads}
        shift = lambda row: [*row[:2], row[2] + eda.MOVE, *row[3:]] if moved in (row[0], row[5]) else row
        return {"count": {}, "comps": [shift(c) for c in comps], "pads": [shift(p) for p in pads]}


    def _description(self, docs, component):
        """器件的描述：自己写了的照自己的，没有写的照器件文档。"""
        device = next(d for d in docs if d.uuid == next(r.body["value"] for r in next(d for d in docs if d.doc_type == "PCB").records if r.type == "ATTR" and r.body["parentId"] == component.id and r.body["key"] == "Device"))
        return component.body["attrs"].get("Description", device.records[0].body["attributes"]["Description"])


def _drawn(area, offset):
    """把一层的图形写成 Gerber。从外到里一层一层地画：先画外圈，再挖里面的洞，然后画洞里的图形。"""
    polygons = list(getattr(area, "geoms", [area]))
    outside = STRtree([Polygon(g.exterior) for g in polygons])
    depth = [len(outside.query(g.representative_point(), predicate="within")) for g in polygons]
    rings = [(r, dark) for level in sorted(set(depth)) for dark in (True, False) for g, d in zip(polygons, depth) if d == level for r in ([g.exterior] if dark else g.interiors)]
    return gerber_text(regions=[([(from_mm(x) - offset[0], from_mm(y) - offset[1]) for x, y in r.coords[:-1]], dark) for r, dark in rings])


@functools.cache
def _exported(case_id):
    board, folder = board_of(case_id), fab_of(case_id)
    sources, source = load_sources(folder), Source(board)
    offset, fab = align(board, sources)[0], read_fab(board, sources, align(board, sources)[0], source)
    files = {name: data.decode("latin-1") for name, data in _iter_files(folder) if not name.upper().endswith(".GKO")}
    ring = [(from_mm(x) - offset[0], from_mm(y) - offset[1]) for x, y in board_contours(board)[0][1].exterior.coords]
    files["Gerber_BoardOutlineLayer.GKO"] = gerber_text(path=ring)
    # 原厂文件把丝印上的圆弧画成了折线，客户端画的是真正的圆弧
    return files | {layer.file: _drawn(fab.patched(number, source), offset) for number, layer in fab.layers.items() if layer.arcs is not None and layer.info.kind == "silk"}


def fab_as_export(case_id):
    """原厂的 Gerber 和钻孔，加上一份按客户端习惯命名的板框。"""
    return dict(_exported(case_id))


def fab_with_a_moved_part(case_id, designator, dx, dy):
    """有人在客户端里把一个顶面的器件挪走以后导出的样子：顶面各层照 PcbDoc 画，只有它的图形平移（mm），走线不动。"""
    board, files = board_of(case_id), fab_as_export(case_id)
    offset = align(board, load_sources(fab_of(case_id)))[0]
    part, source = next(c.index for c in board.components if c.designator == designator), Source(board)
    for layer, ending in ((1, ".GTL"), (37, ".GTS"), (35, ".GTP"), (33, ".GTO")):
        shapes = [translate(p.shape, dx, dy) if getattr(board, p.kind)[p.index].component == part else p.shape for p in source.primitives(layer)]
        # 它的丝印文字也跟着走，画一小块代替笔画
        shapes += [Point(mm(t.x) + dx, mm(t.y) + dy).buffer(0.2) for t in board.texts if t.component == part and t.layer == layer and board.shown(t)]
        files[next(n for n in files if n.upper().endswith(ending))] = _drawn(unary_union(shapes), offset)
    return files


def run(case_id, tmp_path, monkeypatch, *, files=None, change=None, change_sheets=None, fab=True, show=False, schematic=True):
    board = board_of(case_id)
    client = FakeClient(board, files or fab_as_export(case_id), change, change_sheets)
    monkeypatch.setattr(migrate.eda, "Client", lambda *given: client)
    monkeypatch.setattr(migrate.eda, "open_projects", lambda *given: [])
    source = load_cases()[case_id].pcbdoc_path(default_data_dir())
    drawing = migrate.nearby_schematic(source, board) if schematic else None
    result = migrate.run(board, source, tmp_path / "out", fab=fab_of(case_id) if fab is True else fab or None, drawing=drawing, show=show)
    return result, json.loads(result.json.read_text(encoding="utf-8")), client


def valid(value, schema, where="证书"):
    """JSON Schema 的一小部分，够检查证书用。"""
    if "const" in schema:
        assert value == schema["const"], where
    if "enum" in schema:
        assert value in schema["enum"], f"{where} = {value!r}"
    kinds = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool, "null": type(None)}
    names = schema.get("type", [])
    if names:
        names = [names] if isinstance(names, str) else names
        assert any(isinstance(value, kinds[n]) for n in names), f"{where} 的类型是 {type(value).__name__}，应为 {names}"
    if "pattern" in schema:
        assert re.search(schema["pattern"], value), where
    if isinstance(value, dict) and "properties" in schema:
        assert set(schema["required"]) <= set(value) <= set(schema["properties"]), f"{where}：{set(schema['properties']) ^ set(value)}"
        for key, item in value.items():
            valid(item, schema["properties"][key], f"{where}.{key}")
    if isinstance(value, list) and "items" in schema:
        for k, item in enumerate(value):
            valid(item, schema["items"], f"{where}[{k}]")
