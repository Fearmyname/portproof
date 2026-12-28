import json
import os
import subprocess
import sys

from synthetic import SAMPLE_BOTTOM, SAMPLE_BOTTOM_STROKES, SAMPLE_HOLES, SAMPLE_TOP, SAMPLE_TOP_STROKES, build_cfb, excellon_text, gerber_text, sample_pcbdoc

from portproof import cli
from portproof.cli import main


def write_sample(tmp_path):
    path = tmp_path / "示例板.PcbDoc"
    path.write_bytes(build_cfb(sample_pcbdoc()))
    return path


def test_inspect_prints_chinese_summary(tmp_path, capsys):
    assert main(["inspect", str(write_sample(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "3 层：Top → GND Plane* → Bottom（* 为负片内电层，共 1 层）" in out
    assert "2 个引脚（位号.焊盘号），未连网络 0，网络冲突 0" in out
    assert "8 位副本的代码页：gbk（由 Unicode 副本与 8 位副本对照判定）" in out
    assert "焊盘形状  矩形 3；通孔：圆孔 1" in out
    assert not any(line.startswith("铺铜") for line in out.splitlines())  # 合成板没有铺铜、区域和填充，不出这一行
    assert "规则　　  2 条，启用 1 条：线宽 1 · 间距 1" in out
    assert "网络类　  Power（2 个网络）" in out and "差分对　  1 对，例如 PAIR：VCC / GND" in out


def test_inspect_json_and_netlist(tmp_path, capsys):
    path = write_sample(tmp_path)
    assert main(["inspect", str(path), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["counts"]["pads"] == 3
    assert summary["pins"] == {"total": 2, "unconnected": 0, "conflicts": 0}
    assert summary["text_encoding"]["codepage"] == "gbk"

    assert main(["inspect", str(path), "--netlist"]) == 0
    assert capsys.readouterr().out.splitlines() == ["位号\t焊盘\t网络", "R1\t1\tGND", "R1\t2\tVCC"]


def test_a_folder_is_accepted_and_its_boards_are_listed(tmp_path, capsys):
    path = write_sample(tmp_path)
    assert main(["inspect", str(tmp_path)]) == 0 and "3 层" in capsys.readouterr().out
    (tmp_path / "旧版").mkdir()
    path.with_name("旧版").joinpath("示例板.PcbDoc").write_bytes(path.read_bytes())
    assert main(["inspect", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "里有 2 块板" in out and out.count("示例板.PcbDoc") == 2
    assert main(["convert", str(tmp_path)]) == 2 and "请指定一个" in capsys.readouterr().err  # 要动手的命令不替用户挑


def test_errors_exit_with_code_2(tmp_path, capsys):
    bogus = tmp_path / "bogus.PcbDoc"
    bogus.write_bytes(b"not a compound file" * 50)
    assert main(["inspect", str(bogus)]) == 2
    assert "不是 CFB" in capsys.readouterr().err
    assert main(["inspect", "Z9"]) == 2
    assert "既不是已存在的文件，也不是用例编号" in capsys.readouterr().err
    assert main(["inspect", str(write_sample(tmp_path)), "--codepage", "no-such-codepage"]) == 2
    assert "代码页" in capsys.readouterr().err


def test_cases_lists_manifest(tmp_path, capsys):
    assert main(["cases", "--dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "C4  核心  未下载   6 层" in out
    assert "S2  扩展  未下载  12 层" in out


def test_precheck_exit_codes(tmp_path, capsys):
    pcbdoc = write_sample(tmp_path)
    good = tmp_path / "good"
    good.mkdir()
    (good / "board.TXT").write_text(excellon_text(SAMPLE_HOLES))
    (good / "board.GTL").write_text(gerber_text(SAMPLE_TOP, strokes=SAMPLE_TOP_STROKES))
    (good / "board.GBL").write_text(gerber_text(SAMPLE_BOTTOM, strokes=SAMPLE_BOTTOM_STROKES))
    assert main(["precheck", str(pcbdoc), "--gerber", str(good)]) == 0
    out = capsys.readouterr().out
    assert "钻孔　　  一致：2 个孔全部对上" in out and "结论　　  一致" in out

    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "board.TXT").write_text(excellon_text(SAMPLE_HOLES[:1]))
    assert main(["precheck", str(pcbdoc), "--gerber", str(bad), "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "fail" and report["checks"][0]["details"]["missing"] == 1

    assert main(["precheck", str(pcbdoc)]) == 2
    assert "--gerber" in capsys.readouterr().err


def test_convert_writes_project_and_reports_readback(tmp_path, capsys):
    path = write_sample(tmp_path)
    out = tmp_path / "out"
    assert main(["convert", str(path), "-o", str(out)]) == 0
    text = capsys.readouterr().out
    assert "回读　　  焊盘级网表 2 个引脚与源文件一致；焊盘 3 个，位置最大偏差 0.0000 mil" in text
    assert "自查　　  0 个问题" in text
    assert "内电层没有分区，也没有网络，未写出铜：1" in text
    assert "这份工程还没有核对过" in text and "portproof verify" in text
    project = out / "portproof"  # 文件名全是汉字，工程名退回默认值
    assert (project / "portproof.eprj3").is_file() and (project / "pcb" / "示例板.epcb2").is_file()

    assert main(["convert", str(path), "-o", str(out), "--name", "demo-board", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["readback"]["ok"] and report["self_check"] == []
    assert report["documents"] == {"footprints": 1, "devices": 1, "pcb": 1}
    assert report["records"]["PAD_NET"] == 2


def test_convert_without_shapely_says_what_to_install(tmp_path, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "shapely.geometry", None)
    assert main(["convert", str(write_sample(tmp_path)), "-o", str(tmp_path / "out")]) == 2  # 示例板有一个内电层
    assert "pip install shapely" in capsys.readouterr().err


def test_the_program_starts_without_the_heavy_libraries():
    """命令行一启动就加载 numpy，每次都慢；KiCad 自带的 Python 里没有它，读板子、下载用例也得能用。"""
    script = "import sys; sys.modules.update(numpy=None, shapely=None); import portproof.cli, portproof.desktop; sys.exit(portproof.cli.main(['cases']))"
    done = subprocess.run([sys.executable, "-X", "utf8", "-c", script], capture_output=True, text=True, encoding="utf-8", env=os.environ | {"PYTHONPATH": os.path.dirname(os.path.dirname(cli.__file__))})
    assert done.returncode == 0 and "C1" in done.stdout, done.stderr


def test_convert_rejects_bad_template(tmp_path, capsys):
    template = tmp_path / "bad.epcb2"
    template.write_text("not records", encoding="utf-8")
    assert main(["convert", str(write_sample(tmp_path)), "-o", str(tmp_path / "out"), "--template", str(template)]) == 2
    assert "错误" in capsys.readouterr().err
