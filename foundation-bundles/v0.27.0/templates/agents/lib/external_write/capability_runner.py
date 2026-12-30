"""Kernel-as-runner: the sealed kernel RUNS a capability and INJECTS what it
needs (Cut 1.6 / bundle v0.20.0, Task 5 -- the keystone).

The defect this closes (F-VAL19-5, SEV-HIGH)
--------------------------------------------
A bespoke bulk writer that must READ external data to build its proposal had no
sanctioned way to obtain a read-only client. The only builder was an
adapter-class method, and CAPABILITY-zone code importing the adapter is an
``adapter_module_import`` violation. **A writer that complied could not read; a
writer that read could not comply.** Under the coarse presence-of-violation gate that made
acceptance permanently unreachable project-wide.

STEP 0 (the build-side validation record)
proved this was NOT a legacy-estate problem: a FRESHLY scaffolded capability
shared it. Of the four possible entrypoint shapes, three are scan-blocked and
the only compliant one is functionally dead (its client is necessarily ``None``;
the first read raises ``AttributeError``).

Why INVERSION rather than a provisioning function
-------------------------------------------------
The root cause is not a missing function -- it is that the scaffold emitted
three files that cannot run and deferred the credential seam to "whoever wires
this capability's entrypoint together", into the one zone where that seam is
illegal. Handing capability code a provisioner would legalise the seam; moving
the wiring into the kernel DELETES it.

Both cross-vendor advisors split on the question as posed (facade vs frozen
snapshot) but, when asked to ignore that framing entirely, independently
proposed this same shape (gpt-5.5's "Proposal Kernel", gemini's "Inverted
Entrypoint"). See the build-side validation record and
the disposition in the build-side validation record § D-1.

``capability_api`` gains NO new export: capability code never asks for anything,
so the property that module's docstring asserts is untouched.

Why op_kind is DERIVED, never passed (do not "simplify" this)
-------------------------------------------------------------
A caller-supplied ``op_kind`` would let a capability built for one surface
request a facade for another and read across surfaces -- write isolation fixed,
read isolation left horizontally open (gemini's regret-mode finding). Here the
kernel reads ``OP_KIND`` from the capability module it is actually running, so
requesting someone else's surface is not merely disallowed, it is
unrepresentable: a capability would have to change its own declared OP_KIND,
which changes its identity, breaks the 4-way capability-identity invariant, and is
visible at build time.

Honesty bound (do not overclaim)
--------------------------------
This removes the raw read-only client from the sanctioned path and removes the
only reason for capability code to import the adapter. It is NOT a structural
guarantee that capability code cannot recover a read-only client in-process:
``read_facade.py``'s disclosed residuals are unchanged -- ``facade._read`` accepts
arbitrary method names (``read_facade.py`` ~:367-397) and ``_WRAPPED_CLIENTS`` is
import-reachable (~:58-63). Both leak the READ-ONLY client only, never the
write-capable credential, and both sit inside this package's stated ceiling:
build-time + operator-as-approver, NOT a runtime/OS sandbox.

Stdlib only -- no third-party dependencies.
"""

from __future__ import annotations

import importlib
import inspect
import sys
from pathlib import Path
from typing import Any, List, Optional

# sys.path bootstrap: mirrors every sibling module's own convention (scan.py,
# capability_health.py, capability_invariants.py, trial_executor.py, ...) so the
# ``external_write.*`` imports below resolve when this file is RUN as a script.
#
# It is not optional here and it is not cosmetic. The command this module's own
# CLI block documents -- and that the emitted capability scaffold prints into
# every operator project -- is run from the project root, which puts only
# ``agents/lib/external_write`` on the path, not ``agents/lib``. Without this
# block the first import below raises ``ModuleNotFoundError`` and the operator
# gets a raw traceback: the exact outcome every refusal in this module exists to
# prevent, on the one route an operator is actually told to take. This module was
# the only operator-invocable file in the package missing the block.
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    import sys as _bootstrap_sys
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in _bootstrap_sys.path:
        _bootstrap_sys.path.insert(0, _pkg_parent)

from external_write.adapter_registry import (  # noqa: E402
    ensure_adapters_registered, get_dispatch, registered_op_kinds,
)
from external_write.read_facade import build_read_facade  # noqa: E402

CAPABILITIES_DIR_REL = "agents/capabilities"
CAPABILITY_MODULE_SUFFIX = "_capability"
EXTERNAL_WRITE_PKG = "external_write"


#: THE ONE PLACE this package spells what the kernel resolves on an operator's
#: capability module. Every slot the kernel reaches for is named here, and for
#: the proposal step the COMPLETE CALL SHAPE is named too, not merely the
#: symbol -- because knowing what a step is CALLED does not tell you whether it
#: can be CALLED, and a step that cannot accept what the kernel hands it fails
#: with a raw Python error in front of someone who cannot read one.
#:
#:   op_kind_constant   the constant naming the kind of change this capability
#:                      makes (read by `declared_capability_op_kind`).
#:   surface_constant   the constant naming the outside system it writes to
#:                      (read by `declared_capability_surface`).
#:   entrypoint_symbol  the step that works out what to change.
#:   entrypoint_positional_params
#:                      the arguments the kernel passes that step, in order,
#:                      and the WHOLE of what it passes -- there are no keyword
#:                      arguments and no conditional extras. Names, not just a
#:                      count, so a reader can render the expected shape rather
#:                      than re-spelling it.
#:
#: DELIBERATELY AN AST LITERAL, and it must stay one. Every value here is a
#: plain string or tuple, so this whole declaration can be recovered by parsing
#: THIS FILE with `ast` and calling `ast.literal_eval` on the assigned value --
#: no import, no interpreter, no kernel code executed. That is what lets a
#: build-time check hold operator capability code to this same contract WITHOUT
#: importing operator code, which is not a safe thing to do: build-time tooling
#: runs under a different interpreter than an operator project's virtualenv,
#: and importing a capability module executes whatever is in it. The moment any
#: value here needs a running interpreter to evaluate -- a computed string, a
#: name lookup, a call -- that reader stops working.
CAPABILITY_MODULE_ABI = {
    "op_kind_constant": "OP_KIND",
    "surface_constant": "SURFACE",
    "entrypoint_symbol": "propose_operations",
    "entrypoint_positional_params": ("facade", "batch_id"),
}


class CapabilityRunnerError(Exception):
    """A fail-closed refusal to run a capability's proposal step. Always carries
    a plain-language, operator-facing reason -- never a raw traceback (the
    repo's "no raw errors to the operator" convention)."""


class CapabilityDeclarationError(CapabilityRunnerError):
    """The capability's module WAS located and loaded, and it does not declare
    something the kernel needs.

    A SUBCLASS, so every existing ``except CapabilityRunnerError`` keeps catching
    it and no caller changes behaviour by its introduction. It exists because two
    failures that look alike to a caller that only reads the message are different
    ANSWERS to a caller that has to decide how far a check reaches:

      * ``CapabilityRunnerError`` from the module load -- "this project has no
        capability by that name / it will not import." The capability is OUTSIDE
        the set of capabilities this project declares, so a check quantified over
        the DECLARED set has nothing to say about it.
      * ``CapabilityDeclarationError`` -- "the capability is right here, and it is
        SILENT about the thing being checked." That is inside the declared set,
        and silence inside the declared set must refuse; nothing may pass because
        a declaration is missing.

    Collapsing the two would force a caller to choose one behaviour for both, and
    either choice is wrong for the other case: refusing on the first fires on every
    project that legitimately has no such capability, and tolerating the second
    lets an undeclared value pass by default."""


def _import_capability_module(project_root: Path, capability_id: str) -> Any:
    """Import ``agents/capabilities/<capability_id>_capability.py``.

    Uses the 4-way capability-identity invariant (``capability_id == module
    stem``) rather than inferring the module from anything incidental. Mirrors
    the kernel-side importlib precedent in ``registered_adapters.py``."""
    # resolver-monopoly-exempt: a CAPABILITY module's stem is not a guess at its
    # identity -- it IS the canonical identity, by definition, because the
    # emitter owns that filename and a build-time check refuses any capability
    # whose four identity fields disagree. This holds for a CAPABILITY module's
    # stem and for NOTHING else: an adapter's or a reader's module name is
    # chosen freely and nothing pins it, so those must be resolved by asking
    # what the module declares, never by rebuilding the name from an id.
    module_stem = f"{capability_id}{CAPABILITY_MODULE_SUFFIX}"
    capabilities_dir = project_root / CAPABILITIES_DIR_REL
    source = capabilities_dir / f"{module_stem}.py"
    if not source.is_file():
        raise CapabilityRunnerError(
            f"there is no capability called `{capability_id}` in this project "
            f"(expected {CAPABILITIES_DIR_REL}/{module_stem}.py)")
    if str(capabilities_dir) not in sys.path:
        sys.path.insert(0, str(capabilities_dir))
    try:
        return importlib.import_module(module_stem)
    except Exception as exc:  # noqa: BLE001 -- turned into a plain-language refusal.
        raise CapabilityRunnerError(
            f"`{capability_id}` could not be loaded ({exc.__class__.__name__}) -- "
            "it needs to be rebuilt before it can run") from exc


#: Read OFF the declaration above rather than re-spelled here -- one name, one
#: place. Kept as a module constant because it is what the refusal and the
#: `getattr` in the function below already read, and a reader of that function
#: should not have to carry a dict subscript in their head to see which constant
#: is being resolved.
OP_KIND_CONSTANT_NAME = CAPABILITY_MODULE_ABI["op_kind_constant"]


def declared_capability_op_kind(project_root: Any, capability_id: str) -> str:
    """The kind of operation the capability with this identity DECLARES -- read off
    the capability module its own identity selects, never off an operation.

    The ONE place this project turns a trusted capability identity into that
    capability's ``OP_KIND``. Three kernel reads previously each did their own
    ``getattr`` for this constant and each re-spelled its name; they now all come
    through here, because "what kind of change does this capability make" is a
    classification, and two implementations of one classification is this package's
    most expensive recurring defect shape.

    WHY A CALLER WOULD WANT IT. An ``Operation`` carries a ``surface`` and an
    ``op_kind`` and no capability identity at all, so there is nothing on an
    operation to compare a capability identity against directly. What CAN be
    compared is what the identity's own module declares: the identity selects the
    module, and the module says which kind of change this capability makes. An
    operation of some other kind, run under a record that names THIS capability,
    does not match -- and the code that built that operation did not get to choose
    which module answers, which is what stops the comparison being a value checked
    against itself. Read the same way ``SURFACE`` already is: ``getattr`` on the
    module the identity selected, never a parse of a filename or a directory.

    LIMIT, stated rather than implied: two capabilities that genuinely declare the
    SAME op_kind are not distinguished by this value, so a caller using it to bind a
    record to an operation binds it to "a capability that makes this kind of change",
    not to a unique one. It is the strongest join available between an operation and
    a capability identity, and it is not a proof of which capability ran.

    Raises ``CapabilityRunnerError`` when there is no such capability module in this
    project or it will not load, and ``CapabilityDeclarationError`` -- a subclass --
    when the module loaded but declares no usable ``OP_KIND``. The distinction is
    load-bearing for a caller whose check is scoped to the capabilities this project
    declares; see that class's docstring."""
    module = _import_capability_module(Path(project_root), capability_id)
    op_kind = getattr(module, OP_KIND_CONSTANT_NAME, None)
    if not isinstance(op_kind, str) or not op_kind:
        raise CapabilityDeclarationError(
            f"`{capability_id}` does not declare what kind of operation it "
            "performs, so it cannot be run safely -- it needs to be rebuilt")
    return op_kind


class ReadFacadeDeclarationError(Exception):
    """The declaring module for an op_kind's read facade was located but could
    not be turned into a usable facade class.

    Carries the facts a caller needs to say something specific rather than
    generic, because the two ways this happens want different sentences and a
    caller that could not tell them apart would have to emit one vaguer message
    for both:

      relpath           — the file the declaration topology named.
      cause_class_name  — the exception class raised by IMPORTING that file, or
                          None when the file imported cleanly and simply
                          registered nothing for the op_kind.

    Deliberately NOT a `CapabilityRunnerError`: this is raised by the shared,
    op_kind-keyed resolver, which has callers that are not running a capability
    at all (the trial recovery entrypoint resolves a facade from a journal's
    op_kind, with no capability in the picture). A capability-flavoured exception
    type escaping into those callers would make them either re-word it or leak
    "this capability needs to be rebuilt" at an operator who never named one.
    """

    def __init__(self, message: str, *, relpath: str,
                 cause_class_name: Optional[str] = None) -> None:
        super().__init__(message)
        self.relpath = relpath
        self.cause_class_name = cause_class_name


def import_declared_read_facade(op_kind: str, *,
                                lib_dir: Optional[Any] = None) -> type:
    """Resolve, IMPORT and return the registered ReadFacade subclass for
    ``op_kind`` — the single implementation of that resolution.

    Three steps, in this order, none of them substitutable:

      1. the DECLARATION TOPOLOGY names which module declares a read facade for
         ``op_kind``. A filename is never an input and never a fallback: two
         files claiming the same op_kind, an unreadable file, and nothing
         declaring it at all are three different answers, and they surface as a
         ``TopologyError`` carrying which one it was.
      2. that ONE module is imported, inside its own try/except, matching
         `registered_adapters.py`'s per-module isolation.
      3. the class comes from ``read_facade.get_read_facade_class`` — the SAME
         registry accessor ``register_read_facade`` populates, and only populates
         after checking ``issubclass(..., ReadFacade)``. So whatever this returns
         is already a validated ReadFacade subclass. The declaration's ``symbol``
         is advisory (it names things in messages) and is never the source of the
         returned object: a declaration that can be located but whose symbol
         cannot be read plainly must still never hand back an unvalidated value.

    WHY THIS IS A SHARED FUNCTION rather than a step inside the capability-facing
    resolver where it started. It now has two callers with genuinely different
    inputs — a capability id, and a crashed trial's journal — and step 1's
    op_kind → module resolution is a classification. A second copy of it would be
    two paths that have to agree about which file provides read-only access for
    an operation, which is this package's most expensive recurring defect shape.
    The capability-facing wrapper keeps its own operator-facing wording; only the
    resolution is shared.

    ``lib_dir`` defaults to THIS module's own directory, and that default is
    load-bearing rather than a convenience: the resolved module is imported as
    ``external_write.<module_stem>``, so the directory scanned for declarations
    has to be the same directory that import will actually load from. Deriving it
    from a project root instead risks scanning one directory while importing from
    another — which would itself be a two-paths-must-agree defect.

    Raises ``TopologyError`` (nothing declares it / conflicting declarations /
    unreadable candidate) or ``ReadFacadeDeclarationError`` (the declaring module
    would not import, or imported and registered nothing).
    """
    from external_write.read_facade import get_read_facade_class
    from external_write.topology import build_topology

    anchor = Path(lib_dir) if lib_dir is not None \
        else Path(__file__).resolve().parent
    declaration = build_topology(anchor).find_read_facade(op_kind)

    try:
        importlib.import_module(f"{EXTERNAL_WRITE_PKG}.{declaration.module_stem}")
    except Exception as exc:  # noqa: BLE001 -- isolation, and it is REPORTED.
        raise ReadFacadeDeclarationError(
            f"{declaration.relpath} could not be loaded "
            f"({exc.__class__.__name__})",
            relpath=declaration.relpath,
            cause_class_name=exc.__class__.__name__) from exc

    facade_cls = get_read_facade_class(op_kind)
    if facade_cls is None:
        raise ReadFacadeDeclarationError(
            f"{declaration.relpath} loaded, but registered no read-only reader "
            f"for {op_kind!r}",
            relpath=declaration.relpath)
    return facade_cls


def resolve_read_facade_class(project_root: Any, capability_id: str) -> type:
    """Resolve the ReadFacade subclass for ``capability_id``'s op_kind by
    reading what the modules DECLARE, never by deriving a filename from the
    id -- and never by pulling an unvalidated object out of the declaring
    module's namespace.

    THE RESOLUTION ITSELF LIVES IN ONE PLACE, ``import_declared_read_facade``
    above: declaration topology names the module, that module is imported, and
    the class comes from the read-facade registry. This function is the
    CAPABILITY-FACING wrapper around it -- it supplies the op_kind by asking the
    capability module what it declares, and it translates each failure into the
    plain, operator-actionable sentence a capability's operator needs. It carries
    no second copy of the lookup, because "which file provides read-only access
    for this operation" is a classification and two implementations of one
    classification is this package's most expensive recurring defect.

    The directory scanned for declarations is the KERNEL module's OWN location,
    not anything derived from ``project_root`` -- see the shared resolver's
    docstring for why that is load-bearing rather than incidental.
    """
    from external_write.topology import TopologyError

    root = Path(project_root)
    op_kind = declared_capability_op_kind(root, capability_id)

    try:
        return import_declared_read_facade(op_kind)
    except TopologyError as exc:
        # Translate the build-time-audience topology message into plain,
        # operator-actionable language -- the detail stays available via
        # exception chaining, never in the sentence handed to the operator.
        # The classification (conflict / unreadable / neither) comes from
        # the exception's own attributes, set by Topology._find itself --
        # never re-derived here, so this can never drift from what _find
        # actually decided.
        if exc.conflicting_relpaths:
            raise CapabilityRunnerError(
                f"more than one file in this project claims to provide "
                f"read-only access for `{capability_id}` "
                f"({', '.join(exc.conflicting_relpaths)}), so it is unclear "
                "which one to use. One of them needs to be removed or fixed "
                "so only one remains.") from exc
        if exc.unreadable_relpaths:
            # Say only what this failure actually establishes: a file could
            # not be read, so the question cannot be answered either way. It
            # does NOT establish that the named file declares anything -- a
            # file that could not be read at all may declare nothing, and
            # claiming otherwise sends someone to repair a file that cannot
            # change the answer. The count matters too: the sentence names
            # every such file, so it may not say "one of".
            named = ", ".join(exc.unreadable_relpaths)
            subject = ("A file in this project"
                       if len(exc.unreadable_relpaths) == 1
                       else "Some files in this project")
            raise CapabilityRunnerError(
                f"`{capability_id}` cannot be set up to read yet. "
                f"{subject} ({named}) could not be read, so this check "
                f"cannot tell whether anything here provides what "
                f"`{capability_id}` needs.") from exc
        raise CapabilityRunnerError(
            f"`{capability_id}` cannot look at the outside system in "
            "read-only mode yet, so it cannot safely work out what to "
            "change -- it needs to be rebuilt") from exc
    except ReadFacadeDeclarationError as exc:
        # Two distinct facts, two distinct sentences, and the shared resolver
        # carries the classification rather than this branch re-deriving it: a
        # file that would not import needs fixing for a different reason than a
        # file that imported and registered nothing.
        if exc.cause_class_name is not None:
            raise CapabilityRunnerError(
                f"the file that provides read-only access for `{capability_id}` "
                f"({exc.relpath}) could not be loaded "
                f"({exc.cause_class_name}). It needs to be fixed before this "
                "can run.") from exc
        raise CapabilityRunnerError(
            f"{exc.relpath} loaded, but did not provide a working "
            f"reader for `{capability_id}`. It needs to be fixed before "
            "this can run.") from exc


def build_capability_read_facade(project_root: Any, capability_id: str) -> Any:
    """Resolve a READ-ONLY facade for ``capability_id``, entirely kernel-side.

    The capability never names, imports, holds, or constructs the raw client --
    it receives only the facade. ``op_kind`` is read from the capability
    module's own ``OP_KIND`` constant, never from a caller argument (see the
    module docstring).

    IT LOADS THE CONNECTORS BEFORE IT ASKS FOR ONE, and it does that HERE rather
    than in any entrypoint's ``__main__``. An adapter registers at import of its
    own module, so in a freshly-invoked process the registry answers ``None``
    for an op_kind whose adapter is enrolled and perfectly good. This is the one
    function every capability run passes through -- the CLI's, the trial's, and
    any later one -- so loading here is inherited rather than remembered, and an
    entrypoint added tomorrow THAT RUNS A CAPABILITY cannot get it wrong by
    omission. Scoped exactly that far and no further: an entrypoint that reaches
    the registry by some other route is not covered by this, and four sibling
    entrypoints load it for themselves for their own reasons.

    AND IT DOES NOT SAY "THIS CAPABILITY IS UNBUILT" WHEN WHAT IT MEANS IS
    "NOTHING IS LOADED". Those are different facts with different repairs, and
    they shared a sentence: an operator whose capability had just been built
    correctly, and had just passed its structural checks, was told it needed
    rebuilding -- and rebuilding produced the same sentence again, every time,
    because nothing about the capability was wrong. A refusal that names a
    repair which cannot clear it is a state the operator cannot leave."""
    root = Path(project_root)
    op_kind = declared_capability_op_kind(root, capability_id)

    try:
        ensure_adapters_registered()
    except Exception as exc:  # noqa: BLE001 -- turned into a plain-language refusal.
        # LOADING IS ITSELF A STEP THAT CAN FAIL, AND ITS FAILURE IS AN OPERATOR
        # -FACING ONE. The loader hard-imports the shipped connectors at its own
        # module scope, outside the per-module isolation it applies to the
        # operator-enrolled ones -- deliberately, since a project whose shipped
        # connectors will not load is broken rather than partly configured. So a
        # missing or unimportable loader raises here, and without this branch it
        # left the process as a raw traceback, from the one command an operator
        # is told to run. This sentence is raised HERE because here is where
        # "could not be loaded" is what actually happened; below, where the
        # loader succeeded, it would not be true.
        raise CapabilityRunnerError(
            f"`{capability_id}` cannot reach the outside system, and right now "
            "neither can anything else in this project: the file that loads this "
            "project's connectors (`agents/lib/external_write/"
            f"registered_adapters.py`) could not be loaded "
            f"({exc.__class__.__name__}). That is a problem with this project's "
            f"own files, not with `{capability_id}`, so rebuilding "
            f"`{capability_id}` will not change this answer. Fix step: ask for "
            "that file -- and the connector files it loads -- to be repaired. "
            "Nothing was changed and nothing was written.") from exc

    try:
        dispatch = get_dispatch(op_kind)
    except Exception as exc:  # noqa: BLE001
        raise CapabilityRunnerError(
            f"`{capability_id}` cannot reach the outside system: looking up what "
            f"handles `{op_kind}` failed ({exc.__class__.__name__}). Fix step: ask "
            "for this project's outside-system connectors to be checked. Nothing "
            "was changed and nothing was written.") from exc
    if dispatch is None:
        # TWO FACTS, TWO SENTENCES. The registry is read for what it holds, not
        # merely for whether it holds THIS -- because "nothing here at all" and
        # "nothing here for this one" send the operator to different places, and
        # only one of them is about their capability.
        #
        # Reaching HERE with nothing registered is a narrower state than the
        # branch above, and its sentence has to be narrower too: the loader
        # imported perfectly well and enrolled nothing, so this may NOT say the
        # file could not be loaded. The state is real -- an upgrade re-copies
        # that file wholesale from a bundle template, so a template that had
        # lost its shipped-connector import would land in exactly this shape.
        if not registered_op_kinds():
            raise CapabilityRunnerError(
                f"`{capability_id}` cannot reach the outside system, and right now "
                "neither can anything else in this project: no connector is loaded "
                "at all, not even the ones this project ships with. The file that "
                "loads them (`agents/lib/external_write/registered_adapters.py`) "
                "was read without any trouble and enrolled nothing, so what is "
                "missing is its contents. That is a problem with this project's "
                f"own files, not with `{capability_id}`, so rebuilding "
                f"`{capability_id}` will not change this answer. Fix step: ask for "
                "that file to be restored from this project's toolkit. Nothing was "
                "changed and nothing was written.")
        raise CapabilityRunnerError(
            f"`{capability_id}` works on `{op_kind}`, and nothing in this project "
            f"handles `{op_kind}`. Other connectors ARE loaded, so this is specific "
            f"to `{capability_id}`: the piece that talks to the outside system for "
            "it is either missing or is not switched on. Fix step: this capability "
            "needs to be rebuilt -- that re-creates that piece and switches it on. "
            "Nothing was changed and nothing was written.")

    provision = getattr(dispatch, "provision_read_only_client", None)
    if provision is None:
        # Name the ADAPTER, not a rebuild of the capability. This is a defect in
        # the adapter's shape -- the read-only reader has to be a method on the
        # registered adapter class -- and the rebuild flow carries no guidance
        # for it, so "rebuild this capability" sends the operator in a circle.
        # Same wording the upgrade uses for the same fact, deliberately.
        raise CapabilityRunnerError(
            f"`{capability_id}` cannot look at the outside system in read-only "
            "mode yet, so it cannot safely work out what to change. What is "
            f"missing is on the adapter that handles `{op_kind}`, not in "
            f"`{capability_id}` itself: that adapter class needs a read-only "
            f"reader on it. Rebuilding `{capability_id}` will not fix this -- "
            "ask for the adapter to be updated instead")
    try:
        client = provision(dispatch.instance, None)
    except Exception as exc:  # noqa: BLE001
        raise CapabilityRunnerError(
            f"`{capability_id}` could not connect to the outside system in read-only "
            "mode -- check that its access is set up, then try again") from exc
    if client is None:
        raise CapabilityRunnerError(
            f"`{capability_id}` could not obtain read-only access to the outside "
            "system -- check that its access is set up, then try again")

    facade_cls = resolve_read_facade_class(project_root, capability_id)
    return build_read_facade(op_kind, client, facade_cls)


#: Read OFF the declaration above, for the same reason its `OP_KIND` sibling is.
SURFACE_CONSTANT_NAME = CAPABILITY_MODULE_ABI["surface_constant"]


def declared_capability_surface(project_root: Any, capability_id: str) -> str:
    """The external surface the capability with this identity DECLARES — read off
    the capability module its own identity selects, never off an operation.

    The ONE place this project turns a trusted capability identity into that
    capability's ``SURFACE``. It exists so a caller that must bind an operation to
    the capability actually running has a value it did not get from the operation:
    the identity picks the module (the same 4-way identity invariant
    ``_import_capability_module`` uses for every other kernel read), and the
    constant is read off THAT module. Capability code chooses what an Operation
    carries; it does not choose what this returns, and an equality between two
    values the same code supplied would prove nothing.

    Read the same way ``OP_KIND`` already is: ``getattr`` on the module the kernel
    is running, not a parse of a filename, a directory or any other incidental
    structure. In production the module is already imported (the kernel ran the
    capability's own proposal step through it), so this is a cache hit rather than
    a fresh load.

    Raises ``CapabilityRunnerError`` — in plain language, with the repair named —
    when there is no such capability module, when it cannot be loaded, or when it
    declares no usable ``SURFACE``. It never returns a guess and never falls back
    to anything derived from an operation."""
    module = _import_capability_module(Path(project_root), capability_id)
    surface = getattr(module, SURFACE_CONSTANT_NAME, None)
    if not (isinstance(surface, str) and surface.strip()):
        raise CapabilityRunnerError(
            f"`{capability_id}` does not say which outside system it writes to, so "
            "there is nothing to check its changes against. Fix step: this "
            "capability needs to be rebuilt so that it declares the outside system "
            f"it works on (a `{SURFACE_CONSTANT_NAME}` line naming that system, at "
            "the top of its file). Nothing was changed.")
    return surface


def declared_capability_entrypoint(project_root: Any, capability_id: str) -> Any:
    """The proposal step of the capability with this identity, resolved THROUGH
    the declaration at the top of this module -- the ONE place the kernel turns
    a trusted capability identity into the callable it runs, and the one place
    that step's name and call shape are spelled.

    Read the same way ``OP_KIND`` and ``SURFACE`` already are: the identity
    selects the module, and the slot is read off THAT module by the name the
    declaration gives. Nothing is inferred from a filename or from anything else
    incidental.

    IT CHECKS THE CALL SHAPE, NOT ONLY THE NAME, and it checks it BEFORE the
    capability is called. The declaration says exactly what the kernel hands
    this step; a step that cannot accept that is refused here, in plain
    language, naming how many things the kernel passes and -- where a count is
    the whole story rather than half of it -- how many this one needs. Without
    that check the kernel calls the step anyway and Python raises
    a bare ``TypeError`` -- a traceback, at a non-technical operator, which is
    precisely what every refusal in this module exists to prevent.

    WHAT "ACCEPTS" MEANS, stated because the narrower reading would be wrong and
    expensive. The test is whether the step CAN BE CALLED with the declared
    arguments, not whether its parameter list is character-for-character the
    declared one. A step written as ``propose_operations(facade, batch_id,
    something=None)`` accepts the declared call perfectly well and must keep
    running: real capability code carries extra parameters with defaults for
    callers other than the kernel, and refusing those would be a gate that
    breaks working capabilities to enforce a cosmetic property. What is refused
    is a step the kernel genuinely cannot call.

    THE NAME JOIN, AND EXACTLY WHAT IT IS WORTH. Binding proves the call can be
    MADE. It cannot see an order that has been SWAPPED: a step written
    ``propose_operations(batch_id, facade)`` accepts the declared call perfectly
    and then reads the run label as though it were the read-only view -- a silent
    misbinding whose first symptom is a raw error thrown from somewhere inside
    capability code, which is the class of failure this whole declaration exists
    to convert into a plain refusal. So the first inputs the step can be given BY
    POSITION must also be NAMED as the declaration names them, in that order.

    What that is NOT, said plainly rather than left to be assumed: it is not a
    check of types, and not a check of meaning. A step is free to name its first
    input ``facade`` and treat it as something else entirely; nothing readable
    from the outside can see that, and this makes no claim to. It establishes
    only that the two sides agree about ORDER, joined on the one thing both of
    them spell -- and a declaration that stored a call shape while enforcing
    nothing about it would be a surface asserting more than it proves.

    A step that takes its inputs through ``*args`` has no names to disagree with,
    and is accepted: there is no order to get wrong where nothing is named.

    Raises ``CapabilityRunnerError`` when there is no such capability module in
    this project or it will not load, and ``CapabilityDeclarationError`` -- a
    subclass -- when the module loaded and its proposal step is missing, cannot
    take what the kernel passes, or names its first inputs differently from the
    declaration. That distinction is the same one ``declared_capability_op_kind``
    draws, for the same reason; see ``CapabilityDeclarationError``'s own
    docstring."""
    symbol = CAPABILITY_MODULE_ABI["entrypoint_symbol"]
    params = CAPABILITY_MODULE_ABI["entrypoint_positional_params"]
    declared = len(params)

    module = _import_capability_module(Path(project_root), capability_id)
    entrypoint = getattr(module, symbol, None)
    if not callable(entrypoint):
        raise CapabilityDeclarationError(
            f"`{capability_id}` has no step that works out what to change, so there "
            "is nothing to propose -- it needs to be rebuilt")

    try:
        signature = inspect.signature(entrypoint)
    except (TypeError, ValueError) as exc:
        # Silence refuses. A step whose shape cannot be read is not a step known
        # to be fine -- it is a step nothing can vouch for, and calling it anyway
        # is the fail-open direction. An ordinary `def` always reads; what does
        # not is something exotic standing in for one.
        raise CapabilityDeclarationError(
            f"`{capability_id}`'s step that works out what to change cannot be "
            "read, so there is no way to tell whether it can take what this "
            "project hands it. Fix step: this capability needs to be rebuilt so "
            f"that `{symbol}` is an ordinary function. Nothing was changed and "
            "nothing was written.") from exc

    try:
        # Placeholder values: binding a signature is a check of SHAPE, and never
        # looks at what is passed. The capability itself is not called here.
        signature.bind(*(None,) * declared)
    except TypeError as exc:
        # WHY THIS BRANCHES INSTEAD OF ALWAYS QUOTING A COUNT. The gate above is
        # a question about SHAPE; a count is a different question, and for some
        # real shapes the two disagree -- so quoting a count unconditionally can
        # print a number that contradicts the sentence around it. Measured:
        # `(*, facade, batch_id)` requires two things and still cannot be handed
        # them positionally, so "we pass 2, yours needs 2" would be printed at an
        # operator, about a step that genuinely cannot take them. A count is only
        # quoted where the count IS the whole story -- every parameter suppliable
        # by position, nothing keyword-only and no catch-alls -- and in that case
        # the number can never equal the declared one, because a step whose
        # parameters are all plain positional and whose required count is
        # `declared` would have bound.
        plain_positional = all(
            p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                       inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for p in signature.parameters.values())
        if plain_positional:
            needed = sum(1 for p in signature.parameters.values()
                         if p.default is inspect.Parameter.empty)
            mismatch = f"which needs {needed}"
        else:
            mismatch = (f"which does not take them as {declared} plain inputs "
                        "in that order")
        # Both shapes are rendered from what each side actually says -- the
        # expected one from the declaration, the found one from the module --
        # so this sentence cannot drift from either.
        raise CapabilityDeclarationError(
            f"`{capability_id}` cannot be run: the step that works out what to "
            "change does not accept what this project hands it. This project "
            f"always calls `{symbol}` with exactly {declared} things, in this "
            f"order -- `{symbol}({', '.join(params)})` -- and this capability's "
            f"is written as `{symbol}{signature}`, {mismatch}. Fix "
            "step: this capability needs to be rebuilt so that step takes "
            f"exactly those {declared}. Nothing was changed and nothing was "
            "written.") from exc

    # THE NAME JOIN. Binding proves the call can be MADE; it cannot see an order
    # that has been swapped. See this function's docstring for exactly what this
    # does and does not establish.
    by_position = [p.name for p in signature.parameters.values()
                   if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                 inspect.Parameter.POSITIONAL_OR_KEYWORD)][:declared]
    if by_position != list(params[:len(by_position)]):
        raise CapabilityDeclarationError(
            f"`{capability_id}` cannot be run: the step that works out what to "
            "change names what it is handed differently from what this project "
            "passes it, so there is no way to be sure it would receive them the "
            f"right way round. This project calls "
            f"`{symbol}({', '.join(params)})` -- in that order -- and this "
            f"capability's is written as `{symbol}{signature}`. Fix step: this "
            f"capability needs to be rebuilt so that the first {declared} inputs "
            f"of that step are named {' and '.join('`%s`' % n for n in params)}, "
            "in that order. Nothing was changed and nothing was written.")
    return entrypoint


def run_capability_proposal(project_root: Any,
                            capability_id: str,
                            *,
                            batch_id: str) -> List[Any]:
    """Run ``capability_id``'s proposal step with a kernel-built read facade
    injected, and return the Operations it proposes.

    This is the sanctioned entrypoint: the capability is CALLED, it does not
    bootstrap. Nothing here authorizes a write -- proposing is read-only; the
    write still goes through ``run_sanctioned_bulk`` under an operator-approved
    RunEnvelope.

    IT BINDS THROUGH THE DECLARATION. The step's name is not spelled here; it is
    resolved by ``declared_capability_entrypoint`` from the one declaration at
    the top of this module, which also fixes the arguments passed below. So the
    name, the call shape, and the check that the capability can accept that call
    shape are one statement of one fact rather than three that have to agree.

    HOW FAR THAT GOES, and no further. It does NOT make a second lookup
    impossible -- nothing at this package's ceiling does. That ceiling is
    build-time checking plus the operator as approver, never a runtime sandbox,
    and code elsewhere could still reach into a capability module for itself and
    it would work. What the declaration buys is narrower and real: there is
    exactly one SANCTIONED place the kernel binds a capability's proposal step,
    and because the declaration is a plain literal, a check that reads source can
    find any second spelling instead of it having to be noticed by eye. This
    module carries the declaration, not that check.

    THE STEP IS PASSED WHAT THE DECLARATION SAYS AND NOTHING ELSE. There is no
    conditional extra argument and no way for a caller to add one. This was not
    always so: an earlier shape here took an optional `context` and passed it as
    a third argument when it was not None, which no caller anywhere ever set --
    so the three-argument call was an undeclared second call shape that never
    ran. Capability code is entitled to rely on what it is handed, and at least
    one real capability already does, in writing: it confines what it proposes to
    a small practice set on the stated grounds that the kernel gives it nothing
    to widen that scope with. Retiring the parameter makes that a property of the
    declaration rather than of a branch that happened never to be taken. Stated
    exactly: the retired branch passed the extra argument only when a caller set
    it, and none ever did -- so removing it changes no behaviour that ever ran,
    and that is the point, because an unexercised second call shape is precisely
    what nothing can be relied on about."""
    root = Path(project_root)
    facade = build_capability_read_facade(root, capability_id)
    propose = declared_capability_entrypoint(root, capability_id)
    try:
        operations = propose(facade, batch_id)
    except NotImplementedError as exc:
        raise CapabilityRunnerError(
            f"`{capability_id}` has not been finished yet -- the step that works out "
            "what to change is still a placeholder") from exc
    if operations is None:
        return []
    return list(operations)


# ---------------------------------------------------------------------------
# CLI entrypoint -- the sanctioned way to run a capability's proposal step.
#
# This is deliberately part of the KERNEL rather than an emitted per-capability
# runner script. An emitted entrypoint is a file that can drift, and every place
# an operator project could put one is CAPABILITY-zoned, where obtaining a read
# client is a scan violation -- which is precisely how F-VAL19-5 happened. The
# kernel already holds the only legitimate wiring, so it holds the entrypoint
# too, and there is no per-capability file to get wrong.
#
# Usage:
#   python3 agents/lib/external_write/capability_runner.py <capability_id> [batch_id]
#
# Exits 0 on success (proposal count on stdout), 1 on a plain-language refusal.
# Never prints a traceback -- a non-technical operator reads this output.
# ---------------------------------------------------------------------------

if __name__ == "__main__":  # pragma: no cover
    import sys as _sys

    _argv = _sys.argv[1:]
    if not _argv or len(_argv) > 2:
        print("Usage: python3 agents/lib/external_write/capability_runner.py "
              "<capability_id> [batch_id]", file=_sys.stderr)
        raise SystemExit(2)

    _capability_id = _argv[0]
    _batch_id = _argv[1] if len(_argv) == 2 else "manual"
    try:
        _ops = run_capability_proposal(".", _capability_id, batch_id=_batch_id)
    except CapabilityRunnerError as _exc:
        print(f"Cannot run this yet: {_exc}", file=_sys.stderr)
        raise SystemExit(1)
    print(f"{_capability_id}: proposed {len(_ops)} change(s) for review.")
