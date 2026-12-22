"""等价证书的三种样子：JSON 给程序和 Agent 读，HTML 给人看（单个文件，不联网），文字摘要给命令行。"""

from __future__ import annotations

import json
import math
from html import escape
from pathlib import Path

from .artwork import SILK_LAYERS, outline_shape
from .notes import ASSUMED, CHANGED, EFFECTS, LOST, PENDING
from .verify import VERDICTS, Certificate

STATUS = {"pass": "通过", "fail": "没通过", "skip": "没有做"}
CAUSES = {
    "conversion": "PcbDoc 里不是这样，是转换或客户端造成的",
    "source": "与 PcbDoc 的读取结果一致，但与原厂文件不同：可能是读取有误，也可能是原厂文件与 PcbDoc 本身不同",
}
SIDES = {"missing": "少了", "extra": "多了"}
NOT_COVERED = [
    "丝印文字的字形：两边字体不同，只核对了文字内容和图形",
    "设计规则、网络类和差分对：还没有迁移，客户端用的是自己的默认规则",
    "机械层、装配层和三维模型",
    "原理图：目前只迁移 PCB",
    "设计本身对不对：证书只说明转换前后一样",
]
MAX_CROPS = 24  # HTML 里最多画这么多处差异的局部图，全部差异都在 JSON 里


def schema() -> dict:
    return json.loads((Path(__file__).parent / "schema" / "certificate-1.json").read_text(encoding="utf-8"))


# ---- 文字摘要 ----


def to_text(data: dict) -> str:
    """由证书的 JSON 得出的摘要，命令行和 Agent 用。"""
    reference = data["reference"]
    lines = [f"结论：{VERDICTS[data['verdict']]}（{data['verdict']}）", data["conclusion"], "",
             f"源文件：{data['source']['file']}（{data['source']['format']}）", f"工程：{data['project']['name']}", f"参照：{reference['note']}",
             f"客户端：{data['client']['version'] or '没有用到'}", "", "核对项目："]
    for c in data["checks"]:
        lines.append(f"  [{STATUS[c['status']]}] {c['title']}：{c['summary']}")
        lines += [f"      · {e}" for e in c["examples"][:5]]
    if data["differences"]:
        lines += ["", f"差异 {len(data['differences'])} 处（坐标与 Altium、嘉立创EDA 界面上显示的相同，单位 mm）："]
        for d in sorted(data["differences"], key=lambda d: -d["area_mm2"])[:20]:
            lines.append(f"  {d['title']}：({d['at_mm'][0]}, {d['at_mm'][1]}) {SIDES[d['side']]} {d['area_mm2']} mm²" + (f"，在{_sources(d)}" if d["source"] else "") + f"。{CAUSES[d['cause']]}")
        if len(data["differences"]) > 20:
            lines.append(f"  其余 {len(data['differences']) - 20} 处见 certificate.json")
    for effect in (LOST, ASSUMED):
        items = [n for n in data["exceptions"] if n["effect"] == effect]
        if items:
            lines += ["", f"{EFFECTS[effect]}："] + [f"  {n['note']}：{n['count']}" for n in items]
    return "\n".join(lines)


def _sources(d: dict) -> str:
    return "、".join(s["label"] + (f"（{s['net']}）" if s["net"] else "") for s in d["source"])


# ---- 图 ----


class _Canvas:
    """板上的一块区域画成 SVG。坐标取整数，省地方：整层图 1 mm 为 100，局部放大图为 1000。"""

    def __init__(self, bounds: tuple[float, float, float, float], margin: float, detail: float, scale: int = 100) -> None:
        x0, y0, x1, y1 = bounds
        self.x0, self.y1, self.scale = x0 - margin, y1 + margin, scale
        self.width, self.height = max(1, round((x1 - x0 + 2 * margin) * scale)), max(1, round((y1 - y0 + 2 * margin) * scale))
        self.detail = detail  # 画图时允许的偏差，mm

    def xy(self, x: float, y: float) -> tuple[int, int]:
        return round((x - self.x0) * self.scale), round((self.y1 - y) * self.scale)

    def path(self, shape, css: str) -> str:
        if shape.is_empty:
            return ""
        shape = shape.simplify(self.detail, preserve_topology=False) if self.detail else shape
        out = []
        for polygon in getattr(shape, "geoms", [shape]):
            if polygon.geom_type != "Polygon" or polygon.is_empty:
                continue
            for ring in (polygon.exterior, *polygon.interiors):
                points = [self.xy(x, y) for x, y in ring.coords]
                steps = [(bx - ax, by - ay) for (ax, ay), (bx, by) in zip(points, points[1:-1]) if (ax, ay) != (bx, by)]
                if len(steps) >= 2:
                    out.append(f"M{points[0][0]} {points[0][1]}l" + " ".join(f"{dx} {dy}" for dx, dy in steps) + "z")
        return f'<path class="{css}" d="{"".join(out)}"/>' if out else ""

    def svg(self, body: str, label: str) -> str:
        return f'<svg viewBox="0 0 {self.width} {self.height}" role="img" aria-label="{escape(label)}">{body}</svg>'


def _layer_figure(cert: Certificate, result, board_edge) -> str:
    canvas = _Canvas(board_edge.bounds, 1.0, 0.03)
    info = result.info
    body = canvas.path(board_edge, "edge") + canvas.path(result.client, info.kind)
    for side in ("missing", "extra"):
        for d in (d for d in result.differences if d.side == side):
            body += canvas.path(d.shape, side)
    radius = max(canvas.width, canvas.height) // 60
    for d in result.differences[:200]:
        x, y = canvas.xy(d.shape.centroid.x, d.shape.centroid.y)
        body += f'<circle class="mark" cx="{x}" cy="{y}" r="{radius}"/>'
    count = len(result.differences)
    facts = f"{count} 处差异" if count else "没有差异"
    if info.kind == "silk":
        detail = f"文字的字体不同，笔画出入 {result.text_area:.2f} mm²，不算差异"
    else:
        detail = f"参照 {result.reference.area:.2f} mm²，客户端 {result.client.area:.2f} mm²，边缘出入共 {result.deviation:.3f} mm²"
    return (f'<figure class="{"bad" if count else "good"}">{canvas.svg(body, info.title)}<figcaption><strong>{escape(info.title)}</strong>'
            f'<span class="tag">{facts}</span><small>{detail}</small></figcaption></figure>')


def _difference_rows(cert: Certificate, data: dict) -> str:
    items = [(r, d) for r in cert.layers for d in r.differences]
    items.sort(key=lambda t: -t[1].area)
    rows = []
    for result, d in items[:MAX_CROPS]:
        entry = cert._difference(result, d)
        x0, y0, x1, y1 = d.shape.bounds
        size = max(x1 - x0, y1 - y0, 0.6)
        cx, cy, half = (x0 + x1) / 2, (y0 + y1) / 2, size * 0.9 + 0.6
        window = (cx - half, cy - half, cx + half, cy + half)
        canvas = _Canvas(window, 0, 0.002, 1000)
        from shapely.geometry import box

        frame = box(*window)
        body = canvas.path(result.client.intersection(frame), result.info.kind) + canvas.path(d.shape, d.side)
        rows.append(f'<tr><td class="crop">{canvas.svg(body, entry["title"])}<small>{2 * half:.1f} mm 见方</small></td><td><strong>{escape(entry["title"])}</strong><br>'
                    f'({entry["at_mm"][0]}, {entry["at_mm"][1]}) {SIDES[d.side]} {entry["area_mm2"]} mm²'
                    + (f'<br>源图元：{escape(_sources(entry))}' if entry["source"] else "") + f'<br><span class="muted">{CAUSES[d.cause]}</span></td></tr>')
    more = f'<p class="muted">共 {len(items)} 处，这里画出最大的 {MAX_CROPS} 处，全部在 certificate.json 里。</p>' if len(items) > MAX_CROPS else ""
    return f'<table class="differences">{"".join(rows)}</table>{more}'


# ---- HTML ----

_STYLE = """
:root{color-scheme:light dark;--bg:#fbfaf8;--card:#fff;--ink:#1d1c1a;--muted:#6b6862;--line:#e2dfd8;--good:#1a7f4b;--bad:#c4281c;--warn:#9a6700;--idle:#5b6472;
--copper:#c98a4b;--plane:#b98f62;--solder:#5f9e7c;--paste:#8b94a3;--silk:#6d6a78;--edge:#f3efe6;--missing:#d92d20;--extra:#1d5fd1}
@media (prefers-color-scheme:dark){:root{--bg:#171614;--card:#201f1c;--ink:#edeae3;--muted:#a39f95;--line:#38352f;--good:#4cc38a;--bad:#ff7a6e;--warn:#e2b13c;--idle:#a3adbd;
--copper:#c08347;--plane:#a67f55;--solder:#5b9676;--paste:#7f8898;--silk:#a9a5b8;--edge:#2a2823;--missing:#ff5f52;--extra:#6ea2ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 20px 64px}h1{font-size:20px;margin:0 0 4px;font-weight:600}h2{font-size:17px;margin:40px 0 12px}
.muted,small{color:var(--muted)}small{font-size:13px}.verdict{margin:20px 0 8px;padding:20px 24px;border-radius:10px;background:var(--card);border:1px solid var(--line);border-left:6px solid var(--tone)}
.verdict b{display:block;font-size:30px;line-height:1.3;color:var(--tone)}.verdict p{margin:6px 0 0;font-size:16px}
.PASS{--tone:var(--good)}.FAIL{--tone:var(--bad)}.REVIEW{--tone:var(--warn)}.INCOMPLETE{--tone:var(--idle)}
dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 18px;margin:16px 0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}
table{border-collapse:collapse;width:100%;background:var(--card);border:1px solid var(--line);border-radius:8px}td,th{padding:9px 14px;border-top:1px solid var(--line);text-align:left;vertical-align:top}tr:first-child td{border-top:0}
td.state{white-space:nowrap;font-weight:600}.pass{color:var(--good)}.fail{color:var(--bad)}.skip{color:var(--idle)}td ul{margin:4px 0 0;padding-left:18px;color:var(--muted)}td.name{white-space:nowrap}
.layers{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}figure{margin:0;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden;cursor:zoom-in}
figure.bad{border-color:var(--bad)}figure.big{grid-column:1/-1;cursor:zoom-out}figure svg{display:block;width:100%;height:auto;max-height:86vh}figcaption{padding:10px 14px;display:grid;grid-template-columns:1fr auto;gap:2px 10px}figcaption small{grid-column:1/-1}
.tag{font-size:13px;color:var(--good)}.bad .tag{color:var(--bad)}path{fill-rule:evenodd;stroke:none}.edge{fill:var(--edge)}.copper{fill:var(--copper)}.plane{fill:var(--plane)}.solder{fill:var(--solder)}.paste{fill:var(--paste)}.silk{fill:var(--silk)}
.missing{fill:var(--missing)}.extra{fill:var(--extra)}.mark{fill:none;stroke:var(--missing);stroke-width:12}.crop{width:180px}.crop svg{width:160px;height:160px;background:var(--edge);display:block}
.key{display:inline-block;width:12px;height:12px;border-radius:2px;margin:0 4px 0 14px;vertical-align:-1px}details{margin:8px 0}summary{cursor:pointer}ul.plain{margin:6px 0;padding-left:20px}
@media (max-width:600px){td.name{white-space:normal}.crop{width:120px}.crop svg{width:110px;height:110px}}@media print{figure{break-inside:avoid}body{background:#fff}}
"""


def to_html(cert: Certificate) -> str:
    data = cert.to_dict()
    b = data["board"]
    checks = "".join(
        f'<tr><td class="name">{escape(c["title"])}</td><td class="state {c["status"]}">{STATUS[c["status"]]}</td><td>{escape(c["summary"])}'
        + (f'<ul>{"".join(f"<li>{escape(e)}</li>" for e in c["examples"][:8])}</ul>' if c["examples"] and c["status"] == "fail" else "") + "</td></tr>" for c in data["checks"])
    parts = [
        f'<h1>等价证书 · {escape(data["source"]["file"])}</h1><p class="muted">Altium Designer → 嘉立创EDA 专业版，由迁证 PortProof {escape(data["tool"]["version"])} 核对</p>',
        f'<section class="verdict {data["verdict"]}"><b>{VERDICTS[data["verdict"]]}</b><p>{escape(data["conclusion"])}</p></section>',
        "<dl>" + "".join(f"<dt>{k}</dt><dd>{escape(str(v))}</dd>" for k, v in [
            ("参照", data["reference"]["note"]), ("板子", f'{b["width_mm"]:g} × {b["height_mm"]:g} mm，{b["copper_layers"]} 个铜层，{b["components"]} 个器件，{b["pads"]} 个焊盘，{b["nets"]} 个网络，{b["vias"]} 个过孔'),
            ("工程", data["project"]["name"]), ("客户端", f'嘉立创EDA 专业版 {data["client"]["version"]}' if data["client"]["version"] else "没有用到"), ("时间", data["created"].replace("T", " ")),
        ]) + "</dl>",
        f"<h2>核对结果</h2><table>{checks}</table>",
    ]
    if data["differences"]:
        parts.append(f'<h2>差异</h2><p>坐标与 Altium、嘉立创EDA 界面上显示的相同，单位 mm。<span class="key" style="background:var(--missing)"></span>参照里有、工程里没有'
                     f'<span class="key" style="background:var(--extra)"></span>工程里多出来的</p>{_difference_rows(cert, data)}')
    if cert.layers:
        edge = outline_shape(cert.board)
        parts.append('<h2>逐层图</h2><p class="muted">画的是嘉立创EDA 导出的制造文件，有差异的地方用圆圈标出。点一下放大。</p>'
                     f'<div class="layers">{"".join(_layer_figure(cert, r, edge) for r in cert.layers if not (r.reference.is_empty and r.client.is_empty))}</div>')
    if data["exceptions"]:
        parts.append("<h2>转换说明</h2>")
        for effect in (LOST, ASSUMED, PENDING, CHANGED):
            items = [n for n in data["exceptions"] if n["effect"] == effect]
            if items:
                listed = "".join(f'<li>{escape(n["note"])}：{n["count"]}</li>' for n in items)
                parts.append(f'<details{" open" if effect in (LOST, ASSUMED) else ""}><summary>{EFFECTS[effect]}（{len(items)} 类）</summary><ul class="plain">{listed}</ul></details>')
    parts.append(f'<h2>证书不包括什么</h2><ul class="plain">{"".join(f"<li>{escape(t)}</li>" for t in NOT_COVERED)}</ul>')
    parts.append("<h2>核对这份证书</h2><p>证书说的是下面这两份文件，改动过就不再适用。</p><dl>"
                 f'<dt>源文件 SHA-256</dt><dd>{data["source"]["sha256"]}</dd><dt>工程摘要</dt><dd>{data["project"]["digest"]}</dd></dl>')
    script = "document.querySelectorAll('figure').forEach(f=>f.addEventListener('click',()=>f.classList.toggle('big')))"
    return (f'<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>等价证书 · {escape(data["source"]["file"])}</title><style>{_STYLE}</style></head><body><main>{"".join(parts)}</main><script>{script}</script></body></html>\n')


def write(cert: Certificate, folder: Path) -> tuple[Path, Path]:
    """写出 certificate.json 和 certificate.html。"""
    folder.mkdir(parents=True, exist_ok=True)
    data, page = folder / "certificate.json", folder / "certificate.html"
    data.write_text(json.dumps(cert.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    page.write_text(to_html(cert), encoding="utf-8")
    return data, page
