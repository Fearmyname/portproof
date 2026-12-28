"""组装 Windows 免安装包的脚本，用假的下载内容试。装好的包由 tools/try_bundle.py 在 Windows 上试。"""

import hashlib
import io
import re
import sys
import zipfile
from pathlib import Path

import pytest
from fake_client import CASES

from portproof.cases import default_data_dir, load_cases
from portproof.locate import find_fab, find_schematic, locate
from portproof.pcbdoc import read_pcbdoc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import bundle  # noqa: E402


def packed(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buffer.getvalue()


RUNTIME = packed({"python.exe": "x", "python314.dll": "x", "python314.zip": "x", "python314._pth": "python314.zip\r\n.\r\n#import site\r\n", "LICENSE.txt": "PSF"})
WHEEL = packed({"numpy/__init__.py": "", "numpy/testing/__init__.py": "", "numpy/tests/test_x.py": "", "numpy/_core/include/a.h": "", "numpy/__init__.pyi": "",
                "numpy.libs/openblas.dll": "", "numpy-2.dist-info/licenses/numpy/tests/LICENSE.txt": "BSD"})


def test_the_package_finds_its_own_modules_and_nothing_else():
    files = bundle.layout(RUNTIME, [WHEEL], ROOT / "src/portproof")
    assert files["runtime/python314._pth"] == b"python314.zip\r\n.\r\nLib\\site-packages\r\n"
    library = {name.removeprefix("runtime/Lib/site-packages/") for name in files if name.startswith("runtime/Lib/site-packages/")}
    assert {"portproof/desktop.py", "portproof/schema/certificate-1.json", "numpy/testing/__init__.py", "numpy.libs/openblas.dll"} <= library
    assert "numpy-2.dist-info/licenses/numpy/tests/LICENSE.txt" in library  # 许可证一份都不能少
    assert not {"numpy/tests/test_x.py", "numpy/_core/include/a.h", "numpy/__init__.pyi"} & library
    assert not any("__pycache__" in name for name in files)
    assert {name for name in files if "/" not in name} == {"portproof.cmd", "portproof-补料号.cmd", "使用说明.txt", "LICENSE.txt"}
    guide = files["使用说明.txt"].decode("utf-8-sig")
    assert guide.startswith(f"迁证 PortProof {bundle.__version__}") and all(name in guide for name in bundle.LAUNCHERS)


@pytest.mark.parametrize("name, called", [("portproof.cmd", b"-m portproof.desktop %*\r\n"), ("portproof-补料号.cmd", b"-m portproof.desktop --fill-parts %*\r\n")])
def test_the_launchers_are_readable_in_any_code_page(name, called):
    """中文版 Windows 按 GBK 读 .cmd 文件。中文只能出现在换成 UTF-8 以后，而且不能影响前面的命令。"""
    launcher = bundle.layout(RUNTIME, [], ROOT / "src/portproof")[name]
    commands, notice = launcher.split(b"chcp 65001", 1)
    assert commands.isascii() and called in commands and b"\n" not in launcher.replace(b"\r\n", b"")
    assert "全部解压出来" in notice.decode("utf-8")
    assert commands.index(b"goto missing") < commands.index(b":missing")


def test_a_download_that_does_not_match_is_refused(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(bundle.urllib.request, "urlopen", lambda request, timeout: asked.append(request.full_url) or io.BytesIO(b"data"))
    good = hashlib.sha256(b"data").hexdigest()
    with pytest.raises(bundle.BundleError, match="SHA-256"):
        bundle.download("https://example.com/a.zip", "0" * 64, tmp_path)
    assert not list(tmp_path.iterdir())
    assert bundle.download("https://example.com/a.zip", good, tmp_path) == b"data" == bundle.download("https://example.com/a.zip", good, tmp_path)
    assert len(asked) == 2  # 第三次用的是已经下载好的
    (tmp_path / "a.zip").write_bytes(b"broken")
    assert bundle.download("https://example.com/a.zip", good, tmp_path) == b"data" and len(asked) == 3


def test_something_else_than_the_official_runtime_is_refused():
    with pytest.raises(bundle.BundleError, match="免安装版"):
        bundle.layout(packed({"python.exe": "x"}), [], ROOT / "src/portproof")
    with pytest.raises(bundle.BundleError, match="没有想到"):
        bundle.layout(RUNTIME, [packed({"x-1.data/scripts/x.exe": ""})], ROOT / "src/portproof")
    with pytest.raises(bundle.BundleError, match="没有附许可证"):
        bundle.layout(RUNTIME, [packed({"x/__init__.py": "", "x-1.dist-info/METADATA": ""})], ROOT / "src/portproof")


def test_everything_is_in_one_folder(tmp_path):
    target = tmp_path / "x" / "p.zip"
    bundle.write({"portproof.cmd": b"a", "使用说明.txt": b"b", "runtime/python.exe": b"c"}, target)
    with zipfile.ZipFile(target) as z:
        assert z.namelist() == ["portproof/portproof.cmd", "portproof/使用说明.txt", "portproof/runtime/python.exe"]


def test_the_pinned_files_belong_together():
    """换版本时，Python 和两个库要一起换。"""
    address, _ = bundle.RUNTIME
    major, minor, _ = address.rsplit("/", 1)[1].split("-")[1].split(".")
    assert all(f"cp{major}{minor}-win_amd64" in wheel for wheel, _ in bundle.WHEELS)
    assert all(len(digest) == 64 for _, digest in (bundle.RUNTIME, *bundle.WHEELS))


def test_the_release_notes_belong_to_this_version():
    """打标签时，草稿用的就是这一份。"""
    version = bundle.__version__
    notes = (ROOT / f"docs/releases/{version}.md").read_text(encoding="utf-8")
    assert f"portproof-{version}-py3-none-any.whl" in notes and "portproof-windows.zip" in notes
    assert set(re.findall(r"/(?:blob|download)/v([\d.]+)/", notes)) == {version}
    assert all((ROOT / file).is_file() for file in re.findall(r"/blob/v[\d.]+/([\w./-]+)", notes))


@pytest.mark.skipif("C1" not in CASES, reason="C1 未下载")
def test_the_sample_is_complete_and_carries_nobodys_user_name(tmp_path):
    """示例板子的原始文件里记着作者电脑上的路径。抹掉用户名以后，读出来的板子一点不变；原理图里没有，照原样放。"""
    case, kept = load_cases()["C1"], default_data_dir() / "C1"
    files = bundle.sample(case, kept, b"MIT")
    for name, data in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(data)
        assert not re.search(rb":\\Users\\(?!x+\\|Public\\)", data), name
    assert {"示例/Debugger.PcbDoc", "示例/LICENSE.txt", "示例/说明.txt", "示例/gerber/2020-08-03.GTL", "示例/gerber/2020-08-03.TXT"} <= files.keys() and len(files) < 25
    sheets = {p.name for p in (kept / "sch").iterdir()}
    assert len(sheets) == 5 and all(files[f"示例/{name}"] == (kept / "sch" / name).read_bytes() for name in sheets)
    board, original = locate(tmp_path / "示例"), case.pcbdoc_path(default_data_dir())
    assert board.stat().st_size == original.stat().st_size and read_pcbdoc(board).summary() | {"file": ""} == read_pcbdoc(original).summary() | {"file": ""}
    found, _ = find_fab(board, read_pcbdoc(board))
    assert found.report.verdict == "pass" and found.path == board.parent / "gerber"
    design, others = find_schematic(board, read_pcbdoc(board))
    assert len(design.schematic.pages) == 4 and design.project.name == "Debugger.PrjPcb" and not others and not design.match.different
