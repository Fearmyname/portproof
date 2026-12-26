import io
import textwrap
import urllib.error

import pytest

from portproof.cases import (
    Case,
    CaseError,
    CaseFile,
    FetchError,
    fetch_case,
    file_blob_sha1,
    git_blob_sha1,
    load_cases,
    raw_url,
    stale_files,
)

HELLO = b"hello\n"
HELLO_BLOB = "ce013625030ba8dba906f756967f9e9ca394464a"  # git hash-object 的结果
EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


def test_git_blob_sha1_matches_git(tmp_path):
    assert git_blob_sha1(b"") == EMPTY_BLOB
    assert git_blob_sha1(HELLO) == HELLO_BLOB
    path = tmp_path / "hello.txt"
    path.write_bytes(HELLO)
    assert file_blob_sha1(path) == HELLO_BLOB


def make_case(*files: tuple[str, bytes, str]) -> Case:
    return Case(
        id="T1",
        title="测试",
        repo="owner/repo",
        commit="0" * 40,
        license="MIT",
        role="core",
        layers=2,
        focus="",
        pcbdoc=files[0][2],
        files=tuple(CaseFile(path, len(data), git_blob_sha1(data), to) for path, data, to in files),
    )


class FakeServer:
    """按 URL 结尾返回内容的假下载器，记录每次请求。"""

    def __init__(self, responses: dict[str, bytes]):
        self.responses = responses
        self.calls: list[str] = []

    def __call__(self, url: str):
        self.calls.append(url)
        for suffix, data in self.responses.items():
            if url.endswith(suffix):
                return io.BytesIO(data)
        raise OSError("HTTP 404")


def test_fetch_downloads_verifies_and_skips_existing(tmp_path, monkeypatch):
    monkeypatch.delenv("PORTPROOF_MIRROR", raising=False)
    board = b"\xd0\xcf\x11\xe0" * 100
    case = make_case(("dir/My Board.PcbDoc", board, "My Board.PcbDoc"), ("dir/gerber/a.GTL", HELLO, "gerber/a.GTL"))
    server = FakeServer({"My%20Board.PcbDoc": board, "a.GTL": HELLO})

    result = fetch_case(case, tmp_path, opener=server)
    assert (result.downloaded, result.kept, result.bytes_downloaded) == (2, 0, len(board) + len(HELLO))
    assert (tmp_path / "T1" / "My Board.PcbDoc").read_bytes() == board
    assert (tmp_path / "T1" / "gerber" / "a.GTL").read_bytes() == HELLO
    assert server.calls[0] == f"https://raw.githubusercontent.com/owner/repo/{'0' * 40}/dir/My%20Board.PcbDoc"

    again = fetch_case(case, tmp_path, opener=server)
    assert (again.downloaded, again.kept, len(server.calls)) == (0, 2, 2)  # 已存在且校验一致，不再请求

    (tmp_path / "T1" / "gerber" / "a.GTL").write_bytes(b"HELLO\n")  # 本地文件被改动
    repaired = fetch_case(case, tmp_path, opener=server)
    assert (repaired.downloaded, repaired.kept) == (1, 1)
    assert (tmp_path / "T1" / "gerber" / "a.GTL").read_bytes() == HELLO


def test_stale_files_are_listed(tmp_path):
    case = make_case(("a.PcbDoc", HELLO, "a.PcbDoc"))
    fetch_case(case, tmp_path, opener=FakeServer({"a.PcbDoc": HELLO}))
    assert stale_files(case, tmp_path) == []
    old = tmp_path / "T1" / "gerber" / "old.GTL"
    old.parent.mkdir()
    old.write_text("left over from a previous manifest")
    assert stale_files(case, tmp_path) == [old]


def test_fetch_rejects_tampered_download(tmp_path):
    case = make_case(("a.PcbDoc", HELLO, "a.PcbDoc"))
    with pytest.raises(FetchError, match="git blob SHA-1 不一致"):
        fetch_case(case, tmp_path, opener=FakeServer({"a.PcbDoc": b"HELLO\n"}))  # 大小相同、内容不同
    assert not (tmp_path / "T1").exists()  # 校验不通过的内容不落盘


@pytest.mark.parametrize(
    ("served", "message"),
    [(HELLO + b"extra", "超过清单记录"), (HELLO[:3], "只收到 3 字节")],
)
def test_fetch_rejects_wrong_size(tmp_path, served, message):
    case = make_case(("a.PcbDoc", HELLO, "a.PcbDoc"))
    with pytest.raises(FetchError, match=message):
        fetch_case(case, tmp_path, opener=FakeServer({"a.PcbDoc": served}))


class FlakyServer(FakeServer):
    """前 failures 次请求抛出 exc，之后正常返回。"""

    def __init__(self, responses, failures, exc):
        super().__init__(responses)
        self.failures, self.exc = failures, exc

    def __call__(self, url):
        if len(self.calls) < self.failures:
            self.calls.append(url)
            raise self.exc
        return super().__call__(url)


def test_fetch_retries_transient_errors(tmp_path):
    case = make_case(("a.PcbDoc", HELLO, "a.PcbDoc"))
    server = FlakyServer({"a.PcbDoc": HELLO}, failures=2, exc=urllib.error.URLError("EOF occurred in violation of protocol"))
    events = []
    result = fetch_case(case, tmp_path, opener=server, retry_delays=(0, 0), progress=lambda f, s: events.append(s))
    assert (result.downloaded, len(server.calls)) == (1, 3)
    assert [e.split("（")[0] for e in events] == ["重试：第 1 次下载中断", "重试：第 2 次下载中断", "已下载"]


def test_a_busy_server_is_given_time(tmp_path, monkeypatch):
    """GitHub 忙的时候会一连十来秒都回答 503。2026-12-26 就这样停过一次组装。"""
    case, waited = make_case(("a.PcbDoc", HELLO, "a.PcbDoc")), []
    monkeypatch.setattr("portproof.cases.time.sleep", waited.append)
    busy = urllib.error.HTTPError("https://example/a.PcbDoc", 503, "Backend.max_conn reached", None, None)
    assert fetch_case(case, tmp_path, opener=FlakyServer({"a.PcbDoc": HELLO}, failures=4, exc=busy)).downloaded == 1
    assert sum(waited) > 30


def test_fetch_gives_up_after_retries_and_on_http_404(tmp_path):
    case = make_case(("a.PcbDoc", HELLO, "a.PcbDoc"))
    server = FlakyServer({"a.PcbDoc": HELLO}, failures=3, exc=TimeoutError("timed out"))
    with pytest.raises(FetchError, match="下载失败"):
        fetch_case(case, tmp_path, opener=server, retry_delays=(0, 0))
    assert len(server.calls) == 3

    not_found = urllib.error.HTTPError("https://example/a.PcbDoc", 404, "Not Found", None, None)
    server = FlakyServer({"a.PcbDoc": HELLO}, failures=1, exc=not_found)
    with pytest.raises(FetchError, match="404"):
        fetch_case(case, tmp_path, opener=server, retry_delays=(0, 0))
    assert len(server.calls) == 1  # 404 不重试


def test_mirror_base(monkeypatch):
    case = make_case(("PCB/板 1.PcbDoc", HELLO, "a.PcbDoc"))
    monkeypatch.setenv("PORTPROOF_MIRROR", "https://mirror.example/raw/")
    assert raw_url(case, case.files[0]) == f"https://mirror.example/raw/owner/repo/{'0' * 40}/PCB/%E6%9D%BF%201.PcbDoc"
    assert raw_url(case, case.files[0], base="http://localhost:8000").startswith("http://localhost:8000/owner/repo/")


def test_bundled_manifest():
    cases = load_cases()
    assert [c.id for c in cases.values() if c.role == "core"] == ["C1", "C2", "C3", "C4"]
    assert [c.id for c in cases.values() if c.role == "stretch"] == ["S1", "S2"]
    for case in cases.values():
        assert case.pcbdoc.lower().endswith(".pcbdoc")
        if case.role == "core":
            assert case.expect["counts"]["pins"] > 0 and case.expect["copper_ids"][0] == 1


MINIMAL = """\
schema = 1
[[case]]
id = "C9"
title = "t"
repo = "o/r"
commit = "{commit}"
license = "MIT"
role = "core"
layers = 2
focus = "f"
pcbdoc = "{to}"
files = [{{ path = "x.PcbDoc", size = 1, blob = "{blob}", to = "{to}" }}]
"""


def write_manifest(tmp_path, **fields):
    values = {"commit": "a" * 40, "blob": "b" * 40, "to": "x.PcbDoc"} | fields
    path = tmp_path / "cases.toml"
    path.write_text(textwrap.dedent(MINIMAL.format(**values)), encoding="utf-8")
    return path


def test_manifest_validation(tmp_path):
    assert list(load_cases(write_manifest(tmp_path))) == ["C9"]
    bad_fields = (
        {"to": "../escape.PcbDoc"},
        {"to": "/abs.PcbDoc"},
        {"to": "C:x.PcbDoc"},
        {"to": "a\\\\b.PcbDoc"},
        {"to": "dir./x.PcbDoc"},
        {"commit": "main"},
        {"blob": "1234"},
    )
    for bad in bad_fields:
        with pytest.raises(CaseError, match="不合法"):
            load_cases(write_manifest(tmp_path, **bad))
    with pytest.raises(CaseError, match="找不到"):
        load_cases(tmp_path / "missing.toml")
