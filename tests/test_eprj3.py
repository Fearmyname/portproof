import json

import pytest

from portproof import eprj3
from portproof.eprj3 import Eprj3Error, IdMaker, dumps, loads, new_document, num, ring_path


def two_docs():
    fp = new_document("FOOTPRINT", "0123456789abcdef", "fedcba9876543210", 1700000000000)
    fp.add("META", "META", {"title": "R0402", "description": "", "tags": [], "source": ""})
    fp.add("PAD", "e1", {"num": "1", "centerX": -20, "centerY": 0})
    fp.add("PAD", "e2", {"num": "2", "centerX": 20, "centerY": 0})
    pcb = new_document("PCB", "1111111111111111", "fedcba9876543210", 1700000000000)
    pcb.add("META", "META", {"title": "PCB1", "parent": "", "source": "", "board": "2222222222222222"})
    pcb.add("NET", '["NET","GND"]', {"netType": None})
    pcb.add("POLY", "aaaaaaaaaaaaaaaa", {"netName": "", "layerId": 11, "width": 10, "polyType": "BOARD_OUTLINE",
                                         "path": [0, 0, "L", 100, 0, 100, 100, 0, 0]})
    pcb.add("COMPONENT", "c000000000000001", {"layerId": 1, "x": 0, "y": 0, "angle": 0,
                                              "pinSwapInfo": {"c000000000000001e1": {}, "c000000000000001e2": {}}})
    pcb.add("ATTR", "c000000000000001e3", {"parentId": "c000000000000001", "key": "Footprint", "value": "0123456789abcdef"})
    pcb.add("PAD_NET", '["PAD_NET","c000000000000001","1","e1"]', {"padNet": "GND"})
    pcb.add("LINE", "bbbbbbbbbbbbbbbb", {"netName": "GND", "layerId": 1, "startX": 0, "startY": 0, "endX": 10, "endY": 0, "width": 10})
    return [fp, pcb]


def test_record_lines_round_trip():
    docs = two_docs()
    text = dumps(docs)
    lines = text.split("|\n")
    assert lines[0].startswith('{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT"')
    assert lines[1] == '{"type":"META","ticket":2,"id":"META"}||{"title":"R0402","description":"","tags":[],"source":""}'
    assert not text.endswith("|") and not text.endswith("\n")  # 与编辑器写出的文件一样，最后一条后面没有分隔符
    back = loads(text)
    assert [d.doc_type for d in back] == ["FOOTPRINT", "PCB"]
    assert [(r.type, r.id, r.ticket) for r in back[1].records] == [(r.type, r.id, r.ticket) for r in docs[1].records]
    assert back[0].head["editVersion"] == "2.3.0" and back[0].head["version"] == "1700000000000"


def test_loads_tolerates_trailing_separator_and_reads_deletions():
    text = '{"type":"DOCHEAD"}||{"docType":"PCB","client":"a","uuid":"b"}|\n{"type":"LINE","ticket":5,"id":"x"}||{"width":1}|\n{"type":"NET","ticket":6,"id":"[\\"NET\\",\\"\\"]"}|||\n'
    doc = loads(text)[0]
    assert doc.head_ticket is None  # 官方示例的 DOCHEAD 没有 ticket
    assert [(r.type, r.body) for r in doc.records] == [("LINE", {"width": 1}), ("NET", None)]  # 内容为空串：删除标记


@pytest.mark.parametrize(
    "text, message",
    [
        ('{"type":"LINE","id":"x"}||{}', "缺少 DOCHEAD"),
        ('{"type":"DOCHEAD"}||{"docType":"PCB"}|\n{"type":"LINE","id":"x"}{"a":1}', "没有 '||'"),
        ('{"type":"DOCHEAD"}||{"docType":"PCB"}|\n{"type":"LINE","id":"x"}||{bad', "不是合法 JSON"),
    ],
)
def test_loads_errors(text, message):
    with pytest.raises(Eprj3Error, match=message):
        loads(text)


def test_numbers_paths_and_ids():
    assert (num(12.000000001), num(-0.00001), num(1.23456789), num(89.9998175, 6)) == (12, 0, 1.2346, 89.999818)
    assert isinstance(num(3.0), int)
    path = ring_path([(0, 0, 0), (10, 0, 90), (20, 10, 0), (20, 20, 0)])
    assert path == [0, 0, "L", 10, 0, "ARC", 90, 20, 10, "L", 20, 20, 0, 0]  # 连续直线共用一个 L，每段圆弧各写角度
    assert eprj3.path_points(path) == [(0, 0), (10, 0), (20, 10), (20, 20), (0, 0)]
    a, b = IdMaker("seed"), IdMaker("seed")
    assert a.hex16("pad", 1) == b.hex16("pad", 1) and len(a.hex32("x")) == 32
    assert a.hex16("pad", 1) != a.hex16("pad", 1)  # 同一组键再要一次也不重复


def test_check_passes_clean_documents():
    assert eprj3.check(two_docs()) == []


def test_check_reports_broken_references_and_degenerate_geometry():
    fp, pcb = two_docs()
    pcb.add("PAD_NET", '["PAD_NET","c000000000000001","2","e9"]', {"padNet": "VCC"})
    pcb.add("PAD_NET", '["PAD_NET","c000000000000001","3","e2"]', {"padNet": "GND"})
    pcb.add("ATTR", "c000000000000009e1", {"parentId": "c000000000000009", "key": "Designator", "value": "R9"})
    pcb.add("LINE", "cccccccccccccccc", {"netName": "", "layerId": 1, "startX": 5, "startY": 5, "endX": 5.05, "endY": 5, "width": 10})
    pcb.add("ARC", "dddddddddddddddd", {"netName": "", "layerId": 1, "startX": 0, "startY": 0, "endX": 0, "endY": 0, "angle": 360, "width": 5})
    pcb.records.append(eprj3.Record("VIA", "bbbbbbbbbbbbbbbb", {"netName": "GND"}, 3))
    fp.head["uuid"] = "XYZ"
    problems = eprj3.check([fp, pcb])
    text = "\n".join(problems)
    assert "DOCHEAD.uuid 不是 16 位小写十六进制" in text
    assert "Footprint 指向不存在的封装" in text  # 封装 uuid 改坏了，器件的 Footprint 属性找不到它
    assert "id bbbbbbbbbbbbbbbb 重复" in text and "ticket 3 重复" in text
    assert "parentId c000000000000009 不是器件" in text
    assert "LINE cccccccccccccccc 长度不足 0.1 mil" in text
    assert "ARC dddddddddddddddd 角度 360 会被客户端丢弃" in text and "起点与终点重合" in text


def test_check_reports_pad_net_problems():
    fp, pcb = two_docs()
    pcb.add("PAD_NET", '["PAD_NET","c000000000000001","2","e9"]', {"padNet": "VCC"})
    pcb.add("PAD_NET", '["PAD_NET","c000000000000001","3","e2"]', {"padNet": "GND"})
    pcb.records = [r for r in pcb.records if r.type != "POLY"]
    text = "\n".join(eprj3.check([fp, pcb]))
    assert "指向封装里不存在的图元 e9" in text
    assert "网络 VCC 没有定义" in text
    assert "焊盘号与封装里的焊盘不一致" in text
    assert "没有板框" in text


def test_check_reports_records_the_client_drops():
    fp, pcb = two_docs()
    pcb.add("LINE", "cccccccccccccccc", {"netName": "", "layerId": 3, "startX": 0, "startY": 0, "endX": 10, "endY": 0, "width": 5})
    fp.add("ARC", "e9", {"netName": "", "layerId": 3, "startX": 0, "startY": 0, "endX": 10, "endY": 0, "angle": 90, "width": 5})
    text = "\n".join(eprj3.check([fp, pcb]))
    assert "LINE cccccccccccccccc 在非铜层 3 上，客户端会丢弃" in text
    pcb.add("LAYER", '["LAYER",15]', {"layerId": 15, "layerType": "PLANE"})
    pcb.add("LINE", "dddddddddddddddd", {"netName": "", "layerId": 15, "startX": 0, "startY": 0, "endX": 10, "endY": 0, "width": 5})
    assert any("LINE dddddddddddddddd 在内电层 15 上" in p for p in eprj3.check([fp, pcb]))
    pcb.add("VIA", "eeeeeeeeeeeeeeee", {"netName": "", "topSolderExpansion": -1000, "bottomSolderExpansion": None})
    assert any("VIA eeeeeeeeeeeeeeee 的开窗扩展只写了一部分" in p for p in eprj3.check([fp, pcb]))
    assert "封装里有 ARC e9，客户端读到它会中断" in text


def test_component_ticket_must_precede_its_attributes():
    fp, pcb = two_docs()
    for r in pcb.records:
        if r.type == "COMPONENT":
            r.ticket = 99
    assert any("ticket 不小于它的属性" in p for p in eprj3.check([fp, pcb]))


def test_shell_keeps_json_array_ids():
    _, pcb = two_docs()
    line = eprj3.record_line(pcb.records[-2])
    shell = json.loads(line.partition("||")[0])
    assert json.loads(shell["id"]) == ["PAD_NET", "c000000000000001", "1", "e1"]
