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
do anything, and this says so. What it adds is narrower than "nothing knew": the
kernel finds out, loudly, at the moment it tries to run the step, so what is new
here is the TIMING -- before a trial rather than during one. And a check that
only asked whether the step EXISTS would report a freshly scaffolded capability
as ready, because the scaffold emits the symbol.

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
It deliberately mirrors those three and adds no fourth: a fourth READINESS
state would be one this check has no way to support, because these three are the
whole of what reading the source establishes. (The kernel draws finer
distinctions than three when it BINDS -- a step it cannot call is refused
separately -- but those are questions about the call shape, which this
deliberately leaves to it; see below.)

WHAT `structurally_compatible` CLAIMS, AND WHAT IT DOES NOT
-----------------------------------------------------------
It claims exactly this: the capability declares the step the project's own
kernel says it calls, and that step is not the placeholder the scaffold emits.

It is NOT a claim that the capability will run, and the verdict is not named as
though it were. Nothing this reads establishes that: the step's logic may be
wrong, half-written, or write nothing useful, and none of that is visible in
what it looks at. Naming this verdict after running would be the same overclaim this
mechanism exists to correct -- a check whose name promises more than its inputs
support.

It is also NOT a check of the call shape. The kernel checks, at the moment it
binds, that the step can accept what it is handed and that it names its inputs
in the declared order, and the kernel is the ONE implementation of that check. A
static second opinion here would be two implementations of one decision that
could disagree -- a decorated step is the obvious candidate, since what a
reader sees in the source and what the interpreter ends up holding need not
match. That case is reasoning rather than something measured here, and the
objection to a second implementation does not rest on it. So this classifier
reads the declaration for the step's NAME and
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
A verdict is about one capability and says nothing about any other. It is
INTENDED to bear on that capability's trial and its approval for live use and on
nothing else -- not on other capabilities, not on read-only work -- but that is a
property of how a caller uses it rather than something this module can enforce.
There is now one caller: the pass that writes these verdicts down for the
project, which adds bindings and decides nothing. What a refusing verdict costs a
capability is still decided further on, by the check that reads what was written,
and that check asks about one declared capability at a time.

EVERY refusal names a repair, but NOT the same repair, and anyone building an
operator surface from these needs the difference. When the capability itself is
what needs work -- there is no step, or the step is still the emitter's
placeholder -- the refusal names the two exits: write the step, or retire the
capability. When the CHECK could not run -- no kernel, an unreadable file, a
step this cannot see into -- neither exit applies, and the refusal names a
repair for the thing that actually stopped it instead. `state` is what tells
those apart: the two exits go with `ABSENT` and `PLACEHOLDER`, and only those.
An earlier version of this paragraph said both exits were named in every
refusal, which was false for every refusing path that reports `None` -- most of
them, on either way of counting: refusal sites in this file, or the shapes the
tests reach. (It first said "thirteen", a number that matched neither.)

THIS MODULE BLOCKS NOTHING BY ITSELF, and the distinction matters to whoever
wires it up. It returns verdicts and writes nothing; what a refusing verdict
costs a capability is decided by the caller.

There is exactly ONE thing it does that a caller cannot ignore, and it is said
here rather than left to be discovered: ``classify_declared_capabilities``
RAISES ``CapabilityCompatibilityError`` when it cannot read which capabilities
the project declares. It does not return an empty verdict set, because an empty
set reads as "nothing is wrong" and is indistinguishable from a project that
declares no capabilities at all. A caller running this inside a larger pass --
an update, say -- therefore has to catch that and treat it as "no capability was
cleared", never as a reason to abandon the pass. Whether the project's own
ability to update itself survives is the CALLER'S to keep; this module cannot
promise it, and an earlier version of this section wrongly did.

Stdlib only -- no third-party dependencies.
"""

import ast
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
#: Note for a later change: the engine is expected to reach this classifier in
#: turn, and when it does there are TWO cycles to close, not one --
#: `adapter_migrations` -> here -> `upgrade_reconcile` -> `adapter_migrations`,
#: and `adapter_migrations` -> here -> `capability_code_scaffold` ->
#: `adapter_migrations`, since the scaffold imports it at module scope too. One
#: deferral closes both: the ENGINE-side import is the one that moves into the
#: function that uses it -- the convention this toolkit already follows where two
#: modules need each other -- because binding both at module scope would leave
#: whichever imported first holding a half-built copy of the other.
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

                              ★ WHAT A TRUE VALUE DOES NOT SAY, stated HERE
                              because this is the field a gate reads and the
                              field an operator-facing sentence gets built from.
                              It says the step is declared and is not the
                              emitter's placeholder. It says NOTHING about the
                              step's call shape -- not that its inputs are named
                              as the kernel declares them, not that they are in
                              that order, not that it can accept what the kernel
                              hands it. The kernel checks all of that as it
                              binds, and is the ONE implementation of that check;
                              a second, static opinion here could disagree with
                              it. So a step whose parameters are misnamed or
                              swapped IS `structurally_compatible` by this field
                              and is still refused, in plain language, at the
                              moment it would have run. Do not build a sentence
                              on this field that promises the capability will
                              run.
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
            "worked out. Fix step: update this project with the wizard so it "
            "carries the current version of that file.") from exc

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
        # THE ONE CAUSE HERE THAT RE-RUNNING CANNOT CLEAR, which is why this
        # sentence names a version update and deliberately does NOT name the
        # re-run command the stale-verdict refusals name. Found-zero is the state
        # of every project whose copy of that file predates the declaration --
        # i.e. every project already deployed before it existed -- and a re-run
        # reads the same file and writes the same refusal. Sending an operator to
        # a command that completes cleanly and changes nothing is worse than
        # refusing: it teaches them the instruction was followed.
        #
        # The bound is disclosed rather than left to be discovered, because the
        # update this names can only be applied once a version carrying the
        # declaration has been released, and the wizard refuses an update when
        # there is nothing newer to apply. Phrased as a condition, never as
        # "no such version exists yet": that would be a claim with an expiry
        # date, shipped into an operator's project, and it would read as false
        # the moment one is released.
        raise CapabilityCompatibilityError(
            "this project's copy of the file that runs capabilities does not "
            f"say, exactly once, what it expects of a capability (found "
            f"{len(values)} statements of it). Fix step: update this project "
            "with the wizard so it carries the current version of that file. "
            "Running this check again will not clear it on its own. If the "
            "wizard tells you there is no newer version to apply, then the "
            "version that carries this has not been released yet, and there is "
            "nothing further you can do about it for now.")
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


def kernel_runner_path(project_root: Any) -> Path:
    """Where this project's own copy of the file that runs capabilities lives.

    One spelling of that join, so a caller that needs the same file -- to bind a
    recorded verdict to the exact bytes of the contract it was made against, say
    -- asks here rather than rebuilding the path beside this module's own."""
    return (Path(project_root) / DEFAULT_EXTERNAL_WRITE_REL
            / KERNEL_RUNNER_BASENAME)


def _read_declared_entrypoint_symbol(project_root: Path) -> str:
    """The name of the step the PROJECT'S OWN kernel says it calls."""
    path = kernel_runner_path(project_root)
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


#: Returned by ``_bound_names`` for ``from x import *``, which may bind ANY name
#: and says which ones nowhere in this file. Not a legal identifier, so it can
#: never collide with a real one. Callers must keep it distinct from a name they
#: actually saw bound -- it means "possibly", and a caller that reads it as
#: "yes" states a binding this file cannot see. ``_resolve_step`` keeps that
#: distinction as a separate outcome; see its ``_STEP_MAYBE_IMPORTED``.
_ANY_NAME = "*"

#: Statements that open a scope of their own. A name bound inside one is not the
#: module's, so the walk below yields them but never descends into them.
_SCOPE_OPENERS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _module_scope_statements(body: List[ast.stmt], conditional: bool = False):
    """Yield ``(statement, conditional)`` for every statement that can bind a
    name in the module's OWN scope.

    ``conditional`` is False ONLY for a statement sitting directly in the
    module's top-level statement list -- one that runs every time the file is
    imported, no exceptions. It is True for everything nested inside a
    module-level compound statement (``if`` / ``try`` / ``for`` / ``while`` /
    ``with``, and ``match`` on interpreters that have it), because such a
    statement MAY not run.

    ★ THAT DISTINCTION IS THE WHOLE POINT, and an earlier version of this file
    did not draw it. It descended into those bodies and treated what it found as
    a binding the module definitely has, justified in writing by the claim that
    those bodies "really do bind module-level names." That is true only of a
    branch that actually executes. Measured consequence: a capability whose only
    step sat under ``if False:`` or ``if TYPE_CHECKING:`` was reported as having
    a written step -- a false green, on the exact question this module exists to
    answer, for a capability the kernel would report as having no step at all.
    Nested statements are still WALKED, because a name that may be bound is not
    a name that is absent; they are just no longer vouched for.

    The descent is written generically -- statement children, then the statement
    children of non-expression helper nodes -- rather than by naming statement
    types. That is deliberate: ``except`` handlers and ``match`` cases both carry
    statement bodies without being statements themselves -- and ``match`` is the
    worked example of a named list falling behind, because it was missing from
    the one that used to be here. A generic rule cannot fall behind the same
    way, which is the argument for it; what the language adds next is a guess. It also
    keeps this readable on an interpreter whose ``ast`` has no ``Match`` at all.
    """
    for node in body:
        yield node, conditional
        if isinstance(node, _SCOPE_OPENERS):
            continue
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt):
                for pair in _module_scope_statements([child], True):
                    yield pair
            elif not isinstance(child, ast.expr):
                nested = [g for g in ast.iter_child_nodes(child)
                          if isinstance(g, ast.stmt)]
                for pair in _module_scope_statements(nested, True):
                    yield pair


def _bound_names(node: ast.AST) -> Tuple[str, ...]:
    """The names ``node`` binds when it runs.

    THE ENUMERATION IS THE CLAIM, and it is written out rather than described
    loosely, because everything downstream is allowed to say exactly this much
    about a name and no more.

    RECOGNISED: ``def`` / ``async def`` / ``class``; plain and annotated
    assignment to a bare name; ``import`` and ``from ... import``, with or
    without ``as``; and ``from ... import *``, which returns ``_ANY_NAME``
    because it may bind the step and this file cannot see whether it does.

    NOT RECOGNISED: a loop variable, a ``with ... as`` target, tuple unpacking,
    ``globals()``, or a call that installs the name while the module runs. A
    step bound one of those ways reads as absent, which is a direction this
    list is still wrong in -- known, and said plainly here rather than left for
    someone to find. It is not offered as the only one: this list is what has
    been thought of, not a proof of coverage.
    """
    if isinstance(node, _SCOPE_OPENERS):
        return (node.name,)
    if isinstance(node, ast.Assign):
        return tuple(t.id for t in node.targets if isinstance(t, ast.Name))
    if isinstance(node, ast.AnnAssign):
        if node.value is not None and isinstance(node.target, ast.Name):
            return (node.target.id,)
        return ()
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return tuple(alias.asname or alias.name.split(".")[0]
                     for alias in node.names)
    return ()


def _deleted_names(node: ast.AST) -> Tuple[str, ...]:
    """The bare names ``node`` UNBINDS. ``del propose_operations`` after a
    definition leaves the module with no step, and a resolver that only ever
    accumulated bindings would report the deleted definition as the module's."""
    if isinstance(node, ast.Delete):
        return tuple(t.id for t in node.targets if isinstance(t, ast.Name))
    return ()


#: What ``_resolve_step`` concluded. Deliberately NOT extra classification
#: states -- these are internal, and the caller maps every non-readable one onto
#: an answer this module already had: ``ABSENT``, or a ``state=None`` refusal.
#:
#: THE OUTCOMES THAT FOUND SOMETHING ARE KEPT SEPARATE BECAUSE THEY DIFFER IN
#: WHAT IS KNOWN, not merely in wording. Two of those three cannot say the step
#: is there:
#: `_STEP_CONDITIONAL` knows a statement binding it exists but not whether it
#: runs; `_STEP_MAYBE_IMPORTED` knows only that a wildcard import could have
#: brought it in. Only `_STEP_ELSEWHERE` has actually seen the name bound. A
#: single outcome for all three would force one sentence on three different
#: states of knowledge, and the sentence would have to be either the certain one
#: (wrong twice) or the hedged one (needlessly vague once).
_STEP_UNBOUND = "unbound"          # nothing seen that could bind the name
_STEP_READABLE = "readable"        # a plain top-level def, whose body can be read
_STEP_ELSEWHERE = "elsewhere"      # the name IS bound, by something unreadable here
_STEP_CONDITIONAL = "conditional"  # the last thing to bind or unbind it may not run
_STEP_MAYBE_IMPORTED = "maybe"     # a wildcard import may or may not have bound it


def _resolve_step(tree: ast.Module,
                  entrypoint_symbol: str) -> Tuple[str, Optional[ast.AST]]:
    """``(outcome, definition)`` for ``entrypoint_symbol`` at module scope.

    LAST WINS, in source order, over both bindings and ``del``. That is not a
    guess between candidates -- it is the rule the interpreter applies, so this
    answers about the object the kernel would actually be handed. A later
    unconditional ``def`` really does overwrite anything before it, whether or
    not the earlier thing ran.

    ★ ONLY AN UNCONDITIONAL BINDING IS VOUCHED FOR. If the last statement to
    touch the name is nested inside a module-level compound statement, the
    outcome is ``_STEP_CONDITIONAL``: the name may or may not end up bound, and
    which it is depends on something that has not happened yet. This module's
    doctrine is that nothing passes by default, so a binding that cannot be
    vouched for does not produce a written verdict -- it produces a refusal
    saying the question could not be answered, which is what this module already
    does everywhere else it cannot see.

    That is narrower than reading the branch anyway, and deliberately so: three
    measured shapes -- ``if False:``, ``if TYPE_CHECKING:``, and a ``def``
    followed by ``del`` -- each read as a written step under the wider rule,
    while the kernel would find no step at all.

    It is also NOT a rule of "unconditional bindings only," which would refuse a
    legitimate ``try: from ._fast import propose_operations / except ImportError:
    from ._slow import propose_operations`` fallback by calling it absent. Both
    arms genuinely bind; what this cannot do is read the body of whichever wins.
    So that shape resolves as conditional -- refused, but never told that the
    step is missing.

    ★ A WILDCARD IMPORT IS ITS OWN OUTCOME, and the reason is the whole subject
    of this module. ``from x import *`` may bind the step or may not; which it
    does lives in a file this never opens. Folding it in with a binding that was
    actually SEEN would put the sentence "this capability does have a step" in
    front of an operator whose ``_steps`` module contains no such thing --
    stating as fact something the code explicitly cannot establish. It gets
    ``_STEP_MAYBE_IMPORTED``, and a sentence that hedges to match.
    """
    outcome = _STEP_UNBOUND
    definition = None
    for node, conditional in _module_scope_statements(tree.body):
        names = _bound_names(node)
        names_it = entrypoint_symbol in names
        may_bind_anything = _ANY_NAME in names
        unbinds = entrypoint_symbol in _deleted_names(node)
        if not (names_it or may_bind_anything or unbinds):
            continue
        if conditional:
            outcome, definition = _STEP_CONDITIONAL, None
        elif unbinds:
            outcome, definition = _STEP_UNBOUND, None
        elif not names_it:
            outcome, definition = _STEP_MAYBE_IMPORTED, None
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            outcome, definition = _STEP_READABLE, node
        else:
            outcome, definition = _STEP_ELSEWHERE, None
    return outcome, definition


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
    decision: nothing else in this module decides it, and a consumer wanting it
    decided is meant to come through here rather than read source for itself.
    (It is reached through ``classify_declared_capabilities`` by the pass that
    records these verdicts for the project -- see the module docstring.)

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

    outcome, step = _resolve_step(tree, entrypoint_symbol)
    if outcome == _STEP_UNBOUND:
        return CapabilityCompatibility(
            capability_id=capability_id, state=ABSENT,
            structurally_compatible=False,
            reason=(f"`{capability_id}` has no step that works out what to "
                    f"change -- nothing this can find in its own file provides "
                    f"a `{entrypoint_symbol}`, so it has nothing to propose. "
                    f"{_EXITS}"))
    if outcome == _STEP_ELSEWHERE:
        # Bound for certain, but not by anything whose body this can read --
        # brought in from another file, or built when the module runs. Saying it
        # is missing would deny a step the operator may well have written;
        # saying it is finished would vouch for code never looked at. Neither.
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,
            reason=(f"`{capability_id}` does have a step called "
                    f"`{entrypoint_symbol}`, but it is not written out in this "
                    "capability's own file -- it is brought in from somewhere "
                    "else, or built while the file runs -- so there is no way to "
                    "tell from here whether it has been finished. Fix step: this "
                    f"capability needs to be rebuilt so that `{entrypoint_symbol}` "
                    "is written as an ordinary function at the top level of its "
                    "own file."))
    if outcome == _STEP_MAYBE_IMPORTED:
        # A wildcard import MIGHT have brought the step in. Saying it did would
        # assert something only the other file knows, and this never opens it;
        # saying nothing is here would deny a step that may well exist. The
        # sentence hedges because the knowledge does.
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,
            reason=(f"`{capability_id}` may or may not have a step called "
                    f"`{entrypoint_symbol}`: its file pulls in everything from "
                    "somewhere else at once, so this cannot see whether a step "
                    "is among what it pulls in. Fix step: this capability needs "
                    f"to be rebuilt so that `{entrypoint_symbol}` is written as "
                    "an ordinary function at the top level of its own file."))
    if outcome == _STEP_CONDITIONAL:
        # Written, but under something that may or may not happen -- so whether
        # this capability ends up with a step at all is not settled by its
        # source. Vouching for it would be the false green this check exists to
        # prevent, and calling it missing would deny a step that was written.
        return CapabilityCompatibility(
            capability_id=capability_id, state=None,
            structurally_compatible=False,

            reason=(f"`{capability_id}` may or may not have a step called "
                    f"`{entrypoint_symbol}` when it runs: one is written, "
                    "brought in, or removed again inside something conditional, "
                    "so whether it is there at all depends on what happens as "
                    "the file loads -- and there is no way to tell from here "
                    "whether it has been finished. Fix step: this "
                    f"capability needs to be rebuilt so that `{entrypoint_symbol}` "
                    "is written as an ordinary function at the top level of its "
                    "own file, not inside a condition."))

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
                "and it is written rather than left as a placeholder. Whether "
                "that step takes what this project hands it is checked when it "
                "runs, not here."))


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

    RAISES ``CapabilityCompatibilityError`` -- it does not return -- when the
    declared inventory itself cannot be read. This is the ONE way this function
    fails differently from ``classify_capability``, which turns every failure
    into a refusing verdict, and a caller inside a larger pass owes it a
    ``try/except``: see this module's docstring, "BLOCKING IS PER-CAPABILITY",
    for what that except branch must and must not do.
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
