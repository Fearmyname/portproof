"""预料之中的错误：文件有问题、找不到东西、客户端没有响应。

说明都是写给用户看的，命令行和 MCP 服务照样转述。不在这里面的是程序自己的错，要让它露出来，不能换个说法盖过去。
"""

from __future__ import annotations

from .cases import CaseError, FetchError
from .cfb import CFBError
from .client import ClientError
from .eprj3 import Eprj3Error
from .excellon import ExcellonError
from .gerber import GerberError
from .locate import LocateError
from .masks import MaskError
from .pcbdoc import PcbDocError
from .planes import PlaneError
from .precheck import PrecheckError
from .project import VerifyError
from .schdoc import SchDocError
from .schematic import SchematicError
from .scope import RuleError


class FillError(Exception):
    """补料号时给的位号、编号不对。写在这里，不写在 fill.py：那里要用 numpy，命令行一启动就得加载它。"""


_KINDS = (CaseError, FetchError, CFBError, ClientError, Eprj3Error, ExcellonError, GerberError, LocateError, MaskError, PcbDocError, PlaneError,
          PrecheckError, VerifyError, SchDocError, SchematicError, RuleError, FillError, OSError)


def is_expected(exc: BaseException) -> bool:
    return isinstance(exc, _KINDS) or type(exc) is LookupError  # 不认识的代码页。KeyError、IndexError 也是 LookupError，但那是程序的错


def message(exc: BaseException) -> str:
    if type(exc) is LookupError:
        return f"不认识的代码页（{exc}）"
    if isinstance(exc, OSError) and exc.filename is not None:
        reason = {FileNotFoundError: "找不到", PermissionError: "没有权限读写", IsADirectoryError: "这是文件夹，不是文件：", FileExistsError: "已经存在"}.get(type(exc))
        return f"{reason} {exc.filename}" if reason else f"{exc.strerror}：{exc.filename}"
    return str(exc)
