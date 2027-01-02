"""Finds strategy plug-ins and builds the configured ones (card P4-1, spec 5.7).

Anything wrong refuses the whole run: nothing is built.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from collections.abc import Iterator, Mapping, Sequence
from types import ModuleType
from typing import Any

from pydantic import ValidationError

from trading.core.config import StrategyConfig
from trading.core.types import StrategyId
from trading.strategies.base import PluginStrategy, StrategyError

StrategyTypes = Mapping[str, type[PluginStrategy[Any]]]


def discover(package: ModuleType | None = None) -> StrategyTypes:
    """The plug-ins defined in the modules of `package` (default: trading.strategies), by name."""
    package = importlib.import_module(__package__) if package is None else package
    prefix = f"{package.__name__}."
    for module in pkgutil.walk_packages(package.__path__, prefix):
        importlib.import_module(module.name)
    found: dict[str, type[PluginStrategy[Any]]] = {}
    for cls in _subclasses(PluginStrategy):
        if not cls.__module__.startswith(prefix) or inspect.isabstract(cls):
            continue
        name = cls.__dict__.get("type_name")
        if name is None:
            continue
        if name in found:
            raise StrategyError(f"two strategies have the type name {name!r}")
        found[name] = cls
    return found


def _subclasses(cls: type) -> Iterator[type]:
    children: list[type] = cls.__subclasses__()
    for child in children:
        yield child
        yield from _subclasses(child)


def load(
    configs: Sequence[StrategyConfig], types: StrategyTypes
) -> tuple[PluginStrategy[Any], ...]:
    """Build every configured strategy, or raise StrategyError."""
    built: dict[str, PluginStrategy[Any]] = {}
    for config in configs:
        who = f"strategy {config.id}"
        if config.id in built:
            raise StrategyError(f"more than one strategy has the id {config.id}")
        cls = types.get(config.type)
        if cls is None:
            raise StrategyError(f"{who}: unknown strategy type {config.type!r}")
        try:
            params = cls.params_model.model_validate(config.params)
        except ValidationError as error:
            # Names and kinds of fault only: a value could be anything.
            faults = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['type']}"
                for e in error.errors(include_input=False, include_url=False)
            )
            raise StrategyError(f"{who}: wrong parameters: {faults}") from None
        strategy = cls(StrategyId(config.id), params)
        if not strategy.needs:
            raise StrategyError(f"{who} needs no bars, so it would never be called")
        if not all(need.features for need in strategy.needs):
            raise StrategyError(f"{who} has a need with no features, which would never be ready")
        built[config.id] = strategy
    return tuple(built.values())
