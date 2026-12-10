"""The shared run guard, and static checks of the VNA page (no browser)."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from pydantic import BaseModel

from app.run_guard import RunConflictError, RunGuard
from app.vna_models import VnaRunSettings

WEB = Path(__file__).resolve().parents[2] / "src" / "web"


def test_guard_allows_one_owner_at_a_time():
    guard = RunGuard()
    guard.claim("VNA")
    with pytest.raises(RunConflictError, match="VNA run is already active"):
        guard.claim("lock-in")
    guard.release("lock-in")  # not the owner: no effect
    assert guard.owner == "VNA"
    guard.release("VNA")
    guard.claim("lock-in")
    assert guard.owner == "lock-in"


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.names: set[str] = set()
        self.links: set[str] = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        if tag in ("input", "select") and a.get("name"):
            self.names.add(a["name"])
        if tag == "a" and a.get("href"):
            self.links.add(a["href"])


def _page(name):
    collector = _Collector()
    collector.feed((WEB / name).read_text(encoding="utf-8"))
    return collector


def _leaf_fields(model, prefix=""):
    for name in type(model).model_fields:
        value = getattr(model, name)
        if isinstance(value, BaseModel):
            yield from _leaf_fields(value, f"{prefix}{name}.")
        else:
            yield f"{prefix}{name}"


def test_every_vna_setting_has_an_input_on_the_vna_page():
    page = _page("vna.html")
    fields = set(_leaf_fields(VnaRunSettings())) - {"confirm_nonlinear"}
    assert fields <= page.names


def test_every_element_the_vna_script_uses_exists():
    page = _page("vna.html")
    script = (WEB / "vna.js").read_text(encoding="utf-8")
    used = set(re.findall(r'getElementById\("([^"]+)"\)', script))
    assert used and used <= page.ids


def test_pages_link_to_each_other():
    assert "vna.html" in _page("index.html").links
    assert "index.html" in _page("vna.html").links
