# Patent Reform Check

Mechanical checks of US patent law and the bills that would change it.
Companion code for the Standards at Risk Substack.

Two checks, both run against the official text:

- **Bill check** (`tools/bill_check.py`) applies every amendment instruction in
  three pending bills (119th Congress) to current title 35, then tests the
  result:
  - **PERA**, the Patent Eligibility Restoration Act (S.1546 and H.R.3152)
  - **PREVAIL** (S.1553 and H.R.3160)
  - **RESTORE**, the RESTORE Patent Rights Act (S.708 and H.R.1574)
- **AIA check** (`tools/aia_check.py`) asks what the America Invents Act of 2011
  left behind in title 35 and in the PTO rules (37 CFR parts 1, 11, 41 and 42).

Findings are in [`reports/bills.md`](reports/bills.md) and
[`reports/aia.md`](reports/aia.md).

## What the bill check does

1. It parses each bill's amendment instructions, such as "by striking X and
   inserting Y" or "by redesignating subsections (c) through (e) as (d)
   through (f)".
2. It applies them in order to a copy of title 35. If a target, word or
   sentence is missing, or a redesignation collides, the instruction fails.
3. It checks the amended law:
   - every cross-reference resolves;
   - references to provisions the bill moved are updated;
   - designations run in order;
   - official names are spelled right ("Patent Trial and Appeal Board");
   - the parallel inter partes review (chapter 31) and post-grant review
     (chapter 32) provisions match, word for word, apart from the proceeding
     name.
4. It applies all three bills together to look for collisions, and compares
   the Senate and House versions word by word.

## What the AIA check does

1. **Title 35 cross-references:** stale targets, repealed sections, and units
   given the wrong name (a subsection called a "paragraph").
2. **Pre-AIA words:** looks for words still in title 35, such as "interference"
   and "date of invention".
3. **37 CFR parts 1, 11, 41 and 42:** checks citations to title 35 and to
   other rules, reserved sections and duplicate definitions.
4. **Transition law:** AIA section 3(n) keeps pre-AIA law for applications
   filed before March 16, 2013. Rules that cite repealed provisions for those
   older cases are listed apart from real errors.

## Mechanical findings and reading findings

Both reports keep two kinds of findings apart:

- **Mechanical findings** come from the text alone. Anyone running the code
  gets the same result.
- **Reading findings** are judgment. They are listed in
  `tools/bill_check_data/reading.json` and `aia_reading.json`, each with its
  source. Some AIA items come from Lexifina's
  [lean-us-law](https://github.com/lexifina/lean-us-law) project (CC0) and are
  credited there.

## Run it

```
pip install -r requirements.txt
python tools/bill_check.py > reports/bills.md
python tools/aia_check.py > reports/aia.md
python -m unittest discover -s tests
```

The tests include broken instructions written on purpose, to show the bill
check catches missing words, missing subsections, ambiguous strikes,
redesignation collisions and stale references.

## Sources

All source texts are US government works in the public domain. See
[`tools/bill_check_data/SOURCES.md`](tools/bill_check_data/SOURCES.md) for
URLs and dates.

## Limits

- The bills are the introduced versions. If one is marked up or amended, its
  results change.
- A reference can resolve and still point to the wrong place. Only the reading
  findings test meaning.
- Citations into other titles and Acts are not checked.
- 37 CFR paragraph checks go one level deep.

## Not legal advice

This is a drafting check, not an opinion on any bill's merits or on any
patent.

## License

The code is under the MIT License. The source texts in
`tools/bill_check_data/` are public domain, and the Lexifina material is CC0.
