"""组装 Windows 免安装包的脚本，用假的下载内容试。装好的包由 tools/try_bundle.py 在 Windows 上试。"""

import hashlib
import io
import sys
import zipfile
from pathlib import Path

import pytest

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
    assert {name for name in files if "/" not in name} == {"portproof.cmd", "使用说明.txt", "LICENSE.txt"}


def test_the_launcher_is_readable_in_any_code_page():
    """中文版 Windows 按 GBK 读 .cmd 文件。中文只能出现在换成 UTF-8 以后，而且不能影响前面的命令。"""
    launcher = bundle.layout(RUNTIME, [], ROOT / "src/portproof")["portproof.cmd"]
    commands, notice = launcher.split(b"chcp 65001", 1)
    assert commands.isascii() and b"-m portproof.desktop %*" in commands and b"\n" not in launcher.replace(b"\r\n", b"")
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
    assert bundle.version() == __import__("portproof").__version__
