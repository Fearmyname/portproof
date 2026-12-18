import struct

import pytest
from synthetic import build_cfb, directory_offset, fat_offset

from portproof.cfb import CFBError, CompoundFile

BIG = bytes(range(256)) * 40  # 10240 字节，写进普通扇区
SMALL = b"altium" * 20  # 120 字节，写进迷你流


@pytest.mark.parametrize("version", [3, 4])
def test_reads_back_small_large_and_empty_streams(version):
    cf = CompoundFile(build_cfb({"Pads6/Header": struct.pack("<I", 1), "Pads6/Data": SMALL, "Big/Data": BIG, "Empty": b""}, version))
    assert cf.version == version
    assert cf.read("Pads6/Data") == SMALL
    assert cf.read("big/data") == BIG  # 路径不区分大小写
    assert cf.read("Empty") == b""
    assert cf.storages() == ["Big", "Pads6"]
    assert cf.exists("PADS6/HEADER")
    assert cf.get("Missing/Data") is None
    with pytest.raises(KeyError):
        cf.read("Missing/Data")
    with pytest.raises(CFBError, match="存储区"):
        cf.read("Pads6")


def test_many_streams_span_several_directory_and_minifat_sectors():
    streams = {f"S{i}/Data": bytes([i % 256]) * (i + 1) for i in range(300)}
    cf = CompoundFile(build_cfb(streams))
    assert len(cf.storages()) == 300
    for path, data in streams.items():
        assert cf.read(path) == data


def test_rejects_files_that_are_not_cfb():
    with pytest.raises(CFBError, match="不是 CFB"):
        CompoundFile(b"PK\x03\x04" + bytes(1020))
    with pytest.raises(CFBError):
        CompoundFile(b"\xd0\xcf\x11\xe0")


def test_detects_fat_cycle():
    data = bytearray(build_cfb({"Big/Data": BIG}))
    struct.pack_into("<I", data, fat_offset(data, 0), 0)  # 0 号扇区指向自己
    cf = CompoundFile(bytes(data))
    with pytest.raises(CFBError, match="成环"):
        cf.read("Big/Data")


def test_detects_directory_cycle():
    data = bytearray(build_cfb({"A": b"1", "B": b"2"}))
    struct.pack_into("<I", data, directory_offset(data, 2) + 0x48, 1)  # B 的右兄弟指回 A
    with pytest.raises(CFBError, match="目录树"):
        CompoundFile(bytes(data))


def test_detects_truncated_file():
    data = build_cfb({"Big/Data": BIG, "Small": SMALL})
    with pytest.raises(CFBError):
        CompoundFile(data[: len(data) - 600]).read("Big/Data")


def test_rejects_stream_longer_than_file():
    data = bytearray(build_cfb({"A": b"x", "Big/Data": BIG}))
    # 目录项 3 是 Big/Data：根、A、Big、Data
    struct.pack_into("<Q", data, directory_offset(data, 3) + 0x78, 1 << 31)
    cf = CompoundFile(bytes(data))
    with pytest.raises(CFBError, match="超过文件大小"):
        cf.read("Big/Data")
