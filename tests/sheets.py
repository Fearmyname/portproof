"""照客户端的规则读写出来的原理图，和写它的代码没有关系：同一组导线里首尾相接的才连，组与组之间靠网络名，各页通用；引脚要正好在导线的端点上。
坐标差一点点不计较：用公制画的图在客户端里试过，引脚和导线照样连着（D26、D37）。"""

import json
from collections import defaultdict
from pathlib import Path

from portproof import eprj3


cell = lambda x, y: (round(x * 100), round(y * 100))  # 坐标换成 0.01 一格
around = lambda x, y: {(i + di, j + dj) for i, j in [cell(x, y)] for di in (-1, 0, 1) for dj in (-1, 0, 1)}


def attributes(page, owner):
    return {r.body["key"]: r.body for r in page.records if r.type == "ATTR" and r.body["parentId"] == owner}


def placed_pins(docs):
    """图上每个引脚：(器件记录的编号, 位号或名称, 引脚号, 引脚名) → 接线一头的坐标。器件先转、再左右翻。"""
    page, symbols, found = docs[-1], {d.uuid: d for d in docs if d.doc_type == "SYMBOL"}, []
    for c in (r for r in page.records if r.type == "COMPONENT"):
        own = attributes(page, c.id)
        symbol = symbols[own["Symbol"]["value"]]
        for pin in (r for r in symbol.records if r.type == "PIN" and r.body["partId"] == c.body["partId"]):
            x, y = pin.body["x"], pin.body["y"]
            for _ in range(c.body["rotation"] // 90):
                x, y = -y, x
            texts = {key: body["value"] for key, body in attributes(symbol, pin.id).items()}
            found.append(((c.id, own["Designator"]["value"] if "Designator" in own else f"[{own['Name']['value']}]", texts["Pin Number"], texts["Pin Name"]), (round(c.body["x"] + (-x if c.body["isMirror"] else x), 6), round(c.body["y"] + y, 6))))
    return found


def read_nets(pages):
    """→ (引脚 → 网络的编号, 网络的编号 → 名字)。引脚写成 placed_pins 的键。"""
    parent = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            a = parent[a]
        return a

    for number, docs in enumerate(pages.values()):
        page, ends, kinds, corners = docs[-1], defaultdict(set), {r.id: r.type for r in docs[-1].records}, defaultdict(list)
        for line in (r.body for r in page.records if r.type == "LINE"):
            ends[line["lineGroup"]] |= around(line["startX"], line["startY"]) | around(line["endX"], line["endY"])
            corners[line["lineGroup"]] += [(line["startX"], line["startY"]), (line["endX"], line["endY"])]
        for mask in (r.body for r in page.records if r.type == "MASK_REGION"):  # 整个在屏蔽区域里面的导线不算
            for group, points in corners.items():
                if all(mask["dotX1"] < x < mask["dotX2"] and mask["dotY2"] < y < mask["dotY1"] for x, y in points):
                    ends.pop(group, None)
        pins = placed_pins(docs)
        for key, _ in pins:
            find(("pin", key))
        for group, points in ends.items():
            if kinds[group] == "WIRE":
                if name := attributes(page, group).get("NET"):
                    parent[find((number, group))] = find(("name", name["value"]))
                for key, place in pins:
                    if cell(*place) in points:
                        parent[find(("pin", key))] = find((number, group))
    names = {find(item): item[1] for item in list(parent) if item[0] == "name"}
    return {item[1]: find(item) for item in list(parent) if item[0] == "pin"}, names


def pages_of(files):
    """工程里的图页：名称 → 其中的各个文档。files 是 路径 → 内容。"""
    return {name.rsplit("/", 1)[-1][:-6]: eprj3.loads(text) for name, text in files.items() if name.endswith(".esch2")}


def parts_of(pages):
    """→ {器件自己的编号: (参数, {引脚号: 网络名})}，几个部件合在一起。"""
    where, names = read_nets(pages)
    found = {}
    for docs in pages.values():
        devices = {d.uuid: d.records[0].body["attributes"] for d in docs if d.doc_type == "DEVICE"}
        for c in (r for r in docs[-1].records if r.type == "COMPONENT"):
            own = {key: body["value"] for key, body in attributes(docs[-1], c.id).items()}
            if "Designator" in own:
                props, pins = found.setdefault(own["Unique ID"], ({**devices[own["Device"]], **own}, {}))
                pins |= {key[2]: names.get(net, "") for key, net in where.items() if key[0] == c.id}
    return found


def client_reading(project: Path, comps, pads):
    """client.read_schematic 的结果。comps、pads 是客户端读到的板上器件和焊盘。更新 PCB：编号相同的照原理图改，板上多的删掉，少的补上；
    图上没有对应引脚的焊盘，网络去掉（B2、V16 在客户端里就是这样）。没有引脚的、写成“不转到 PCB”的器件不在网表里（D30）。"""
    pages = pages_of({p.name: p.read_text(encoding="utf-8") for p in sorted((project / "sch").rglob("*.esch2"))})
    parts = parts_of(pages)
    pcb = next(d for d in eprj3.loads(next((project / "pcb").glob("*.epcb2")).read_text(encoding="utf-8")) if d.doc_type == "PCB")
    unique = {r.id: r.body["attrs"].get("Unique ID") for r in pcb.records if r.type == "COMPONENT"}
    netlist = {"components": {uid: {"props": props, "pinInfoMap": {n: {"name": n, "number": n, "net": net} for n, net in pins.items()}} for uid, (props, pins) in parts.items() if pins and props["Convert to PCB"] == "yes"}}
    before = {"count": {"LINE": 1}, "comps": [list(c) for c in comps], "pads": [list(p) for p in pads]}
    kept = {c[0]: parts[unique[c[0]]] for c in comps if unique[c[0]] in parts}
    after = {"count": {"LINE": 1}, "comps": [[c[0], kept[c[0]][0]["Designator"], *c[2:]] for c in comps if c[0] in kept],
             "pads": [[*p[:4], kept[p[5]][1].get(p[1], "") if p[5] in kept else p[4], p[5]] for p in pads if p[5] in kept or not p[5]]}
    after["comps"] += [[uid, props["Designator"], 0, 0, 0, 1] for uid, (props, _) in parts.items() if uid not in unique.values() and props["Convert to PCB"] == "yes"]
    return {"pages": [list(pages)], "netlist": json.dumps(netlist), "problems": [], "before": before, "updated": True, "after": after}
