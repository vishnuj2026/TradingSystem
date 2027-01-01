"""Architecture rules: package layout, dependency allow-list and lint checks (task P0-1).

The checks read source with `ast`, so nothing under test is executed. Dynamic imports
(importlib, __import__) are not seen; review catches those.
"""

from __future__ import annotations

import ast
import importlib
import re
from collections.abc import Iterator
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "trading"

PACKAGES = (
    "app",
    "core",
    "instruments",
    "feeds",
    "hub",
    "features",
    "features.library",
    "strategies",
    "execution",
    "execution.brokers",
    "sessions",
    "portfolio",
    "storage",
    "reporting",
    "tools",
)

# The dependency table in CLAUDE.md. A package may import itself.
# A test below fails if this differs from the CLAUDE.md table.
ANY_BUT_TOOLS = frozenset(
    {
        "core",
        "instruments",
        "feeds",
        "hub",
        "features",
        "strategies",
        "execution",
        "sessions",
        "portfolio",
        "storage",
        "reporting",
        "app",
    }
)
ALLOWED: dict[str, frozenset[str]] = {
    "__main__": frozenset({"app"}),
    "app": ANY_BUT_TOOLS,
    "tools": ANY_BUT_TOOLS | {"tools"},
    "core": frozenset(),
    "instruments": frozenset({"core"}),
    "storage": frozenset({"core"}),
    "sessions": frozenset({"core", "storage"}),
    "feeds": frozenset({"core", "instruments"}),
    "hub": frozenset({"core", "instruments", "storage"}),
    "features": frozenset({"core"}),
    "strategies": frozenset({"core", "features"}),
    "execution": frozenset({"core", "instruments", "storage"}),
    "portfolio": frozenset({"core", "storage"}),
    "reporting": frozenset({"core", "storage", "portfolio"}),
}

MODE_VALUES = frozenset({"backtest", "paper", "live", "record"})
SYSTEM_TIME = frozenset(
    {
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.datetime.today",
        "datetime.date.today",
        "time.time",
        "time.time_ns",
    }
)


# --- Checkers ---------------------------------------------------------------------------
# Each takes a path relative to src/trading (for example 'hub/hub.py') and its source.


def _package_of(path: str) -> str:
    """'hub/hub.py' is in 'hub'; '__main__.py' is its own entry."""
    return path.split("/")[0].removesuffix(".py")


def _imports(path: str, tree: ast.AST) -> Iterator[tuple[str, str]]:
    """Yield (local name, fully qualified name) for every import, resolving relative ones."""
    parents = ["trading", *path.split("/")[:-1]]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    yield alias.asname, alias.name
                else:
                    top = alias.name.split(".")[0]
                    yield top, top
                    if "." in alias.name:
                        yield alias.name, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = parents[: len(parents) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            for alias in node.names:
                yield alias.asname or alias.name, f"{module}.{alias.name}"


def import_violations(path: str, source: str) -> list[str]:
    package = _package_of(path)
    if package == "__init__":  # the package root is not in the table: it imports nothing
        allowed: frozenset[str] = frozenset()
    elif package in ALLOWED:
        allowed = ALLOWED[package] | ({package} - {"__main__"})
    else:
        return [f"{path}: package '{package}' has no allow-list entry"]
    violations = []
    for _, name in _imports(path, ast.parse(source)):
        parts = name.split(".")
        if parts[0] != "trading":
            continue
        # A bare `import trading` or `from trading import *` could reach anything.
        target = parts[1] if len(parts) > 1 else "*"
        if target not in allowed:
            violations.append(f"{path}: '{package}' may not import {name}")
    return violations


def parse_dependency_table(markdown: str) -> dict[str, frozenset[str]]:
    """Read the '| Module | May import from |' table into the same shape as ALLOWED."""
    lines = iter(markdown.splitlines())
    if not any(line.startswith("| Module | May import from |") for line in lines):
        raise ValueError("dependency table not found")
    next(lines)  # the |---|---| separator
    rows: dict[str, str] = {}
    for line in lines:
        if not line.startswith("|"):
            break
        modules, imports = (cell.strip() for cell in line.strip("|").split("|"))
        # Notes such as '(composition root)' are allowed in the first column only.
        for name in re.sub(r"\(.*?\)", "", modules).split(","):
            key = name.strip().strip("`").removesuffix(".py")
            if key in rows:
                raise ValueError(f"'{key}' is listed twice")
            rows[key] = imports
    every = frozenset(rows) - {"__main__"}
    table = {}
    for module, imports in rows.items():
        if imports == "nothing in the project":
            table[module] = frozenset()
        elif imports.startswith("all modules"):
            excluded = imports.removeprefix("all modules").removeprefix(" except ")
            table[module] = every - {excluded}
        else:
            table[module] = frozenset(name.strip() for name in imports.split(","))
    return table


def _qualified(node: ast.expr, names: dict[str, str]) -> str | None:
    """The fully qualified name a Name or Attribute chain refers to, if it was imported."""
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _qualified(node.value, names)
        return f"{base}.{node.attr}" if base else None
    return None


def _is_mode_member(node: ast.expr, names: dict[str, str]) -> bool:
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return any(_is_mode_member(item, names) for item in node.elts)
    name = _qualified(node, names)
    return name is not None and name.startswith("trading.core.types.Mode.")


def _is_mode_variable(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "mode"
    return isinstance(node, ast.Attribute) and node.attr == "mode"


def _is_mode_string(node: ast.expr) -> bool:
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return any(_is_mode_string(item) for item in node.elts)
    return isinstance(node, ast.Constant) and node.value in MODE_VALUES


def mode_violations(path: str, source: str) -> list[str]:
    """Only app/ may branch on the run mode (spec 5.1)."""
    if _package_of(path) == "app":
        return []
    tree = ast.parse(source)
    names = dict(_imports(path, tree))
    violations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            found = any(_is_mode_member(side, names) for side in sides) or (
                any(map(_is_mode_variable, sides)) and any(map(_is_mode_string, sides))
            )
        elif isinstance(node, ast.MatchValue):
            found = _is_mode_member(node.value, names)
        else:
            continue
        if found:
            violations.append(f"{path}:{node.lineno}: compares the run mode")
    return violations


def time_violations(path: str, source: str) -> list[str]:
    """Time comes from a Clock. Only RealClock in core/clock.py may read the system time."""
    tree = ast.parse(source)
    names = dict(_imports(path, tree))
    exempt: set[int] = set()
    if path == "core/clock.py":
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "RealClock":
                exempt.update(id(child) for child in ast.walk(node))
    return [
        f"{path}:{node.lineno}: reads the system time"
        for node in ast.walk(tree)
        if isinstance(node, ast.Name | ast.Attribute)
        and id(node) not in exempt
        and _qualified(node, names) in SYSTEM_TIME
    ]


MARKET_DATA_PATH = frozenset({"feeds", "hub", "instruments", "sessions"})
NETWORK_MODULE = "sessions/transport.py"  # the only one there that may use the network
NETWORK_IMPORTS = (
    "socket", "ssl", "http", "urllib.request", "urllib3", "requests",
    "httpx", "aiohttp", "websockets", "websocket",
)
NETWORK_CALLS = frozenset({"open_connection", "create_connection"})
# Other ways out of the process, refused in the whole path, the transport included.
ESCAPE_IMPORTS = (
    "subprocess", "os.system", "os.popen", "webbrowser", "ctypes", "ftplib", "smtplib", "xmlrpc",
)
ESCAPE_CALLS = frozenset({"create_subprocess_exec", "create_subprocess_shell"})
# The calls in the Zerodha adapter notes that place, change or cancel something.
ORDER_METHODS = frozenset(
    {
        "place_order", "place_autoslice_order", "modify_order", "cancel_order", "exit_order",
        "place_gtt", "modify_gtt", "delete_gtt", "convert_position", "place_mf_order",
        "cancel_mf_order", "place_mf_sip", "modify_mf_sip", "cancel_mf_sip",
    }
)


def market_data_violations(path: str, source: str) -> list[str]:
    if _package_of(path) not in MARKET_DATA_PATH:
        return []
    tree = ast.parse(source)
    banned = ["kiteconnect", *ESCAPE_IMPORTS]
    if path != NETWORK_MODULE:
        banned += NETWORK_IMPORTS
    names = dict(_imports(path, tree))
    violations = [
        f"{path}: imports {name}"
        for _, name in _imports(path, tree)
        if any(name == module or name.startswith(f"{module}.") for module in banned)
    ]
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            used = node.attr
        elif isinstance(node, ast.Name):
            used = node.id
        else:
            continue
        if _qualified(node, names) in ("os.system", "os.popen"):
            violations.append(f"{path}:{node.lineno}: uses os.{used}")
        network = used in NETWORK_CALLS and path != NETWORK_MODULE
        if used in ORDER_METHODS or used in ESCAPE_CALLS or network:
            violations.append(f"{path}:{node.lineno}: uses {used}")
    return violations


# Canonical ids are built by the functions in core/types.py and are never taken apart: some
# hold spaces or a further colon. Fields come from the InstrumentRecord.
ID_SEPARATORS = (":", "|")  # what the builders and feature_key join with
SPLITTERS = frozenset({"split", "rsplit", "partition", "rpartition", "find", "rfind", "index",
                       "rindex"})
PARSERS = SPLITTERS | {"startswith", "endswith", "removeprefix", "removesuffix", "strip",
                       "lstrip", "rstrip", "replace", "splitlines"}
REGEX_CALLS = frozenset({"match", "fullmatch", "search", "findall", "finditer", "split", "sub",
                         "subn"})
# These take the pattern first. re.compile is left out: the log redaction patterns hold ':'.
PATTERN_FIRST = frozenset({"re.split", "re.match", "re.search", "re.fullmatch", "re.findall",
                           "re.finditer"})
ID_NAME = re.compile(r"(^|_)(instrument_id|instrument|canonical_id|underlying_id|feature_key)$",
                     re.IGNORECASE)
ID_BUILDERS = frozenset({"cash_id", "future_id", "option_id", "feature_key", "InstrumentId"})


def _annotated_ids(tree: ast.AST) -> set[str]:
    """Names declared as InstrumentId, whatever they are called."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.arg):
            name, annotation = node.arg, node.annotation
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, annotation = node.target.id, node.annotation
        else:
            continue
        if isinstance(annotation, ast.Name) and annotation.id == "InstrumentId":
            found.add(name)
    return found


def _is_id(node: ast.expr, annotated: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in annotated or bool(ID_NAME.search(node.id))
    if isinstance(node, ast.Attribute):
        return bool(ID_NAME.search(node.attr))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id == "str":
            return any(_is_id(arg, annotated) for arg in node.args)
        return node.func.id in ID_BUILDERS
    return False


def _has_separator(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and any(separator in node.value for separator in ID_SEPARATORS)
    )


def _pattern_takes_ids_apart(pattern: ast.expr) -> bool:
    """A literal pattern that matches ':' or a literal '|'. A non-capturing group and a clock
    time such as 09:15 are not that."""
    if not (isinstance(pattern, ast.Constant) and isinstance(pattern.value, str)):
        return False
    text = pattern.value.replace("(?:", "(").replace(r"\d:\d", "")
    return ":" in text or r"\|" in text


def id_parsing_violations(path: str, source: str) -> list[str]:
    """Splitting on ':' or '|' anywhere; any parsing of a value that is named, declared or built
    as an id. A renamed, unannotated id split on something else is not seen: review catches that."""
    tree = ast.parse(source)
    names = dict(_imports(path, tree))
    annotated = _annotated_ids(tree)
    violations = []
    for node in ast.walk(tree):
        found = False
        if isinstance(node, ast.Subscript):
            found = isinstance(node.slice, ast.Slice) and _is_id(node.value, annotated)
        elif isinstance(node, ast.Call):
            arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
            qualified = _qualified(node.func, names) or ""
            method = node.func.attr if isinstance(node.func, ast.Attribute) else None
            if qualified.startswith("re.") or method in REGEX_CALLS:
                found = any(_is_id(a, annotated) for a in arguments) or (
                    qualified in PATTERN_FIRST and _pattern_takes_ids_apart(arguments[0])
                )
            if method in PARSERS and isinstance(node.func, ast.Attribute):
                found = found or _is_id(node.func.value, annotated)
            if method in SPLITTERS:
                found = found or any(_has_separator(a) for a in arguments)
        if found:
            violations.append(f"{path}:{node.lineno}: splits or parses an id")
    return violations


def _sources() -> Iterator[tuple[str, str]]:
    for file in sorted(SRC.rglob("*.py")):
        yield file.relative_to(SRC).as_posix(), file.read_text(encoding="utf-8")


# --- The real tree ----------------------------------------------------------------------


@pytest.mark.parametrize("package", PACKAGES)
def test_package_imports(package: str) -> None:
    module = importlib.import_module(f"trading.{package}")
    assert module.__file__ is not None, f"trading.{package} has no __init__.py"


def test_every_module_has_an_allow_list_entry_and_obeys_it() -> None:
    assert [v for path, source in _sources() for v in import_violations(path, source)] == []


def test_only_app_branches_on_mode() -> None:
    assert [v for path, source in _sources() for v in mode_violations(path, source)] == []


def test_nothing_reads_the_system_time() -> None:
    assert [v for path, source in _sources() for v in time_violations(path, source)] == []


def test_exchange_time_zone_loads() -> None:
    assert ZoneInfo("Asia/Kolkata").key == "Asia/Kolkata"


# --- The checkers themselves ------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("core/bus.py", "from trading.app import engine"),
        ("core/bus.py", "from trading import app"),
        ("core/bus.py", "from ..app import engine"),
        ("core/bus.py", "import trading"),
        ("hub/hub.py", "from trading.feeds.base import X"),
        ("execution/oms.py", "import trading.portfolio.positions"),
        ("feeds/base.py", "from trading.sessions import manager"),
        ("__main__.py", "from trading.core import types"),
        ("app/engine.py", "from trading.tools import run_backtest"),
        ("hub/hub.py", "def f() -> None:\n    from trading.execution import oms"),
        ("newthing/x.py", ""),
    ],
)
def test_forbidden_imports_fail(path: str, source: str) -> None:
    assert import_violations(path, source)


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("__main__.py", "from trading.app import cli"),
        ("tools/run_backtest.py", "from trading.app import engine\nfrom trading.hub import hub"),
        (
            "tools/login.py",
            "from trading.sessions import manager, transport, zerodha\n"
            "from trading.storage import audit\nfrom trading.core import bus, clock",
        ),
        ("hub/hub.py", "from trading.core.interfaces import MarketDataView\nfrom . import journal"),
        ("core/events.py", "from trading.core.types import Side\nimport datetime"),
    ],
)
def test_allowed_imports_pass(path: str, source: str) -> None:
    assert import_violations(path, source) == []


@pytest.mark.parametrize(
    "source",
    [
        "from trading.core.types import Mode\nif x == Mode.LIVE: pass",
        "from trading.core.types import Mode as M\nif x is not M.PAPER: pass",
        "from trading.core import types\nif x in (types.Mode.LIVE, types.Mode.PAPER): pass",
        "from trading.core.types import Mode\nmatch x:\n    case Mode.LIVE:\n        pass",
        "if config.mode == 'live': pass",
        "if mode in ('paper', 'live'): pass",
    ],
)
@pytest.mark.parametrize("path", ["hub/hub.py", "tools/run_backtest.py", "core/config.py"])
def test_mode_comparisons_fail_outside_app(path: str, source: str) -> None:
    assert mode_violations(path, source)
    assert mode_violations("app/profiles.py", source) == []


@pytest.mark.parametrize(
    "source",
    [
        "from datetime import datetime\ndatetime.now()",
        "import datetime as dt\ndt.datetime.now(tz=dt.UTC)",
        "from datetime import date\ndate.today()",
        "import time\ntime.time()",
        "from time import time as clock\nclock()",
        "from datetime import datetime\nfield(default_factory=datetime.utcnow)",
    ],
)
@pytest.mark.parametrize("path", ["hub/hub.py", "tools/run_backtest.py", "app/engine.py"])
def test_system_time_fails(path: str, source: str) -> None:
    assert time_violations(path, source)


def test_only_real_clock_may_read_system_time() -> None:
    body = "from datetime import datetime\nclass {}:\n    def now(self):\n        datetime.now()"
    assert time_violations("core/clock.py", body.format("RealClock")) == []
    assert time_violations("core/clock.py", body.format("SimClock"))
    assert time_violations("hub/hub.py", body.format("RealClock"))


# --- The table in CLAUDE.md -------------------------------------------------------------


def test_allow_list_matches_claude_md() -> None:
    markdown = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert parse_dependency_table(markdown) == ALLOWED


SAMPLE_TABLE = """
| Module | May import from |
|---|---|
| app (composition root) | all modules except tools |
| `__main__.py` | app |
| tools | all modules |
| core | nothing in the project |
| instruments, storage | core |

Text after the table.
"""


def test_dependency_table_is_parsed() -> None:
    assert parse_dependency_table(SAMPLE_TABLE) == {
        "app": {"app", "core", "instruments", "storage"},
        "__main__": {"app"},
        "tools": {"app", "tools", "core", "instruments", "storage"},
        "core": set(),
        "instruments": {"core"},
        "storage": {"core"},
    }


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("| instruments, storage | core |", "| instruments, storage | core, feeds |"),
        ("| instruments, storage | core |", "| instruments, storage | core (read) |"),
        ("| instruments, storage | core |", "| instruments | core |"),
        (
            "| core | nothing in the project |",
            "| core | nothing in the project |\n| extra | core |",
        ),
        ("all modules except tools", "all modules"),
    ],
)
def test_a_changed_table_is_detected(old: str, new: str) -> None:
    changed = SAMPLE_TABLE.replace(old, new)
    assert changed != SAMPLE_TABLE
    assert parse_dependency_table(changed) != parse_dependency_table(SAMPLE_TABLE)


def test_a_table_that_differs_from_the_allow_list_is_detected() -> None:
    assert parse_dependency_table(SAMPLE_TABLE) != ALLOWED
    markdown = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    drifted = markdown.replace("| features | core |", "| features | core, hub |")
    assert drifted != markdown
    assert parse_dependency_table(drifted) != ALLOWED


# --- The market-data path cannot place orders (P1-5) -------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "import kiteconnect",
        "from kiteconnect import KiteConnect",
        "def f(k):\n    k.place_order()",
        "def f(k):\n    k.modify_order(1)",
        "def f(k):\n    k.cancel_order(1)",
        "def f(k):\n    k.place_gtt()",
        "def f(k):\n    k.cancel_mf_sip()",
        "from x import place_order\nplace_order()",
        "def f(k):\n    send = k.exit_order",
        "import socket",
        "import ssl",
        "import http.client",
        "from http import client",
        "import urllib.request",
        "from urllib import request",
        "from urllib.request import urlopen",
        "import requests",
        "import httpx",
        "import aiohttp",
        "import websockets",
        "from websockets.asyncio.client import connect",
        "import asyncio\nasync def f():\n    await asyncio.open_connection('h', 1)",
        "async def f(loop):\n    await loop.create_connection(None, 'h', 1)",
        "import subprocess",
        "from subprocess import run",
        "import asyncio\nasync def f():\n    await asyncio.create_subprocess_exec('curl')",
        "import asyncio\nasync def f():\n    await asyncio.create_subprocess_shell('curl')",
        "import os\nos.system('curl')",
        "import os\nos.popen('curl')",
        "import os as o\no.system('curl')",
        "from os import system",
        "from os import popen as run",
        "import os\nsend = os.system",
        "import webbrowser",
        "import ctypes",
        "from ctypes import windll",
        "import ftplib",
        "import smtplib",
        "import xmlrpc.client",
        "from xmlrpc import client",
    ],
)
@pytest.mark.parametrize(
    "path",
    ["feeds/zerodha.py", "hub/hub.py", "instruments/loaders/zerodha.py", "sessions/manager.py"],
)
def test_the_market_data_checker_catches(path: str, source: str) -> None:
    assert market_data_violations(path, source)


def test_the_market_data_checker_lets_the_transport_use_the_network_only() -> None:
    path = "sessions/transport.py"
    assert market_data_violations(path, "import http.client\nimport ssl\nimport websockets") == []
    assert market_data_violations(path, "import kiteconnect")
    assert market_data_violations(path, "def f(k):\n    k.place_order()")
    for escape in ("import subprocess", "import ftplib", "import os\nos.system('x')"):
        assert market_data_violations(path, escape)  # not even the transport
    assert market_data_violations(path, "import os\nos.getpid()\nplatform.system()") == []
    assert market_data_violations("feeds/base.py", "from urllib.parse import urlencode") == []
    assert market_data_violations("execution/brokers/zerodha.py", "import requests") == []


def test_the_market_data_path_cannot_place_orders() -> None:
    assert [v for path, source in _sources() for v in market_data_violations(path, source)] == []


# --- Canonical ids are never split or parsed (P1-3, "As built") ---------------------------


@pytest.mark.parametrize(
    "source",
    [
        'def f(x):\n    return x.split(":")',
        'def f(x):\n    return x.rsplit(":", 1)',
        'def f(x):\n    return x.partition(":")[0]',
        'def f(x):\n    return x.rpartition(sep=":")',
        'def f(x):\n    return x.split("|")',  # feature keys
        'def f(x):\n    return x[: x.index(":")]',
        'def f(x):\n    return x[x.find(":OPT:") :]',
        "def f(instrument_id):\n    return instrument_id.split()",
        'def f(record):\n    return record.instrument_id.split("-")',
        "def f(instrument_id):\n    return str(instrument_id).split()",
        "def f(instrument_id):\n    return instrument_id[:3]",
        'def f(instrument_id):\n    return instrument_id.startswith("NSE")',
        'def f(instrument_id):\n    return instrument_id.removeprefix("NSE")',
        "def f(key: InstrumentId):\n    return key.split()",
        "key: InstrumentId = g()\nkey.split()",
        'def f(e, s):\n    return cash_id(e, s).split("/")',
        'import re\ndef f(instrument_id):\n    return re.match(r"(\\w+)", instrument_id)',
        'import re\ndef f(r):\n    return re.sub("x", "", r.instrument_id)',
        "from re import search as find_in\ndef f(instrument_id):\n    find_in(P, instrument_id)",
        "def f(instrument_id):\n    return PATTERN.fullmatch(instrument_id)",
        'import re\ndef f(x):\n    return re.split(":", x)',
        'import re\ndef f(x):\n    return re.match(r"(NSE|NFO):(.+)", x)',
    ],
)
@pytest.mark.parametrize("path", ["hub/hub.py", "core/types.py", "tools/login.py"])
def test_splitting_or_parsing_an_id_fails(path: str, source: str) -> None:
    assert id_parsing_violations(path, source)


@pytest.mark.parametrize(
    "source",
    [
        'parts = re.split(r"[\\\\/]", root.lower())',
        'keys = {pair.split("=", 1)[0] for pair in query.split("&")}',
        'text = f"{exchange}:{symbol}"',
        'key = f"{instrument}|{timeframe}|{feature}"',
        'import re\nre.compile(r"(?:bearer|basic)\\s+\\S+")',
        'import re\nre.fullmatch(r"\\d\\d:\\d\\d", value)',
        "def f(record):\n    return record.underlying.split()",
        'import re\nre.search(r"(?:a|b)+", value)',
        "def f(instrument_id):\n    return names[instrument_id]",
        "def f(instrument_ids):\n    return instrument_ids[:10]",
        'def f(name):\n    return name.startswith("DATA_")',
        "def f(instrument_id):\n    return master.lot_size(instrument_id, day)",
    ],
)
def test_other_string_handling_passes(source: str) -> None:
    assert id_parsing_violations("hub/hub.py", source) == []


def test_no_code_splits_or_parses_an_id() -> None:
    assert [v for path, source in _sources() for v in id_parsing_violations(path, source)] == []


def test_only_the_parquet_module_imports_pyarrow() -> None:
    users = {
        path
        for path, source in _sources()
        if any(name.split(".")[0] == "pyarrow" for _, name in _imports(path, ast.parse(source)))
    }
    assert users == {"storage/parquet.py"}


def test_only_the_storage_and_the_tools_write_market_data() -> None:
    """Runs read it. (The interface itself only defines the methods.)"""
    writes = {"write_bars", "write_ticks", "purge_source"}
    writers = {
        path
        for path, source in _sources()
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in writes
    }
    assert writers
    assert all(path.startswith(("storage/", "tools/")) for path in writers), writers
