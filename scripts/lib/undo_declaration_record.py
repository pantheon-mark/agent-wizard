"""RECORD an operator's reviewed answer about an adapter's undo step — the second half of
the one operator turn that makes a capability trialable.

What this is for
----------------
A journaled trial (apply -> verify -> undo -> verify-restored) needs TWO declarations, and
they are facts about two different objects:

  1. the ADAPTER's: that its ``undo_one`` writes the recorded PRIOR state rather than a
     relative compensating action, so re-running it after a crash converges;
  2. the CAPABILITY's: that it may be trialled at all, recorded on its descriptor entry by
     ``capability_registration.record_trial_declaration``.

Both must hold. Neither implies the other, and NEITHER IS EVER DERIVED FROM THE OTHER. What
makes them one operator turn is that one operator answer authorizes both, and the same words
are recorded with each.

The migration (:mod:`undo_declaration_migration`) delivers (1)'s declaration SITE, set to
``False``. That is deliberate and stays that way: nothing static can read an operator's
``undo_one`` and know whether it restores the prior state, so a machine-written affirmative
would be a false declaration at a gate that authorizes an external write. This module does
not change that rule; it gives the answer a HUMAN reached a way to be recorded, with the
words that authorized it kept next to it.

WHAT THIS DOES NOT DO, and must never be read as doing
------------------------------------------------------
It does not decide the answer, and it cannot check one. It reads no ``undo_one`` body, makes
no judgment about the vendor call inside it, and would record exactly the same thing whether
the undo restores the prior state or not. The judgment is the operator's, made after reading
the code; this only carries it to disk.

Enforcement ceiling: build-time plus operator-as-approver. It refuses a blank approval and
refuses the visible blank the repair command renders, so an unedited copy-paste cannot pass.
It cannot tell whose words it was handed. That bound is real and is not narrowed by anything
here.

Deliberately NOT a member of ``adapter_migrations.ADAPTER_MIGRATIONS``
---------------------------------------------------------------------
The migration set is iterated automatically by the upgrade engine. A transform that writes an
affirmative safety declaration must never be reachable that way: it runs only when an operator
invokes it and hands it their own words. It is reached from the command below.

Resolution is REUSED, never re-derived
--------------------------------------
Which class a declaration belongs on is an MRO-order question that
``undo_declaration_migration.resolve_undo_declaration_site`` already answers, and which class
a module registers is one ``capability_code_scaffold.resolve_registered_adapter_classes``
already answers. Both are imported. A recorder that decided either for itself would be a
second implementation of a classification the migration and the conformance post-condition
already share — the shared-resolver defect this package has paid for before.

Stdlib only. AST-static: the operator's module is parsed, never imported.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import List, Optional

try:  # sibling modules under wizard/scripts/lib
    from capability_code_scaffold import (  # type: ignore
        has_register_adapter_call, resolve_registered_adapter_classes,
    )
    from undo_declaration_migration import (  # type: ignore
        UNDO_DECLARATION_ATTR, UNDO_DECLARATION_DECLARED, UNDO_DECLARATION_MISSING,
        UNDO_DECLARATION_SUPERSEDED_STATUS, UNDO_DECLARATION_UNDO_NOT_FOUND,
        resolve_undo_declaration_site,
    )
except ImportError:  # pragma: no cover - direct-script invocation from another cwd
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from capability_code_scaffold import (  # type: ignore  # noqa: E402
        has_register_adapter_call, resolve_registered_adapter_classes,
    )
    from undo_declaration_migration import (  # type: ignore  # noqa: E402
        UNDO_DECLARATION_ATTR, UNDO_DECLARATION_DECLARED, UNDO_DECLARATION_MISSING,
        UNDO_DECLARATION_SUPERSEDED_STATUS, UNDO_DECLARATION_UNDO_NOT_FOUND,
        resolve_undo_declaration_site,
    )


#: The visible blank the command renders for the operator's words. Refused verbatim, for the
#: same reason the trial's own approval flag refuses its placeholder: a command copied out of
#: an instruction and run unedited must not carry the instruction's words to disk as if an
#: operator had written them.
APPROVAL_PLACEHOLDER = "<your own words about what the undo step does>"

FLAG_MODULE = "--adapter-module"
FLAG_CLASS = "--adapter-class"
FLAG_APPROVAL = "--operator-approval"


@dataclass(frozen=True)
class RecordResult:
    """Outcome of recording the undo declaration.

    source:    the replacement module source — the INPUT text unchanged on any refusal.
    recorded:  True IFF the declaration was changed to affirmative in `source`.
    reason:    plain-language account, always populated (a refusal names its repair).
    class_name: the class whose declaration was read/written, when one was resolved.
    """

    source: str
    recorded: bool
    reason: str
    class_name: Optional[str] = None


def _refuse(source: str, reason: str, class_name: Optional[str] = None) -> RecordResult:
    return RecordResult(source, False, reason, class_name)


def _own_declaration_assign(node: ast.ClassDef):
    """The class's OWN assignment of the declaration attribute, or None.

    Only a direct module-level-in-class-body ``Assign``/``AnnAssign`` counts — the same shape
    the migration writes and the same shape the resolver reads. Anything else (a conditional,
    a loop body, a ``setattr``) is not something this can rewrite in place, and it refuses
    rather than rewriting a construct it does not fully understand."""
    for stmt in node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == UNDO_DECLARATION_ATTR:
                    return stmt
        elif isinstance(stmt, ast.AnnAssign):
            if (stmt.value is not None and isinstance(stmt.target, ast.Name)
                    and stmt.target.id == UNDO_DECLARATION_ATTR):
                return stmt
    return None


def _one_line(text: str) -> str:
    """The operator's words, safe to carry in a comment: newlines and carriage returns
    collapsed to spaces. Nothing else is altered — the words are the record."""
    return " ".join(text.replace("\r", "\n").split("\n")).strip()


def plan_undo_declaration_record(
    source: str,
    *,
    operator_approval: str,
    class_name: Optional[str] = None,
) -> RecordResult:
    """Record the affirmative undo declaration in ``source``, and return the replacement.

    PURE: no filesystem access, so a caller can compose it and write once.

    Refuses — source returned unchanged — when: the operator's words are blank or are the
    rendered placeholder; the module does not parse; it registers no adapter; the class cannot
    be resolved uniquely; the declaration site is missing, superseded, or describes an
    ``undo_one`` this static walk cannot see; the declaration is not a plain literal; the
    literal is not ``False``; or the rewrite would not parse, would not re-resolve through the
    SAME resolver, or would not leave the value affirmative. Every refusal names a repair.
    """
    approval = operator_approval if isinstance(operator_approval, str) else ""
    if not approval.strip() or approval.strip() == APPROVAL_PLACEHOLDER:
        return _refuse(
            source,
            "this records a judgment about whether an undo step puts things back exactly, so "
            "it is recorded only on the operator's own words -- never on the blank the command "
            f"was printed with ({APPROVAL_PLACEHOLDER}). Replace it with your own words -- what "
            "authorizes this has to be what you said, not what was printed for you to fill in "
            "-- then run it again. If you are not sure what to put there, ask your assistant to "
            "show you the command with your own wording already in it. Nothing was changed.")

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return _refuse(
            source,
            f"this file does not parse as Python ({exc}), so nothing was changed. Repair: fix "
            "the syntax error, then re-run.")

    if not has_register_adapter_call(tree):
        return _refuse(
            source,
            "this module registers no adapter with register_adapter(...), so there is no "
            "adapter class whose undo step this could describe — nothing was changed. Repair: "
            "point the command at the module that registers the adapter.")

    resolved, ambiguous_count = resolve_registered_adapter_classes(tree)
    if class_name is not None:
        if class_name not in resolved:
            return _refuse(
                source,
                f"no uniquely-resolved registered adapter class named {class_name!r} in this "
                f"module (resolved: {sorted(resolved) or 'none'}; {ambiguous_count} "
                f"registration(s) could not be resolved). Nothing was changed. Repair: name a "
                f"class from that list with {FLAG_CLASS}.")
        target_name = class_name
    elif len(resolved) == 1:
        target_name = next(iter(resolved))
    else:
        return _refuse(
            source,
            f"this module registers {len(resolved)} adapter class(es) "
            f"({sorted(resolved) or 'none'}) and {ambiguous_count} that could not be resolved, "
            "so which one the answer is about cannot be decided here — and guessing would "
            "record a judgment about an undo step nobody was asked about. Nothing was changed. "
            f"Repair: name the class with {FLAG_CLASS}.")

    site = resolve_undo_declaration_site(tree, target_name)
    if site.status == UNDO_DECLARATION_MISSING:
        return _refuse(
            source,
            f"{target_name!r} has no place to record this yet: the declaration is not present "
            f"on {site.undo_defining_class!r}, the class that defines the undo step. Nothing "
            "was changed. Repair: run the project's upgrade, which adds the declaration there "
            "set to the safe value, then re-run this.", target_name)
    if site.status == UNDO_DECLARATION_SUPERSEDED_STATUS:
        return _refuse(
            source,
            f"{target_name!r} carries the declaration on {site.declaring_class!r}, but "
            f"{site.undo_defining_class!r} overrides the undo step below it — so that "
            "declaration describes an implementation written after it and is not read. "
            "Recording an answer there would look right and change nothing. Nothing was "
            "changed. Repair: run the project's upgrade, which re-places the declaration on "
            "the overriding class, then re-run this.", target_name)
    if site.status == UNDO_DECLARATION_UNDO_NOT_FOUND:
        return _refuse(
            source,
            f"no undo step is defined in this module for {target_name!r}, so there is nothing "
            "here for this answer to be about. Nothing was changed. Repair: point the command "
            "at the module that defines the undo step.", target_name)
    if site.status != UNDO_DECLARATION_DECLARED:  # pragma: no cover - vocabulary is closed
        return _refuse(source, f"unrecognized declaration state {site.status!r}; nothing was "
                               "changed.", target_name)

    declaring = site.declaring_class
    class_node = None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == declaring:
            class_node = node
            break
    assign = _own_declaration_assign(class_node) if class_node is not None else None
    if assign is None:
        return _refuse(
            source,
            f"the declaration on {declaring!r} is not a plain assignment this can rewrite in "
            "place. Nothing was changed. Repair: set it by hand, having read the undo step.",
            target_name)
    if not (isinstance(assign.value, ast.Constant) and assign.value.value is False):
        current = getattr(assign.value, "value", "<not a literal>")
        if current is True:
            return _refuse(
                source,
                f"{declaring!r} already records that its undo step puts things back exactly; "
                "nothing was changed and the answer already on file was not overwritten.",
                target_name)
        return _refuse(
            source,
            f"the declaration on {declaring!r} currently holds {current!r}, which is not the "
            "safe value this expects to replace, so it was left exactly as it is. Nothing was "
            "changed. Repair: set it by hand, having read the undo step.", target_name)

    lines = source.splitlines(keepends=True)
    start = assign.lineno - 1
    end = assign.end_lineno  # exclusive
    original_line = lines[start]
    indent = original_line[:len(original_line) - len(original_line.lstrip())]
    newline = "\r\n" if original_line.endswith("\r\n") else "\n"
    replacement = (
        f"{indent}# RECORDED BY THE OPERATOR, after reading the undo step. Their words:{newline}"
        f"{indent}# {_one_line(approval)}{newline}"
        f"{indent}{UNDO_DECLARATION_ATTR} = True{newline}"
    )
    rewritten = "".join(lines[:start]) + replacement + "".join(lines[end:])

    # END-STATE verification through the SAME resolver, not an enumeration of what was
    # written: a rewrite that landed somewhere the runtime will not look is the "looks
    # recorded, still ineligible" failure this check exists to catch.
    try:
        new_tree = ast.parse(rewritten)
    except SyntaxError:  # pragma: no cover - defensive
        return _refuse(source, "the rewrite would not have parsed, so nothing was changed.",
                       target_name)
    new_site = resolve_undo_declaration_site(new_tree, target_name)
    if new_site.status != UNDO_DECLARATION_DECLARED:  # pragma: no cover - defensive
        return _refuse(
            source,
            "the rewrite did not leave the answer where it will actually be read, so nothing "
            "was changed.", target_name)
    new_class = None
    for node in ast.walk(new_tree):
        if isinstance(node, ast.ClassDef) and node.name == new_site.declaring_class:
            new_class = node
            break
    new_assign = _own_declaration_assign(new_class) if new_class is not None else None
    if not (new_assign is not None and isinstance(new_assign.value, ast.Constant)
            and new_assign.value.value is True):  # pragma: no cover - defensive
        return _refuse(
            source,
            "the rewrite did not leave the answer affirmative where it is read, so nothing "
            "was changed.", target_name)

    return RecordResult(
        rewritten, True,
        f"recorded on {declaring!r} that its undo step puts things back exactly, with the "
        "operator's own words beside it. This authorizes nothing on its own: the capability "
        "must separately be declared for a trial, and every other gate still applies.",
        target_name)


def _main(argv: List[str]) -> int:  # pragma: no cover - exercised through the CLI tests
    from pathlib import Path

    opts = {FLAG_MODULE: None, FLAG_CLASS: None, FLAG_APPROVAL: None}
    usage = (f"Usage: undo_declaration_record.py {FLAG_MODULE} <adapter module path> "
             f"{FLAG_APPROVAL} '{APPROVAL_PLACEHOLDER}' [{FLAG_CLASS} <ClassName>]")
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in opts:
            if i + 1 >= len(argv):
                print(usage)
                return 2
            opts[a] = argv[i + 1]
            i += 2
        else:
            print(f"unknown argument {a!r}\n{usage}")
            return 2
    if not opts[FLAG_MODULE]:
        print(f"missing required {FLAG_MODULE}\n{usage}")
        return 2

    path = Path(opts[FLAG_MODULE])
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"REFUSED: could not read {path}: {exc}")
        return 1
    result = plan_undo_declaration_record(
        source, operator_approval=opts[FLAG_APPROVAL] or "", class_name=opts[FLAG_CLASS])
    if not result.recorded:
        print(f"REFUSED: {result.reason}")
        return 1
    path.write_text(result.source, encoding="utf-8")
    print(f"RECORDED: {result.reason}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys as _sys
    _sys.exit(_main(_sys.argv[1:]))
