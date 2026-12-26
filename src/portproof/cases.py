"""测试工程清单（tests/cases.toml）、按需下载，以及与预期值的核对。

测试数据不进本仓库。清单固定每个上游仓库的一个 commit，并列出每个文件的路径、大小和
git blob SHA-1（与 GitHub 上 git ls-tree 显示的对象 ID 相同）。fetch 下载后逐个重算，
不一致就丢弃，因此也可以通过 PORTPROOF_MIRROR 指定的镜像下载。
"""

from __future__ import annotations

import hashlib
import http.client
import os
import re
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Sequence, TypeVar

from . import __version__

T = TypeVar("T")

RAW_BASE = "https://raw.githubusercontent.com"
RETRY_DELAYS = (2.0, 5.0, 15.0, 30.0)  # 临时性网络错误时的重试间隔（秒），即最多下载 5 次。GitHub 忙的时候，会一连十来秒都回答 503
_TRANSIENT_HTTP = {408, 425, 429, 500, 502, 503, 504}
_HEX40 = re.compile(r"[0-9a-f]{40}")


class CaseError(ValueError):
    """清单格式错误，或者用例不存在、尚未下载。"""


class FetchError(RuntimeError):
    """下载失败或校验不通过。"""


@dataclass(frozen=True)
class CaseFile:
    path: str  # 上游仓库内的路径
    size: int
    blob: str  # git blob SHA-1
    to: str  # 保存到 cases/<用例编号>/ 下的相对路径


@dataclass(frozen=True)
class Case:
    id: str
    title: str
    repo: str
    commit: str
    license: str
    role: str  # "core" 计入验收，"stretch" 用于扩展目标
    layers: int
    focus: str
    pcbdoc: str
    files: tuple[CaseFile, ...]
    note: str = ""
    expect: dict = field(default_factory=dict)
    adds: bool = False  # 只是往别的清单里已有的用例添文件，板子不在这份清单里

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.files)

    def local_path(self, root: Path, rel: str) -> Path:
        return Path(root) / self.id / Path(*PurePosixPath(rel).parts)

    def pcbdoc_path(self, root: Path) -> Path:
        return self.local_path(root, self.pcbdoc)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_cases_file() -> Path:
    """依次查找：环境变量 PORTPROOF_CASES_FILE、源码仓库里的 tests/cases.toml、当前目录。"""
    env = os.environ.get("PORTPROOF_CASES_FILE")
    if env:
        return Path(env)
    beside_source = repo_root() / "tests" / "cases.toml"
    if beside_source.is_file():
        return beside_source
    return Path("tests") / "cases.toml"


def default_data_dir() -> Path:
    """测试数据目录：环境变量 PORTPROOF_DATA，默认是源码仓库下的 cases/。"""
    env = os.environ.get("PORTPROOF_DATA")
    if env:
        return Path(env)
    if (repo_root() / "tests" / "cases.toml").is_file():
        return repo_root() / "cases"
    return Path("cases")


_UNSAFE_CHARS = set('<>:"|?*\\')  # Windows 文件名里不能出现的字符，以及反斜杠


def _safe_relative(rel: str) -> bool:
    """保存路径只能是 cases/<用例编号>/ 下的相对路径，并且在 Windows 上也合法。"""
    parts = PurePosixPath(rel).parts
    return (
        bool(parts)
        and not rel.startswith("/")
        and not any(ch in _UNSAFE_CHARS or ord(ch) < 32 for ch in rel)
        and all(part != ".." and not part.endswith((" ", ".")) for part in parts)
    )


def load_cases(path: str | os.PathLike[str] | None = None) -> dict[str, Case]:
    """读取并校验清单，返回 {用例编号: Case}，顺序与清单一致。"""
    path = Path(path) if path else default_cases_file()
    try:
        with open(path, "rb") as fh:
            doc = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise CaseError(f"找不到测试工程清单 {path}；请在仓库根目录运行，或设置 PORTPROOF_CASES_FILE") from exc
    except tomllib.TOMLDecodeError as exc:
        raise CaseError(f"{path} 不是合法的 TOML：{exc}") from exc
    if doc.get("schema") != 1:
        raise CaseError(f"{path}：不支持的 schema {doc.get('schema')!r}")
    cases: dict[str, Case] = {}
    for item in doc.get("case", []):
        cid = str(item.get("id", ""))
        try:
            files = tuple(
                CaseFile(path=f["path"], size=int(f["size"]), blob=f["blob"], to=f["to"]) for f in item["files"]
            )
            case = Case(
                id=cid,
                title=item["title"],
                repo=item["repo"],
                commit=item["commit"],
                license=item["license"],
                role=item["role"],
                layers=int(item["layers"]),
                focus=item["focus"],
                pcbdoc=item["pcbdoc"],
                files=files,
                note=item.get("note", ""),
                expect=item.get("expect", {}),
                adds=bool(doc.get("adds")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CaseError(f"{path}：用例 {cid or '?'} 缺少字段或字段类型不对（{exc}）") from exc
        if not re.fullmatch(r"[A-Z][0-9]+", cid) or cid in cases:
            raise CaseError(f"{path}：用例编号 {cid!r} 不合法或重复")
        if not _HEX40.fullmatch(case.commit) or case.role not in ("core", "stretch"):
            raise CaseError(f"{path}：用例 {cid} 的 commit 或 role 不合法")
        targets = [f.to for f in files]
        # macOS、Windows 的文件系统默认不区分大小写，所以按小写判断重名
        if len({t.lower() for t in targets}) != len(targets) or case.pcbdoc not in targets and not case.adds:
            raise CaseError(f"{path}：用例 {cid} 的保存路径重复，或 pcbdoc 不在文件列表里")
        for f in files:
            if not _HEX40.fullmatch(f.blob) or f.size < 0 or not _safe_relative(f.to):
                raise CaseError(f"{path}：用例 {cid} 的文件 {f.path} 校验值、大小或保存路径不合法")
        cases[cid] = case
    if not cases:
        raise CaseError(f"{path}：没有任何用例")
    return cases


def git_blob_sha1(data: bytes) -> str:
    """git 对象 ID：sha1(b"blob <字节数>\\0" + 内容)。"""
    digest = hashlib.sha1(b"blob %d\0" % len(data))
    digest.update(data)
    return digest.hexdigest()


def file_blob_sha1(path: Path) -> str:
    size = path.stat().st_size
    digest = hashlib.sha1(b"blob %d\0" % size)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _urlopen(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": f"portproof/{__version__}"})
    return urllib.request.urlopen(request, timeout=60)


def raw_url(case: Case, f: CaseFile, base: str | None = None) -> str:
    base = (base or os.environ.get("PORTPROOF_MIRROR") or RAW_BASE).rstrip("/")
    return f"{base}/{case.repo}/{case.commit}/{urllib.parse.quote(f.path)}"


def _download_once(url: str, size: int, opener: Callable) -> bytes:
    chunks, total = [], 0
    with opener(url) as response:
        while total <= size:  # 最多读 size + 1 字节，伪造的超长响应不会占满内存
            chunk = response.read(min(1 << 20, size + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    if total > size:
        raise FetchError(f"{url}：内容超过清单记录的 {size} 字节")
    if total < size:
        raise FetchError(f"{url}：只收到 {total} 字节，应为 {size} 字节")
    return b"".join(chunks)


def _transient(exc: BaseException) -> bool:
    """连接中断、超时、5xx 等可以重试；404 之类的 HTTP 错误重试也没用。"""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _TRANSIENT_HTTP
    return isinstance(exc, (OSError, http.client.HTTPException))


def patiently(action: Callable[[], T], retry_delays: Sequence[float] = RETRY_DELAYS, on_retry: Callable[[int, BaseException], None] | None = None) -> T:
    """做一件要用网络的事。碰上临时性的错误，过一会儿再试；一直不行，把最后一次的错误原样抛出。"""
    for attempt, delay in enumerate(retry_delays, 1):
        try:
            return action()
        except (OSError, http.client.HTTPException) as exc:  # 含 URLError、超时、连接中途断开
            if not _transient(exc):
                raise
            if on_retry:
                on_retry(attempt, exc)
        time.sleep(delay)
    return action()


def _download(
    url: str,
    size: int,
    opener: Callable,
    retry_delays: Sequence[float] = RETRY_DELAYS,
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> bytes:
    try:
        return patiently(lambda: _download_once(url, size, opener), retry_delays, on_retry)
    except (OSError, http.client.HTTPException) as exc:
        raise FetchError(f"下载失败：{url}（{exc}）") from exc


@dataclass
class FetchResult:
    downloaded: int = 0
    kept: int = 0
    bytes_downloaded: int = 0


def fetch_case(
    case: Case,
    root: Path,
    *,
    opener: Callable | None = None,
    base: str | None = None,
    force: bool = False,
    progress: Callable[[CaseFile, str], None] | None = None,
    retry_delays: Sequence[float] = RETRY_DELAYS,
) -> FetchResult:
    """下载一个用例的全部文件。已存在且校验一致的文件跳过；校验不一致的文件不会落盘。

    每个文件校验通过后立即落盘，所以中途失败后重新运行只会补下缺少的文件。
    progress(文件, 状态) 的状态为 "已存在"、"已下载"，或以 "重试" 开头的说明。
    """
    opener = opener or _urlopen
    result = FetchResult()
    for f in case.files:
        target = case.local_path(root, f.to)
        if not force and target.is_file() and target.stat().st_size == f.size and file_blob_sha1(target) == f.blob:
            result.kept += 1
            if progress:
                progress(f, "已存在")
            continue
        on_retry = (lambda n, exc, f=f: progress(f, f"重试：第 {n} 次下载中断（{exc}）")) if progress else None
        data = _download(raw_url(case, f, base), f.size, opener, retry_delays, on_retry)
        digest = git_blob_sha1(data)
        if digest != f.blob:
            raise FetchError(f"{case.id} {f.path}：git blob SHA-1 不一致（应为 {f.blob[:12]}，实际 {digest[:12]}）")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        partial.write_bytes(data)
        os.replace(partial, target)
        result.downloaded += 1
        result.bytes_downloaded += len(data)
        if progress:
            progress(f, "已下载")
    return result


def stale_files(case: Case, root: Path) -> list[Path]:
    """用例目录里不在清单上的文件，通常是清单改版后留下的旧文件。预检会读到它们，所以要提示。"""
    base = Path(root) / case.id
    if case.adds or not base.is_dir():
        return []
    expected = {case.local_path(root, f.to).resolve() for f in case.files}
    return sorted(p for p in base.rglob("*") if p.is_file() and p.resolve() not in expected)


def check_expectations(board, expect: dict) -> list[str]:
    """把读取结果与清单里的 [case.expect] 逐项核对，返回不一致之处；全部一致时返回空列表。"""
    problems: list[str] = []
    if "format_version" in expect and board.format_version != expect["format_version"]:
        problems.append(f"格式版本：应为 {expect['format_version']}，实际 {board.format_version}")
    if "copper_ids" in expect:
        ids = [layer.id for layer in board.layers]
        if ids != list(expect["copper_ids"]):
            problems.append(f"铜层编号：应为 {expect['copper_ids']}，实际 {ids}")
    if "copper_names" in expect:
        names = [layer.name for layer in board.layers]
        if names != list(expect["copper_names"]):
            problems.append(f"铜层名称：应为 {expect['copper_names']}，实际 {names}")
    if "codepage" in expect and board.codepage != expect["codepage"]:
        problems.append(f"代码页：应为 {expect['codepage']}，实际 {board.codepage}")
    if "net_classes" in expect:
        names = sorted(c.name for c in board.classes_of("net"))
        if names != sorted(expect["net_classes"]):
            problems.append(f"网络类：应为 {sorted(expect['net_classes'])}，实际 {names}")
    counts = board.counts()
    for key, value in expect.get("counts", {}).items():
        if counts.get(key) != value:
            problems.append(f"{key}：应为 {value}，实际 {counts.get(key)}")
    pool: Iterable[str] = board.strings()
    for text in expect.get("strings", []):
        if not any(text in s for s in pool):
            problems.append(f"没有找到文本：{text}")
    return problems
