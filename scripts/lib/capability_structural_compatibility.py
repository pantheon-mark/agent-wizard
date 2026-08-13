"""The ONE classifier for whether a capability provides the step the kernel
calls -- read statically, from source, never by running operator code.

THE QUESTION IT ANSWERS
-----------------------
A capability's proposal step is the one part of a capability a machine must not
write: it is the domain logic that decides what to change, and only a human
knows what that is. The scaffold therefore emits it as a stub that raises, and
leaves it. Everything else about a capability -- its adapter, its contract, its
read-only facade, its zone membership -- is emitted complete and wired.

So a project can be entirely gate-clean and still have a capability that cannot
do anything, and until this existed nothing said so before a trial was
attempted. Worse, a check that only asked whether the step EXISTS would report a
freshly scaffolded capability as ready, because the scaffold emits the symbol.

THE THREE STATES ARE THE KERNEL'S OWN THREE, not a taxonomy invented here
-------------------------------------------------------------------------
The kernel that runs a capability already distinguishes exactly three outcomes,
and says each of them in plain language:

  absent       there is no step to bind at all;
  placeholder  the step is there and raises the not-written-yet exception the
               scaffold emits, which the kernel turns into "this capability has
               not been finished yet";
  implemented  the step is there and is something other than that stub.

This classifier answers the same question at build time, before a trial is
attempted, so the operator learns it from a check rather than from a failed run.
It deliberately mirrors those three and adds no fourth: a fourth state here
would be a distinction the thing that actually runs cannot make.

WHAT `structurally_compatible` CLAIMS, AND WHAT IT DOES NOT
-----------------------------------------------------------
It claims exactly this: the capability declares the step the project's own
kernel says it calls, and that step is not the placeholder the scaffold emits.

It is NOT a claim that the capability will run, and the verdict is not named as
though it were. Nothing readable from source can establish that: the step's
logic may be wrong, half-written, or write nothing useful, and none of that is
visible here. Naming this verdict after running would be the same overclaim this
mechanism exists to correct -- a check whose name promises more than its inputs
support.

It is also NOT a check of the call shape. The kernel checks, at the moment it
binds, that the step can accept what it is handed and that it names its inputs
in the declared order, and the kernel is the ONE implementation of that check. A
static second opinion here would be two implementations of one decision that
could disagree -- for instance about a decorated step, where only the running
one is right. So this classifier reads the declaration for the step's NAME and
leaves the call shape to the code that does the calling.

WHY THE CONTRACT IS READ OFF THE PROJECT'S OWN KERNEL
-----------------------------------------------------
The declaration is read from the kernel module inside the operator's project --
the very file that will bind the capability -- and not from the toolkit's own
copy of it. Those are two files, and a project can be running an older kernel
than the toolkit that is checking it; joining on the toolkit's copy would answer
about a kernel that is not installed. Reading the project's own kernel makes the
checker and the runner the same statement of one contract.

A project whose kernel does not declare the contract therefore cannot be
answered, and refuses. That refusal is not a dead end: installing the current
toolkit's own machinery is what puts the declaration there, and the refusal says
so.

AST-STATIC, ALWAYS
------------------
This runs under a different interpreter from the operator's project, and
importing a capability module executes whatever is in it. Everything here is
`ast.parse` on text.

IT NEVER WRITES ANYTHING
------------------------
Not the file, not the step, not a declaration that the step is fine. The step is
the human-owned part; a machine writing it -- or writing an affirmative on its
behalf -- would be manufacturing the one thing a person is supposed to supply.

BLOCKING IS PER-CAPABILITY
--------------------------
A verdict is about one capability. It bears on that capability's trial and its
approval for live use, and on nothing else: not on other capabilities, not on
read-only work, and not on the project's own ability to update itself. Both
exits are named in every refusal -- write the step, or retire the capability.

Stdlib only -- no third-party dependencies.
"""

import ast
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from capability_code_scaffold import (
    DEFAULT_CAPABILITIES_REL, DEFAULT_EXTERNAL_WRITE_REL,
    CapabilityCodeScaffoldError, declared_entrypoint_stub,
    module_stem_from_canonical_id,
)
#: The declared capability inventory, project-root-relative -- IMPORTED from the
#: toolkit module that already owns this path, never spelled again here. The
#: emitted side of the project states this path in more than one module already;
#: a fresh spelling on the toolkit side would add one more place for it to drift.
#:
#: Note for a later change: the module it comes from is the upgrade engine, and
#: the engine is expected to reach this classifier in turn. When it does, the
#: engine-side import is the one that has to be deferred into the function that
#: uses it -- the convention this toolkit already follows where two modules need
#: each other -- because binding both at module scope would leave whichever
#: imported first holding a half-built copy of the other.
from upgrade_reconcile import (
    CAPABILITY_DESCRIPTOR_SET_REL as DESCRIPTOR_SET_REL,
)

#: The kernel module that declares what it resolves on a capability module. A
#: test pins this name to the set of lib files a build actually emits, so a
#: rename cannot leave this pointing at a file no project has.
KERNEL_RUNNER_BASENAME = "capability_runner.py"

#: The name of the kernel's own declaration, and the key on it naming the step.
#: Spelled here because the whole point is to find a symbol in text without
#: importing the module that defines it -- there is no earlier constant to read.
ABI_DECLARATION_NAME = "CAPABILITY_MODULE_ABI"
ENTRYPOINT_SYMBOL_KEY = "entrypoint_symbol"

#: The three states, mirrored from the kernel. There is no fourth. When the
#: question cannot be answered at all the state is ``None`` -- an absence of an
#: answer, not another answer -- and the verdict still refuses.
ABSENT = "absent"
PLACEHOLDER = "placeholder"
IMPLEMENTED = "implemented"

_EXITS = ("Either write that step's logic, or retire the capability if it is "
          "no longer wanted.")


class CapabilityCompatibilityError(Exception):
    """Raised when this check cannot be performed at all -- never to report that
    a capability failed it. A capability that fails is a verdict; a check that
    could not run is not a verdict, and returning one would be a definite answer
    to a question nobody asked."""


@dataclass(frozen=True)
class CapabilityCompatibility:
    """One capability's verdict.

    capability_id:            the declared identity this is about.
    state:                    ``ABSENT`` / ``PLACEHOLDER`` / ``IMPLEMENTED``, or
                              ``None`` when the question could not be answered.
    structurally_compatible:  true ONLY for ``IMPLEMENTED``. Every other value of
                              ``state``, including ``None``, is false -- silence
                              refuses, and there is no path through this module
                              that produces a true verdict without having read a
                              written step.
    reason:                   plain language, for someone who cannot read a
                              traceback, naming what was found and what to do.
    """

    capability_id: str
    state: Optional[str]
    structurally_compatible: bool
    reason: str


def read_capability_module_abi(kernel_runner_source: str) -> Dict[str, Any]:
    """Recover the kernel's declaration from its source TEXT.

    The declaration is a plain literal assigned once at module scope, precisely
    so it can be recovered this way -- parse, find the assignment, evaluate the
    literal. No import, no interpreter, nothing from the kernel executed.

    Refuses rather than guesses on all four ways this can go wrong: source that
    does not parse, no such declaration, more than one (picking either would be
    a guess about which the kernel means), and a value that is not a plain
    literal -- a computed value would need the interpreter this exists to avoid.
    """
    try:
        tree = ast.parse(kernel_runner_source)
    except SyntaxError as exc:
        raise CapabilityCompatibilityError(
            "this project's copy of the file that runs capabilities could not "
            "be read as Python, so what it expects of a capability cannot be "
            "worked out") from exc

    values = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == ABI_DECLARATION_NAME
               for t in targets):
            values.append(node.value)

    if len(values) != 1:
        raise CapabilityCompatibilityError(
            "this project's copy of the file that runs capabilities does not "
            f"say, exactly once, what it expects of a capability (found "
            f"{len(values)} statements of it). Fix step: update this project "
            "with the wizard so it carries the current version of that file.")
    try:
        declaration = ast.literal_eval(values[0])
    except (ValueError, SyntaxError, TypeError) as exc:
        raise CapabilityCompatibilityError(
            "what this project's copy of the file that runs capabilities "
            "expects of a capability is not written in a form that can be read "
            "without running it, and running it is not safe here. Fix step: "
            "update this project with the wizard so it carries the current "
            "version of that file.") from exc
    if not isinstance(declaration, dict) or not declaration.get(ENTRYPOINT_SYMBOL_KEY):
        raise CapabilityCompatibilityError(
            "this project's copy of the file that runs capabilities does not "
            "name the step it calls on a capability. Fix step: update this "
            "project with the wizard so it carries the current version of "
            "that file.")
    return declaration


def _read_declared_entrypoint_symbol(project_root: Path) -> str:
    """The name of the step the PROJECT'S OWN kernel says it calls."""
    path = (Path(project_root) / DEFAULT_EXTERNAL_WRITE_REL
            / KERNEL_RUNNER_BASENAME)
    try:
        source = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CapabilityCompatibilityError(
            "this project does not have the file that runs capabilities, so "
            "there is nothing to check a capability against. Fix step: update "
            "this project with the wizard, which installs it.") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise CapabilityCompatibilityError(
            "this project's copy of the file that runs capabilities could not "
            "be read, so what it expects of a capability cannot be worked out. "
            "Fix step: check that file is readable, then run this again."
        ) from exc
    return read_capability_module_abi(source)[ENTRYPOINT_SYMBOL_KEY]


def _top_level_step(tree: ast.Module, entrypoint_symbol: str) -> Optional[ast.AST]:
    """The module-scope binding of ``entrypoint_symbol``, or None.

    LAST one wins, matching what the interpreter would hand the kernel if a
    module defined the step twice -- that is not a guess between candidates, it
    is the rule Python itself applies. Anything bound at module scope counts as
    a binding here, including a non-function; the caller distinguishes those,
    because "there is no step" and "there is something here this cannot read"
    are different answers.
    """
    found = None
    for node in tree.body:
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == entrypoint_symbol):
            found = node
        elif isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == entrypoint_symbol
                   for t in node.targets):
                found = node
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name) and node.target.id == entrypoint_symbol:
                found = node
    return found


def _is_emitter_stub(step: ast.AST, stub: Any) -> bool:
    """True when ``step`` is still the stub the emitter writes.

    The shape compared against is the emitter's OWN -- ``stub`` comes from the
    emitter reading its own template -- so this recognises "not written yet"
    without holding a copy of what the emitter writes. Reword the stub's
    docstring or its message and this keeps working; replace the stub with real
    logic and the emitter refuses to describe it, which is loud rather than
    quietly wrong.

    The test is that the step does nothing but raise the emitter's
    not-written-yet exception, which is also exactly what the kernel keys on
    when it runs one: a step that raises it unconditionally cannot propose
    anything, whatever else its text says. Its docstring is skipped -- prose is
    not behaviour -- and its arguments are not looked at, because a step being
    unwritten has nothing to do with what it would have taken.
    """
    body = list(step.body)
    if (body and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Raise):
        return False
    raised = body[0].exc
    if isinstance(raised, ast.Call):
        raised = raised.func
    return isinstance(raised, ast.Name) and raised.id == stub.unimplemented_exception


def classify_capability(project_root: Any, capability_id: str) -> CapabilityCompatibility:
    """Classify ONE declared capability. The single implementation of this
    decision -- everything else in this module, and every consumer of it, comes
    through here.

    Reads two files and runs nothing: the project's own kernel, for the name of
    the step it calls, and the capability's own module, for what is bound to
    that name.
    """
    try:
        entrypoint_symbol = _read_declared_entrypoint_symbol(Path(project_root))
    except CapabilityCompatibilityError as exc:
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,
            reason=(f"`{capability_id}` cannot be checked yet: {exc}"))

    module_path = (Path(project_root) / DEFAULT_CAPABILITIES_REL
                   / f"{module_stem_from_canonical_id(capability_id)}.py")
    # os.stat, not a truth-test on the path: an existence test reports a file it
    # was not allowed to look at as a file that is not there, which turns "this
    # could not be checked" into the definite answer "there is nothing here."
    try:
        os.stat(str(module_path))
    except FileNotFoundError:
        return CapabilityCompatibility(
            capability_id=capability_id, state=ABSENT,
            structurally_compatible=False,
            reason=(f"`{capability_id}` is declared but its code has not been "
                    f"built yet, so there is no step that works out what to "
                    f"change. {_EXITS}"))
    except OSError:
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,
            reason=(f"`{capability_id}`'s code could not be looked at, so there "
                    "is no way to tell whether the step that works out what to "
                    "change has been written. Fix step: check that this "
                    "capability's file, and the folder holding it, can be read, "
                    "then run this again."))

    try:
        source = module_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,
            reason=(f"`{capability_id}`'s code could not be read, so there is "
                    "no way to tell whether the step that works out what to "
                    "change has been written. Fix step: check that file can be "
                    "read, then run this again."))
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,
            reason=(f"`{capability_id}`'s code could not be read as Python, so "
                    "there is no way to tell whether the step that works out "
                    "what to change has been written -- and it could not run "
                    "either way. Fix step: this capability needs to be rebuilt."))

    step = _top_level_step(tree, entrypoint_symbol)
    if step is None:
        return CapabilityCompatibility(
            capability_id=capability_id, state=ABSENT,
            structurally_compatible=False,
            reason=(f"`{capability_id}` has no step that works out what to "
                    f"change, so it has nothing to propose. {_EXITS}"))
    if not isinstance(step, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,
            reason=(f"`{capability_id}`'s step that works out what to change is "
                    "not written as an ordinary function, so there is no way to "
                    "tell from its code whether it has been finished. Fix step: "
                    "this capability needs to be rebuilt so that step is an "
                    "ordinary function."))

    try:
        stub = declared_entrypoint_stub(entrypoint_symbol)
    except CapabilityCodeScaffoldError:
        # Two ways to land here, and both mean the same thing for this check:
        # the emitter's own stub is no longer a stub it can describe, or this
        # project's kernel calls a step this wizard does not write. Either way
        # an unwritten step cannot be told from a written one. Refusing is the
        # only honest answer -- the alternative is calling every capability
        # written, which is a pass granted because a check stopped working.
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,
            reason=(f"`{capability_id}` could not be checked: this wizard cannot "
                    "describe what an unfinished version of this capability's "
                    f"`{entrypoint_symbol}` step would look like, so it cannot "
                    "tell a finished one from an unfinished one. Fix step: "
                    "update this project with the wizard, then run this again."))

    if _is_emitter_stub(step, stub):
        return CapabilityCompatibility(
            capability_id=capability_id, state=PLACEHOLDER,
            structurally_compatible=False,
            reason=(f"`{capability_id}` has not been finished yet -- the step "
                    "that works out what to change is still a placeholder, so "
                    f"it would stop rather than propose anything. {_EXITS}"))

    return CapabilityCompatibility(
        capability_id=capability_id, state=IMPLEMENTED,
        structurally_compatible=True,
        reason=(f"`{capability_id}` has a step that works out what to change, "
                "and it is written rather than left as a placeholder."))


def _load_declared_inventory(project_root: Path) -> List[Any]:
    """The declared capability inventory, or a refusal.

    Fail-CLOSED where the toolkit's other reader of this file is fail-safe, and
    the difference is deliberate rather than an oversight: a reader that turns
    an unreadable inventory into an empty one is right for a reporting pass and
    wrong for a check, because "no capabilities are declared" and "the list of
    declared capabilities could not be read" would then be the same answer, and
    one of them means nothing was checked.

    A genuinely missing file is NOT a refusal: a system that writes back to
    nothing declares no capabilities and has no inventory file, which is a
    complete and true answer.
    """
    path = Path(project_root) / DESCRIPTOR_SET_REL
    try:
        os.stat(str(path))
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise CapabilityCompatibilityError(
            "the list of this project's capabilities could not be looked at, "
            "so which capabilities to check is unknown. Fix step: check that "
            f"{DESCRIPTOR_SET_REL} can be read, then run this again.") from exc
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise CapabilityCompatibilityError(
            "the list of this project's capabilities could not be read, so "
            "which capabilities to check is unknown. Fix step: repair "
            f"{DESCRIPTOR_SET_REL}, then run this again.") from exc
    if not isinstance(entries, list):
        raise CapabilityCompatibilityError(
            "the list of this project's capabilities is not a list, so which "
            f"capabilities to check is unknown. Fix step: repair "
            f"{DESCRIPTOR_SET_REL}, then run this again.")
    return entries


def classify_declared_capabilities(project_root: Any) -> List[CapabilityCompatibility]:
    """Classify every capability the project DECLARES.

    The population is the declared inventory and never a listing of the
    capabilities folder. Those two sets can differ -- a file can be left behind,
    or a capability declared before its code exists -- and if the checker walked
    files while the kernel resolves declarations, the set being checked and the
    set being run would be two things that have to agree.

    Every entry produces a verdict, including one whose identity cannot be read:
    dropping it would leave a declared capability nothing can ever block.
    """
    verdicts = []
    for entry in _load_declared_inventory(Path(project_root)):
        capability_id = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(capability_id, str) or not capability_id.strip():
            verdicts.append(CapabilityCompatibility(
                capability_id="", state=None, structurally_compatible=False,
                reason=("One of the capabilities in this project's list does "
                        "not say which capability it is, so it cannot be "
                        "checked. Fix step: give that entry the same name the "
                        f"capability uses everywhere else, in {DESCRIPTOR_SET_REL}.")))
            continue
        verdicts.append(classify_capability(project_root, capability_id))
    return verdicts
