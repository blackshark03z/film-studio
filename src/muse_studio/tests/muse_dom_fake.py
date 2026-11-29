"""A tiny DOM over the sanitized Muse fixtures (tests/fixtures/muse_*.html, 2026-11-23 live probe) that answers the
discovery scripts the way the browser does: ACTIVITY_ITEMS_JS, TASK_DIALOG_JS and the attachment-card locator. Pure
Python (html.parser); it only emulates what those scripts read, not a browser."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional

FIXTURES = Path(__file__).resolve().parent / "fixtures"
_VOID = {"img", "br", "hr", "input", "meta", "link", "source", "path", "svg", "use"}
_BLOCK = {"div", "p", "h1", "h2", "h3", "h4", "h5", "li", "ul", "ol", "section", "pre", "main", "header", "nav"}


class Node:
    def __init__(self, tag: str, attrs: Dict[str, str], parent: Optional["Node"]):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.kids: List[Any] = []

    @property
    def children(self) -> List["Node"]:
        return [k for k in self.kids if isinstance(k, Node)]

    def walk(self):
        for k in self.children:
            yield k
            yield from k.walk()

    def closest(self, pred) -> Optional["Node"]:
        n: Optional[Node] = self
        while n is not None:
            if pred(n):
                return n
            n = n.parent
        return None

    def inner_text(self) -> str:
        out: List[str] = []

        def rec(n):
            for k in n.kids:
                if isinstance(k, str):
                    out.append(k)
                elif k.tag in _BLOCK:
                    out.append("\n")
                    rec(k)
                    out.append("\n")
                else:
                    rec(k)
        rec(self)
        lines = [ln.strip() for ln in "".join(out).split("\n")]
        return "\n".join(ln for ln in lines if ln)


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, {k: v or "" for k, v in attrs}, self.cur)
        self.cur.kids.append(n)
        if tag not in _VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.kids.append(Node(tag, {k: v or "" for k, v in attrs}, self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.kids.append(data)


def parse(html_text: str) -> Node:
    t = _Tree()
    t.feed(html_text)
    return t.root


def load(name: str) -> Node:
    return parse((FIXTURES / name).read_text(encoding="utf-8"))


def activity_items(root: Node) -> List[Dict[str, Any]]:
    """ACTIVITY_ITEMS_JS: marks each group header with data-afp-group and each item button with data-afp-activity;
    returns {key, group, expanded, lines} per item and {key: "", hkey, group, expanded, lines: []} per collapsed or
    empty group."""
    out: List[Dict[str, Any]] = []
    n = g = 0
    for h in [x for x in root.walk() if x.tag == "button" and "aria-expanded" in x.attrs
              and x.parent is not None and x.parent.tag == "h3"]:
        if h.closest(lambda e: e.tag == "section"):
            continue
        group = h.inner_text().strip()[:60]
        hkey = str(g)
        g += 1
        h.attrs["data-afp-group"] = hkey
        expanded = h.attrs.get("aria-expanded") == "true"
        box = h.parent.parent.parent if h.parent.parent is not None else None
        kids = box.children if box is not None else []
        lst = kids[1] if len(kids) > 1 else None
        if lst is None or not expanded:
            out.append({"key": "", "hkey": hkey, "group": group, "expanded": expanded, "lines": []})
            continue
        rows = 0
        for b in [x for x in lst.walk() if x.tag == "button"]:
            lines = [s.strip() for s in b.inner_text().split("\n") if s.strip()][:4]
            lines = [s[:200] for s in lines]
            if not lines:
                continue
            rows += 1
            if len(lines) < 2:   # kept: a row that cannot be read whole is never silently dropped
                out.append({"key": "", "group": group, "expanded": True, "short": True, "lines": lines})
                continue
            key = str(n)
            n += 1
            b.attrs["data-afp-activity"] = key
            out.append({"key": key, "group": group, "expanded": True, "lines": lines})
        if not rows:
            out.append({"key": "", "hkey": hkey, "group": group, "expanded": expanded, "lines": []})
    return out


def task_dialog(root: Node) -> Optional[Dict[str, Any]]:
    """TASK_DIALOG_JS over the last open dialog."""
    ds = [x for x in root.walk() if x.attrs.get("role") == "dialog" and x.attrs.get("data-state") != "closed"]
    if not ds:
        return None
    d = ds[-1]
    h2 = next((x for x in d.walk() if x.tag == "h2"), None)
    spans = [c.inner_text().strip() for c in h2.children if c.tag == "span"] if h2 else []
    p = next((c for c in h2.parent.children if c.tag == "p"), None) if h2 is not None and h2.parent else None
    failed = []
    for i in d.walk():
        if i.attrs.get("data-testid") == "goal-action-failed-icon":
            b = i.closest(lambda e: e.tag == "button")
            failed.append(b.inner_text().strip()[:200] if b else "")
    return {"badge": spans[0][:40] if len(spans) > 1 else "", "title": (spans[-1] if spans else "")[:200],
            "status": p.inner_text().strip()[:300] if p else "", "failed_steps": failed,
            "text": d.inner_text()[:30000]}


def card_text(node: Node) -> str:
    """innerText of an attachment card. The live page lays the file name and the type badge out as separate lines
    ("x_result.zip\\nZIP"); the stripped fixture has no CSS, so each text leaf is one line here."""
    out: List[str] = []

    def rec(n):
        for k in n.kids:
            if isinstance(k, str):
                if k.strip():
                    out.append(k.strip())
            else:
                rec(k)
    rec(node)
    return "\n".join(out)


def role_buttons_with_text(root: Node, needle: str) -> List[Node]:
    """`[role="button"]:has-text(needle)` in document order."""
    return [x for x in root.walk() if x.attrs.get("role") == "button" and needle in card_text(x)]
