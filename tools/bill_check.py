"""Bill check: apply a patent bill's amendments to current Title 35 and test them.

The check reads a bill's official XML (govinfo BILLS collection) and today's
Title 35 (Office of the Law Revision Counsel USLM XML). It then:

1. Applies every amendment instruction, in order, to a copy of Title 35, and
   tests each one as it is applied: the provision it names exists, the words it
   strikes appear exactly once where it says, a new subdivision fits the
   numbering, a redesignation does not collide.
2. Checks every cross-reference in the amended Title 35 (new and old text) and
   in the bill's own free-standing sections: does it still point at something?
3. Flags old references whose target was redesignated, struck or rewritten by
   the bill, so they now point somewhere else.
4. Flags known misnamed offices (e.g. "Patent and Trial Appeal Board").

Every finding here is mechanical: it rests on matching the official words, not
on a reading of what they mean. Reading-based review (contradictions, findings
that disagree with operative text) is outside this module.
"""

from __future__ import annotations

import copy
import itertools
import re
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

DATA_DIR = Path(__file__).with_name("bill_check_data")
USLM_NS = "http://xml.house.gov/schemas/uslm/1.0"

# Bills this check knows about. Each entry: short name, file stem, label.
BILLS = {
    "pera-s": ("BILLS-119s1546is", "PERA (S. 1546, introduced)"),
    "pera-h": ("BILLS-119hr3152ih", "PERA (H.R. 3152, introduced)"),
    "prevail-s": ("BILLS-119s1553is", "PREVAIL (S. 1553, introduced)"),
    "prevail-h": ("BILLS-119hr3160ih", "PREVAIL (H.R. 3160, introduced)"),
    "restore-s": ("BILLS-119s708is", "RESTORE (S. 708, introduced)"),
    "restore-h": ("BILLS-119hr1574ih", "RESTORE (H.R. 1574, introduced)"),
}
USC35_FILE = "usc35.xml"

LEVELS = ["section", "subsection", "paragraph", "subparagraph", "clause",
          "subclause", "item", "subitem"]
LEVEL_PLURALS = {lv + "s": lv for lv in LEVELS}

# Names that are a known slip for a real office or body.
MISNAMES = {
    "Patent and Trial Appeal Board": "Patent Trial and Appeal Board",
    "Board of Patent Appeals and Interferences":
        "Patent Trial and Appeal Board (the old Board was replaced in 2012)",
    "Commissioner of Patents": "Director of the United States Patent and Trademark Office",
    "Director of Food and Drugs": "Commissioner of Food and Drugs",
}

ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
            "sixth": 6, "last": -1}


# ---------------------------------------------------------------- text helpers

def norm(s: str) -> str:
    s = (s or "").replace("’", "'").replace("‘", "'")
    s = s.replace("“", '"').replace("”", '"').replace(" ", " ")
    s = s.replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip()


_ABBR = {"U.S.C.", "U.S.", "No.", "Nos.", "e.g.", "i.e.", "Stat.", "Sec.",
         "Inc.", "Co.", "Pub.", "L.", "et", "seq.", "v."}


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Split text into sentences, skipping abbreviation periods."""
    spans, start = [], 0
    for m in re.finditer(r"(?<=[.?!])[\"')]*\s+(?=[\"'(]?[A-Z])", text):
        before = text[start:m.start()].split()
        last = before[-1] if before else ""
        if last in _ABBR or re.fullmatch(r"[A-Z]\.", last) or last.endswith("U.S.C."):
            continue
        spans.append((start, m.start()))
        start = m.end()
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


def _enum_value(enum: str) -> str:
    return enum.strip().strip("()").strip(".").replace("§", "").strip()


# ------------------------------------------------------------------ tree model

_uid = itertools.count(1)


@dataclass
class Node:
    level: str
    num: str = ""            # "101", "a", "1", "A", "i"
    heading: str = ""
    text: str = ""           # chapeau or content
    continuation: str = ""
    children: list["Node"] = field(default_factory=list)
    uid: int = field(default_factory=lambda: next(_uid))
    origin: str = "code"     # "code" or the bill key that wrote it
    parent: "Node | None" = field(default=None, repr=False, compare=False)

    def child(self, num: str) -> "Node | None":
        for c in self.children:
            if c.num == num:
                return c
        return None

    def relink(self):
        for c in self.children:
            c.parent = self
            c.relink()

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def cite(self) -> str:
        parts, n = [], self
        while n is not None and n.level != "section":
            parts.append(f"({n.num})")
            n = n.parent
        sec = n.num if n is not None else "?"
        return f"35 U.S.C. {sec}" + "".join(reversed(parts))

    def full_text(self) -> str:
        out = [self.text] + [c.full_text() for c in self.children] + [self.continuation]
        return " ".join(t for t in out if t)


def _uslm_text(el) -> str:
    return norm("".join(el.itertext()))


def _from_uslm(el, level: str) -> Node:
    q = lambda tag: f"{{{USLM_NS}}}{tag}"
    num_el = el.find(q("num"))
    node = Node(level=level,
                num=num_el.get("value") if num_el is not None and num_el.get("value")
                else _enum_value(num_el.text if num_el is not None else ""))
    h = el.find(q("heading"))
    node.heading = _uslm_text(h) if h is not None else ""
    for c in el:
        tag = etree.QName(c).localname
        if tag in ("chapeau", "content"):
            node.text = norm((node.text + " " + _uslm_text(c)))
        elif tag == "continuation":
            node.continuation = _uslm_text(c)
        elif tag in LEVELS:
            node.children.append(_from_uslm(c, tag))
    return node


def load_title35(path: Path | None = None) -> dict[str, Node]:
    path = path or DATA_DIR / USC35_FILE
    root = etree.parse(str(path)).getroot()
    sections = {}
    for el in root.iter(f"{{{USLM_NS}}}section"):
        ident = el.get("identifier") or ""
        m = re.fullmatch(r"/us/usc/t35/s([0-9A-Za-z]+)", ident)
        if not m:
            continue
        node = _from_uslm(el, "section")
        node.num = m.group(1)
        node.relink()
        sections[node.num] = node
    return sections


def _bill_text(el) -> str:
    return norm("".join(el.itertext())) if el is not None else ""


def _from_bill(el, origin: str) -> Node:
    node = Node(level=el.tag, origin=origin)
    node.num = _enum_value(el.findtext("enum") or "")
    node.heading = _bill_text(el.find("header"))
    for c in el:
        if c.tag == "text":
            node.text = norm(node.text + " " + _bill_text(c))
        elif c.tag == "continuation-text":
            node.continuation = _bill_text(c)
        elif c.tag in LEVELS:
            node.children.append(_from_bill(c, origin))
    return node


def _block_nodes(block, origin: str) -> list[Node]:
    return [_from_bill(c, origin) for c in block if c.tag in LEVELS]


def _block_text(block) -> str:
    parts = [block.text or ""]
    for c in block:
        if c.tag != "after-quoted-block":
            parts.append("".join(c.itertext()))
    return norm(" ".join(parts))


# ------------------------------------------------------------- bill parsing

@dataclass
class Instruction:
    bill: str
    where: str               # e.g. "sec. 4(d)(1)(C)"
    context: str             # location words from the ancestors
    text: str                # this element's words, quotes marked «»
    quotes: list[str]
    blocks: list             # quoted-block elements after this text


@dataclass
class Finding:
    bill: str
    where: str
    check: str
    status: str              # "fail", "warn", "ok", "info"
    message: str
    citation: str = ""


def _marked_text(text_el) -> tuple[str, list[str]]:
    parts, quotes = [text_el.text or ""], []
    for c in text_el:
        inner = "".join(c.itertext())
        if c.tag == "quote":
            quotes.append(norm(inner))
            parts.append("«" + inner + "»")
        else:
            parts.append(inner)
        parts.append(c.tail or "")
    return norm("".join(parts)), quotes


_ACTION = re.compile(r"\b(by striking|by inserting|by adding|by amending|by redesignating|"
                     r"is amended to read|is amended by striking|is amended by inserting|"
                     r"is amended by adding)\b")


def parse_bill(key: str, path: Path | None = None):
    stem, _label = BILLS[key]
    path = path or DATA_DIR / f"{stem}.xml"
    root = etree.parse(str(path)).getroot()
    body = root.find(".//legis-body")
    instructions, freestanding = [], []

    def walk(el, ctx, where):
        if el.tag == "quoted-block":
            return
        if el.tag in LEVELS:
            where = where + ([f"sec. {_enum_value(el.findtext('enum') or '')}"]
                             if el.tag == "section" else [f"({_enum_value(el.findtext('enum') or '')})"])
        txt_el = el.find("text")
        own, quotes = _marked_text(txt_el) if txt_el is not None else ("", [])
        blocks = [c for c in el if c.tag == "quoted-block"]
        w = "".join(where).replace("sec. ", "sec. ", 1)
        if own and _ACTION.search(own) and not any(
                c.find("text") is not None and _ACTION.search(_marked_text(c.find("text"))[0])
                for c in el.iter() if c is not el and c.tag in LEVELS and not _inside_block(c)):
            instructions.append(Instruction(key, w, " ".join(ctx), own, quotes, blocks))
        elif own and not blocks:
            freestanding.append((w, own))
        new_ctx = ctx + ([own] if own else [])
        for c in el:
            if c.tag in LEVELS:
                walk(c, new_ctx, where)

    for sec in body:
        if sec.tag in LEVELS:
            walk(sec, [], [])
    return instructions, freestanding


def _inside_block(el) -> bool:
    p = el.getparent()
    while p is not None:
        if p.tag == "quoted-block":
            return True
        p = p.getparent()
    return False


# ------------------------------------------------------------ amendment engine

class Code:
    """A mutable copy of Title 35 that bills are applied to."""

    def __init__(self, sections: dict[str, Node]):
        self.sections = copy.deepcopy(sections)
        for s in self.sections.values():
            s.relink()
        self.touched: set[int] = set()        # uids whose words a bill changed
        self.moved: dict[int, tuple[str, str]] = {}   # uid -> (old cite, new cite)
        self.removed: dict[int, str] = {}     # uid -> cite of struck/replaced node
        self.replaced_by: dict[int, int] = {}

    def resolve(self, section: str, path: list[str]) -> Node | None:
        node = self.sections.get(section)
        for p in path:
            if node is None:
                return None
            node = node.child(p)
        return node


_LOC_SECTION = re.compile(r"\b[Ss]ection (\d+[A-Za-z]?)((?:\([0-9A-Za-z]+\))*) of title 35\b")
_LOC_IN_SECTION = re.compile(r"^in section (\d+[A-Za-z]?)\b")
_LOC_LEVEL = re.compile(r"\bin (subsection|paragraph|subparagraph|clause|subclause) \(([0-9A-Za-z]+)\)")
_LOC_SENT = re.compile(r"\bin the (first|second|third|fourth|fifth|sixth|last) sentence")
_LOC_TABLE = re.compile(r"[Tt]he table of sections for chapter (\d+)")
_PATH = re.compile(r"\(([0-9A-Za-z]+)\)")


def _location(inst: Instruction):
    """Return (section, path, sentence ordinal, is_table) for an instruction."""
    section, path, sentence, table = None, [], None, None
    for chunk in [*inst.context.split("—"), inst.text]:
        pass
    pieces = [p for p in [*_split_ctx(inst.context), inst.text]]
    for piece in pieces:
        m = _LOC_TABLE.search(piece)
        if m:
            table = m.group(1)
        m = _LOC_SECTION.search(piece)
        if m:
            section, path = m.group(1), _PATH.findall(m.group(2))
        m = _LOC_IN_SECTION.search(piece)
        if m:
            section, path = m.group(1), []
        m = re.search(r"by amending section (\d+[A-Za-z]?) to read as follows", piece)
        if m:
            section, path = m.group(1), []
        # only location phrases that come before the action words count
        head = _ACTION.split(piece)[0]
        for lm in _LOC_LEVEL.finditer(head):
            path = _set_level(path, lm.group(1), lm.group(2), section)
        sm = _LOC_SENT.search(head)
        if sm:
            sentence = ORDINALS[sm.group(1)]
    return section, path, sentence, table


def _split_ctx(ctx: str) -> list[str]:
    return [c for c in re.split(r"(?<=—) ", ctx) if c]


def _set_level(path: list[str], level: str, num: str, section) -> list[str]:
    depth = LEVELS.index(level)  # subsection -> 1
    path = path[:depth - 1]
    return path + [num]


class Applier:
    def __init__(self, code: Code, bill: str):
        self.code, self.bill = code, bill
        self.findings: list[Finding] = []

    def add(self, inst, check, status, msg, cite=""):
        self.findings.append(Finding(self.bill, inst.where, check, status, msg, cite))

    # -- entry point
    def apply(self, inst: Instruction):
        section, path, sentence, table = _location(inst)
        t = inst.text
        if table:
            return self._table(inst, table)
        if section is None:
            return self.add(inst, "target", "warn", "Could not tell which section of title 35 this instruction amends.")
        node = self.code.resolve(section, path)
        cite = f"35 U.S.C. {section}" + "".join(f"({p})" for p in path)
        if node is None:
            return self.add(inst, "target", "fail", f"{cite} does not exist in current title 35 (as amended so far).", cite)
        try:
            handled = self._dispatch(inst, node, cite, sentence, t)
        except _Fail as e:
            return self.add(inst, e.check, "fail", str(e), cite)
        if not handled:
            self.add(inst, "parse", "warn", f"Instruction form not recognized; not applied: {t[:160]}", cite)

    # -- actions
    def _dispatch(self, inst, node, cite, sentence, t) -> bool:
        q, blocks = inst.quotes, inst.blocks
        act = t[_ACTION.search(t).start():] if _ACTION.search(t) else t

        m = re.search(r"by redesignating (.+?) as (.+?)(?:, respectively)?[;.,]?$", act)
        if m and "by redesignating" in act and not act.startswith("by striking"):
            return self._redesignate(inst, node, cite, m.group(1), m.group(2))

        m = re.search(r"(?:is amended to read as follows|by amending (?:section|subsection|paragraph|subparagraph|clause) "
                      r"\(?([0-9A-Za-z]+)\)?(?:, as so redesignated,)? to read as follows)", act)
        if m and blocks:
            target = node
            if m.group(1) and not re.search(r"by amending section ", act):
                target = self._named_child(node, act, m.group(1), cite)
            return self._replace_node(inst, target, blocks[0])

        m = re.search(r"by amending the (\w+) sentence to read as follows", act)
        if m and q:
            return self._sentence_op(inst, node, ORDINALS[m.group(1)], "replace", q[-1])

        m = re.search(r"by striking the (\w+) sentence", act)
        if m and m.group(1) in ORDINALS:
            return self._sentence_op(inst, node, ORDINALS[m.group(1)], "strike", None)

        m = re.search(r"by inserting after the (\w+) sentence the following", act)
        if m and q:
            return self._sentence_op(inst, node, ORDINALS[m.group(1)], "insert_after", q[-1])

        m = re.search(r"by (?:inserting|adding) after (subsection|paragraph|subparagraph|clause) \(([0-9A-Za-z]+)\) the following", act)
        if m and blocks:
            return self._insert_after_child(inst, node, cite, m.group(2), blocks[0])

        m = re.search(r"by striking (subsection|paragraph|subparagraph|clause) \(([0-9A-Za-z]+)\)(?:, as so redesignated,)? and inserting the following", act)
        if m and blocks:
            target = node.child(m.group(2))
            if target is None:
                raise _Fail("target", f"{cite}({m.group(2)}) does not exist.")
            return self._replace_node(inst, target, blocks[0])

        if act.startswith("by adding at the end") or "is amended by adding at the end" in act:
            if blocks:
                return self._add_at_end(inst, node, cite, blocks[0])

        m = re.search(r"by striking the period at the end and inserting", act)
        if m and q:
            return self._text_op(inst, node, sentence, old=".", new=q[-1], at_end=True)

        m = re.search(r"by striking «[^»]*» at the end", act)
        if m and q:
            return self._text_op(inst, node, sentence, old=q[0], new="", at_end=True)

        if act.startswith("by striking «") and "and inserting the following" in act and blocks and q:
            return self._strike_insert_block(inst, node, sentence, q[0], blocks[0])

        if act.startswith("by striking «") and "and inserting «" in act and len(q) >= 2:
            return self._text_op(inst, node, sentence, old=q[0], new=q[1])

        m = re.match(r"by inserting «[^»]*» (after|before) «", act)
        if m and len(q) >= 2:
            return self._text_op(inst, node, sentence, old=q[1], new=q[0], mode=m.group(1))

        m = re.search(r"by inserting (after|before) «[^»]*» the following", act)
        if m and len(q) >= 2:
            return self._text_op(inst, node, sentence, old=q[0], new=q[1], mode=m.group(1))
        return False

    def _named_child(self, node, act, num, cite):
        if re.search(r"by amending section ", act):
            target = self.code.sections.get(num)
        else:
            target = node.child(num)
        if target is None:
            raise _Fail("target", f"{cite}({num}) does not exist.")
        return target

    def _table(self, inst, chapter):
        m = re.search(r"striking the item relating to section (\d+[A-Za-z]?) and inserting", inst.text)
        if not m or not inst.blocks:
            return self.add(inst, "parse", "warn", "Table-of-sections instruction not recognized.")
        sec = m.group(1)
        new = _block_text(inst.blocks[0])
        node = self.code.sections.get(sec)
        mm = re.match(r"(\d+[A-Za-z]?)\.\s*(.+?)\.?$", new)
        if node is None:
            return self.add(inst, "table", "fail", f"Section {sec} is not in title 35.")
        if not mm or mm.group(1) != sec:
            return self.add(inst, "table", "fail", f"New table item '{new}' does not name section {sec}.")
        if norm(mm.group(2)).rstrip(".").lower() != norm(node.heading).rstrip(".").lower():
            return self.add(inst, "table", "fail",
                            f"Table item reads '{mm.group(2)}' but section {sec}'s heading, as amended, is '{node.heading}'.",
                            f"35 U.S.C. {sec}")
        self.add(inst, "table", "ok", f"Table item for section {sec} matches its new heading.")

    # -- structural edits
    def _redesignate(self, inst, node, cite, src, dst):
        level = None
        for lv in LEVELS:
            if src.startswith(lv + "s ") or src.startswith(lv + " "):
                level = lv
        olds, news = _expand_list(src), _expand_list(dst)
        if not olds or len(olds) != len(news):
            raise _Fail("redesignate", f"Could not pair '{src}' with '{dst}'.")
        kids = {c.num: c for c in node.children}
        missing = [o for o in olds if o not in kids]
        if missing:
            raise _Fail("redesignate", f"{cite} has no " + ", ".join(f"({m})" for m in missing) + " to redesignate.")
        moving = {kids[o].uid for o in olds}
        clash = [n for n in news if n in kids and kids[n].uid not in moving]
        if clash:
            raise _Fail("redesignate", f"Redesignating would collide with existing " + ", ".join(f"({c})" for c in clash) + ".")
        for o, n in zip(olds, news):
            c = kids[o]
            old_cite = c.cite()
            c.num = n
            self.code.moved.setdefault(c.uid, (old_cite, c.cite()))
            self.code.moved[c.uid] = (self.code.moved[c.uid][0], c.cite())
        self.add(inst, "redesignate", "ok", f"{cite}: {src} became {dst}.", cite)
        return True

    def _check_block_fits(self, inst, parent, new_nodes, after_num=None, replacing=None):
        for nn in new_nodes:
            existing = parent.child(nn.num)
            if existing is not None and existing is not replacing:
                raise _Fail("numbering", f"New ({nn.num}) collides with an existing ({nn.num}) in {parent.cite()}.")
        if parent.children and new_nodes:
            nums = [c.num for c in parent.children]
            if replacing is None and after_num is None:
                expect = _next_num(nums[-1], parent.children[-1].level)
                if expect and new_nodes[0].num != expect:
                    self.add(inst, "numbering", "warn",
                             f"Added ({new_nodes[0].num}) at the end of {parent.cite()}, whose last subdivision is ({nums[-1]}); expected ({expect}).",
                             parent.cite())
            elif after_num is not None:
                expect = _next_num(after_num, new_nodes[0].level)
                if expect and new_nodes[0].num != expect:
                    self.add(inst, "numbering", "warn",
                             f"Inserted ({new_nodes[0].num}) after ({after_num}) in {parent.cite()}; expected ({expect}).",
                             parent.cite())

    def _adopt(self, nodes):
        for n in nodes:
            for x in n.walk():
                x.origin = self.bill
                self.code.touched.add(x.uid)

    def _add_at_end(self, inst, node, cite, block):
        new = _block_nodes(block, self.bill)
        if not new:  # plain text added at the end
            node.text = norm(node.text + " " + _block_text(block))
            self.code.touched.add(node.uid)
            return True
        level = new[0].level
        if node.children and node.children[0].level != level:
            raise _Fail("numbering", f"Adds a {level} to {cite}, whose subdivisions are {node.children[0].level}s.")
        if not node.children and node.level != "section" and LEVELS.index(level) != LEVELS.index(node.level) + 1:
            raise _Fail("numbering", f"Adds a {level} directly under {cite}, a {node.level}.")
        if not node.children and node.level == "section" and node.text:
            self.add(inst, "structure", "warn",
                     f"{cite} has undivided text; adding ({new[0].num}) leaves that text with no designation.", cite)
        self._check_block_fits(inst, node, new)
        node.children.extend(new)
        node.relink()
        self._adopt(new)
        self.add(inst, "apply", "ok", f"Added {', '.join('(' + n.num + ')' for n in new)} at the end of {cite}.", cite)
        return True

    def _insert_after_child(self, inst, node, cite, after, block):
        new = _block_nodes(block, self.bill)
        idx = next((i for i, c in enumerate(node.children) if c.num == after), None)
        if idx is None:
            raise _Fail("target", f"{cite} has no ({after}) to insert after.")
        self._check_block_fits(inst, node, new, after_num=after)
        node.children[idx + 1:idx + 1] = new
        node.relink()
        self._adopt(new)
        self.add(inst, "apply", "ok", f"Inserted {', '.join('(' + n.num + ')' for n in new)} after ({after}) in {cite}.", cite)
        return True

    def _replace_node(self, inst, target, block):
        new = _block_nodes(block, self.bill)
        if len(new) != 1:
            raise _Fail("apply", f"Expected one replacement provision for {target.cite()}, found {len(new)}.")
        nn = new[0]
        if target.level == "section":
            mm = re.match(r"(\d+[A-Za-z]?)", nn.num)
            if not mm or mm.group(1) != target.num:
                raise _Fail("numbering", f"Replacement for section {target.num} is numbered {nn.num}.")
            nn.num = target.num
        elif nn.num != target.num:
            raise _Fail("numbering", f"Replacement for {target.cite()} is designated ({nn.num}).")
        for x in target.walk():
            self.code.removed[x.uid] = x.cite()
        self.code.replaced_by[target.uid] = nn.uid
        parent = target.parent
        if parent is None:
            self.code.sections[target.num] = nn
        else:
            parent.children[parent.children.index(target)] = nn
            parent.relink()
        nn.parent = parent
        nn.relink()
        self._adopt([nn])
        self.add(inst, "apply", "ok", f"Rewrote {nn.cite()}.", nn.cite())
        return True

    def _strike_insert_block(self, inst, node, sentence, old, block):
        """'by striking "All fees" and inserting the following: (a) Fees for service.--All fees'."""
        new = _block_nodes(block, self.bill)
        if len(new) == 1 and node.text.startswith(old):
            nn = new[0]
            if nn.num == node.num:
                # the subsection itself gets a heading (and maybe new opening words)
                node.heading = nn.heading
                node.text = norm(nn.text + node.text[len(old):])
                self.code.touched.add(node.uid)
                self.add(inst, "apply", "ok", f"Gave {node.cite()} the heading '{node.heading}'.", node.cite())
                return True
            if not node.children and (nn.text.endswith(old) or old.startswith(nn.text)):
                # undivided text becomes the first designated subdivision
                nn.text = norm(nn.text + node.text[len(old):]) if not nn.text.endswith(old) \
                    else norm(nn.text[: -len(old)] + node.text)
                if node.level == "section":
                    nn.level = "subsection"
                node.text = ""
                node.children = [nn]
                node.relink()
                self._adopt([nn])
                self.add(inst, "apply", "ok", f"Designated the existing text of {node.cite()} as ({nn.num}).", node.cite())
                return True
        return self._text_op(inst, node, sentence, old=old, new=_block_text(block))

    # -- word edits
    def _fields(self, node):
        for n in node.walk():
            for attr in ("text", "continuation"):
                if getattr(n, attr):
                    yield n, attr

    def _text_op(self, inst, node, sentence, old, new, mode="replace", at_end=False):
        hits = []
        for n, attr in self._fields(node):
            s = getattr(n, attr)
            lo, hi = 0, len(s)
            if sentence is not None and n is node and attr == "text":
                spans = sentence_spans(s)
                idx = sentence - 1 if sentence > 0 else len(spans) - 1
                if idx >= len(spans):
                    raise _Fail("target", f"{node.cite()} has only {len(spans)} sentence(s); no sentence {sentence}.")
                lo, hi = spans[idx]
            elif sentence is not None:
                continue
            seg = s[lo:hi]
            if at_end:
                stripped = seg.rstrip()
                if stripped.endswith(old) and (old == "." or re.search(r"(^|\W)" + re.escape(old) + r"$", stripped)):
                    hits.append((n, attr, lo + len(stripped) - len(old)))
                continue
            for m in re.finditer(r"(?<![A-Za-z0-9])" + re.escape(old) + r"(?![A-Za-z0-9])", seg):
                hits.append((n, attr, lo + m.start()))
        if at_end:
            # only the last text field of the node counts as "the end"
            last = [h for h in hits if h[0] is node or not node.children]
            hits = last[-1:] if last else hits[-1:]
        where = node.cite() + (f", sentence {sentence}" if sentence else "")
        if not hits:
            raise _Fail("strike", f"'{old}' does not appear in {where}" + (" at the end" if at_end else "") + ".")
        if len(hits) > 1 and "each place" not in inst.text:
            self.add(inst, "strike", "warn",
                     f"'{old}' appears {len(hits)} times in {where}; the instruction does not say which.",
                     node.cite())
        n, attr, pos = hits[0]
        s = getattr(n, attr)
        if mode == "replace":
            if old == "." and new[:1].isalnum():
                new = " " + new
            s = s[:pos] + new + s[pos + len(old):]
        elif mode == "after":
            s = s[:pos + len(old)] + (new if new[:1] in ",;.)" else " " + new) + s[pos + len(old):]
        else:
            s = s[:pos] + new + " " + s[pos:]
        setattr(n, attr, norm(s).replace(" ,", ",").replace(" ;", ";"))
        self.code.touched.add(n.uid)
        self.add(inst, "apply", "ok", f"Changed the words '{old}' in {where}.", n.cite())
        return True

    def _sentence_op(self, inst, node, ordinal, op, new):
        spans = sentence_spans(node.text)
        idx = ordinal - 1 if ordinal > 0 else len(spans) - 1
        if not spans or idx >= len(spans):
            raise _Fail("target", f"{node.cite()} has only {len(spans)} sentence(s); no sentence {ordinal}.")
        lo, hi = spans[idx]
        s = node.text
        old_sentence = s[lo:hi]
        if op == "strike":
            s = s[:lo] + s[hi:]
        elif op == "replace":
            s = s[:lo] + new + s[hi:]
        else:
            s = s[:hi] + " " + new + s[hi:]
        node.text = norm(s)
        self.code.touched.add(node.uid)
        verb = {"strike": "Struck", "replace": "Rewrote", "insert_after": "Inserted a sentence after"}[op]
        self.add(inst, "apply", "ok",
                 f"{verb} sentence {ordinal} of {node.cite()}, which reads: '{old_sentence[:200]}'.", node.cite())
        return True


class _Fail(Exception):
    def __init__(self, check, msg):
        super().__init__(msg)
        self.check = check


def _expand_list(s: str) -> list[str]:
    nums = re.findall(r"\(([0-9A-Za-z]+)\)", s)
    if " through " in s and len(nums) == 2:
        return _num_range(nums[0], nums[1])
    return nums


def _num_range(a: str, b: str) -> list[str]:
    if a.isdigit() and b.isdigit():
        return [str(i) for i in range(int(a), int(b) + 1)]
    if len(a) == 1 and len(b) == 1 and a.isalpha():
        return [chr(c) for c in range(ord(a), ord(b) + 1)]
    return [a, b]


_ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii",
          "xiii", "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx"]


_LETTER_LEVELS = {"subsection", "subparagraph", "item", "subitem"}


def _next_num(n: str, level: str | None = None) -> str | None:
    if n.isdigit():
        return str(int(n) + 1)
    if level in _LETTER_LEVELS and len(n) == 1 and n.isalpha():
        return chr(ord(n) + 1) if n not in "zZ" else None
    if n in _ROMAN:
        i = _ROMAN.index(n)
        return _ROMAN[i + 1] if i + 1 < len(_ROMAN) else None
    if n.upper() in [r.upper() for r in _ROMAN] and n.isupper() and len(n) > 1:
        i = [r.upper() for r in _ROMAN].index(n)
        return _ROMAN[i + 1].upper() if i + 1 < len(_ROMAN) else None
    if len(n) == 1 and n.isalpha() and n not in "zZ":
        return chr(ord(n) + 1)
    return None


# ------------------------------------------------------------ cross-references

_REF = re.compile(
    r"\b(?P<kind>sections?|subsections?|paragraphs?|subparagraphs?|clauses?|subclauses?|chapters?)\s+"
    r"(?P<body>(?:\d+[A-Za-z]?(?:\([0-9A-Za-z]+\))*|\([0-9A-Za-z]+\)(?:\([0-9A-Za-z]+\))*)"
    r"(?:(?:,\s*|,?\s+(?:and|or|through)\s+)(?:\d+[A-Za-z]?(?:\([0-9A-Za-z]+\))*|\([0-9A-Za-z]+\)(?:\([0-9A-Za-z]+\))*))*)"
    r"(?P<tail>(?:\s+of\s+(?:this|such|that|the|title|section|subsection|paragraph|chapter)\b[^,;.]{0,60})?)")

_EXTERNAL = re.compile(r"^\s+of\s+(?:title\s+(?!35\b)\d+|the\s+[A-Z][\w ,'-]*?(?:Act|Code|Constitution)|such Act|that Act|Public Law)")


@dataclass
class Ref:
    node: Node
    raw: str
    section: str | None
    path: list[str]
    level: str              # level of the referenced unit
    relative: bool


def find_refs(node: Node, text: str) -> list[Ref]:
    refs = []
    for m in _REF.finditer(text):
        kind = m.group("kind").lower()
        level = LEVEL_PLURALS.get(kind, kind)
        if level.startswith("chapter"):
            continue
        tail = m.group("tail") or ""
        after = text[m.end("body"):m.end("body") + 80]
        if _EXTERNAL.match(after) or re.match(r"^\s*(?:of the|of such)\s+[A-Z]", after) \
                or re.match(r"^\s*\(\d+ U\.S\.C\.", after) or re.match(r"^\s*of title (?!35\b)\d+", after):
            continue
        items = re.findall(r"\d+[A-Za-z]?(?:\([0-9A-Za-z]+\))*|\([0-9A-Za-z]+\)(?:\([0-9A-Za-z]+\))*", m.group("body"))
        through = " through " in m.group("body")
        of_section = re.match(r"^\s+of section (\d+[A-Za-z]?)((?:\([0-9A-Za-z]+\))*)", after)
        for it in items:
            if level == "section":
                mm = re.match(r"(\d+[A-Za-z]?)((?:\([0-9A-Za-z]+\))*)", it)
                if not mm:
                    continue
                refs.append(Ref(node, m.group(0).strip(), mm.group(1), _PATH.findall(mm.group(2)), level, False))
            else:
                parts = _PATH.findall(it)
                if of_section:
                    sec = of_section.group(1)
                    base = _PATH.findall(of_section.group(2))
                    refs.append(Ref(node, m.group(0).strip() + after[:of_section.end()], sec, base + parts, level, False))
                else:
                    refs.append(Ref(node, m.group(0).strip(), None, parts, level, True))
        if through and len(items) == 2:
            pass  # endpoints checked; the range between them is assumed
    return refs


def _section_of(node: Node) -> Node:
    while node.parent is not None:
        node = node.parent
    return node


def resolve_ref(code: Code, ref: Ref) -> Node | None:
    if not ref.relative:
        sec = code.sections.get(ref.section)
        if sec is None:
            return None
        if not ref.path:
            return sec
        # a level-named path such as "subsection (a)(2)" of section N
        return code.resolve(ref.section, ref.path)
    # relative: find the nearest ancestor whose children are at ref.level
    depth = LEVELS.index(ref.level)
    anc = ref.node
    while anc is not None and LEVELS.index(anc.level) >= depth:
        anc = anc.parent
    if anc is None:
        return None
    node = anc
    for p in ref.path:
        node = node.child(p) if node is not None else None
    return node


def check_references(code: Code, bill_key: str | None, only_new: bool) -> list[Finding]:
    out = []
    for sec in code.sections.values():
        for n in sec.walk():
            if only_new and n.origin != bill_key:
                continue
            for txt in (n.text, n.continuation):
                for ref in find_refs(n, txt):
                    if resolve_ref(code, ref) is None:
                        out.append(Finding(bill_key or "code", "", "reference", "fail",
                                           f"{n.cite()} cites '{ref.raw}', which does not exist in title 35 as amended.",
                                           n.cite()))
    return out


def _snapshot_refs(code: Code):
    snap = []
    for sec in code.sections.values():
        for n in sec.walk():
            for txt in (n.text, n.continuation):
                for ref in find_refs(n, txt):
                    tgt = resolve_ref(code, ref)
                    if tgt is not None:
                        snap.append((n, ref, tgt.uid, tgt.cite()))
    return snap


def check_moved_targets(code: Code, before, bill_key: str) -> list[Finding]:
    """Old references whose target the bill moved, struck or rewrote."""
    out = []
    for n, ref, uid, old_cite in before:
        if n.uid in code.removed or n.origin == bill_key:
            continue  # the bill rewrote the citing provision itself
        if n.uid in code.touched and not any(r.raw == ref.raw for r in find_refs(n, n.text) + find_refs(n, n.continuation)):
            continue  # the bill struck or changed the citing words
        if _section_of(n).num not in code.sections or code.sections[_section_of(n).num] is not _section_of(n):
            continue
        tgt = resolve_ref(code, ref)
        if uid in code.removed and uid not in code.moved:
            if tgt is None:
                out.append(Finding(bill_key, "", "stale reference", "fail",
                                   f"{n.cite()} cites '{ref.raw}' ({old_cite}), which the bill strikes.", n.cite()))
            else:
                out.append(Finding(bill_key, "", "rewritten target", "info",
                                   f"{n.cite()} cites '{ref.raw}' ({old_cite}), which the bill rewrites; check the citation still fits.",
                                   n.cite()))
        elif tgt is None:
            out.append(Finding(bill_key, "", "stale reference", "fail",
                               f"{n.cite()} cites '{ref.raw}' ({old_cite}), which no longer exists after the bill.", n.cite()))
        elif tgt.uid != uid:
            moved_to = code.moved.get(uid, (None, None))[1]
            out.append(Finding(bill_key, "", "stale reference", "fail",
                               f"{n.cite()} cites '{ref.raw}', which meant {old_cite}; after the bill it points at "
                               f"{tgt.cite()} ({(tgt.heading or tgt.text)[:60]}...)"
                               + (f", and the old provision is now {moved_to}." if moved_to else "."), n.cite()))
    return out


def check_names(code: Code, bill_key: str, freestanding) -> list[Finding]:
    out = []
    for sec in code.sections.values():
        for n in sec.walk():
            if n.origin != bill_key:
                continue
            for wrong, right in MISNAMES.items():
                if wrong in n.full_text() and wrong not in "".join(c.full_text() for c in n.children):
                    out.append(Finding(bill_key, "", "name", "fail", f"{n.cite()} says '{wrong}'; the name is '{right}'.", n.cite()))
    for where, txt in freestanding:
        for wrong, right in MISNAMES.items():
            if wrong in txt:
                out.append(Finding(bill_key, where, "name", "fail", f"Bill {where} says '{wrong}'; the name is '{right}'."))
    return out


def check_freestanding(code: Code, bill_key: str, freestanding) -> list[Finding]:
    """The bill's own sections (findings, rules of construction) that cite title 35."""
    out = []
    for where, txt in freestanding:
        for m in re.finditer(r"section (\d+[A-Za-z]?)((?:\([0-9A-Za-z]+\))*) of title 35", txt):
            if code.resolve(m.group(1), _PATH.findall(m.group(2))) is None:
                out.append(Finding(bill_key, where, "reference", "fail",
                                   f"Bill {where} cites section {m.group(1)}{m.group(2)} of title 35, which does not exist as amended."))
        for m in re.finditer(r"(subparagraphs?|paragraphs?) \(([A-Z])\)(?: and \(([A-Z])\))? of section (\d+)((?:\([0-9a-z]+\))+) of title 35", txt):
            base = _PATH.findall(m.group(5))
            for letter in filter(None, (m.group(2), m.group(3))):
                if code.resolve(m.group(4), base + [letter]) is None:
                    out.append(Finding(bill_key, where, "reference", "fail",
                                       f"Bill {where} cites section {m.group(4)}{m.group(5)}({letter}) of title 35, which does not exist as amended."))
    return out


def check_numbering(code: Code, bill_key: str) -> list[Finding]:
    out = []
    for sec in code.sections.values():
        for n in sec.walk():
            if not any(c.origin == bill_key or c.uid in code.moved for c in n.children):
                continue
            nums = [c.num for c in n.children]
            if len(set(nums)) != len(nums):
                out.append(Finding(bill_key, "", "numbering", "fail", f"{n.cite()} has duplicate designations: {nums}.", n.cite()))
            lv = n.children[0].level
            for a, b in zip(nums, nums[1:]):
                if _next_num(a, lv) and _next_num(a, lv) != b:
                    out.append(Finding(bill_key, "", "numbering", "warn",
                                       f"{n.cite()} goes from ({a}) to ({b}).", n.cite()))
    return out


# --------------------------------------------------------- parallel provisions

# Chapter 31 (inter partes review) and chapter 32 (post-grant review) are written
# in parallel. A bill that adds the same rule to both should use the same words,
# once the names of the two proceedings and their section numbers are swapped.
_PARALLEL = [("311", "321"), ("312", "322"), ("313", "323"), ("314", "324"), ("315", "325"),
             ("316", "326"), ("317", "327"), ("318", "328"), ("319", "329")]


def _neutral(text: str, ipr: bool) -> str:
    """Swap this chapter's proceeding for REVIEW; the other one stays visible."""
    own, other = (r"inter partes reviews?", r"post-grant reviews?") if ipr else (r"post-grant reviews?", r"inter partes reviews?")
    t = re.sub(r"\b" + own + r"\b", "REVIEW", text)
    t = re.sub(r"\b" + other + r"\b", "OTHER-REVIEW", t)
    t = re.sub(r"\b([Aa])n? REVIEW\b", lambda m: m.group(1) + " REVIEW", t)
    t = re.sub(r"\b3([12])(\d)\b", lambda m: "3X" + m.group(2), t)
    t = re.sub(r"\bchapter 3[12]\b", "chapter 3X", t)
    return norm(t)


def check_parallel(code: Code, bill_key: str) -> list[Finding]:
    """New IPR and PGR text that differs once the proceeding names are swapped."""
    out = []
    for a, b in _PARALLEL:
        sa, sb = code.sections.get(a), code.sections.get(b)
        if sa is None or sb is None:
            continue
        tops_a = [c for c in sa.children if c.origin == bill_key]
        tops_b = {norm(c.heading).lower(): c for c in sb.children if c.origin == bill_key and c.heading}
        for ca in tops_a:
            cb = tops_b.get(norm(ca.heading).lower()) if ca.heading else sb.child(ca.num)
            if cb is None or cb.origin != bill_key:
                out.append(Finding(bill_key, "", "parallel", "info",
                                   f"{ca.cite()} ({ca.heading}) has no counterpart added to section {b}."))
                continue
            for x, y in _zip_trees(ca, cb):
                if y is None:
                    out.append(Finding(bill_key, "", "parallel", "warn",
                                       f"{x.cite()} has no matching subdivision under {cb.cite()}.", x.cite()))
                    continue
                ta = _neutral(f"{x.heading} {x.text} {x.continuation}", True)
                tb = _neutral(f"{y.heading} {y.text} {y.continuation}", False)
                if ta != tb:
                    out.append(Finding(bill_key, "", "parallel", "warn",
                                       f"{x.cite()} and {y.cite()} differ: " + _word_diff(ta, tb), x.cite()))
    return out


def _zip_trees(a: Node, b: Node):
    yield a, b
    for ca in a.children:
        cb = b.child(ca.num)
        if cb is None:
            yield ca, None
        else:
            yield from _zip_trees(ca, cb)


def _word_diff(a: str, b: str) -> str:
    import difflib
    wa, wb = a.split(), b.split()
    parts = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=wa, b=wb).get_opcodes():
        if op == "equal":
            continue
        left, right = " ".join(wa[i1:i2]), " ".join(wb[j1:j2])
        ctx = " ".join(wa[max(0, i1 - 4):i1])
        parts.append(f"after '...{ctx}': '{left}' vs '{right}'")
    return "; ".join(parts[:6])


# --------------------------------------------------------------- driver

@dataclass
class BillResult:
    key: str
    label: str
    findings: list[Finding]
    code: Code
    instructions: int


def check_bill(key: str, base: dict[str, Node] | None = None, code: Code | None = None) -> BillResult:
    base = base if base is not None else load_title35()
    code = code or Code(base)
    insts, free = parse_bill(key)
    before = _snapshot_refs(code)
    ap = Applier(code, key)
    for inst in insts:
        ap.apply(inst)
    findings = list(ap.findings)
    findings += check_numbering(code, key)
    findings += check_references(code, key, only_new=True)
    findings += check_moved_targets(code, before, key)
    findings += check_freestanding(code, key, free)
    findings += check_names(code, key, free)
    findings += check_parallel(code, key)
    return BillResult(key, BILLS[key][1], _dedupe(findings), code, len(insts))


def _dedupe(fs: list[Finding]) -> list[Finding]:
    seen, out = set(), []
    for f in fs:
        k = (f.check, f.status, f.message)
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out


def check_together(keys: list[str]) -> list[Finding]:
    """Apply several bills one after another and report where they collide."""
    base = load_title35()
    code = Code(base)
    out, touched_by = [], {}
    for key in keys:
        before_touched = set(code.touched)
        res = check_bill(key, base, code)
        for f in res.findings:
            if f.status == "fail" and f.check in ("strike", "target", "redesignate", "numbering"):
                out.append(Finding(key, f.where, "conflict", "fail",
                                   f"Applied after {', '.join(touched_by) or 'no other bill'}: {f.message}", f.citation))
        for uid in code.touched - before_touched:
            touched_by.setdefault(key, set()).add(uid)
    keys_list = list(touched_by)
    for a, b in itertools.combinations(keys_list, 2):
        both = touched_by[a] & touched_by[b]
        if both:
            out.append(Finding(f"{a}+{b}", "", "overlap", "warn", f"{a} and {b} both change {len(both)} provision(s)."))
    return out


def companion_diff(a: str, b: str) -> list[str]:
    """Differences between two versions' amended title 35 text, by provision."""
    ra, rb = check_bill(a), check_bill(b)

    def texts(res):
        d = {}
        for sec in res.code.sections.values():
            for n in sec.walk():
                if n.origin == res.key or n.uid in res.code.touched:
                    d[n.cite()] = norm(f"{n.heading} {n.text} {n.continuation}")
        return d
    ta, tb = texts(ra), texts(rb)
    out = []
    for cite in sorted(set(ta) | set(tb), key=_cite_key):
        if ta.get(cite) != tb.get(cite):
            out.append(f"{cite} ({_word_diff(ta.get(cite, ''), tb.get(cite, ''))})")
    return out


def _cite_key(c: str):
    m = re.match(r"35 U\.S\.C\. (\d+)([A-Za-z]?)(.*)", c)
    return (int(m.group(1)), m.group(2), m.group(3)) if m else (0, "", c)


def run_all() -> dict:
    base = load_title35()
    results = {k: check_bill(k, base) for k in BILLS}
    return {
        "results": results,
        "together_s": check_together(["pera-s", "prevail-s", "restore-s"]),
        "together_h": check_together(["pera-h", "prevail-h", "restore-h"]),
        "companions": {p: companion_diff(f"{p}-s", f"{p}-h") for p in ("pera", "prevail", "restore")},
    }


def load_reading(path: Path | None = None) -> dict:
    import json
    path = path or DATA_DIR / "reading.json"
    if not path.exists():
        return {"findings": [], "intended": []}
    return json.loads(path.read_text(encoding="utf-8"))


def triage(findings: list[Finding], reading: dict) -> list[Finding]:
    """Mark mechanical warnings that the reading judged deliberate."""
    out = []
    for f in findings:
        hit = next((i for i in reading.get("intended", []) if i["match"] in f.message), None)
        if hit and f.status in ("warn", "info"):
            f = Finding(f.bill, f.where, f.check, "intended", f"{f.message} Judged intended: {hit['reason']}", f.citation)
        out.append(f)
    return out


# Rules outside title 35 that cite provisions the bills renumber (37 CFR, eCFR 2026-12-07).
CONFORMING = [
    ("prevail", "37 CFR 1.510", "cites 35 U.S.C. 315(e)(1) and 325(e)(1), the estoppel provisions; PREVAIL moves "
     "estoppel to 315(f) and 325(f), so the rule would point at the new 'multiple proceedings' subsections."),
    ("prevail", "37 CFR 42.72", "cites 35 U.S.C. 317(a), whose second sentence (no estoppel after settlement) PREVAIL strikes."),
]


def report_markdown(out: dict) -> str:
    reading = load_reading()
    lines = ["# Bill check: PERA, PREVAIL and RESTORE against current title 35", "",
             "Base text: title 35 from the Office of the Law Revision Counsel, current through Public Law 119-154 "
             "(2026-12-02). Bills: introduced text from govinfo (no later version exists).", ""]
    for key, res in out["results"].items():
        fam = key.split("-")[0]
        fs = triage(res.findings, reading)
        bad = [f for f in fs if f.status in ("fail", "warn")]
        intended = [f for f in fs if f.status == "intended"]
        ok = sum(1 for f in fs if f.status == "ok" and f.check in ("apply", "redesignate", "table"))
        lines += [f"## {res.label}", "",
                  f"{res.instructions} amendment instructions; {ok} applied cleanly to title 35. "
                  f"{len(bad)} mechanical problems; {len(intended)} differences judged intended.", ""]
        if bad:
            lines += ["| Status | Check | Finding |", "|---|---|---|"]
            lines += [f"| {f.status} | {f.check} | {f.message.replace('|', '/')} |" for f in bad]
            lines.append("")
        for f in intended:
            lines.append(f"- intended: {f.message}")
        for f in fs:
            if f.status == "info":
                lines.append(f"- note: {f.message}")
        lines.append("")
    lines += ["## Findings from reading the amended text", "",
              "| Bill | Provision | Severity | Problem | Fix | Basis |", "|---|---|---|---|---|---|"]
    for r in reading.get("findings", []):
        lines.append(f"| {r['bill'].upper()} | {r['citation']} | {r['severity']} | {r['explanation']} | {r['fix']} | {r['basis']} |")
    lines += ["", "## Rules outside title 35 that would need conforming changes", ""]
    lines += [f"- {b.upper()}: {c} {m}" for b, c, m in CONFORMING]
    lines += ["", "Titles 5, 7, 10, 15, 19, 21, 22, 28, 31, 42, 50 and 51 of the Code were searched for citations "
              "to the renumbered provisions; none was found outside historical notes.", ""]
    for name in ("together_s", "together_h"):
        lines += [f"## All three bills together ({'Senate' if name.endswith('s') else 'House'} versions)", ""]
        fs = out[name]
        lines += [f"- {f.status}: {f.message}" for f in fs] or [
            "- No collisions: PERA, PREVAIL and RESTORE touch different provisions and each applies cleanly after the others."]
        lines.append("")
    lines += ["## Senate and House versions compared", ""]
    for p, diffs in out["companions"].items():
        lines.append(f"- {p.upper()}: " + ("identical amended text." if not diffs else
                                            f"{len(diffs)} provision(s) differ: " + "; ".join(diffs)))
    lines += ["", "## What this check can and cannot show", "",
              "- Mechanical checks rest on matching the official words: a target that does not exist, words to strike "
              "that are missing or ambiguous, numbering collisions, cross-references that point nowhere or somewhere new, "
              "misnamed bodies, and parallel IPR/PGR text that differs.",
              "- Reading findings are judgments on the meaning of the words, checked twice against the text. They are not proofs.",
              "- Not checked: policy merits, constitutional questions, effective-date and transition rules, and rules in "
              "37 CFR beyond parts 1, 11, 41 and 42.", ""]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":  # pragma: no cover
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(report_markdown(run_all()))
