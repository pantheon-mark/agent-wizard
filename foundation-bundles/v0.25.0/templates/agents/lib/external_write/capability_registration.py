"""The operate-time capability-REGISTRATION helper: the deterministic writer the
add-capability cascade invokes to land a newly-DECLARED (never accepted) capability descriptor in
``security/capability_descriptors.json`` AND, in the SAME fail-safe operation, regenerate the
QA-visible ``quality/co-protected-workflows.md`` table.

Why this is its own trust-critical unit
---------------------------------------
The whole reason the operator-originated-enhancement flow exists is that an off-plan capability the
plan never anticipated was invisible to the QA guard: nothing registered its high-risk action class
in ``co-protected-workflows.md``, so the guard had no pattern to match and was silently blind to it.
This helper closes that seam BY CONSTRUCTION: a GATED capability cannot be landed in the descriptor
set unless its high-risk class is registered in the co-protected table in the same call. If the
table cannot be regenerated, the descriptor is NOT written (no half-registration) — the guard is
never left blind to a live-eligible capability.

Fail-safe / fail-closed properties (every branch defaults to refuse + write nothing):
  * the descriptor set must load as a JSON list; else refuse;
  * a declared descriptor MUST carry a non-empty ``phase_id`` (the acceptance ceremony refuses
    without it — a capability with no phase binding can never be accepted); else refuse;
  * ``accepted`` must be false — this helper is NEVER a path to ``accepted: true`` (the acceptance
    ceremony is the SOLE writer of that field); an accepted:true input is refused;
  * the id must be free-form and unique, never the reserved ``__builtin__:`` base sentinel --
    unique INCLUDING after case/separator folding (Task A4 / F-72): an id that normalizes (via
    ``capability_identity.assert_no_normalized_collision``) to the SAME identity as an id already
    in the descriptor set is refused, whether the two strings are byte-identical (a plain
    duplicate) or merely a case/hyphen-vs-underscore twin of one another (the estate finding: a
    stale ``"inbox-management"`` entry coexisting with the canonical, live ``"inbox_management"``)
    -- this closes the seam where such a twin could ever form going forward. This check says
    nothing about a twin that ALREADY exists on disk from before this guard was added; classifying
    that is ``capability_health.py``'s job (a distinct ``identity_conflict`` / ``pending`` health
    state), not this write-time refusal's;
  * an absent / out-of-vocabulary ``risk_class`` is resolved FAIL-SAFE to the most-protected class
    (never silently treated as safe), so an unclassified writer lands GATED and
    co-protected-registered, not invisible;
  * for a GATED capability the co-protected table MUST be present and locatable; if it is not, the
    descriptor is not landed;
  * a descriptor id that resolves -- via an already-emitted capability module's own stem OR its
    declared SURFACE -- to a DIFFERENT capability than the id being registered is refused, via a
    real call to ``capability_identity.assert_identity_coherent`` (Task A2 / A3.1's four-way
    identity coherence check — descriptor_id / capability_id / mechanism_id / module_stem must
    all agree; ``surface`` is deliberately excluded). This closes the seam where a descriptor id
    was silently authored to equal a capability's external-system SURFACE instead of its
    capability_id (the estate finding: descriptor id "inbox-labels" vs. capability_id/module
    "inbox_management"), which broke migration-close and health downstream. A cap_id that
    resolves to NOTHING yet (no capability module emitted under this id, and it is not any
    existing capability's surface either) is a normal not-yet-built capability and is NOT
    refused — this reuses capability_identity.py's exact-alias-only resolution (no fuzzy
    matching, no guessing) and never checks a capability's own surface against itself;
  * for a GATED capability the co-protected table is written FIRST, the descriptor set SECOND —
    reversed from the naive order — so a hard crash (SIGKILL / power loss) between the two
    ``os.replace`` calls is fail-SAFE, not fail-open: it leaves at worst a harmless PHANTOM guard
    row with no matching descriptor (over-protective, never blind), and a retry regenerates the
    co-protected table from the FULL descriptor set (reconciling the phantom row away) and lands
    the descriptor idempotently — self-healing. The opposite order (descriptor first) would leave
    a live gated descriptor with NO guard row on crash — the exact blindness this helper exists to
    prevent — and could never self-heal, because a retry would hit the duplicate-id refusal
    forever with the guard still blind;
  * if the descriptor-set write fails AFTER the co-protected write, the co-protected table is
    rolled back to its exact prior text — the pair is all-or-nothing.

Boundary discipline: this module lives in the external_write package (emitted into the
operator system) and MUST NOT import the build-side tree. The few build-side constants it needs
(the descriptor-entry key order, the reserved base prefix, the protection-note prose, the
protection-requiring risk-class set) are DUPLICATED here and pinned equal to their build-side
originals by cross-tree tests — exactly as ``write_gate`` pins its risk-class vocabulary. The
co-protected registration rule is the SAME set the runtime write gate gates on
(``write_gate.GATED_RISK_CLASSES``), imported directly, so the guard-visible half and the
enforced half can never diverge on what counts as high-risk.

Stdlib only — no third-party dependencies.
"""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

# sys.path bootstrap (mirrors acceptance_ceremony.py): make the package parent importable when run
# as a direct script from the project root, so the sibling ``external_write.*`` imports resolve.
if __package__ in (None, ""):  # pragma: no cover - only true when run as a script
    import sys as _bootstrap_sys
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in _bootstrap_sys.path:
        _bootstrap_sys.path.insert(0, _pkg_parent)

from external_write.capability_identity import (
    build_capability_index,
    IdentityResolutionError,
    assert_identity_coherent,
    IdentityCoherenceError,
    assert_no_normalized_collision,
    CanonicalIdentityError,
)
from external_write.contracts import RISK_CLASSES
from external_write.write_gate import (
    GATED_RISK_CLASSES,
    FAIL_SAFE_RISK_CLASS,
    DESCRIPTOR_SET_PATH,
    TRIAL_TARGET,
    TRIAL_DECLARATION_KEY,
    TRIAL_DECLARATION_APPROVAL_KEY,
)


# The default operate-time location of the QA-visible co-protected table (project-root-relative).
DEFAULT_CO_PROTECTED_PATH = "quality/co-protected-workflows.md"

# The descriptor-entry key order — DUPLICATED from capability_descriptor_registry.ENTRY_KEYS
# (build-side; not importable here) and pinned equal by
# test_external_write_capability_registration.DriftPinTest. A landed entry carries EXACTLY these
# keys, in this order, so the on-disk descriptor set stays a single uniform shape whether an entry
# came from the build-time producer or from this operate-time helper.
REGISTERED_ENTRY_KEYS = (
    "id", "name", "action_class", "risk_class", "recovery_profile_ref",
    "declared_test_target", "blast_radius_cap", "accepted", "phase_id",
)

# Reserved base-descriptor id/name prefix — DUPLICATED from
# capability_descriptor_registry.BASE_DESCRIPTOR_ID_PREFIX (not importable here) and pinned equal by test. A
# base entry is a placeholder describing that a built-in op EXISTS and is unaccepted; it is never a
# real declarable capability, and it never appears as a QA-matchable co-protected row.
BASE_DESCRIPTOR_ID_PREFIX = "__builtin__:"

# The co-protected registration rule: the protection-requiring risk classes. This is the SAME set
# the runtime write gate gates on (imported directly, not re-declared) — and it equals the
# build-side co_protected_workflows.PROTECTED_RISK_CLASSES (pinned by test). A capability whose
# resolved risk class is in this set MUST be registered in the co-protected table (guard
# visibility); read_only_local / reversible_external are deliberately excluded (no over-firing).
CO_PROTECTED_RISK_CLASSES = GATED_RISK_CLASSES

# The literal header row of the co-protected "Registered capability workflows" table — the anchor
# used to locate the region to regenerate. Must match the emitted template's header exactly.
CO_PROTECTED_TABLE_HEADER = "| Capability | Action class | Risk class | What's protected |"

# The per-risk-class "What's protected" prose — DUPLICATED verbatim from
# co_protected_workflows._PROTECTION_NOTE / STANDING_AUTOMATION_FLOOR_NOTE (not importable here) and pinned
# equal by test, so an operate-time-registered row reads identically to a build-time-projected one.
STANDING_AUTOMATION_FLOOR_NOTE = (
    "Runs on a recurring or unattended basis (a server-side filter, rule, or scheduled job), not "
    "a single confirmed action. It may enter the ceremony-maturity ladder — starting supervised "
    "and earning autonomy over a run of clean outcomes — but its recovery floor is "
    "NON-GRADUATING: maturity graduates supervision and narration, never the backup/recover "
    "safety net."
)
_PROTECTION_NOTE = {
    "irreversible_external": (
        "Has an external effect that cannot be undone without a backup or restore operation."
    ),
    "sensitive_data": (
        "Touches data that requires extra care (personal, financial, or confidential)."
    ),
    "standing_automation": STANDING_AUTOMATION_FLOOR_NOTE,
}


# The CLI flags the trial re-declaration is reached by. Named here, once, because the write
# gate's own refusal renders this command as the repair for an undeclared trial and a test pins
# the two together — a rename that only happened here would leave an operator following a
# command that no longer exists.
FLAG_RECORD_TRIAL_DECLARATION = "--record-trial-declaration"
FLAG_APPROVAL = "--operator-approval"

# The visible blank this module's own usage text renders for the operator's words. It is
# refused verbatim by the parser below (trimmed), so a usage line copied and run unedited
# cannot carry this module's own text into a declaration as if an operator had written it.
# Only the blank ITSELF is refused: words that merely quote it still pass, because a guard
# that over-fires here would block someone from saying what they actually mean.
TRIAL_APPROVAL_PLACEHOLDER = "<your own words approving a trial of this capability>"

TRIAL_DECLARATION_USAGE = (
    f"Usage: capability_registration.py {FLAG_RECORD_TRIAL_DECLARATION} <capability id> "
    f"{FLAG_APPROVAL} '{TRIAL_APPROVAL_PLACEHOLDER}' "
    "[--descriptor-set <path>] [--co-protected <path>] [--project-root <path>]")

# Distinguishes "the key is absent" from "the key is present and holds None". A descriptor that
# was never declared for a trial and one that explicitly holds a null are different facts, and
# only the first is silence.
_ABSENT = object()


class CapabilityRegistrationError(Exception):
    """Raised internally when the co-protected table cannot be located/regenerated. Callers turn
    it into a refusal (never a partial write)."""


@dataclass(frozen=True)
class RegistrationResult:
    """Outcome of an operate-time capability registration.

    registered:           True IFF the descriptor was landed (and, for a gated capability, the
                          co-protected table regenerated) successfully.
    reason:               On refusal, a specific human-readable reason (None on success).
    capability_id:        The target capability id (echoed for the caller).
    co_protected_updated: True IFF the co-protected table was regenerated in this call (always
                          True for a gated capability that registered; False for a non-gated one).
    descriptor_set_path:  The descriptor-set file written (None on refusal).
    co_protected_path:    The co-protected file written (None if not updated).
    note:                 A non-refusal remark for the operator — set when the call succeeded
                          because there was nothing to do (the declaration was already on
                          file), so "succeeded" is never mistaken for "wrote something".
    """
    registered: bool
    reason: Optional[str] = None
    capability_id: Optional[str] = None
    co_protected_updated: bool = False
    descriptor_set_path: Optional[str] = None
    co_protected_path: Optional[str] = None
    note: Optional[str] = None


def _refuse(reason: str, capability_id: Optional[str]) -> RegistrationResult:
    return RegistrationResult(registered=False, reason=reason, capability_id=capability_id)


def _validated_operator_approval(approval: Any) -> Optional[str]:
    """The operator's own words, or None.

    Never defaulted, never generated, and blank is never accepted. The blank this module's own
    usage text renders is refused verbatim (trimmed): copied unedited it would carry this
    package's own words into a declaration as if an operator had written them, which is the
    forged-consent shape in the one field that exists to prevent it. Only that exact string is
    refused — an operator whose real words happen to contain it is not blocked.

    Mirrors ``trial_executor._validated_operator_approval``'s rule deliberately: the two guard
    the same thing (an approval a machine could have supplied) at the two moments it is given.
    They differ in reporting shape only — this module refuses, that one raises."""
    if not (isinstance(approval, str) and approval.strip()):
        return None
    if approval.strip() == TRIAL_APPROVAL_PLACEHOLDER:
        return None
    return approval


def parse_trial_declaration_args(argv: Any) -> "tuple":
    """Strict, fail-closed parse of a trial-declaration invocation's argv.

    Returns ``(options, None)`` for a recognized shape, or ``(None, message)`` for ANY other
    input. DENY BY DEFAULT: no branch ignores an argument it does not recognize and proceeds.

    The operator's approval is REQUIRED here, never defaulted: recording that a capability may
    be trialled is recording a decision a person made, and the one thing this command may not
    do is supply the words that authorize it."""
    args = list(argv or ())
    options: Dict[str, Optional[str]] = {
        FLAG_RECORD_TRIAL_DECLARATION: None, FLAG_APPROVAL: None,
        "--descriptor-set": None, "--co-protected": None, "--project-root": None,
    }
    index = 0
    while index < len(args):
        flag = args[index]
        if flag not in options:
            return None, f"unrecognized argument {flag!r}.\n\n{TRIAL_DECLARATION_USAGE}"
        if index + 1 >= len(args):
            return None, f"{flag} needs a value.\n\n{TRIAL_DECLARATION_USAGE}"
        options[flag] = args[index + 1]
        index += 2
    if not (options[FLAG_RECORD_TRIAL_DECLARATION] or "").strip():
        return None, (f"missing required {FLAG_RECORD_TRIAL_DECLARATION}.\n\n"
                      f"{TRIAL_DECLARATION_USAGE}")
    if not (options[FLAG_APPROVAL] or "").strip():
        return None, (
            f"missing required {FLAG_APPROVAL} -- a trial makes a real change to your own "
            "record and puts it back, so the declaration that one may run is recorded only on "
            f"your own words.\n\n{TRIAL_DECLARATION_USAGE}")
    if (options[FLAG_APPROVAL] or "").strip() == TRIAL_APPROVAL_PLACEHOLDER:
        return None, (
            f"the {FLAG_APPROVAL} is still the blank the command was printed with "
            f"({TRIAL_APPROVAL_PLACEHOLDER}). Replace it with your own words -- what authorizes "
            "a trial has to be what you said, not what was printed for you to fill in -- then "
            "run it again. If you are not sure what to put there, ask your assistant to show "
            f"you the command with your own wording already in it.\n\n"
            f"{TRIAL_DECLARATION_USAGE}")
    return options, None


def _resolve_risk_class(value: Any) -> str:
    """Fail-safe risk-class resolution (mirrors dependency_projection.resolve_risk_class /
    write_gate._effective_risk_class): a present, in-vocabulary value is honored (including
    read_only_local); anything absent/None/out-of-vocabulary resolves to the MOST-protected class
    (never silently to read_only_local)."""
    if isinstance(value, str) and value in RISK_CLASSES:
        return value
    return FAIL_SAFE_RISK_CLASS


def _md_cell(text: Any) -> str:
    # Markdown table cells cannot contain a raw pipe; escape defensively (mirrors the build-side
    # _md_cell in co_protected_workflows.py / capability_descriptor_registry.py).
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def _strict_load_descriptor_set(path: str) -> List[Any]:
    """Read + parse the descriptor set STRICTLY (raises on unreadable / malformed / non-list)."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("descriptor set is not a JSON array")
    return data


def _atomic_write_text(path: str, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file in the same dir + os.replace). Mirrors the
    acceptance ceremony's atomic writer, so a crash can never corrupt a trust file."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".capreg.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _descriptor_set_text(entries: List[Any]) -> str:
    """Canonical descriptor-set JSON text — the SAME formatting the build-side
    render_descriptor_registry_json and the acceptance ceremony emit (indent=2, ensure_ascii=
    False, trailing newline), so re-emit / parity stays reproducible."""
    return json.dumps(entries, indent=2, ensure_ascii=False) + "\n"


def co_protected_rows_from_entries(entries: List[Any]) -> List[str]:
    """The co-protected "Registered capability workflows" table rows for a descriptor set: one row
    per GATED (protection-requiring), non-base entry, in input order. Base ``__builtin__:``
    placeholders never appear (they are not real capabilities); non-gated entries are excluded (no
    over-firing). Risk class is resolved fail-safe, so an unclassified writer still shows up."""
    rows: List[str] = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        ident = str(e.get("id", ""))
        if ident.startswith(BASE_DESCRIPTOR_ID_PREFIX):
            continue
        risk_class = _resolve_risk_class(e.get("risk_class"))
        if risk_class not in CO_PROTECTED_RISK_CLASSES:
            continue
        action_class = e.get("action_class")
        action_class = action_class if action_class is not None else "Unknown"
        note = _PROTECTION_NOTE.get(risk_class, "Protected — see risk class.")
        cells = [_md_cell(e.get("name")), _md_cell(action_class), _md_cell(risk_class),
                 _md_cell(note)]
        rows.append("| " + " | ".join(cells) + " |")
    return rows


def _rewrite_co_protected_table(text: str, rows: List[str]) -> str:
    """Regenerate the co-protected "Registered capability workflows" table BODY, preserving all
    surrounding prose. Locates the header + separator lines, then replaces the region up to the
    next section rule (``---``) or heading (``## ``) with ``rows`` + one trailing blank line.

    Raises CapabilityRegistrationError if the table cannot be located — the caller turns that into
    a refusal, so a gated capability is never landed against a file whose guard table is missing."""
    lines = text.split("\n")
    header_idx = None
    for i, line in enumerate(lines):
        if line.strip() == CO_PROTECTED_TABLE_HEADER:
            header_idx = i
            break
    if header_idx is None:
        raise CapabilityRegistrationError(
            "co-protected-workflows.md has no 'Registered capability workflows' table header — "
            "cannot register the capability's high-risk class for QA visibility")
    sep_idx = header_idx + 1
    if sep_idx >= len(lines) or not (
            lines[sep_idx].strip().startswith("|") and "---" in lines[sep_idx]):
        raise CapabilityRegistrationError(
            "co-protected-workflows.md table header is not followed by a separator row")
    # End of the body region: the first subsequent section rule or heading (exclusive).
    end_idx = len(lines)
    for i in range(sep_idx + 1, len(lines)):
        stripped = lines[i].strip()
        if stripped == "---" or stripped.startswith("## "):
            end_idx = i
            break
    new_lines = lines[:sep_idx + 1] + list(rows) + [""] + lines[end_idx:]
    return "\n".join(new_lines)


def register_declared_capability(
    declared: Dict[str, Any],
    *,
    descriptor_set_path: Optional[str] = None,
    co_protected_path: Optional[str] = None,
    project_root: Optional[str] = None,
) -> RegistrationResult:
    """Land one newly-DECLARED (accepted:false) capability descriptor in the descriptor set and, for
    a GATED capability, regenerate the co-protected table in the same fail-safe operation.

    Fail-safe: on any missing / malformed / ambiguous input, refuse and write nothing. See the
    module docstring for the full set of guaranteed properties.

    Parameters
    ----------
    declared:            The declared-capability fields (a dict): id, name, action_class,
                        risk_class, recovery_profile_ref, declared_test_target, blast_radius_cap,
                        phase_id. ``accepted`` must be absent or false.
    descriptor_set_path: The descriptor-set file (default write_gate.DESCRIPTOR_SET_PATH).
    co_protected_path:   The co-protected table file (default DEFAULT_CO_PROTECTED_PATH).
    project_root:        The operator project root, used to look up any already-emitted
                        capability module for the four-way identity coherence check (see below).
                        Defaults to ``Path(descriptor_set_path).resolve().parent.parent`` --
                        i.e. inferred from the conventional ``<root>/security/
                        capability_descriptors.json`` layout -- when not given explicitly. Pass
                        this explicitly whenever the caller's ``descriptor_set_path`` does not
                        sit at that conventional depth, so the identity check resolves against
                        the REAL project root rather than silently degrading to "nothing found"
                        (fail-open on that one check) for a nonstandard path shape.
    """
    if not isinstance(declared, dict):
        return _refuse("declared capability is not an object", None)

    cap_id = declared.get("id")
    if not (isinstance(cap_id, str) and cap_id.strip()):
        return _refuse("declared capability has no non-empty id", None)
    cap_id = cap_id.strip()
    if cap_id.startswith(BASE_DESCRIPTOR_ID_PREFIX):
        return _refuse(
            f"{cap_id!r} uses the reserved base-descriptor prefix and is not a declarable "
            "capability", cap_id)

    name = declared.get("name")
    if not (isinstance(name, str) and name.strip()):
        return _refuse("declared capability has no non-empty name", cap_id)

    phase_id = declared.get("phase_id")
    if not (isinstance(phase_id, str) and phase_id.strip()):
        return _refuse(
            "declared capability carries no non-empty phase_id — it could never be accepted; "
            "the cascade must bind it to its plan phase before registering it", cap_id)

    # This helper is never a path to accepted:true.
    if declared.get("accepted") is True:
        return _refuse(
            "declared capability is marked accepted:true — registration only ever lands "
            "accepted:false; acceptance is the acceptance ceremony's sole job", cap_id)

    # blast_radius_cap, if present, must be a positive integer (a gated capability needs one before
    # the ceremony will ever accept it, but declaration may legitimately leave it null for now).
    cap = declared.get("blast_radius_cap")
    if cap is not None and not (isinstance(cap, int) and not isinstance(cap, bool) and cap > 0):
        return _refuse(
            f"blast_radius_cap must be a positive integer or null (got {cap!r})", cap_id)

    risk_class = _resolve_risk_class(declared.get("risk_class"))

    if descriptor_set_path is None:
        descriptor_set_path = DESCRIPTOR_SET_PATH
    if not descriptor_set_path:
        return _refuse("no descriptor-set path configured", cap_id)
    if co_protected_path is None:
        co_protected_path = DEFAULT_CO_PROTECTED_PATH

    # --- load the descriptor set (strict, fail-closed) ---
    try:
        entries = _strict_load_descriptor_set(descriptor_set_path)
    except Exception as e:
        return _refuse(
            f"descriptor set is unreadable / malformed / not a JSON array: {e}", cap_id)

    # (Task A4 / F-72) Write-time collision guard: reject a new id that normalizes
    # (case/separator-folded) to the SAME identity as any id already in the descriptor set --
    # this SUBSUMES a plain exact-duplicate check (an exact match trivially normalizes equal to
    # itself), so no separate exact-match loop is needed. Reuses capability_identity's OWN
    # normalization rather than a second, hand-rolled one.
    existing_ids = [
        e.get("id") for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)
    ]
    try:
        assert_no_normalized_collision(cap_id, existing_ids)
    except CanonicalIdentityError as e:
        return _refuse(str(e), cap_id)

    # --- A2 / A3.1: four-way identity coherence -- ACTUALLY GATED by assert_identity_coherent
    # (coordinator review fix: this must be a real production caller of that primitive, not a
    # narrower hand-rolled check that quietly bypasses it). First resolve cap_id against any
    # already-emitted capability module (by its own stem OR its declared SURFACE) via
    # capability_identity's exact-alias-only resolution (no fuzzy matching, no guessing) -- a
    # cap_id that resolves to NOTHING yet (no capability module emitted under this id, and it is
    # not any existing capability's surface either) is a normal not-yet-built capability (e.g. a
    # read-only one, which skips the code-scaffold step entirely) and is NOT refused. Once
    # resolved, the four canonical values (descriptor_id = cap_id itself; capability_id /
    # module_stem = the resolved capability's canonical id; mechanism_id = its own recorded
    # mechanism alias, or construction-derived to the canonical id when none is on record yet)
    # are asserted through assert_identity_coherent -- THAT call is what decides the refusal,
    # catching the estate anti-pattern (descriptor id set to a capability's SURFACE, e.g.
    # "inbox-labels", instead of its capability_id, e.g. "inbox_management") BEFORE the
    # mismatched descriptor is ever landed.
    if project_root is None:
        project_root = Path(descriptor_set_path).resolve().parent.parent
    try:
        identity = build_capability_index(str(project_root)).resolve(cap_id, "unknown")
    except IdentityResolutionError as e:
        if e.kind == "ambiguous":
            return _refuse(
                f"capability id {cap_id!r} cannot be registered: {e.operator_message}", cap_id)
        # kind == "unresolved" -- nothing on disk claims this id yet; proceed normally.
    else:
        # Coordinator review fix (2nd pass): capability_id, mechanism_id, and module_stem are
        # ALL the CANONICAL id BY CONSTRUCTION at registration time -- the scaffold derives the
        # module (and, when this capability migrates a paused mechanism, the mechanism_id) FROM
        # capability_id, so all three are the same canonical value, never an independently
        # observed alias. `identity.mechanism_id` is deliberately NOT used here: it can be a
        # NON-canonical alias (e.g. a stale pending_migrations.json entry recording
        # mechanism_id="inbox-labels" for canonical "inbox_management" -- a real, A1-tolerated
        # historical alias, not a new violation), and feeding that raw alias into
        # assert_identity_coherent would falsely refuse a legitimate, self-consistent
        # registration of the capability's OWN correct descriptor. The only INDEPENDENT,
        # operator-authored input under test here is `descriptor_id` (=cap_id); the check that
        # matters is "does cap_id equal this capability's canonical id" -- mechanism_id/
        # module_stem stay in the 4-way call for the invariant's completeness, but as the
        # canonical value, not an alias.
        try:
            assert_identity_coherent(
                descriptor_id=cap_id,
                capability_id=identity.canonical_id,
                mechanism_id=identity.canonical_id,
                module_stem=identity.canonical_id,
            )
        except IdentityCoherenceError as e:
            return _refuse(
                f"descriptor id {cap_id!r} does not match this capability's own identity -- it "
                f"resolves instead to the already-emitted capability {identity.canonical_id!r}. "
                f"{e}",
                cap_id)

    new_entry = {
        "id": cap_id,
        "name": name.strip(),
        "action_class": declared.get("action_class"),
        "risk_class": risk_class,
        "recovery_profile_ref": declared.get("recovery_profile_ref"),
        "declared_test_target": declared.get("declared_test_target"),
        "blast_radius_cap": cap,
        "accepted": False,
        "phase_id": phase_id.strip(),
    }
    new_entries = list(entries) + [new_entry]

    gated = risk_class in CO_PROTECTED_RISK_CLASSES

    return _land_descriptor_set(
        new_entries, gated=gated, descriptor_set_path=descriptor_set_path,
        co_protected_path=co_protected_path, cap_id=cap_id)


def _land_descriptor_set(new_entries: List[Any], *, gated: bool, descriptor_set_path: str,
                         co_protected_path: str, cap_id: str) -> RegistrationResult:
    """THE fail-safe landing sequence for a descriptor-set change, shared by every write this
    module makes. One implementation, so a later write path cannot land a descriptor under
    weaker crash semantics than the first one did.

    Non-gated: the descriptor set is the only write.

    GATED: regenerate the co-protected table from the FULL descriptor set (mandatory-by-
    construction), then write it FIRST — before the descriptor set. See the module docstring for
    why this order (not the reverse) is the fail-safe one: a crash between the two ``os.replace``
    calls leaves at worst a harmless phantom guard row (never a blind guard on a live descriptor),
    and a retry reconciles the phantom and lands the descriptor idempotently. If the descriptor
    write then fails, the co-protected table is rolled back to its exact prior text — the pair is
    all-or-nothing."""
    if not gated:
        try:
            _atomic_write_text(descriptor_set_path, _descriptor_set_text(new_entries))
        except Exception as e:
            return _refuse(f"could not write the descriptor set; no change made: {e}", cap_id)
        return RegistrationResult(
            registered=True, reason=None, capability_id=cap_id, co_protected_updated=False,
            descriptor_set_path=descriptor_set_path, co_protected_path=None)

    try:
        with open(co_protected_path, encoding="utf-8") as f:
            original_co_text = f.read()
    except Exception as e:
        return _refuse(
            f"the co-protected-workflows table is missing / unreadable ({e}); a high-risk "
            "capability is not registered while the QA guard would stay blind to it", cap_id)
    try:
        rows = co_protected_rows_from_entries(new_entries)
        new_co_text = _rewrite_co_protected_table(original_co_text, rows)
    except CapabilityRegistrationError as e:
        return _refuse(str(e), cap_id)

    try:
        _atomic_write_text(co_protected_path, new_co_text)
    except Exception as e:
        return _refuse(
            f"could not write the co-protected guard table; no change made: {e}", cap_id)

    # --- write the descriptor set; roll the co-protected table back on failure (all-or-nothing) ---
    try:
        _atomic_write_text(descriptor_set_path, _descriptor_set_text(new_entries))
    except Exception as e:
        # Roll back the co-protected table to its exact prior text (a direct write, independent of
        # the atomic replace that just failed) so the guard table never carries a phantom row for a
        # capability that was never actually registered.
        try:
            Path(co_protected_path).write_text(original_co_text, encoding="utf-8")
        except Exception as rb:  # pragma: no cover - defensive
            return _refuse(
                f"descriptor-set write failed ({e}) AND co-protected rollback failed ({rb}); the "
                "co-protected table may carry a phantom guard row for an unregistered capability — "
                "resolve manually", cap_id)
        return _refuse(
            f"could not write the descriptor set ({e}); rolled the co-protected guard table back — "
            "the capability was NOT registered", cap_id)

    return RegistrationResult(
        registered=True, reason=None, capability_id=cap_id, co_protected_updated=True,
        descriptor_set_path=descriptor_set_path, co_protected_path=co_protected_path)


# ---------------------------------------------------------------------------
# RE-declaration: recording that an ALREADY-registered capability may be trialled
# ---------------------------------------------------------------------------

def record_trial_declaration(
    capability_id: Any,
    *,
    operator_approval: Any,
    descriptor_set_path: Optional[str] = None,
    co_protected_path: Optional[str] = None,
    project_root: Optional[str] = None,
) -> RegistrationResult:
    """Record, on the operator's OWN WORDS, that an already-registered capability may also be
    TRIALLED — a real bounded write to the live resource that is then reverted, and the only
    thing that can produce the evidence acceptance needs.

    Why this exists as a distinct entry point rather than a re-run of registration
    ------------------------------------------------------------------------------
    ``register_declared_capability`` lands a capability's FIRST declaration and refuses a
    duplicate id (``assert_no_normalized_collision``) — correctly, because a second entry for
    one capability is the twin defect. The consequence, though, is that once a capability is
    registered there is no path by which its declaration can CHANGE. A capability that declared
    a bounded live sample, or a copy, at the time it was defined could never afterwards declare
    that it may be trialled: the operator would be told the trial needs a declaration and given
    no way to make one. This closes that, through the SAME writer, so there is exactly one
    validating writer of this file and one fail-safe landing sequence, not two.

    ADDITIVE, never an overwrite
    ----------------------------
    ``declared_test_target`` is not read, not rewritten and not reinterpreted here. Whether the
    target it holds was the right choice cannot be settled from the code, so nothing here
    assumes it was wrong: the capability KEEPS it and gains a second, independent declaration
    in ``write_gate.TRIAL_DECLARATION_KEY``. Every other key on the entry, and every other
    entry in the set, is carried through unchanged.

    THE OPERATOR'S WORDS, NEVER AN INFERENCE
    ----------------------------------------
    Nothing in this function looks at the capability's code, its adapter, or any declaration
    the adapter carries about whether its undo restores the prior state. That declaration is a
    separate fact about a different object and a machine must never derive one from the other:
    an affirmative written at a gate that authorizes an external write, on evidence a machine
    assembled for itself, is forged consent. What this records is a token the OPERATOR supplied
    in an operator turn, stored verbatim next to the declaration it authorized. If there is no
    such token there is no write.

    DISCLOSED BOUND, because a guard whose value is overstated is worse than none: this
    function cannot verify that the words it is handed are the operator's. Enforcement here is
    build-time plus operator-as-approver — it refuses blanks and it refuses the placeholder the
    repair command renders, so an unedited copy-paste cannot pass, and it puts the words on
    disk where a reviewer can see what was claimed. It is not a runtime sandbox and does not
    become one.

    Fail-safe: on any missing / malformed / ambiguous input, refuse and write nothing.

    Parameters
    ----------
    capability_id:       The id of the ALREADY-registered capability (exact match on the
                        descriptor entry's ``id``; never a name, never a surface).
    operator_approval:   The operator's own words approving the trial declaration.
    descriptor_set_path: The descriptor-set file (default write_gate.DESCRIPTOR_SET_PATH).
    co_protected_path:   The co-protected table file (default DEFAULT_CO_PROTECTED_PATH).
    project_root:        As for ``register_declared_capability`` — the root the four-way
                        identity coherence check resolves against.
    """
    cap_id = capability_id
    if not (isinstance(cap_id, str) and cap_id.strip()):
        return _refuse("no non-empty capability id was given", None)
    cap_id = cap_id.strip()
    if cap_id.startswith(BASE_DESCRIPTOR_ID_PREFIX):
        return _refuse(
            f"{cap_id!r} is a built-in placeholder, not a declarable capability; it can never "
            "be trialled", cap_id)

    approval = _validated_operator_approval(operator_approval)
    if approval is None:
        return _refuse(
            "a trial makes a real change to the live record and then puts it back, so the "
            "declaration that one may run is recorded only on the operator's own words "
            f"approving it — and never on {TRIAL_APPROVAL_PLACEHOLDER!r}, which is the blank "
            f"the command's own usage line shows. Nothing was changed. Repair: re-run with the "
            f"operator's own words in {FLAG_APPROVAL}.", cap_id)

    if descriptor_set_path is None:
        descriptor_set_path = DESCRIPTOR_SET_PATH
    if not descriptor_set_path:
        return _refuse("no descriptor-set path configured", cap_id)
    if co_protected_path is None:
        co_protected_path = DEFAULT_CO_PROTECTED_PATH

    try:
        entries = _strict_load_descriptor_set(descriptor_set_path)
    except Exception as e:
        return _refuse(
            f"descriptor set is unreadable / malformed / not a JSON array: {e}", cap_id)

    # Join on the DECLARED value, exactly — never on a name, a surface or a normalized twin.
    # Zero matches refuses and names the repair; two or more refuses rather than picking one,
    # because a set that claims one id twice cannot say which entry is authoritative.
    matches = [i for i, e in enumerate(entries)
               if isinstance(e, dict) and e.get("id") == cap_id]
    if not matches:
        return _refuse(
            f"no descriptor entry has id {cap_id!r}, so there is no declaration to add to. "
            "Repair: register the capability first (the add-capability flow lands its "
            "descriptor), then record the trial declaration; check the id you passed matches "
            "the entry's own `id` exactly — a capability's external surface is not its id.",
            cap_id)
    if len(matches) > 1:
        return _refuse(
            f"{len(matches)} descriptor entries claim id {cap_id!r}; the set cannot say which "
            "one a declaration would belong to, so nothing was changed. Repair: remove the "
            "duplicate entry so exactly one remains, then re-run this.", cap_id)
    index = matches[0]
    entry = entries[index]

    # Same four-way identity coherence check the first declaration runs, through the same
    # primitive — a re-declaration must not be a way in for an id that resolves to a DIFFERENT
    # capability than the one it names.
    if project_root is None:
        project_root = Path(descriptor_set_path).resolve().parent.parent
    try:
        identity = build_capability_index(str(project_root)).resolve(cap_id, "unknown")
    except IdentityResolutionError as e:
        if e.kind == "ambiguous":
            return _refuse(
                f"capability id {cap_id!r} cannot be declared for a trial: {e.operator_message}",
                cap_id)
        # kind == "unresolved" -- nothing else on disk claims this id; proceed normally.
    else:
        try:
            assert_identity_coherent(
                descriptor_id=cap_id,
                capability_id=identity.canonical_id,
                mechanism_id=identity.canonical_id,
                module_stem=identity.canonical_id,
            )
        except IdentityCoherenceError as e:
            return _refuse(
                f"descriptor id {cap_id!r} does not match this capability's own identity -- it "
                f"resolves instead to the already-emitted capability {identity.canonical_id!r}. "
                f"{e}",
                cap_id)

    # Already declared for a trial by its ORDINARY declaration — the additive key would add
    # nothing. Idempotent: report it and write nothing, rather than growing the entry.
    if entry.get("declared_test_target") == TRIAL_TARGET:
        return RegistrationResult(
            registered=True, reason=None, capability_id=cap_id,
            descriptor_set_path=descriptor_set_path,
            note=(f"{cap_id!r} already declares {TRIAL_TARGET!r} as its test target, so it is "
                  "already declared for a trial; nothing was changed."))

    existing = entry.get(TRIAL_DECLARATION_KEY, _ABSENT)
    if existing == TRIAL_TARGET:
        return RegistrationResult(
            registered=True, reason=None, capability_id=cap_id,
            descriptor_set_path=descriptor_set_path,
            note=(f"{cap_id!r} is already declared for a trial; nothing was changed. The "
                  "declaration already on file was not overwritten."))
    if existing is not _ABSENT:
        # Some other value is sitting in the declaration slot. This writer never writes one, so
        # it was hand-authored, and silently replacing it would destroy a record nobody here
        # can read the intent of.
        return _refuse(
            f"the trial declaration on {cap_id!r} already holds {existing!r}, which is not "
            f"{TRIAL_TARGET!r} and is not a value this command writes; it was left exactly as "
            "it is. Repair: remove that value from the capability's descriptor entry by hand "
            "if it is not wanted, then re-run this.", cap_id)

    updated = dict(entry)
    updated[TRIAL_DECLARATION_KEY] = TRIAL_TARGET
    updated[TRIAL_DECLARATION_APPROVAL_KEY] = approval
    new_entries = list(entries)
    new_entries[index] = updated

    risk_class = _resolve_risk_class(entry.get("risk_class"))
    return _land_descriptor_set(
        new_entries, gated=risk_class in CO_PROTECTED_RISK_CLASSES,
        descriptor_set_path=descriptor_set_path, co_protected_path=co_protected_path,
        cap_id=cap_id)


# ---------------------------------------------------------------------------
# CLI wrapper — the add-capability cascade writes the declared-capability fields to a JSON file
# (the design it already produced) and invokes this; the helper is the SOLE validating writer, so
# no free-form JSON editing of the trust file happens. Run from the operator project root so the
# default paths resolve. Exits 0 on registration, 1 on refusal, 2 on usage.
# ---------------------------------------------------------------------------

if __name__ == "__main__":  # pragma: no cover
    import sys as _sys

    _args = _sys.argv[1:]
    _usage = ("Usage: capability_registration.py --descriptor <declared.json> "
              "[--descriptor-set <path>] [--co-protected <path>] [--project-root <path>]\n"
              f"   or: {TRIAL_DECLARATION_USAGE}")

    # The two modes are mutually exclusive: one lands a capability's FIRST declaration, the
    # other adds a declaration to one that already exists. Naming both is not a request this
    # can satisfy, and guessing which was meant would pick a write for the caller. The
    # trial-declaration mode is parsed by its OWN strict parser, so the blank it renders and
    # the blank it refuses are checked in one place.
    if FLAG_RECORD_TRIAL_DECLARATION in _args:
        if "--descriptor" in _args:
            print(f"--descriptor and {FLAG_RECORD_TRIAL_DECLARATION} are separate modes; give "
                  f"one or the other, not both\n{_usage}", file=_sys.stderr)
            _sys.exit(2)
        _parsed, _error = parse_trial_declaration_args(_args)
        if _error:
            print(_error, file=_sys.stderr)
            _sys.exit(2)
        _res = record_trial_declaration(
            _parsed[FLAG_RECORD_TRIAL_DECLARATION],
            operator_approval=_parsed[FLAG_APPROVAL],
            descriptor_set_path=_parsed["--descriptor-set"],
            co_protected_path=_parsed["--co-protected"],
            project_root=_parsed["--project-root"])
        if _res.registered:
            print(_res.note or (
                f"RECORDED: capability {_res.capability_id!r} is now declared for a trial, in "
                "addition to the test target it already declared — that one was not changed. "
                "This declares nothing about whether the trial will be allowed to run: the "
                "capability's adapter must separately declare that its undo step restores the "
                "prior state, and every other gate still applies."))
            _sys.exit(0)
        print(f"REFUSED: {_res.reason}", file=_sys.stderr)
        _sys.exit(1)

    _opts: Dict[str, Optional[str]] = {
        "--descriptor": None, "--descriptor-set": None, "--co-protected": None,
        "--project-root": None,
    }
    _i = 0
    while _i < len(_args):
        _a = _args[_i]
        if _a in _opts:
            if _i + 1 >= len(_args):
                print(_usage, file=_sys.stderr)
                _sys.exit(2)
            _opts[_a] = _args[_i + 1]
            _i += 2
        else:
            print(f"unknown argument {_a!r}\n{_usage}", file=_sys.stderr)
            _sys.exit(2)

    if not _opts["--descriptor"]:
        print(f"missing required --descriptor\n{_usage}", file=_sys.stderr)
        _sys.exit(2)

    try:
        with open(_opts["--descriptor"], encoding="utf-8") as _f:
            _declared = json.load(_f)
    except Exception as _e:
        print(f"REFUSED: could not read the declared-capability file: {_e}", file=_sys.stderr)
        _sys.exit(1)

    _res = register_declared_capability(
        _declared,
        descriptor_set_path=_opts["--descriptor-set"],
        co_protected_path=_opts["--co-protected"],
        project_root=_opts["--project-root"])
    if _res.registered:
        _msg = f"REGISTERED: capability {_res.capability_id!r} declared (accepted:false)."
        if _res.co_protected_updated:
            _msg += " Its high-risk class is now registered in the co-protected guard table."
        print(_msg)
        _sys.exit(0)
    else:
        print(f"REFUSED: {_res.reason}", file=_sys.stderr)
        _sys.exit(1)
