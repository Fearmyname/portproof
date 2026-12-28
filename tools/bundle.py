"""组装 Windows 免安装包：python tools/bundle.py，写到 dist/portproof-windows.zip

里面是 Python 官方的免安装版、numpy 和 shapely 官方发布的安装包，加上本仓库的源码，再放一个启动文件。没有另外编译，也没有打包成别的程序：
python.exe 带着 Python 软件基金会的签名，源码也看得见。下载的文件钉住地址和 SHA-256，对不上就不用。
在哪个系统上都能组装；装好的要在 Windows 上试跑，见 tools/try_bundle.py。
文件名里不写版本，这样 releases/latest/download/portproof-windows.zip 一直是最新的一版；版本写在里面的使用说明第一行。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import sys
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from portproof import __version__  # noqa: E402
from portproof.cases import Case, fetch_case, load_cases, patiently  # noqa: E402

RUNTIME = "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip", "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
WHEELS = (
    ("https://files.pythonhosted.org/packages/74/e2/494516771374b43060c1b778b371cba53d576abd3aee1275eecd73896e3b/numpy-2.5.5-cp314-cp314-win_amd64.whl",
     "20145b11776d2f7570cd61351b156a51d3a341822282095baa819d87272bc710"),
    ("https://files.pythonhosted.org/packages/0a/c1/b3acc1c764dff7e47485dd47fc7ff5fdc230257f02006fec049bf2b9449c/shapely-2.2.0-cp314-cp314-win_amd64.whl",
     "48dd1d961391f314ab7fa8812c86ca2a727bee2bdca1478730eacaea007da18e"),
)
SAMPLE_LICENSE = "https://raw.githubusercontent.com/{repo}/{commit}/LICENSE", "8260000da813ba23df85eaaf51054ed34eb88b5e0514c87e4f05aad6d65d1eee"
_SAMPLE = re.compile(r"\.(PcbDoc|SchDoc|PrjPcb|G[TB][LSPO]|GKO|GM1|TXT|DRR)$", re.IGNORECASE)  # 示例只放板子、原理图、Gerber 和钻孔。别的报告里写着作者电脑上的路径，用不上
LIBRARIES = "Lib/site-packages"
_UNUSED = re.compile(r"(^|/)(tests?|include|_examples)/|\.(pyi|pxd|h|lib|c)$")  # 开发时才用得上的

# 启动文件：把板子拖到哪一个上面，就怎么做。值是放在板子前面的选项，见 desktop.main()
LAUNCHERS = {"portproof.cmd": "", "portproof-补料号.cmd": "--fill-parts "}
# 前半段只用 ASCII：中文版 Windows 按 GBK 读这个文件。没有解压就在压缩包里直接双击的，系统只取出这一个文件，要提醒
LAUNCHER = """@echo off
if not exist "%~dp0runtime\\python.exe" goto missing
"%~dp0runtime\\python.exe" -X utf8 -m portproof.desktop %*
exit /b %errorlevel%
:missing
echo Please extract the whole zip file first, then run this file in the extracted folder.
chcp 65001 >nul
echo 请先把压缩包全部解压出来，再到解压出来的文件夹里运行这个文件
pause
exit /b 2
"""

GUIDE = """迁证 PortProof {version}
把 Altium 的板子和原理图转到嘉立创EDA 专业版，再逐项核对，出一份等价证书。

怎么用

1. 先装好嘉立创EDA 专业版（4.1.70 及以上）。不需要 Altium，也不需要另外装 Python。
2. 把压缩包全部解压出来，放在哪里都行。
3. 把 .PcbDoc 文件，或者放着它的文件夹，拖到 portproof.cmd 上。也可以双击 portproof.cmd，再照提示把板子拖进窗口。
   第一次运行时，Windows 可能会问是否信任这个文件。
4. 手上没有板子，把“示例”文件夹拖上去试一试，应该得出“通过”。

图上没有写立创商城编号的器件，想让它顺便找好，就改拖到 portproof-补料号.cmd 上。型号、值和规格、封装都核对过的才写进工程，拿不准的列出候选，由你来挑。
这样要把型号、值和尺寸发到嘉立创的元件库，也会多花一会儿。

板子旁边有原理图（.SchDoc）的，会一起转；有原厂的 Gerber 和钻孔文件的，会自动拿来核对。
一般 1 分钟以内做完，大板子要几分钟，然后自动打开工程和证书。结果写在板子旁边的“<文件名>-portproof”文件夹里，不改动原来的文件。

换新版本时，先把旧的 portproof 文件夹改名或者删掉，再解压新的，不要直接盖在上面。

在 AI 助手里用

在命令提示符里运行 portproof.cmd mcp --config，把打印出来的配置粘贴到助手里，然后对它说：把某某板子转到嘉立创EDA。

其他

程序在你的电脑上运行，不上传板子。要联网的只有到嘉立创的元件库里查料：图上写着立创商城编号的，发出去的只有编号；用 portproof-补料号.cmd 的，还有型号、值和尺寸。
编号也不想发的，在命令提示符里运行 portproof.cmd migrate 你的板子.PcbDoc --no-part-check。
用法、限制和测试结果：https://github.com/Fearmyname/portproof
遇到问题：https://github.com/Fearmyname/portproof/issues

迁证用 MIT 许可证。里面的 Python、numpy、shapely（含 GEOS）各有自己的许可证，全文在 runtime 文件夹里。
"""


SAMPLE = """这块板子来自开源项目 {repo}，作者是 Queen's Formula，MIT 许可证，见旁边的 LICENSE.txt：
https://github.com/{repo}/tree/{commit}/Debugger

把整个“示例”文件夹拖到上一层的 portproof.cmd 上，就能试一遍。4 张 .SchDoc 是它的原理图，会一起转；gerber 文件夹里是原厂的 Gerber 和钻孔文件，会自动拿来核对。
这些都是原来的文件，只抹掉了 Debugger.PcbDoc 里记着的、作者电脑上的用户名。
"""


class BundleError(RuntimeError):
    pass


def download(url: str, digest: str, store: Path) -> bytes:
    """下载并核对 SHA-256。已经下载过、校验也对的不再下载。"""
    kept = store / PurePosixPath(url).name
    if kept.is_file() and hashlib.sha256(data := kept.read_bytes()).hexdigest() == digest:
        return data

    def ask() -> bytes:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=120) as answer:
            return answer.read()

    data = patiently(ask)
    if (found := hashlib.sha256(data).hexdigest()) != digest:
        raise BundleError(f"{kept.name} 的 SHA-256 是 {found}，应该是 {digest}")
    store.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(data)
    return data


def _entries(archive: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        return {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}


def sample(case: Case, folder: Path, license: bytes) -> dict[str, bytes]:
    """示例板子、它的原理图和原厂制造文件，用的是测试工程 C1。原理图和板子放在一起，和原来的仓库里一样。"""
    files = {f.to.removeprefix("sch/"): (folder / f.to).read_bytes() for f in case.files if _SAMPLE.search(f.to) and "report" not in f.to.lower()}
    files = {name: re.sub(rb"(?<=:\\Users\\)(?!Public\\)[^\\|\0]+", lambda m: b"x" * len(m[0]), data) for name, data in files.items()}  # 长度不变，记录的结构才不会乱
    notes = SAMPLE.format(repo=case.repo, commit=case.commit).replace("\n", "\r\n").encode("utf-8-sig")
    return {f"示例/{name}": data for name, data in (files | {"LICENSE.txt": license, "说明.txt": notes}).items()}


def layout(runtime: bytes, wheels: list[bytes], source: Path) -> dict[str, bytes]:
    """程序和运行它要用的全部文件：相对路径 → 内容。"""
    files = {f"runtime/{name}": data for name, data in _entries(runtime).items()}
    paths = [name for name in files if name.endswith("._pth")]  # 官方免安装版靠这个文件决定到哪里找模块，不看环境变量，也不会用到电脑上别的 Python
    if len(paths) != 1 or not {"runtime/python.exe", "runtime/LICENSE.txt"} <= files.keys():
        raise BundleError("这不是 Python 官方的免安装版")
    archive = next(PurePosixPath(name).name for name in files if re.fullmatch(r"runtime/python\d+\.zip", name))
    files[paths[0]] = "\r\n".join([archive, ".", LIBRARIES.replace("/", "\\"), ""]).encode()
    for wheel in wheels:
        for name, data in _entries(wheel).items():
            if ".data/" in name:
                raise BundleError(f"没有想到安装包里有 {name}")
            if not _UNUSED.search(name) or ".dist-info/" in name:
                files[f"runtime/{LIBRARIES}/{name}"] = data
        if not any(".dist-info/" in name and re.search(r"licen[cs]e|copying", name, re.IGNORECASE) for name in _entries(wheel)):
            raise BundleError("有一个库没有附许可证，不能放进去")
    for path in sorted(source.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            files[f"runtime/{LIBRARIES}/portproof/{path.relative_to(source).as_posix()}"] = path.read_bytes()
    files |= {name: LAUNCHER.replace("%*", f"{option}%*").replace("\n", "\r\n").encode("utf-8") for name, option in LAUNCHERS.items()}
    files["使用说明.txt"] = GUIDE.format(version=__version__).replace("\n", "\r\n").encode("utf-8-sig")
    files["LICENSE.txt"] = (ROOT / "LICENSE").read_bytes()
    return files


def write(files: dict[str, bytes], target: Path) -> None:
    """外面套一层 portproof 文件夹，免得解压出来散落一地。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    now = time.localtime()[:6]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(files, key=lambda n: (n.startswith("runtime/"), n)):
            z.writestr(zipfile.ZipInfo(f"portproof/{name}", now), files[name], zipfile.ZIP_DEFLATED)


def main() -> None:
    parser = argparse.ArgumentParser(description="组装 Windows 免安装包")
    parser.add_argument("-o", "--out", type=Path, default=ROOT / "dist", help="写到哪个文件夹，默认 dist/")
    parser.add_argument("--downloads", type=Path, default=ROOT / "build/downloads", help="下载的文件放在哪里，下次不用再下载")
    args = parser.parse_args()
    files = layout(download(*RUNTIME, args.downloads), [download(*wheel, args.downloads) for wheel in WHEELS], ROOT / "src/portproof")
    case = load_cases(ROOT / "tests/cases.toml")["C1"]
    fetch_case(case, ROOT / "cases")
    address, digest = SAMPLE_LICENSE
    files |= sample(case, ROOT / "cases" / case.id, download(address.format(repo=case.repo, commit=case.commit), digest, args.downloads))
    target = args.out / "portproof-windows.zip"
    write(files, target)
    data = target.read_bytes()
    print(f"{target}  {__version__}，{len(files)} 个文件，{len(data) / 1e6:.1f} MB\nSHA-256  {hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
