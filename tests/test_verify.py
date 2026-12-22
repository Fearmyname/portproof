"""一条命令的全流程：转换、核对、出证书。CI 里没有客户端，用原厂制造文件冒充客户端的导出，读回的内容照工程文件给。"""

import base64
import functools
import io
import json
import re
import shutil
import zipfile
from pathlib import Path

import pytest
from synthetic import build_cfb, gerber_text, sample_pcbdoc

from portproof import certificate, client as eda, eprj3, migrate
from portproof.artwork import board_contours
from portproof.cases import default_data_dir, load_cases
from portproof.cli import main
from portproof.ir import UNITS_PER_MIL, from_mm
from portproof.pcbdoc import read_pcbdoc
from portproof.precheck import _iter_files, load_sources, precheck
from portproof.project import project_digest
from portproof.verify import project_files

CASES = [c for c in ("C1", "C2", "C3") if load_cases()[c].pcbdoc_path(default_data_dir()).is_file()]


@functools.cache
def _board(case_id):
    return read_pcbdoc(load_cases()[case_id].pcbdoc_path(default_data_dir()))


def _fab(case_id):
    return load_cases()[case_id].local_path(default_data_dir(), "gerber")


def pack(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(f"gerber/{name}", data)
    return base64.b64encode(buffer.getvalue()).decode()


class FakeClient:
    """冒充客户端：读回的内容照工程文件给，导出的制造文件是给定的。change 可以在交出之前改动它们。"""

    version = "fake"

    def __init__(self, board, files, change=None):
        self.board, self.files, self.change = board, files, change or (lambda read: None)
        self.shown = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def validate(self, pcb):
        assert pcb.is_file()
        return {"error": 0, "warning": 0}

    def show(self, index):
        self.shown.append(index)

    def run(self, index, source):
        _, pcb = project_files(index.parent)
        docs = eprj3.loads(pcb.read_text(encoding="utf-8"))
        board_doc = next(d for d in docs if d.doc_type == "PCB")
        attrs = {(r.body["parentId"], r.body["key"]): r.body["value"] for r in board_doc.records if r.type == "ATTR"}
        ids = {attrs[r.id, "Designator"]: r for r in board_doc.records if r.type == "COMPONENT"}
        mil = lambda v: round(v / UNITS_PER_MIL, 1)  # 客户端的接口只给到 0.1 mil
        comps = [[r.id, d, r.body["x"], r.body["y"], r.body["angle"], r.body["layerId"]] for d, r in ids.items()]
        pads = [[(ids[self.board.components[p.component].designator].id if p.component is not None else "0" * 16) + f"p{p.index}", p.name, mil(p.x), mil(p.y), self.board.net_name(p.net) or ""] for p in self.board.pads]
        if "exportGerber" in source:
            from portproof.verify import _expected_counts

            read = {"count": _expected_counts(docs), "comps": comps, "pads": pads, "drc": [], "strings": [r.body["text"] for r in board_doc.records if r.type == "STRING"],
                    "descriptions": [[c.designator, c.description] for c in self.board.components], "gerber": pack(self.files), "rebuilt": None}
            if "hasPlanes = true" in source:
                read["rebuilt"] = {"drc": [], "gerber": read["gerber"]}
            self.change(read)
            return read
        moved = comps[0][0]
        if "modify(" in source:
            self.moved = True
            return {"moved": moved, "comps": comps, "pads": pads}
        shift = lambda row: [*row[:2], row[2] + eda.MOVE, *row[3:]] if row[0].startswith(moved) else row
        return {"count": {}, "comps": [shift(c) for c in comps], "pads": [shift(p) for p in pads]}


def fab_as_export(case_id):
    """原厂的 Gerber 和钻孔，加上一份按客户端习惯命名的板框。"""
    board, folder = _board(case_id), _fab(case_id)
    offset = precheck(board, load_sources(folder)).gerber_offset
    files = {name: data.decode("latin-1") for name, data in _iter_files(folder) if not name.upper().endswith(".GKO")}
    ring = [(from_mm(x) - offset[0], from_mm(y) - offset[1]) for x, y in board_contours(board)[0][1].exterior.coords]
    files["Gerber_BoardOutlineLayer.GKO"] = gerber_text(path=ring)
    return files


def run(case_id, tmp_path, monkeypatch, *, files=None, change=None, fab=True, show=False):
    board = _board(case_id)
    client = FakeClient(board, files or fab_as_export(case_id), change)
    monkeypatch.setattr(migrate.eda, "Client", lambda given=None: client)
    source = load_cases()[case_id].pcbdoc_path(default_data_dir())
    result = migrate.run(board, source, tmp_path / "out", fab=_fab(case_id) if fab else None, show=show)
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


@pytest.mark.parametrize("case_id", CASES)
def test_a_faithful_export_passes_and_the_certificate_is_complete(case_id, tmp_path, monkeypatch):
    result, data, client = run(case_id, tmp_path, monkeypatch, show=True)
    assert data["verdict"] == "PASS", [(c["title"], c["summary"], c["examples"]) for c in data["checks"] if c["status"] != "pass"]
    assert (data["netlist"]["mismatch"], data["drill"]["mismatch"], data["differences"]) == (0, 0, [])
    assert data["reference"]["kind"] == "fab" and data["project"]["digest"] == project_digest(result.project)
    valid(data, certificate.schema())
    board = _board(case_id)
    assert len(data["layers"]) == len(board.layers) + 6  # 铜层，加上阻焊、锡膏、丝印各两面
    assert ("planes" in {c["key"] for c in data["checks"]}) == any(l.plane for l in board.layers)
    assert client.shown == [project_files(result.project)[0]] and result.opened
    page = result.html.read_text(encoding="utf-8")
    assert "通过" in page and page.count("<figure") >= len(board.layers) and not re.search(r"""(?:src|href)=["']?https?:""", page)  # 单个文件，不联网
    text = certificate.to_text(data)
    assert text.startswith("结论：通过（PASS）") and "差异" not in text.split("核对项目")[0]


def _without_flash(text, number):
    """去掉 Gerber 里第 number 个闪光。"""
    parts = re.split(r"((?:X-?\d+)?(?:Y-?\d+)?D03\*)", text)
    assert len(parts) > 2 * number + 1
    parts[2 * number + 1] = ""
    return "".join(parts)


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_a_missing_pad_is_found_and_traced_to_its_source(tmp_path, monkeypatch):
    files = fab_as_export("C1")
    name = next(n for n in files if n.endswith(".GTL"))
    files[name] = _without_flash(files[name], 0)
    _, data, _ = run("C1", tmp_path, monkeypatch, files=files)
    assert data["verdict"] == "FAIL"
    failed = {c["key"] for c in data["checks"] if c["status"] == "fail"}
    assert "copper" in failed and "drills" not in failed
    # 焊盘压着走线，缺掉的部分可能分成几块，但都指向同一个焊盘
    assert {(d["side"], d["cause"], d["source"][0]["kind"], d["source"][0]["index"]) for d in data["differences"]} == {("missing", "conversion", "pads", data["differences"][0]["source"][0]["index"])}
    d = data["differences"][0]
    board = _board("C1")
    found = getattr(board, d["source"][0]["kind"])[d["source"][0]["index"]]
    x, y = ((v - o) * 2.54e-6 for v, o in zip((found.x, found.y), board.origin))
    assert abs(d["at_mm"][0] - x) < 1 and abs(d["at_mm"][1] - y) < 1  # 坐标与 Altium 界面上显示的相同
    assert d["source"][0]["label"] in certificate.to_text(data)


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_wrong_net_shifted_pin_and_lost_text_are_reported(tmp_path, monkeypatch):
    def change(read):
        read["pads"][0][4] = "WRONG"
        read["pads"][1][2] += 5
        read["descriptions"][0][1] = "???"
        read["count"]["VIA"] -= 1
    _, data, _ = run("C1", tmp_path, monkeypatch, change=change)
    checks = {c["key"]: c for c in data["checks"]}
    assert data["verdict"] == "FAIL" and data["netlist"]["mismatch"] == 2
    assert checks["netlist"]["details"]["wrong_net"] == 1 and "WRONG" in checks["netlist"]["examples"][0]
    assert checks["texts"]["status"] == checks["counts"]["status"] == "fail" and checks["copper"]["status"] == "pass"


@pytest.mark.skipif("C2" not in CASES, reason="C2 未下载")
def test_ground_pads_cut_off_by_a_rebuild_are_reported(tmp_path, monkeypatch):
    """重建内电层后焊盘断开，铜皮和 DRC 都看不出来，要逐孔比。这里把重建后的内电层换成一整圈都挖空的。"""
    def change(read):
        files = fab_as_export("C2")
        name = next(n for n in files if n.endswith(".GP1"))
        board, offset = _board("C2"), precheck(_board("C2"), load_sources(_fab("C2"))).gerber_offset
        holes = [(p.x - offset[0], p.y - offset[1], "C,0.12000") for p in board.pads if p.hole > 0 and board.net_name(p.net) == "GND"]
        files[name] = gerber_text(holes)
        read["rebuilt"]["gerber"] = pack(files)
    _, data, _ = run("C2", tmp_path, monkeypatch, change=change)
    planes = next(c for c in data["checks"] if c["key"] == "planes")
    assert planes["status"] == "fail" and planes["details"]["lost"] == 6 and data["verdict"] == "FAIL"


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_without_fab_files_the_pcbdoc_is_the_reference(tmp_path, monkeypatch):
    result, data, _ = run("C1", tmp_path, monkeypatch, fab=False)
    assert data["verdict"] == "PASS" and data["reference"]["kind"] == "pcbdoc" and "没有原厂制造文件" in data["reference"]["note"]
    result.certificate.notes = [{"note": "某种没有迁移的东西", "count": 3, "effect": "lost"}]
    assert result.certificate.verdict == "REVIEW" and "3 个对象" in result.certificate.conclusion
    result.certificate.reference = "fab"  # 有原厂文件时，影响制造的缺失会在逐层比对里露出来
    assert result.certificate.verdict == "PASS"


def _sample(tmp_path, name="板子"):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "示例.PcbDoc").write_bytes(build_cfb(sample_pcbdoc()))
    return folder / "示例.PcbDoc"


def test_without_a_client_nothing_is_claimed(tmp_path, monkeypatch, capsys):
    def missing(given=None):
        raise eda.ClientError("找不到嘉立创EDA 专业版")
    monkeypatch.setattr(migrate.eda, "Client", missing)
    path = _sample(tmp_path)
    assert main(["migrate", str(path)]) == 3
    shown = capsys.readouterr()
    assert "结论：没有验完（INCOMPLETE）" in shown.out and "找不到嘉立创EDA 专业版" in shown.out and "附近没有原厂制造文件" in shown.err
    folder = path.parent / "示例-portproof"
    assert (folder / "certificate.html").is_file() and list(folder.glob("*/*.eprj3"))
    assert main(["report", str(folder)]) == 3 and "INCOMPLETE" in capsys.readouterr().out
    assert main(["report", str(path)]) == 2 and "不是 PortProof 的证书" in capsys.readouterr().err


def test_results_the_user_changed_are_never_overwritten(tmp_path):
    folder = tmp_path / "板-portproof"
    project = folder / "demo"
    project.mkdir(parents=True)
    (project / "a.txt").write_text("1")
    (folder / "certificate.json").write_text(json.dumps({"schema": "portproof/certificate/1", "project": {"name": "demo", "digest": project_digest(project)}}))
    assert migrate.output_folder(folder) == folder and not folder.exists()  # 没有改过：重做一份就是了
    project.mkdir(parents=True)
    (project / "a.txt").write_text("用户改过")
    (folder / "certificate.json").write_text(json.dumps({"schema": "portproof/certificate/1", "project": {"name": "demo", "digest": "0" * 64}}))
    assert migrate.output_folder(folder) == tmp_path / "板-portproof-2" and (project / "a.txt").read_text() == "用户改过"
    (tmp_path / "别的").mkdir()
    (tmp_path / "别的" / "照片.jpg").write_text("x")
    assert migrate.output_folder(tmp_path / "别的") == tmp_path / "别的-2"


@pytest.mark.skipif(not {"C1", "C2"} <= set(CASES), reason="C1、C2 未下载")
def test_fab_files_nearby_are_used_only_when_they_match(tmp_path):
    board = tmp_path / "工程" / "板.PcbDoc"
    board.parent.mkdir()
    shutil.copy(load_cases()["C1"].pcbdoc_path(default_data_dir()), board)
    assert migrate.find_fab(board, _board("C1")) == (None, [])
    shutil.copytree(_fab("C2"), tmp_path / "工程" / "旧板" / "Gerber")
    found, others = migrate.find_fab(board, _board("C1"))
    assert found is None and tmp_path / "工程" / "旧板" / "Gerber" in others  # 别的板子的，不拿来作参照
    shutil.copytree(_fab("C1"), tmp_path / "Project Outputs")
    assert migrate.find_fab(board, _board("C1"))[0] == tmp_path / "Project Outputs"
