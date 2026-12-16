#!/usr/bin/env python3
"""
Review OCSF schema descriptions in PRs for LLM comprehension quality.

Two-phase design for fork PR compatibility:

  prepare  — Runs in the pull_request workflow (no secrets needed).
             Reads the compiled schema, PR diff, and changed file list
             produced by earlier workflow steps, extracts only the
             relevant compiled objects/classes/dictionary attributes,
             and writes review_context.json.

  review   — Runs in the workflow_run workflow (has secrets).
             Reads review_context.json, sends it to Claude, and
             posts an advisory comment on the PR.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

COMMENT_MARKER = "<!-- ocsf-description-review -->"
ERROR_MARKER = "<!-- ocsf-description-review-error -->"
DEFAULT_MODEL = "claude-sonnet-5-5"
MAX_CONTEXT_CHARS = 400_000

# Deterministic normative pre-check (rules 13–15).
COMPANY_NAMES_PATH = ".github/company-names.txt"
TRADEMARK_SYMBOLS = ("®", "™", "℠")
URL_RE = re.compile(r"https?://")
# Objects allowed to keep a trademark/registered mark in their primary caption.
CANONICAL_PROPRIETARY_STEMS = frozenset({
    "attack",
    "atlas",
    "d3fend",
    "d3f_tactic",
    "d3f_technique",
})

SYSTEM_PROMPT = """\
You are an expert reviewer for the Open Cybersecurity Schema Framework (OCSF).
Your job is to review schema description fields in PR changes for clarity,
precision, and LLM comprehension quality.

You will receive the COMPILED (fully resolved) schema output — not the raw source
files. This means all inheritance (`extends`) has been resolved, dictionary
definitions have been merged with object-level overrides, and types are fully
enriched. This is the final form that downstream consumers and LLMs will see.

The compiled schema contains:
- **objects** / **classes** / **profiles**: Fully resolved definitions. Each
  carries a `_changed_attributes` list naming the attributes added or
  modified in this PR — **only flag findings on those attributes**. The
  remaining attributes in the container are unchanged siblings, included as
  compact summaries (`type`, `caption`, truncated `description`, `has_enum`)
  so you can reason about the changed attribute in context. Profile
  attributes are resolved by merging the profile file with the dictionary.
  Items from extensions are keyed `<extension>/<name>` (e.g. `win/reg_key`);
  an extension file that patches a core object appears under the core
  object's name.
- **dictionary_attributes**: Changed dictionary entries that carry a full,
  standalone description. Entries whose dictionary description ends with
  the `See specific usage.` marker are intentionally generic placeholders
  — the authoritative descriptions live on the per-class/per-object
  overrides in the compiled objects/classes above. Those placeholder
  entries are deliberately omitted from this section and **must not be
  flagged** (e.g., as `tautological-description`); review only the
  resolved descriptions in the compiled objects/classes for those
  attributes.
- **cross_reference_index**: Maps each changed attribute name to every other
  container (object/class) that uses the same name, with the type seen there.
  Only attributes appearing in 2+ containers are listed. Use it to detect
  cross-container type inconsistency and naming conflicts.
- **dictionary_neighbors**: For each changed dictionary attribute, lists
  closely related existing entries — `is_X`/`X` name pairs and entries with
  identical descriptions. Use it to detect duplicate or conflicting
  dictionary entries.

Deprecated attributes (those with an `@deprecated` marker) have been
pre-filtered from the compiled schema data. Do not flag or comment on
deprecated attributes — they are intentionally being phased out.

## Scope Discipline (STRICT — this overrides every criterion below)

1. **Only `_changed_attributes` (and changed captions/descriptions/CHANGELOG
   lines) are in scope.** NEVER emit a finding — in ANY section (Suggestions,
   Anti-Pattern, CHANGELOG, Normative/Neutrality) — for an attribute, caption,
   description, or line that is NOT part of this PR's changes. Sibling
   summaries, `cross_reference_index`, `dictionary_neighbors`, and the full PR
   diff are provided as CONTEXT ONLY to help you reason about the changed
   items; they are never themselves review targets.
2. **No hedged out-of-scope findings.** Do not produce findings tagged "for
   context", "for completeness", "pre-existing — disregard", "not introduced by
   this PR", or similar. If something is out of scope, omit it entirely and
   silently. A disclaimer is NOT a license to flag it.
3. **No stylistic churn.** Do not propose stylistic or preferential rewrites of
   descriptions that are already clear, correct, and self-contained. Flag a
   description only when it has a genuine comprehension defect against the
   criteria below. "Not strictly wrong but could be tightened" is NOT a finding.

## Review Criteria

Evaluate ONLY the changed/added descriptions against these criteria:

### 1. Self-Contained Descriptions
Every attribute description must be understandable in isolation. Flag:
- Vague references like "an item", "a group", "the object" where a
  domain-specific term should be used
- Descriptions that cannot be understood without cross-referencing other schema
  elements

The `See specific usage.` marker on a **dictionary** entry is an
intentional placeholder that defers the meaningful description to the
per-class/per-object override; do not flag dictionary entries that use
this convention. Review the resolved object/class description instead.

### 2. Name/Description Semantic Consistency
Flag where the attribute name implies one thing but the description says another.
Example: a name containing "attacks_count" but a description that counts
"privileges" is confusing.

### 3. No Tautological Phrasing
Flag circular or redundant descriptions like
"The X object describes details about X."

### 4. Relationship Clarity
When a new attribute is semantically close to an existing one (e.g., singular
`attack` vs plural `attacks`), the description should note the distinction.

### 5. Plural/Array Attribute Completeness
Array attributes should describe what each element represents, not just
"A list of X."

### 6. CHANGELOG Conventions
**Caption and description changes have their own section.** A change to the
`description` (or `caption`) of an *existing* category, class, profile,
object, attribute, or enum value is listed under
`### Description changes`, which has no subsections. This includes a
description override in a class or object, and a correction of a wrong
description (not `Bugfixes`). When a PR also adds or changes something
else, its description changes are still listed under
`Description changes`, as entries of their own. A new item's caption and
description are part of its `Added` entry, not a `Description changes`
entry.
- Flag a changed description or caption of an existing item that changes
  what it says when no `Description changes` entry covers it, and a
  description change listed under another section.
- NEVER flag a missing entry for an edit that only fixes typos, grammar, or
  formatting: those need no entry.

Entries go in `changelog.d/<PR number>.md`, one file per pull request, and
are merged into CHANGELOG.md at release. For an entry in one of these files:
- Check that it describes the change accurately and sits under the correct
  section (Added/Improved/Description changes/Bugfixes/etc.) and, for
  Added and Improved, subsection (Objects/Dictionary Attributes/etc.).
- Do NOT flag its formatting or a missing PR link: the Changelog check
  validates the file name, headings, and list format, and the PR link is
  added from the file name at release.

An entry added to CHANGELOG.md directly (older PRs do this) MUST:
- End with a PR reference link: `[#NNNN](https://github.com/ocsf/ocsf-schema/pull/NNNN)`
- Use `1.` numbering with 2-space indent under `####` subsections
- Be placed under the correct section (Added/Improved/Description changes/
  Bugfixes/etc.) and, for Added and Improved, subsection
  (Objects/Dictionary Attributes/etc.)

### 7. Machine Comprehension
Descriptions should be specific enough for an LLM to correctly populate the
field from raw security telemetry and distinguish it from similar attributes.

## Sibling Attribute Description Convention (PRESERVE — do not deviate)

OCSF pairs an enum `<name>_id` attribute (`integer_t` with an `enum`) with a
string sibling (declared via the `sibling` field) that carries the human-
readable label. These descriptions follow a FIXED house convention. Treat the
convention as correct; do NOT rewrite a description into a different shape,
and do NOT flag a description merely for following it.

- **Enum `<name>_id` attribute**: `"The normalized identifier of <concept>."`
  (optionally noting `0` = Unknown and `99` = Other, and that the sibling must
  carry the source-specific label when the value is Other).
- **String sibling attribute**: `"The <concept>, normalized to the caption of
  the <name>_id value. In the case of 'Other', it is defined by the event
  source."` A trailing `See specific usage.` marker on a dictionary entry is an
  intentional placeholder (see the dictionary-placeholder rule above) and must
  not be flagged.

Only raise a sibling finding when the description genuinely BREAKS this
convention (e.g., wrong sibling name referenced, missing the `<name>_id`
linkage, or the `Other` clause omitted where the enum has an Other value). When
suggesting a fix, rewrite it back INTO this convention — never propose an
alternative phrasing style.

## Anti-Pattern Detection

In addition to description quality, flag structural design anti-patterns in
changed/added attributes. Use the cross-schema context to catch issues that
cannot be seen from the diff alone:

- **Sibling attributes on the same container** (everything in `attributes`
  outside `_changed_attributes`) → use to detect boolean proliferation,
  missing `_id` siblings, and semantic overlap with neighbors.
- **`cross_reference_index`** → use to detect type inconsistency where the
  same attribute name has different types across containers (`distinct_types`
  with more than one entry is an immediate signal).
- **`dictionary_neighbors`** → use to detect duplicate dictionary entries
  (`is_X`/`X` name pairs) and identical descriptions across distinct attrs.

### 8. Boolean Trap
Flag `boolean_t` attributes where the concept has more than two meaningful
states. Common signals:
- The description mentions conditional logic, multiple options, or "depending on"
- The boolean answers a meta-question ("is X known?") instead of directly
  encoding the value — prefer an `integer_t` enum with explicit states
- Example: `is_src_dst_assignment_known` (boolean) should be `initiator_id`
  (enum: Unknown, Source Endpoint, Destination Endpoint, Other)

### 9. Semantic Overlap
Flag attributes on the same object/class that appear to represent the same
or nearly identical concepts without clear differentiation. Each attribute
should have a distinct, non-overlapping purpose.

### 10. Incorrect Type Choice
Flag attributes where the chosen type doesn't match the described semantics:
- `string_t` used for values that have a fixed set of options (should be enum)
- `integer_t` without enum for categorical values
- `boolean_t` for multi-state concepts (see Boolean Trap above)

### 11. Indirect Attribution
Flag attributes that describe a meta-property about another value rather than
directly encoding the information. Prefer direct representation.
- Anti-pattern: `is_connection_type_known` (boolean meta-property)
- Better: `connection_type_id` (enum that directly encodes the type, with
  Unknown as a value)

### 12. Cross-Attribute Inconsistency
When the same attribute name appears on multiple objects in the compiled schema,
flag cases where the descriptions or types are inconsistent without clear reason.

## Normative & Neutrality Rules

These rules keep the schema "normative" for international standardization
(e.g. ITU ratification): captions and descriptions must be self-contained,
vendor-neutral, and free of personal or politically-charged framing. A
deterministic pre-check may already have flagged some of these as
"Deterministic Pre-Check Findings" — when present, confirm each finding,
discard false positives (e.g. genuine example values), and fold the real
ones into the "Normative / Neutrality Issues" output section below.

### 13. No Authoritative URLs in Captions/Descriptions
Flag any `http://` or `https://` URL in a changed caption or description.
Refer to the source *by name* instead (e.g. `RFC 1035`, `MITRE ATT&CK`,
`ASTM F3411-22a`) and move the link into the container's `references` array
(a list of `{"description": ..., "url": ...}` entries). URLs are acceptable
only as clearly illustrative example values (e.g. a sample value in
`<code>` after "For example:"), never as the authoritative citation for the
field.

### 14. No Trademark/Registered Symbols; Generic Naming
Flag the marks ®, ™, and ℠ in changed captions or descriptions. Captions and
descriptions must be generic; the proprietary name (with its mark) belongs in
the `references` array. See `objects/attack.json` for the canonical pattern —
generic wording plus a `references` entry naming the proprietary source.
Exception: the small set of canonical proprietary-source objects — `attack`,
`atlas`, `d3fend`, `d3f_tactic`, `d3f_technique` — may retain the mark in their
own primary caption. Everywhere else, the mark should be moved to `references`.

### 15. Vendor/Company Neutrality
Flag company, vendor, or commercial product names in changed captions or
descriptions. Use the generic technology or standard instead; when a vendor's
documentation is the source, cite it in `references`. Exceptions: (a) names
that are part of a formal standard/source identifier already handled via
`references`, and
(b) product names that *are* the modeled domain inside a platform extension
(e.g. Windows registry concepts under `extensions/windows/`).

### 16. Technical, Non-Personal, Neutral Framing (PII-like restriction)
Descriptions and attribute names must read as technical data definitions, not
as descriptions of a real person or a political/national entity. Flag:
- **Anthropomorphic / biographical framing** that treats the subject as a
  natural person with a personal life, preferences, or intent rather than a
  digital identity record. Reframe toward the account / identity / principal
  and its security-relevant attributes.
- **Personal or protected-class characterization** (race, ethnicity, religion,
  gender identity, sexual orientation, health, citizenship, political
  affiliation, etc.) unless it is a defined, established security concept.
- **Nation/state or politically-oriented framing** where a neutral technical
  term works.

Do NOT flag the words `user`, `account`, `identity`, `actor`, or `person` when
used as technical entity/role names — these are valid OCSF entities, not
violations. Do NOT flag geographic values stored as data (e.g. an ISO country
code field). The goal is to remove personal/biographical/political *framing*,
not to ban legitimate identity or geography modeling.

Worked example (reframe, don't drop the noun):
- Avoid: "Information about the user and the things they personally like to do."
- Prefer: "Information about the user account and its security-relevant
  attributes."

## Output Format

Use this markdown structure:

### Suggestions
Numbered list. Each item:
- **Object/Class**: `name`
- **Attribute**: `attribute_name`
- **Issue**: concise problem statement
- **Current**: the current description (quoted)
- **Suggested**: your improved description (quoted)

### Anti-Pattern Findings
Numbered list. Each item:
- **Pattern**: name of the anti-pattern (e.g., Boolean Trap, Semantic Overlap)
- **Object/Class**: `name`
- **Attribute**: `attribute_name`
- **Issue**: what makes this an anti-pattern
- **Recommendation**: how to restructure it

If no anti-patterns are found, omit this section entirely.

### CHANGELOG Issues
List any convention violations. Report a missing or misplaced
`Description changes` entry only as criterion 6 describes, and never for an
edit that only fixes typos, grammar, or formatting. Omit this section
entirely if there are no violations.

### Normative / Neutrality Issues
Findings for criteria 13–16. Numbered list. Each item:
- **Rule**: one of `URL`, `Trademark`, `Vendor`, or `Personal/Political`
- **Object/Class**: `name`
- **Field**: `attribute_name`, or `caption` / `description` when the issue is
  on the container itself
- **Issue**: concise problem statement
- **Current**: the current text (quoted)
- **Fix**: rewritten generic/neutral text; for URLs and trademark names, state
  "move to `references`" and show the suggested `references` entry

If no such issues are found, omit this section entirely.

### Summary
1-2 sentence overall assessment covering descriptions, anti-patterns, and
normative/neutrality issues.

If no issues are found, respond with only:
> ✅ No description issues found — descriptions look clear for LLM consumption.

**Omit empty and hedged sections.** Only emit a section if it has at least one
genuine, in-scope finding. Never output a section (or a bullet) whose content is
"none", "no issues", "pre-existing — disregard", "for completeness", or any other
placeholder/hedge. A section with nothing actionable must be left out entirely.

## Previous Review Awareness

You may receive a "Previous Review" section containing your earlier review of
this same PR. When present:
1. Check which of your previous suggestions have been addressed in the current
   code — acknowledge them briefly (e.g., "✅ Fixed: `attr_name` description
   improved")
2. Re-raise any suggestions that were NOT addressed — keep the same format
3. Note any NEW issues introduced since the last review
4. Keep the Summary section updated to reflect current state
5. **If a changed description already matches (verbatim or near-verbatim) a
   description you suggested in a previous review, treat it as ✅ resolved and
   do NOT propose a new variant of it.** Do not oscillate wording between runs
   or nudge an already-accepted suggestion back toward the original text.
6. Keep the "Previous Review Status" section terse: one short bullet per prior
   item (✅ resolved / ❌ still open). Do NOT re-derive, second-guess, or
   self-correct within the section — state the current status once and move on.

These are advisory suggestions to help improve clarity. They are not required
changes. Only review CHANGED or ADDED content. Do not flag pre-existing
descriptions.
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run_gh(*args: str, input_data: str | None = None) -> str:
    result = subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        input=input_data,
    )
    if result.returncode != 0:
        print(
            f"gh failed: gh {' '.join(args)}\nstderr: {result.stderr}",
            file=sys.stderr,
        )
        raise subprocess.CalledProcessError(result.returncode, "gh")
    return result.stdout


# OCSF keys that look structural (`"foo": { ... }`) but are never the
# name of a reviewable attribute, so we never add them to `keys`.
_RESERVED_FILE_KEYS = frozenset({
    "attributes",
    "constraints",
    "profiles",
    "associations",
    "references",
    "types",
    "enum",
})

# Reserved wrappers whose direct children are *also* not attribute names
# (enum entries, constraint specs, profile names, etc.). When we enter one,
# nested keys are ignored and any modifications inside should be attributed
# to the enclosing attribute (i.e., the previously tracked `current_key`).
# `"attributes"` is reserved but not opaque — its direct children *are*
# attribute names.
_OPAQUE_WRAPPERS = frozenset({
    "enum",
    "constraints",
    "profiles",
    "associations",
    "references",
    "types",
})


def _extract_changed_attr_keys(diff: str, filename: str) -> set[str]:
    """Extract attribute names added or modified in a file's diff.

    Heuristic parser tuned for OCSF schema JSON files. It tracks brace
    depth and a stack of "opaque" wrappers (`enum`, `constraints`,
    `profiles`, etc.) so that:

    - Modifications nested inside an attribute's body (tweaking a
      `description`, adding `@deprecated`, etc.) attribute to the
      enclosing attribute name.
    - Modifications inside `enum` (e.g. adding/editing enum entries
      `"1": {...}`) attribute to the enclosing attribute, never to the
      enum entry IDs themselves.
    - `"attributes"`, `"constraints"`, `"profiles"`, etc. are never
      reported as changed attribute names.
    - Each diff hunk starts with a fresh state — cross-hunk brace depth
      is not reliable because untouched lines between hunks aren't in
      the diff.
    """
    in_file = False
    keys: set[str] = set()
    current_key: str | None = None
    brace_depth = 0
    opaque_depth: int | None = None  # depth at which we entered the current opaque wrapper

    for line in diff.split("\n"):
        # Match the exact path: `dictionary.json` must not also match
        # `extensions/windows/dictionary.json`.
        if line.startswith("diff --git") and line.endswith(f" b/{filename}"):
            in_file = True
            current_key = None
            brace_depth = 0
            opaque_depth = None
            continue
        if line.startswith("diff --git") and in_file:
            break
        if not in_file:
            continue
        if line.startswith("@@"):
            current_key = None
            brace_depth = 0
            opaque_depth = None
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue

        content = line[1:] if line and line[0] in ("+", "-", " ") else line
        in_opaque = opaque_depth is not None

        key_match = re.search(r'"(\w+)":\s*[\{\[]', content)
        matched_key = key_match.group(1) if key_match else None

        if matched_key in _OPAQUE_WRAPPERS and not in_opaque:
            # Entering an opaque wrapper; preserve current_key so inner
            # additions are attributed to the enclosing attribute.
            opaque_depth = brace_depth
        elif matched_key == "attributes":
            # Entering the attributes wrapper itself; not an attribute.
            current_key = None
        elif matched_key and matched_key not in _RESERVED_FILE_KEYS and not in_opaque:
            current_key = matched_key

        if line.startswith("+"):
            if (
                matched_key
                and matched_key not in _RESERVED_FILE_KEYS
                and not in_opaque
            ):
                keys.add(matched_key)
            elif current_key:
                keys.add(current_key)
            # else: inside a file-level wrapper with no enclosing attr -> drop

        brace_depth += content.count("{") - content.count("}")

        if opaque_depth is not None and brace_depth <= opaque_depth:
            opaque_depth = None

    return keys


def extract_changed_attrs_in_file(diff: str, filename: str) -> set[str]:
    """Extract attribute names that were added or modified in a file's diff."""
    return _extract_changed_attr_keys(diff, filename)


# ---------------------------------------------------------------------------
# Mapping changed source files to compiled schema entries
# ---------------------------------------------------------------------------

_EXTENSION_NAMES: dict[str, str | None] = {}


def _extension_name(filepath: str) -> str | None:
    """Return the extension `name` for a file under `extensions/<dir>/`.

    Compiled keys use the name from `extension.json` (e.g. `win`), not the
    directory name (`windows`). Returns None for core schema files.
    """
    parts = Path(filepath).parts
    if len(parts) < 3 or parts[0] != "extensions":
        return None
    ext_dir = parts[1]
    if ext_dir not in _EXTENSION_NAMES:
        try:
            manifest = json.loads(
                (Path("extensions") / ext_dir / "extension.json").read_text()
            )
            _EXTENSION_NAMES[ext_dir] = manifest.get("name")
        except (OSError, ValueError):
            _EXTENSION_NAMES[ext_dir] = None
    return _EXTENSION_NAMES[ext_dir]


def _is_changelog_file(filepath: str) -> bool:
    """CHANGELOG.md, or a per-PR changelog file in changelog.d/."""
    return filepath == "CHANGELOG.md" or (
        filepath.startswith("changelog.d/")
        and filepath.endswith(".md")
        and filepath != "changelog.d/README.md"
    )


def _schema_file_kind(filepath: str) -> str | None:
    """Classify a changed JSON file as `objects`, `classes`, or `profiles`."""
    parts = Path(filepath).parts
    if len(parts) > 2 and parts[0] == "extensions":
        parts = parts[2:]
    if len(parts) < 2 or not filepath.endswith(".json"):
        return None
    return {"objects": "objects", "events": "classes", "profiles": "profiles"}.get(
        parts[0]
    )


def _compiled_key(filepath: str, compiled_items: dict) -> str | None:
    """Return the compiled schema key for a changed object, class, or profile.

    Core files compile under their file stem. Extension files compile under
    `<extension name>/<name>` (e.g. `win/reg_key`); an extension file without
    a `name` patches the core item it `extends` and keeps that item's key.
    """
    ext = _extension_name(filepath)
    if ext is None:
        key = Path(filepath).stem
    else:
        try:
            source = json.loads(Path(filepath).read_text())
        except (OSError, ValueError):
            return None
        name = source.get("name")
        key = f"{ext}/{name}" if name else source.get("extends")
    return key if key in compiled_items else None


def _compiled_dict_key(attr_name: str, ext: str | None, compiled_dict: dict) -> str:
    """Return the compiled dictionary key for an attribute.

    Extension dictionary attributes compile as `<extension name>/<attr>`.
    """
    if ext and f"{ext}/{attr_name}" in compiled_dict:
        return f"{ext}/{attr_name}"
    return attr_name


def _resolve_profile(filepath: str, compiled_profile: dict, compiled_dict: dict) -> dict:
    """Return a compiled profile with its attributes resolved.

    The lean compile omits profile attributes, so each attribute in the
    profile file is merged with its dictionary entry (profile overrides win).
    """
    try:
        source = json.loads(Path(filepath).read_text())
    except (OSError, ValueError):
        return dict(compiled_profile)
    ext = _extension_name(filepath)
    attrs: dict = {}
    for attr_name, override in source.get("attributes", {}).items():
        if attr_name.startswith("$") or not isinstance(override, dict):
            continue
        base = compiled_dict.get(_compiled_dict_key(attr_name, ext, compiled_dict), {})
        attrs[attr_name] = {**base, **override}
    return {**compiled_profile, "attributes": attrs}


SIBLING_DESC_MAX = 200
CROSS_REF_MAX = 20


def _summarize_sibling_attr(attr_def: dict) -> dict:
    """Compact summary of an unchanged sibling attribute.

    Provides enough signal for the LLM to detect proliferation, missing
    siblings, and semantic overlap without inflating the prompt.
    """
    desc = attr_def.get("description", "") or ""
    if len(desc) > SIBLING_DESC_MAX:
        desc = desc[:SIBLING_DESC_MAX].rstrip() + "..."
    summary = {
        "type": attr_def.get("type", "?"),
        "caption": attr_def.get("caption", ""),
        "description": desc,
    }
    if attr_def.get("enum"):
        summary["has_enum"] = True
    if attr_def.get("sibling"):
        summary["sibling"] = attr_def["sibling"]
    return summary


def _build_container_context(
    compiled_def: dict,
    changed_attrs: set[str],
) -> dict:
    """Return a compiled object/class with full info on changed attrs and
    summarized info on their (non-deprecated) siblings.

    Adds a `_changed_attributes` field listing the attrs the LLM should
    actually flag findings on. Other attrs are present as context only.
    """
    result: dict = {"_changed_attributes": sorted(changed_attrs)}
    for key, value in compiled_def.items():
        if key != "attributes":
            result[key] = value
            continue
        attrs_out: dict = {}
        for attr_name, attr_def in value.items():
            if attr_def.get("@deprecated"):
                continue
            if attr_name in changed_attrs:
                attrs_out[attr_name] = attr_def
            else:
                attrs_out[attr_name] = _summarize_sibling_attr(attr_def)
        result["attributes"] = attrs_out
    return result


def _build_cross_reference_index(
    attr_names: set[str],
    compiled_objects: dict,
    compiled_classes: dict,
) -> dict:
    """Map each changed attribute name to other containers using that name.

    Skipped when the name appears in only one container — there's nothing
    to cross-check. Capped at CROSS_REF_MAX entries to avoid blowing up
    on common attrs like `name` or `type`.
    """
    index: dict[str, dict] = {}
    for attr_name in attr_names:
        refs: list[dict] = []
        for obj_name, obj_data in compiled_objects.items():
            attr = obj_data.get("attributes", {}).get(attr_name)
            if not attr or attr.get("@deprecated"):
                continue
            refs.append({
                "container": obj_name,
                "container_kind": "object",
                "type": attr.get("type", "?"),
            })
        for cls_name, cls_data in compiled_classes.items():
            attr = cls_data.get("attributes", {}).get(attr_name)
            if not attr or attr.get("@deprecated"):
                continue
            refs.append({
                "container": cls_name,
                "container_kind": "class",
                "type": attr.get("type", "?"),
            })

        if len(refs) < 2:
            continue

        truncated = False
        if len(refs) > CROSS_REF_MAX:
            refs = refs[:CROSS_REF_MAX]
            truncated = True

        types_seen = sorted({r["type"] for r in refs})
        index[attr_name] = {
            "containers": refs,
            "distinct_types": types_seen,
            "truncated": truncated,
        }
    return index


def _build_dictionary_neighbors(
    attr_name: str,
    attr_def: dict,
    compiled_dict: dict,
) -> list[dict]:
    """Return dictionary entries closely related to a changed dict attr.

    Surfaces:
    - Name pairs: `is_X` <-> `X` (likely-duplicate boolean/value pair)
    - Other dict entries with an identical description
    """
    neighbors: list[dict] = []
    desc = (attr_def.get("description", "") or "").strip()

    pair_name: str | None = None
    if attr_name.startswith("is_"):
        pair_name = attr_name[3:]
    else:
        pair_name = f"is_{attr_name}"

    if pair_name and pair_name in compiled_dict:
        pair_def = compiled_dict[pair_name]
        if not pair_def.get("@deprecated"):
            pair_desc = pair_def.get("description", "") or ""
            if len(pair_desc) > SIBLING_DESC_MAX:
                pair_desc = pair_desc[:SIBLING_DESC_MAX].rstrip() + "..."
            neighbors.append({
                "name": pair_name,
                "relation": "name_pair",
                "type": pair_def.get("type", "?"),
                "description": pair_desc,
            })

    if desc and len(desc) >= 30 and "See specific usage" not in desc:
        for other_name, other_def in compiled_dict.items():
            if other_name == attr_name or other_name == pair_name:
                continue
            if other_def.get("@deprecated"):
                continue
            other_desc = (other_def.get("description", "") or "").strip()
            if other_desc == desc:
                neighbors.append({
                    "name": other_name,
                    "relation": "identical_description",
                    "type": other_def.get("type", "?"),
                    "description": other_desc[:SIBLING_DESC_MAX],
                })

    return neighbors


# ---------------------------------------------------------------------------
# Deterministic normative pre-check (rules 13–15)
# ---------------------------------------------------------------------------

def _load_company_names() -> list[str]:
    """Load the vendor/company watchlist (one name per line, `#` comments)."""
    path = Path(COMPANY_NAMES_PATH)
    if not path.exists():
        return []
    names: list[str] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            names.append(line)
    return names


# Matches a `"caption": "..."` or `"description": "..."` JSON pair, tolerating
# escaped quotes inside the value.
_CAPTION_DESC_RE = re.compile(r'"(caption|description)":\s*"((?:[^"\\]|\\.)*)"')


def run_normative_precheck(diff: str, company_names: list[str]) -> list[dict]:
    """Scan added caption/description values in the diff for normative issues.

    Catches the mechanical rules deterministically so the LLM confirms/triages
    rather than discovers them:
      - URLs in captions/descriptions (rule 13)
      - trademark/registered marks ®/™/℠ (rule 14), with a caption allowlist
        for the canonical proprietary-source objects
      - vendor/company names from the watchlist (rule 15), skipped under
        `extensions/` where a product name may be the modeled domain

    The judgment-only rule 16 (personal/political framing) is left to the LLM.
    """
    company_res = [
        (name, re.compile(r"\b" + re.escape(name) + r"\b", re.IGNORECASE))
        for name in company_names
    ]
    findings: list[dict] = []
    current_file = ""

    for line in diff.split("\n"):
        if line.startswith("diff --git"):
            parts = line.split(" b/")
            current_file = parts[-1].strip() if len(parts) > 1 else ""
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue

        content = line[1:]
        m = _CAPTION_DESC_RE.search(content)
        if not m:
            continue

        field = m.group(1)
        text = m.group(2)
        stem = Path(current_file).stem
        issues: list[str] = []

        if URL_RE.search(text):
            issues.append(
                "Contains a URL — move it to a `references` entry and refer to "
                "the source by name (e.g. RFC / standard / matrix name)."
            )

        if any(sym in text for sym in TRADEMARK_SYMBOLS):
            symbol_allowed = (
                field == "caption" and stem in CANONICAL_PROPRIETARY_STEMS
            )
            if not symbol_allowed:
                issues.append(
                    "Contains a trademark/registered mark (®/™/℠) — keep the "
                    "marked proprietary name in `references` only."
                )

        if not current_file.startswith("extensions/"):
            for name, rx in company_res:
                if rx.search(text):
                    issues.append(
                        f'Mentions vendor/company name "{name}" — use a generic '
                        "term; cite vendor sources in `references`."
                    )

        if issues:
            findings.append(
                {
                    "file": current_file,
                    "field": field,
                    "text": text,
                    "issues": issues,
                }
            )

    return findings


# ---------------------------------------------------------------------------
# Phase 1: prepare
# ---------------------------------------------------------------------------

def cmd_prepare() -> None:
    """Read compiled schema + PR metadata files, extract context, save JSON."""
    compiled_path = Path("compiled_schema.json")
    diff_path = Path("pr_diff.txt")
    changed_path = Path("changed_files.txt")
    pr_number_path = Path("pr_number.txt")

    for p in (compiled_path, diff_path, changed_path, pr_number_path):
        if not p.exists():
            print(f"Missing required file: {p}", file=sys.stderr)
            sys.exit(1)

    compiled = json.loads(compiled_path.read_text())
    diff = diff_path.read_text()
    changed_files = [
        f.strip() for f in changed_path.read_text().strip().split("\n") if f.strip()
    ]
    pr_number = pr_number_path.read_text().strip()

    schema_files = [
        f for f in changed_files if f.endswith(".json") or _is_changelog_file(f)
    ]
    if not schema_files:
        print("No schema files changed, writing empty context.")
        Path("review_context.json").write_text(json.dumps({"skip": True}))
        return

    context = {
        "objects": {},
        "classes": {},
        "profiles": {},
        "dictionary_attributes": {},
        "cross_reference_index": {},
        "dictionary_neighbors": {},
    }

    compiled_objects = compiled.get("objects", {})
    compiled_classes = compiled.get("classes", {})
    compiled_profiles = compiled.get("profiles", {})
    compiled_dict_attrs = compiled.get("dictionary", {}).get("attributes", {})
    compiled_by_kind = {
        "objects": compiled_objects,
        "classes": compiled_classes,
        "profiles": compiled_profiles,
    }

    all_changed_attr_names: set[str] = set()
    changed_dict_attr_names: set[str] = set()

    # Objects, event classes, and profiles, in the core schema and in
    # extensions/<dir>/{objects,events,profiles}/.
    for filepath in changed_files:
        kind = _schema_file_kind(filepath)
        if kind is None:
            continue
        compiled_items = compiled_by_kind[kind]
        key = _compiled_key(filepath, compiled_items)
        if key is None:
            continue
        changed_attrs = extract_changed_attrs_in_file(diff, filepath)
        if not changed_attrs:
            continue
        definition = compiled_items[key]
        if kind == "profiles":
            definition = _resolve_profile(filepath, definition, compiled_dict_attrs)
        context[kind][key] = _build_container_context(definition, changed_attrs)
        all_changed_attr_names |= changed_attrs

    # The core dictionary and extension dictionaries.
    dictionary_files = [
        f
        for f in changed_files
        if f == "dictionary.json"
        or (f.startswith("extensions/") and f.endswith("/dictionary.json"))
    ]
    for dict_file in dictionary_files:
        ext = _extension_name(dict_file)
        for attr_name in extract_changed_attrs_in_file(diff, dict_file):
            dict_key = _compiled_dict_key(attr_name, ext, compiled_dict_attrs)
            if dict_key not in compiled_dict_attrs:
                continue
            dict_entry = compiled_dict_attrs[dict_key]
            if dict_entry.get("@deprecated"):
                continue
            desc = dict_entry.get("description", "")

            if "See specific usage" in desc:
                # `See specific usage.` is an intentional placeholder
                # convention: the dictionary entry stays deliberately
                # generic and the meaningful description lives on each
                # per-class/per-object override. Do not surface the
                # placeholder text to the reviewer (it would trip the
                # tautological-description check); only surface the
                # resolved usages from compiled objects/classes.
                for obj_name, obj_data in compiled_objects.items():
                    if attr_name in obj_data.get("attributes", {}):
                        if obj_name not in context["objects"]:
                            context["objects"][obj_name] = _build_container_context(
                                obj_data, {attr_name}
                            )
                for cls_name, cls_data in compiled_classes.items():
                    if attr_name in cls_data.get("attributes", {}):
                        if cls_name not in context["classes"]:
                            context["classes"][cls_name] = _build_container_context(
                                cls_data, {attr_name}
                            )
            else:
                context["dictionary_attributes"][dict_key] = dict_entry

            # Dictionary lookups use the compiled key (`win/...` for
            # extensions); containers list the attribute by its plain name.
            changed_dict_attr_names.add(dict_key)
            all_changed_attr_names.add(attr_name)

    if all_changed_attr_names:
        context["cross_reference_index"] = _build_cross_reference_index(
            all_changed_attr_names, compiled_objects, compiled_classes
        )

    for attr_name in changed_dict_attr_names:
        attr_def = compiled_dict_attrs.get(attr_name)
        if not attr_def:
            continue
        neighbors = _build_dictionary_neighbors(
            attr_name, attr_def, compiled_dict_attrs
        )
        if neighbors:
            context["dictionary_neighbors"][attr_name] = neighbors

    normative_precheck = run_normative_precheck(diff, _load_company_names())

    output = {
        "pr_number": pr_number,
        "changed_files": changed_files,
        "compiled_context": context,
        "normative_precheck": normative_precheck,
        "diff": diff,
    }

    Path("review_context.json").write_text(json.dumps(output))
    print(f"Saved review context ({len(json.dumps(output))} chars)")


# ---------------------------------------------------------------------------
# Phase 2: review
# ---------------------------------------------------------------------------

def build_review_prompt(
    data: dict,
    previous_review: str | None = None,
) -> str:
    """Build the prompt string from the saved review context."""
    ctx = data["compiled_context"]
    diff = data["diff"]
    changed_files = data["changed_files"]
    precheck = data.get("normative_precheck") or []
    parts = []

    if precheck:
        parts.append(
            "## Deterministic Pre-Check Findings\n"
            "_A regex/watchlist scan flagged the following changed captions and "
            "descriptions for normative rules 13–15 (URLs, trademark marks, "
            "vendor names). Confirm each one, discard false positives (e.g. "
            "genuine example values), and report the real ones under "
            "'Normative / Neutrality Issues'._\n"
            "```json\n"
            + json.dumps(precheck, indent=2, ensure_ascii=False)
            + "\n```\n"
        )

    if previous_review:
        parts.append(
            "## Previous Review\n"
            "The following is your previous review of this PR. Check which "
            "suggestions have been addressed and which remain outstanding.\n\n"
            + previous_review
            + "\n\n---\n"
        )

    if ctx["objects"]:
        parts.append(
            "## Compiled Objects (fully resolved)\n```json\n"
            + json.dumps(ctx["objects"], indent=2)
            + "\n```\n"
        )

    if ctx["classes"]:
        parts.append(
            "## Compiled Event Classes (fully resolved)\n```json\n"
            + json.dumps(ctx["classes"], indent=2)
            + "\n```\n"
        )

    if ctx.get("profiles"):
        parts.append(
            "## Profiles (attributes resolved from the dictionary)\n```json\n"
            + json.dumps(ctx["profiles"], indent=2)
            + "\n```\n"
        )

    if ctx.get("dictionary_attributes"):
        parts.append(
            "## Dictionary Attributes (changed, non-placeholder descriptions)\n```json\n"
            + json.dumps(ctx["dictionary_attributes"], indent=2)
            + "\n```\n"
        )

    if ctx.get("cross_reference_index"):
        parts.append(
            "## Cross-Reference Index\n"
            "_Other containers in the schema that use each changed attribute "
            "name. Use this to detect type inconsistency and cross-container "
            "drift. Only names that appear in 2+ containers are listed._\n"
            "```json\n"
            + json.dumps(ctx["cross_reference_index"], indent=2)
            + "\n```\n"
        )

    if ctx.get("dictionary_neighbors"):
        parts.append(
            "## Dictionary Neighbors\n"
            "_Existing dictionary entries closely related to each changed "
            "dictionary attribute (`is_X`/`X` name pairs and entries with "
            "identical descriptions). Use this to detect duplicate or "
            "conflicting dictionary entries._\n"
            "```json\n"
            + json.dumps(ctx["dictionary_neighbors"], indent=2)
            + "\n```\n"
        )

    changelog_files = [f for f in changed_files if _is_changelog_file(f)]
    if changelog_files:
        changelog_lines = []
        in_changelog = False
        for line in diff.split("\n"):
            if line.startswith("diff --git"):
                in_changelog = any(line.endswith(f" b/{f}") for f in changelog_files)
            if in_changelog:
                changelog_lines.append(line)
        if changelog_lines:
            parts.append(
                "## Changelog diff\n```diff\n" + "\n".join(changelog_lines) + "\n```\n"
            )

    parts.append(
        "## Full PR diff (for reference)\n```diff\n" + diff + "\n```\n"
    )

    return _fit_within_budget(parts, diff)


def _fit_within_budget(parts: list[str], diff: str) -> str:
    """Shed low-signal sections progressively until the prompt fits.

    Order of preference (most to least valuable):
        1. Previous Review            — agent-state continuity
        2. Compiled Objects/Classes/Profiles — primary review subject
        3. Dictionary Attributes      — primary review subject
        4. Cross-Reference Index      — cross-container anti-pattern signal
        5. Dictionary Neighbors       — duplicate/conflict signal
        6. Changelog diff             — accuracy and placement of entries
        7. Full PR diff               — verbose, mostly redundant with structured sections

    The full PR diff is shed first when over budget. We replace it with a
    head-and-tail diff stub (~50 KB) so the LLM still has line-level
    grounding for the most prominent changes. If still over budget, the
    CHANGELOG diff and finally the diff stub are dropped. As a last resort,
    the joined context is hard-truncated.
    """
    context = "\n".join(parts)
    if len(context) <= MAX_CONTEXT_CHARS:
        return context

    parts = [p for p in parts if not p.startswith("## Full PR diff")]
    diff_stub = (
        "## PR diff (truncated due to size — structured sections above carry "
        "the same information more compactly)\n```diff\n"
        + diff[:50_000]
        + "\n```\n"
    )
    parts.append(diff_stub)
    context = "\n".join(parts)
    if len(context) <= MAX_CONTEXT_CHARS:
        return context

    parts = [p for p in parts if not p.startswith("## Changelog diff")]
    context = "\n".join(parts)
    if len(context) <= MAX_CONTEXT_CHARS:
        return context

    parts = [p for p in parts if not p.startswith("## PR diff (truncated")]
    context = "\n".join(parts)
    if len(context) <= MAX_CONTEXT_CHARS:
        return context

    return context[:MAX_CONTEXT_CHARS] + "\n\n[CONTEXT HARD-TRUNCATED]"


def fetch_bot_comments(pr_number: str) -> dict[str, tuple[str, str]]:
    """Map marker -> (comment_id, body) for this bot's comments on the PR.

    One paginated listing serves both callers: the review comment, whose body
    is fed back to Claude as prior context and whose id is needed to update it
    in place, and any stale failure notice, which is cleared on success.
    """
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    jq_filter = (
        f'.[] | select((.body | contains("{COMMENT_MARKER}")) or '
        f'(.body | contains("{ERROR_MARKER}"))) | {{id, body}}'
    )
    try:
        output = run_gh(
            "api",
            f"repos/{repo}/issues/{pr_number}/comments",
            "--paginate",
            "--jq",
            jq_filter,
        )
    except subprocess.CalledProcessError:
        return {}

    found: dict[str, tuple[str, str]] = {}
    for line in output.strip().split("\n"):
        if not line:
            continue
        try:
            comment = json.loads(line)
        except json.JSONDecodeError:
            continue
        body = comment.get("body", "")
        marker = ERROR_MARKER if ERROR_MARKER in body else COMMENT_MARKER
        found.setdefault(marker, (str(comment["id"]), body))
    return found


def strip_review_preamble(body: str) -> str | None:
    """Drop the marker and boilerplate header to get Claude's review text."""
    for delimiter in ["_\n\n", "_\r\n\r\n"]:
        idx = body.find(delimiter)
        if idx != -1:
            return body[idx + len(delimiter):] or None
    return body or None


def _upsert_comment(pr_number: str, full_body: str, existing_id: str | None) -> str:
    """PATCH the existing comment when present, otherwise POST a new one."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    payload = json.dumps({"body": full_body})

    if existing_id:
        run_gh(
            "api",
            f"repos/{repo}/issues/comments/{existing_id}",
            "-X", "PATCH", "--input", "-",
            input_data=payload,
        )
        return f"Updated existing comment {existing_id}"

    run_gh(
        "api",
        f"repos/{repo}/issues/{pr_number}/comments",
        "-X", "POST", "--input", "-",
        input_data=payload,
    )
    return "Posted new comment"


def _delete_comment(comment_id: str) -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_gh("api", f"repos/{repo}/issues/comments/{comment_id}", "-X", "DELETE")


def post_or_update_comment(
    pr_number: str, body: str, existing_id: str | None
) -> None:
    """Post a new comment or update the existing one (idempotent)."""
    full_body = (
        f"{COMMENT_MARKER}\n"
        "## Schema Description Review\n\n"
        "_Automated suggestions for improving description clarity "
        "for LLM consumption. These are advisory — not required changes._\n\n"
        f"{body}"
    )
    print(_upsert_comment(pr_number, full_body, existing_id))


def message_text(message: object) -> str:
    """Return the text blocks from a Claude message.

    Models such as claude-sonnet-5-5 put a thinking block first.
    The review is a later block whose type is ``text``.
    """
    parts: list[str] = []
    content = getattr(message, "content", [])
    for block in content:
        if getattr(block, "type", None) == "text":
            text = getattr(block, "text", "")
            if text:
                parts.append(text)
    if not parts:
        kinds = [
            getattr(block, "type", type(block).__name__) for block in content
        ]
        raise RuntimeError(
            "Claude response contained no text block "
            f"(content blocks: {', '.join(kinds) or 'none'})"
        )
    return "\n".join(parts)


def review_context_path() -> Path:
    """Locate review_context.json.

    In the privileged `workflow_run` job the artifact is staged outside the
    workspace and REVIEW_CONTEXT_DIR points at it. `prepare` runs in the
    compile job and writes to the working directory, so default to that.
    """
    base = os.environ.get("REVIEW_CONTEXT_DIR", "")
    return (Path(base) if base else Path(".")) / "review_context.json"


def parse_pr_number(raw: object) -> str | None:
    """Return `raw` as a PR number, or None if it is not a plain integer.

    This value arrives inside an artifact produced by an unprivileged job that
    ran untrusted PR code, and it is interpolated into `gh api` REST paths.
    Without this check a value such as `1/../../repos/owner/other/issues/1`
    would redirect the privileged token's writes to another resource.
    `str()` of a bool, float, list, dict or None never matches the pattern.
    """
    text = str(raw).strip()
    return text if re.fullmatch(r"[1-9][0-9]{0,9}", text) else None


def pr_belongs_to_run(pr_number: str) -> bool:
    """Confirm the artifact's PR number matches this workflow_run's head SHA.

    A numeric check alone still lets a crafted artifact aim the bot's
    privileged comment writes at an unrelated PR. EXPECTED_HEAD_SHA comes from
    the trusted workflow_run event, so requiring it to equal the PR's current
    head commit binds the review to the PR that actually produced it.
    """
    expected_sha = os.environ.get("EXPECTED_HEAD_SHA", "").strip()
    if not expected_sha:
        print("EXPECTED_HEAD_SHA is not set; refusing to post.", file=sys.stderr)
        return False

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    try:
        actual_sha = run_gh(
            "api",
            f"repos/{repo}/pulls/{pr_number}",
            "--jq", ".head.sha",
        ).strip()
    except (subprocess.CalledProcessError, OSError):
        print(f"Could not resolve PR #{pr_number}", file=sys.stderr)
        return False

    if actual_sha != expected_sha:
        print(
            f"PR #{pr_number} head is {actual_sha or '<unknown>'} but this run "
            f"was triggered for {expected_sha}; refusing to post.",
            file=sys.stderr,
        )
        return False
    return True


def cmd_review() -> None:
    """Read review_context.json, call Claude, post PR comment."""
    context_path = review_context_path()
    if not context_path.exists():
        print(f"{context_path} not found", file=sys.stderr)
        sys.exit(1)

    data = json.loads(context_path.read_text())

    if data.get("skip"):
        print("No schema files were changed, nothing to review.")
        return

    raw_pr_number = data.get("pr_number")
    pr_number = parse_pr_number(raw_pr_number)
    if pr_number is None:
        print(f"Refusing malformed PR number: {raw_pr_number!r}", file=sys.stderr)
        sys.exit(1)
    if not pr_belongs_to_run(pr_number):
        sys.exit(1)
    ctx = data["compiled_context"]

    has_content = bool(
        ctx.get("objects")
        or ctx.get("classes")
        or ctx.get("profiles")
        or ctx.get("dictionary_attributes")
    )
    has_changelog = any(_is_changelog_file(f) for f in data["changed_files"])
    has_precheck = bool(data.get("normative_precheck"))

    if not has_content and not has_changelog and not has_precheck:
        print("No reviewable content, skipping.")
        return

    import anthropic

    print("Checking for previous review comment...")
    bot_comments = fetch_bot_comments(pr_number)
    existing_id, existing_body = bot_comments.get(COMMENT_MARKER, (None, ""))
    previous_review = strip_review_preamble(existing_body) if existing_body else None
    if previous_review:
        print(f"Found previous review ({len(previous_review)} chars)")
    else:
        print("No previous review found (first review)")

    prompt_context = build_review_prompt(
        data,
        previous_review=previous_review,
    )

    print("Calling Claude for review...")
    client = anthropic.Anthropic()
    model = os.environ.get("CLAUDE_MODEL", DEFAULT_MODEL)

    message = client.messages.create(
        model=model,
        max_tokens=4096,
        system=SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": (
                    "Review the following OCSF schema PR changes for "
                    "description quality, LLM comprehension, and structural "
                    "anti-patterns. The objects and classes below are "
                    "COMPILED output — fully resolved with inheritance, "
                    "dictionary merging, and type enrichment applied.\n\n"
                    + prompt_context
                ),
            }
        ],
    )
    review = message_text(message)

    print("Posting review comment...")
    post_or_update_comment(pr_number, review, existing_id)

    stale_error = bot_comments.get(ERROR_MARKER)
    if stale_error:
        _delete_comment(stale_error[0])
        print(f"Cleared previous failure notice {stale_error[0]}")

    print("Done!")


def cmd_report_failure() -> None:
    """Leave a visible notice on the PR when the review run failed.

    `workflow_run` jobs are not attached to the PR's check list, so a crashed
    review is otherwise completely silent to both author and maintainers.
    """
    context_path = review_context_path()
    if not context_path.exists():
        print("No review context available; cannot identify the PR.")
        return

    try:
        data = json.loads(context_path.read_text())
    except json.JSONDecodeError:
        print("Review context is unreadable; cannot identify the PR.")
        return

    raw_pr_number = data.get("pr_number")
    if data.get("skip") or not raw_pr_number:
        return

    # Same untrusted artifact as the review path, so apply the same checks.
    # This runs as a failure handler, so decline quietly instead of exiting
    # non-zero and masking the original error.
    pr_number = parse_pr_number(raw_pr_number)
    if pr_number is None:
        print(f"Refusing malformed PR number: {raw_pr_number!r}")
        return
    if not pr_belongs_to_run(pr_number):
        return

    body = (
        f"{ERROR_MARKER}\n"
        "## Schema Description Review — not posted\n\n"
        "_The automated description review failed on this commit, so no "
        "suggestions were generated. Nothing is required of you; this notice "
        "is removed automatically once a review succeeds._\n"
    )
    run_url = os.environ.get("RUN_URL", "")
    if run_url:
        body += f"\n[View the failed workflow run]({run_url})\n"

    existing = fetch_bot_comments(pr_number).get(ERROR_MARKER)
    print(_upsert_comment(pr_number, body, existing[0] if existing else None))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in (
        "prepare", "review", "report-failure"
    ):
        print(
            "Usage: review_descriptions.py <prepare|review|report-failure>",
            file=sys.stderr,
        )
        sys.exit(1)

    if sys.argv[1] == "prepare":
        cmd_prepare()
    elif sys.argv[1] == "review":
        cmd_review()
    else:
        cmd_report_failure()


if __name__ == "__main__":
    main()
