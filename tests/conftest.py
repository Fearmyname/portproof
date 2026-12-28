import pytest

from portproof.cases import default_data_dir, load_cases


def pytest_report_header(config):
    root = default_data_dir()
    cases = load_cases()
    present = [c.id for c in cases.values() if c.pcbdoc_path(root).is_file()]
    missing = [c.id for c in cases.values() if c.role == "core" and c.id not in present]
    line = f"测试数据目录：{root}；已下载：{' '.join(present) or '无'}"
    if missing:
        line += f"；未下载的核心用例会跳过，先运行 portproof fetch {' '.join(missing)}"
    return line


@pytest.fixture(autouse=True)
def nothing_searched_yet():
    """在商城里搜过的会留半个小时，不能从一个测试带到下一个。"""
    from portproof import migrate

    migrate._searched["since"] = float("-inf")
