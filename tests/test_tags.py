"""Order tags (task card P5-1, decision 113). All ids are made up."""

from __future__ import annotations

import re

import pytest

from trading.execution.tags import is_valid_tag, order_tag

LONG = "st-nifty-long|2031-01-06T04:20:00+00:00|entry|BUY,NIFTY,OPT,CE,weekly_nearest,atm:0"


def test_a_tag_is_twenty_uppercase_letters_and_digits() -> None:
    tag = order_tag(LONG)
    assert re.fullmatch(r"[A-Z0-9]{20}", tag)
    assert is_valid_tag(tag)


def test_the_same_intent_gives_the_same_tag_in_any_run() -> None:
    # A fixed value: a tag that changed between versions would lose the order after a restart.
    assert order_tag("made-up-intent") == "Y7LS7U2KDUZWNK3BU535"
    assert order_tag(LONG) == order_tag(LONG)


def test_different_intents_and_children_get_different_tags() -> None:
    tags = [
        order_tag(LONG),
        order_tag(LONG + " "),
        order_tag(LONG, child=0),
        order_tag(LONG, child=1),
        order_tag(LONG, child=10),
        order_tag(LONG + "1", child=0),
    ]
    assert len(set(tags)) == len(tags)
    assert all(is_valid_tag(tag) for tag in tags)


def test_a_negative_child_is_refused() -> None:
    with pytest.raises(ValueError, match="child"):
        order_tag(LONG, child=-1)


@pytest.mark.parametrize("tag", ["", "A" * 21, "abc", "AB-1", "AB 1", "AB|1", "Ä1", "²"])
def test_a_tag_outside_the_rule_is_not_valid(tag: str) -> None:
    assert not is_valid_tag(tag)
