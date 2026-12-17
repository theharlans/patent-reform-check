"""AIA check: what the America Invents Act (Pub. L. 112-29, 2011) left behind.

The AIA is already in title 35, so there is nothing to apply. This checks the
law as it stands:

  1. title 35 cross-references (stale targets, wrong unit names)
  2. pre-AIA words still in title 35
  3. 37 CFR parts 1, 11, 41 and 42 against title 35 and against themselves,
     sorting pre-AIA citations that AIA § 3(n) keeps alive from real errors
  4. reading findings in aia_reading.json (judgment, marked as such)

Run:  python tools/aia_check.py > aia_report.md
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from lxml import etree

sys.path.insert(0, str(Path(__file__).parent))
import bill_check as bc  # noqa: E402

CFR_DIR = bc.DATA_DIR / "cfr"
CFR_PARTS = ["1", "11", "41", "42"]
READING_FILE = bc.DATA_DIR / "aia_reading.json"

# Title 35 units the AIA repealed or replaced that older patents still use
# through AIA § 3(n)(1) (first-inventor-to-file applies only to applications
# with a claim whose effective filing date is on or after March 16, 2013).
TRANSITION = {
    "102(e)": "pre-AIA § 102(e) (prior art by earlier-filed applications); replaced by AIA § 3(b)",
    "102(f)": "pre-AIA § 102(f) (derivation); replaced by AIA § 3(b)",
    "102(g)": "pre-AIA § 102(g) (prior invention, interferences); replaced by AIA § 3(b)",
    "103(c)": "pre-AIA § 103(c) (common-ownership exception for § 102(e), (f) and (g) art); replaced by AIA § 3(c)",
    "104": "pre-AIA § 104 (invention made abroad); repealed by AIA § 3(d)",
    "134(c)": "pre-AIA § 134(c) (third-party appeal in inter partes reexamination); struck by AIA § 7(c)",
    "157": "statutory invention registration; repealed by AIA § 3(e)",
}

# Pre-AIA words, and the places they are meant to stay.
LEFTOVER_TERMS = {
    "Board of Patent Appeals and Interferences": {"35 U.S.C. 6(a)": "AIA's own carry-over rule: old references mean the PTAB"},
    "interference": {},
    "first to invent": {},
    "date of invention": {},
    "inter partes reexamination": {},
    "statutory invention registration": {},
    "Commissioner of Patents": {},   # renamed Director in 1999 (AIPA), not an AIA change
}

_SENT_EXTERNAL = re.compile(r"\bAct\b|U\.S\.C\.|\btitle (?!35\b)\d+\b|Code of Federal Regulations|Public Law")
_SENT_ACT = re.compile(r"\bAct\b|U\.S\.C\.")


@dataclass
class Item:
    area: str        # "title35", "cfr", "terms", "reading"
    citation: str
    check: str       # reference, label, transition, definition, reserved, term, ...
    status: str      # fail, warn, transition, info, ok
    message: str
    source: str = "mechanical"


# ---------------------------------------------------------------- title 35

def _sentence_at(text: str, pos: int) -> str:
    for a, b in bc.sentence_spans(text):
        if a <= pos < b:
            return text[a:b]
    return text


def _inline(node: bc.Node, parts: list[str]) -> bool:
    """True if the missing designations appear as inline '(x)' in the text."""
    if node.children:
        return False
    t = node.full_text()
    return all(f"({p})" in t for p in parts)


def _walk_path(start: bc.Node, path: list[str]):
    node, i = start, 0
    for i, p in enumerate(path):
        nxt = node.child(p)
        if nxt is None:
            return node, path[i:]
        node = nxt
    return node, []


def check_title35_refs(code: bc.Code) -> tuple[list[Item], int]:
    items, skipped, seen = [], 0, set()
    for sec in code.sections.values():
        if sec.heading.startswith("Repealed"):
            continue
        for n in sec.walk():
            for txt in (n.text, n.continuation):
                if not txt:
                    continue
                for ref in bc.find_refs(n, txt):
                    key = (n.cite(), ref.raw, tuple(ref.path), ref.section)
                    if key in seen:
                        continue
                    seen.add(key)
                    pos = txt.find(ref.raw.split(" of ")[0])
                    sentence = _sentence_at(txt, max(pos, 0))
                    item = _judge_ref(code, n, ref, sentence)
                    if item is None:
                        continue
                    if item == "external":
                        skipped += 1
                        continue
                    if (item.citation, item.message) not in {(i.citation, i.message) for i in items}:
                        items.append(item)
    return items, skipped


def _judge_ref(code: bc.Code, n: bc.Node, ref: bc.Ref, sentence: str):
    raw = ref.raw
    root = bc._section_of(n)
    if re.search(r"\bof title (?!35\b)\d+", raw):
        return "external"
    # "subsection 303(a)": a unit word in front of a section number
    m = re.match(r"(subsection|paragraph)s?\s+(\d+[A-Za-z]?)((?:\([0-9A-Za-z]+\))+)", raw)
    if m:
        sec = code.sections.get(m.group(2))
        if sec is not None and code.resolve(m.group(2), bc._PATH.findall(m.group(3))) is not None:
            return Item("title35", n.cite(), "label", "info",
                        f"{n.cite()} says '{m.group(0)}'; the usual form is 'section {m.group(2)}{m.group(3)}'.")
    if ref.relative:
        sub = re.search(r"\bof subsection \(([0-9A-Za-z]+)\)", raw)
        this_sec = re.search(r"\bof this section\b", raw)
        if sub:
            start = root.child(sub.group(1))
            if start is None:
                return Item("title35", n.cite(), "reference", "fail",
                            f"{n.cite()} cites '{raw}'; {root.cite()} has no subsection ({sub.group(1)}).")
            target, rest = _walk_path(start, ref.path)
        elif this_sec:
            target, rest = _walk_path(root, ref.path)
        else:
            t = bc.resolve_ref(code, ref)
            if t is not None:
                return None
            anc = n.parent or n
            target, rest = anc, ref.path
            if _inline(anc, rest) or _inline(n, rest):
                return None
            return Item("title35", n.cite(), "reference", "warn",
                        f"{n.cite()} cites '{raw}', which does not resolve from where it sits.")
        if rest:
            if _inline(target, rest):
                return None
            return Item("title35", n.cite(), "reference", "fail",
                        f"{n.cite()} cites '{raw}'; {target.cite()} has no ({')('.join(rest)}).")
        if sub and len(ref.path) == 0:
            return None
        if this_sec and len(ref.path) == 1 and ref.level != target.level and target.level in bc.LEVELS:
            return Item("title35", n.cite(), "label", "warn",
                        f"{n.cite()} calls {target.cite()} a '{ref.level}'; it is a {target.level}.")
        return None
    # absolute: "section N(x)(y)"
    sec = code.sections.get(ref.section)
    if sec is None:
        num = int(re.match(r"\d+", ref.section).group())
        if num > 390 or _SENT_EXTERNAL.search(sentence):
            return "external"
        return Item("title35", n.cite(), "reference", "fail",
                    f"{n.cite()} cites section {ref.section}, which is not in title 35.")
    if sec.heading.startswith("Repealed"):
        return Item("title35", n.cite(), "reference", "fail",
                    f"{n.cite()} cites '{raw}', but section {ref.section} was repealed ({sec.heading.rstrip(']')}).")
    target, rest = _walk_path(sec, ref.path)
    if rest:
        if _SENT_ACT.search(sentence):
            return "external"
        if _inline(target, rest):
            return None
        return Item("title35", n.cite(), "reference", "fail",
                    f"{n.cite()} cites '{raw}'; {target.cite()} has no ({')('.join(rest)}).")
    return None


def check_terms(code: bc.Code) -> list[Item]:
    out = []
    for term, allowed in LEFTOVER_TERMS.items():
        pat = re.compile(r"\b" + re.escape(term) + r"\b", re.I)
        hits = []
        for sec in code.sections.values():
            for n in sec.walk():
                if pat.search(" ".join((n.text, n.continuation))):
                    hits.append(n.cite())
        for h in hits:
            if h in allowed:
                out.append(Item("terms", h, "term", "ok", f"'{term}' in {h}: {allowed[h]}."))
            else:
                note = (" The 1999 AIPA renamed this office the Director; the AIA did not touch it."
                        if term == "Commissioner of Patents" else "")
                out.append(Item("terms", h, "term", "warn", f"'{term}' still appears in {h}.{note}"))
        if not hits:
            out.append(Item("terms", "", "term", "ok", f"'{term}' no longer appears in title 35."))
    return out


# ---------------------------------------------------------------- 37 CFR

@dataclass
class CfrSection:
    num: str
    heading: str
    paras: list[str]          # P texts
    top: set[str]             # top-level paragraph letters
    reserved: bool


def _top_letters(paras: list[str]) -> set[str]:
    """Top-level paragraph letters. Letters may skip (removed paragraphs), but
    (i), (v) and (x) count only right after (h), (u) and (w), since otherwise
    they are roman-numeral subparagraphs. '(c)-(d) [Reserved]' adds the range."""
    out, last = set(), None
    for p in paras:
        m = re.match(r"\(([a-z]{1,2})\)(?:\s*[-–]\s*\(([a-z])\))?", p)
        if not m:
            continue
        x, end = m.group(1), m.group(2)
        if len(x) == 2:
            if x[0] == x[1] and (last == "z" or (last and len(last) == 2)):
                out.add(x)
                last = x
            continue
        if last is not None and len(last) == 2:
            continue
        if last is None:
            ok = x == "a"
        elif x in "ivx":
            ok = ord(x) == ord(last) + 1
        else:
            ok = x > last
        if ok:
            out.add(x)
            last = x
            if end and end > x:
                for c in range(ord(x) + 1, ord(end) + 1):
                    out.add(chr(c))
                last = end
    return out


def load_cfr(parts=CFR_PARTS) -> dict[str, CfrSection]:
    out = {}
    for part in parts:
        root = etree.parse(str(CFR_DIR / f"37cfr-{part}.xml")).getroot()
        for d in root.iter("DIV8"):
            num = d.get("N") or ""
            head = bc.norm("".join(d.findtext("HEAD") or ""))
            paras = [bc.norm("".join(p.itertext())) for p in d.iter("P", "FP", "TD")]
            out[num] = CfrSection(num, head, paras, _top_letters(paras),
                                  "[Reserved]" in head or (not paras and "Reserved" in head))
    return out


_USC_LIST = re.compile(
    r"35 U\.S\.C\.\s+((?:\d+[A-Za-z]?(?!\s*U\.S\.C)(?:\([0-9A-Za-z]+\))*(?:\s*[-–]\s*\d+[A-Za-z]?)?"
    r"(?:,\s*|,?\s+(?:and|or)\s+)?)+)")
_CFR_LIST = re.compile(
    r"§§?\s*((?:\d+\.\d+[a-z]?(?:\([0-9A-Za-z]+\))*(?:,\s*|,?\s+(?:and|or|to|through)\s+)?)+)")
_ONE = re.compile(r"(\d+[A-Za-z]?)((?:\([0-9A-Za-z]+\))*)")


def _usc_status(code: bc.Code, sec: str, path: list[str]):
    """None if fine, else (status, why)."""
    s = code.sections.get(sec)
    key_full = sec + "".join(f"({p})" for p in path)
    key_one = sec + (f"({path[0]})" if path else "")
    for k in (key_full, key_one, sec):
        if k in TRANSITION:
            if s is None or s.heading.startswith("Repealed") or code.resolve(sec, path) is None:
                return "transition", TRANSITION[k]
    if s is None:
        return "fail", f"35 U.S.C. {sec} is not in title 35"
    if s.heading.startswith("Repealed"):
        return "fail", f"35 U.S.C. {sec} was repealed"
    target, rest = _walk_path(s, path)
    if rest and not _inline(target, rest):
        return "fail", f"{target.cite()} has no ({')('.join(rest)})"
    return None


def check_cfr(code: bc.Code, cfr: dict[str, CfrSection]) -> list[Item]:
    out, seen = [], set()
    loaded = {p for p in CFR_PARTS}
    for s in cfr.values():
        for i, para in enumerate(s.paras):
            lead = re.match(r"\(([a-z]{1,2})\)", para)
            where = f"37 CFR {s.num}" + (f"({lead.group(1)})" if lead and lead.group(1) in s.top else "")
            # title 35 citations
            for m in _USC_LIST.finditer(para):
                for one in re.finditer(r"(\d+[A-Za-z]?)((?:\([0-9A-Za-z]+\))*)", m.group(1)):
                    sec, path = one.group(1), bc._PATH.findall(one.group(2))
                    key = (where, "usc", sec, tuple(path))
                    if key in seen:
                        continue
                    seen.add(key)
                    res = _usc_status(code, sec, path)
                    if res:
                        status, why = res
                        msg = f"{where} cites 35 U.S.C. {one.group(0)}: {why}."
                        if status == "transition":
                            msg += " AIA § 3(n) keeps it for older applications and patents, so the rule can still apply; it should say so."
                        out.append(Item("cfr", where, "usc-reference", status, msg))
            # rule-to-rule citations
            for m in _CFR_LIST.finditer(para):
                body = m.group(1)
                ranges = re.findall(r"(\d+\.\d+[a-z]?)\s+(?:to|through)\s+(\d+\.\d+[a-z]?)", body)
                for one in re.finditer(r"(\d+)\.(\d+[a-z]?)((?:\([0-9A-Za-z]+\))*)", body):
                    part, num = one.group(1), f"{one.group(1)}.{one.group(2)}"
                    path = bc._PATH.findall(one.group(3))
                    if part not in loaded:
                        continue
                    key = (where, "cfr", num, tuple(path[:1]))
                    if key in seen:
                        continue
                    seen.add(key)
                    tgt = cfr.get(num)
                    is_end = any(num == b for _, b in ranges)
                    if tgt is None:
                        out.append(Item("cfr", where, "cfr-reference", "fail",
                                        f"{where} cites § {one.group(0)}; § {num} is not in 37 CFR part {part}."))
                    elif tgt.reserved:
                        out.append(Item("cfr", where, "reserved", "warn" if is_end else "fail",
                                        f"{where} cites § {num}{' as a range end' if is_end else ''}; § {num} is reserved."))
                    elif path and path[0].isalpha() and path[0].islower() and tgt.top and path[0] not in tgt.top:
                        out.append(Item("cfr", where, "cfr-reference", "fail",
                                        f"{where} cites § {one.group(0)}; § {num} has no paragraph ({path[0]})."))
            # "paragraph (x) of this section"
            for m in re.finditer(r"paragraphs? \(([a-z]{1,2})\)(?:\([0-9A-Za-z]+\))* of this section", para):
                x = m.group(1)
                if s.top and x not in s.top:
                    key = (where, "self", x)
                    if key not in seen:
                        seen.add(key)
                        out.append(Item("cfr", where, "cfr-reference", "fail",
                                        f"{where} cites paragraph ({x}) of this section; § {s.num} has no paragraph ({x})."))
        # duplicate definitions
        if "efinition" in s.heading:
            terms: dict[str, int] = {}
            text = " ".join(s.paras)
            for a, b in bc.sentence_spans(text):
                mm = re.match(r"\s*(?:\(\w+\)\s*)?([A-Z][\w'-]*(?: [\w'-]+){0,4}?) (?:means|is)\b", text[a:b])
                if mm:
                    terms[mm.group(1)] = terms.get(mm.group(1), 0) + 1
            for t, k in terms.items():
                if k > 1:
                    out.append(Item("cfr", f"37 CFR {s.num}", "definition", "warn",
                                    f"37 CFR {s.num} defines '{t}' {k} times."))
    return out


# ---------------------------------------------------------------- driver

def load_reading(path: Path | None = None) -> list[dict]:
    path = path or READING_FILE
    return json.loads(path.read_text(encoding="utf-8"))["findings"] if path.exists() else []


def run_all() -> dict:
    code = bc.Code(bc.load_title35())
    refs, skipped = check_title35_refs(code)
    cfr = load_cfr()
    return {
        "title35": refs,
        "external_skipped": skipped,
        "terms": check_terms(code),
        "cfr": check_cfr(code, cfr),
        "cfr_sections": len(cfr),
        "title35_sections": sum(1 for s in code.sections.values() if not s.heading.startswith("Repealed")),
        "reading": load_reading(),
    }


def _table(items: list[Item]) -> list[str]:
    rows = ["| Where | Check | Status | Finding |", "|---|---|---|---|"]
    for it in sorted(items, key=lambda i: (bc._cite_key(i.citation) if i.citation.startswith("35") else (9, i.citation))):
        rows.append(f"| {it.citation} | {it.check} | {it.status} | {it.message.replace('|', '/')} |")
    return rows


def report_markdown(out: dict) -> str:
    L = ["# AIA check: what the America Invents Act left behind", ""]
    L.append(f"Title 35 sections checked: {out['title35_sections']}. 37 CFR sections checked "
             f"(parts {', '.join(CFR_PARTS)}): {out['cfr_sections']}. Citations into other titles or Acts "
             f"not checked: {out['external_skipped']}.")
    L += ["", "## 1. Title 35 cross-references", ""]
    t35 = [i for i in out["title35"] if i.status != "ok"]
    L += _table(t35) if t35 else ["No problems."]
    L += ["", "## 2. Pre-AIA words still in title 35", ""]
    L += _table(out["terms"])
    cfr = out["cfr"]
    L += ["", "## 3. 37 CFR parts 1, 11, 41 and 42", "", "### Errors", ""]
    errs = [i for i in cfr if i.status in ("fail", "warn")]
    L += _table(errs) if errs else ["No problems."]
    L += ["", "### Pre-AIA citations kept alive by AIA § 3(n)", "",
          "These rules cite title 35 provisions the AIA repealed or replaced. They are not errors: older "
          "applications and patents still use pre-AIA law. But nothing in the rule text says so.", ""]
    tr = [i for i in cfr if i.status == "transition"]
    L += _table(tr) if tr else ["None."]
    L += ["", "## 4. Reading findings", "",
          "| Where | Kind | Severity | Finding | Source |", "|---|---|---|---|---|"]
    for r in out["reading"]:
        L.append(f"| {r['citation']} | {r['kind']} | {r['severity']} | {r['explanation']} | {r['source']} |")
    L += ["", "## Limits", "",
          "- Paragraph checks in 37 CFR go one level deep; deeper designations are not verified.",
          "- Citations to other titles, other Acts and 37 CFR parts not loaded are skipped.",
          "- A reference can resolve and still point to the wrong place; only the reading findings test meaning.",
          "- Title 35 is the OLRC release point through Pub. L. 119-154; 37 CFR is eCFR as of 2026-12-07."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(report_markdown(run_all()))
