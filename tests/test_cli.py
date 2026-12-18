import json

from synthetic import build_cfb, sample_pcbdoc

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


def test_inspect_json_and_netlist(tmp_path, capsys):
    path = write_sample(tmp_path)
    assert main(["inspect", str(path), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["counts"]["pads"] == 3
    assert summary["pins"] == {"total": 2, "unconnected": 0, "conflicts": 0}
    assert summary["text_encoding"]["codepage"] == "gbk"

    assert main(["inspect", str(path), "--netlist"]) == 0
    assert capsys.readouterr().out.splitlines() == ["位号\t焊盘\t网络", "R1\t1\tGND", "R1\t2\tVCC"]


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
