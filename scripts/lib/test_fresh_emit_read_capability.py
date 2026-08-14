"""PERMANENT GATE (Cut 1.6 / Task 6): a freshly scaffolded capability that must
READ external data is BOTH scan-clean AND runnable.

This is the STEP 0 fixture, promoted. It is the check that would have caught
F-VAL19-5 three cuts earlier.

WHY BOTH PROPERTIES IN ONE TEST -- do not split them. Checking either alone is
exactly what let this ship three times:

  * The v0.15.0/v0.16.0 fresh-build e2e proved a fresh capability was SCAN-CLEAN
    and concluded fresh builds were fine.
  * Nothing proved it was RUNNABLE. It was not: the scaffold emitted three files
    with no entrypoint, deferring the credential seam to "whoever wires this
    capability's entrypoint together" -- and every place to do that in an
    operator project is CAPABILITY-zoned, where obtaining a read client is a
    scan violation.

A writer that complied could not read; a writer that read could not comply. The
gap was invisible to a scan-only gate because the compliant shape scans
perfectly -- it just cannot work. See
the build-side validation record.

Run:  python3 -m unittest discover -s wizard/scripts/lib \\
          -p test_fresh_emit_read_capability.py
"""

import ast
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_WIZARD = Path(__file__).resolve().parents[2]
_SCRIPTS_LIB = _WIZARD / "scripts" / "lib"
_AGENTS_LIB = _WIZARD / "agents" / "lib"
for _p in (str(_SCRIPTS_LIB), str(_AGENTS_LIB)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from capability_code_scaffold import (  # noqa: E402
    CapabilityCodeSpec, emit_capability_code_scaffold,
)


def _read_dependent_spec():
    """A capability whose op REQUIRES a capability-side read to build its
    proposal -- i.e. every bulk whittle. A write-only capability would not have
    exercised the gap."""
    return CapabilityCodeSpec(
        capability_id="vendor_cleanup",
        display_name="Vendor Record Cleanup",
        op_kind="archive_vendor_record",
        surface="acme_crm",
        read_only_scope="acme.records.readonly",
        blast_radius_cap=50,
        read_methods=("list_records", "get_record"),
    )


class FreshEmitReadCapabilityGate(unittest.TestCase):

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        # A real operator project: the emitted lib, then a real emit through the
        # real producer entrypoint (never a hand-built stand-in).
        lib_dst = self.root / "agents" / "lib" / "external_write"
        lib_dst.parent.mkdir(parents=True)
        shutil.copytree(_AGENTS_LIB / "external_write", lib_dst,
                        ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
        (self.root / "agents" / "capabilities").mkdir(parents=True, exist_ok=True)
        emit_capability_code_scaffold(_read_dependent_spec(), self.root)

    def _capability_src(self):
        return (self.root / "agents" / "capabilities"
                / "vendor_cleanup_capability.py").read_text(encoding="utf-8")

    # ------------------------------------------------------ property 1: CLEAN

    def test_a_fresh_read_dependent_capability_is_scan_clean(self):
        """The property the old e2e checked -- necessary, and on its own
        insufficient."""
        result = subprocess.run(
            [sys.executable, "agents/lib/external_write/scan.py", "agents/"],
            cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         f"fresh emit must be scan-clean:\n{result.stdout}{result.stderr}")

    # ------------------------------------------- property 3: THE COMMAND RUNS
    #
    # Property 2 below proves the emitted WIRING can produce a working facade.
    # It proves it through a harness this file wrote, and that harness imports
    # the adapter module by hand ("# registers") before it asks the kernel for
    # anything. A real operator never types that line. The thing an operator is
    # actually told to type is the command the emitted capability module's own
    # docstring names -- and until this test existed, NOTHING ran it.
    #
    # A capability that was correctly built, and whose structural battery
    # passed, answered that command with a refusal saying it "is not wired up to
    # anything that can talk to the outside system yet -- it needs to be
    # rebuilt". Rebuilding produced the identical sentence, because the fault
    # was never in the capability: the command's own process had loaded no
    # connector, so the kernel's lookup found nothing and reported that absence
    # as a fact about the capability.
    #
    # The command string is not re-typed here. It is READ OUT OF the emitted
    # docstring and executed verbatim, so this test cannot pass against a
    # command the operator is not given, and cannot drift from the one they are.

    def _fill_in_the_vendor_auth_todo(self):
        """Fill ONLY the single documented TODO the scaffold emits for
        vendor-specific auth -- the one thing the emitter genuinely cannot
        write. If a fresh capability needs MORE than that to read, the scaffold
        is incomplete, which is exactly the condition this gate exists for.

        (The provisioner cannot be monkey-patched after import: the registry
        CAPTURES the class-bound method at register_adapter time precisely so
        instance/class patching is inert. So the TODO is filled in the source,
        before import, which is also what a real operator build does.)"""
        adapter_path = (self.root / "agents" / "lib" / "external_write"
                        / "adapters_vendor_cleanup.py")
        src = adapter_path.read_text(encoding="utf-8")
        todo_start = src.index("    def build_read_only_client(self, op: Any) -> Any:")
        todo_end = src.index("\n\n", src.index("here and return it.", todo_start))
        adapter_path.write_text(
            src[:todo_start]
            + "    def build_read_only_client(self, op: Any) -> Any:\n"
              "        class _C:\n"
              "            def list_records(self):\n"
              "                return ['r1', 'r2']\n"
              "        return _C()"
            + src[todo_end:], encoding="utf-8")

    def _finish_the_proposal_step(self):
        """Stand in for the operator having actually BUILT the capability.

        The emitted `propose_operations` is a declared structural stub; running
        it is a different refusal ("has not been finished yet"), which is honest
        and is not what this test is about. This replaces the stub with the
        smallest real body -- read through the injected facade, propose nothing
        -- so what the command meets is a capability that genuinely works."""
        path = (self.root / "agents" / "capabilities"
                / "vendor_cleanup_capability.py")
        src = path.read_text(encoding="utf-8")
        start = src.index("def propose_operations(")
        path.write_text(
            src[:start]
            + "def propose_operations(facade, batch_id):\n"
              "    facade.list_records()\n"
              "    return []\n", encoding="utf-8")

    def _documented_run_command(self):
        """The command the EMITTED module tells the operator to run, taken from
        the emitted module's own docstring by parsing it -- never re-typed here.

        `ast`, not a text scan: the string this returns has to be the one the
        operator reads, and a docstring is the one place in that file where the
        text is the artifact. Reading it structurally also means a second,
        differently-worded mention elsewhere in the file cannot be picked up by
        accident."""
        src = self._capability_src()
        doc = ast.get_docstring(ast.parse(src))
        self.assertIsNotNone(doc, "the emitted capability module must have a docstring")
        lines = [ln.strip() for ln in doc.splitlines()
                 if ln.strip().startswith("python3 ")
                 and "capability_runner.py" in ln]
        self.assertEqual(
            len(lines), 1,
            "the emitted docstring must name the run command exactly once "
            f"(found {len(lines)}): {lines}")
        return shlex.split(lines[0])

    def _operator_env(self):
        """The environment an operator's own shell gives the command, with the
        one variable that could mask a path defect REMOVED.

        This is not belt-and-braces. The whole claim of a fresh-process gate is
        that the command works from the project root on its own, and the module
        under test resolves its imports from a path it inserts itself. A parent
        process that happened to export `PYTHONPATH=.../agents/lib` -- which the
        real operator estate's own scripts do -- would supply that path for free
        and turn this guard green while the shipped file was still broken.
        Inheriting the ambient environment makes the property accidental; the
        test has to control it."""
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        return env

    def _run_documented_command(self):
        command = self._documented_run_command()
        self.assertIn("capability_runner.py", command[1])
        return subprocess.run([sys.executable] + command[1:], cwd=self.root,
                              capture_output=True, text=True,
                              env=self._operator_env())

    def test_the_run_command_the_emitted_docstring_names_actually_runs(self):
        """A FRESH PROCESS, the operator's own working directory, and the exact
        command string the operator is handed. No PYTHONPATH, no pre-import, no
        harness -- because none of those are things the operator does, and every
        one of them is a way for this to pass while the real thing fails."""
        self._fill_in_the_vendor_auth_todo()
        self._finish_the_proposal_step()

        result = self._run_documented_command()
        self.assertNotIn(
            "Traceback", result.stderr,
            "the documented command must never put a raw traceback in front of "
            f"a non-technical operator:\n{result.stdout}{result.stderr}")
        self.assertEqual(
            result.returncode, 0,
            "the command the emitted docstring names must WORK on a correctly "
            "built capability, run exactly as an operator would run it:\n"
            f"{result.stdout}{result.stderr}")

    def test_a_capability_with_no_connector_refuses_with_a_different_sentence(self):
        """The other half: a genuinely un-connected capability must still
        refuse -- and must NOT be told the same thing as one whose only problem
        was that nothing had loaded a connector yet. Same command, same fresh
        process; the only difference is that this capability's adapter is not
        enrolled."""
        self._fill_in_the_vendor_auth_todo()
        self._finish_the_proposal_step()
        # Un-enroll the capability's own adapter: the on-disk state of a
        # capability whose connector was never built or was lost.
        manifest = (self.root / "agents" / "lib" / "external_write"
                    / "operator_adapters.json")
        manifest.write_text("[]\n", encoding="utf-8")

        result = self._run_documented_command()
        self.assertNotEqual(result.returncode, 0,
                            "an un-connected capability must still refuse")
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("archive_vendor_record", result.stderr,
                      "the refusal must name the kind of change nothing here "
                      f"handles, not just the capability:\n{result.stderr}")

    # ------------------------------------- the loader's OWN two failure states
    #
    # Loading the connectors is a step that can itself fail, and a refusal that
    # tells the operator a file "is missing or could not be loaded" has to be
    # raised where that is what happened. Two distinct states, and neither had
    # ever been run:
    #
    #   * the loader will not IMPORT -- it is missing, or a file it hard-imports
    #     at module scope is. Its own per-module isolation covers only the
    #     operator-added adapters it reads from the enrolment manifest; the
    #     shipped baseline import above that is unguarded, by design.
    #   * the loader imports CLEANLY and registers nothing.
    #
    # Both are exercised here through the operator's own command, in a fresh
    # process, by putting the project's files into the state each sentence
    # names -- not by reaching into a process-global registry from a test.

    def _loader_path(self):
        return (self.root / "agents" / "lib" / "external_write"
                / "registered_adapters.py")

    def test_a_loader_that_will_not_import_refuses_instead_of_crashing(self):
        """The state the 'missing or could not be loaded' sentence names. Before
        this test existed, this path raised an uncaught ModuleNotFoundError --
        a raw traceback, at the operator, from the one command they are told to
        run. The base defect produced a plain-language (wrong) sentence here, so
        this would have been a REGRESSION in operator-facing honesty."""
        self._fill_in_the_vendor_auth_todo()
        self._finish_the_proposal_step()
        self._loader_path().unlink()

        result = self._run_documented_command()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(
            "Traceback", result.stderr,
            "a loader that will not import must still reach the operator as a "
            f"sentence, never as a traceback:\n{result.stdout}{result.stderr}")
        self.assertIn("registered_adapters.py", result.stderr,
                      f"the refusal must name the file:\n{result.stderr}")
        self.assertNotIn("needs to be rebuilt", result.stderr,
                         "this is not a fault in the capability, so it must not "
                         f"send the operator to rebuild it:\n{result.stderr}")

    def test_a_loader_that_registers_nothing_is_a_different_sentence(self):
        """The other loader state, and the one the empty-registry branch is
        genuinely for: the file imports perfectly well and registers nothing.

        Reachable in production exactly as written here -- an upgrade re-copies
        this file wholesale from a bundle template, so a template that had lost
        its baseline import would land in precisely this shape. Proven through
        the operator's command against real project files, not by clearing a
        process-global registry from inside a test."""
        self._fill_in_the_vendor_auth_todo()
        self._finish_the_proposal_step()
        self._loader_path().write_text(
            '"""A loader that imports cleanly and enrols nothing."""\n',
            encoding="utf-8")

        result = self._run_documented_command()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("no connector is loaded at all", result.stderr,
                      f"{result.stderr}")
        # It must NOT claim the file could not be loaded -- it loaded fine.
        self.assertNotIn("could not be loaded", result.stderr,
                         "the loader imported cleanly, so the refusal may not "
                         f"say it could not be loaded:\n{result.stderr}")

    # --------------------------------------------------- property 2: RUNNABLE

    def test_a_fresh_read_dependent_capability_can_actually_read(self):
        """The property nothing checked before Cut 1.6, and the whole point.

        Runs in a subprocess against the EMITTED tree so the emitted lib is what
        executes -- not the build-side copy already imported into this process.
        The adapter's provisioner is stubbed (a real one needs live vendor
        credentials); everything else is the real emitted wiring."""
        # Fill in ONLY the single documented TODO the scaffold emits for
        # vendor-specific auth -- the one thing the emitter genuinely cannot
        # write. If a fresh capability needs MORE than that to read, the
        # scaffold is incomplete, which is exactly the F-VAL19-5 condition.
        #
        # (The provisioner cannot be monkey-patched after import: the registry
        # CAPTURES the class-bound method at register_adapter time precisely so
        # instance/class patching is inert -- the credential-isolation invariant's captured-dispatch
        # property. So the TODO is filled in the source, before import, which is
        # also what a real operator build does.)
        adapter_path = (self.root / "agents" / "lib" / "external_write"
                        / "adapters_vendor_cleanup.py")
        src = adapter_path.read_text(encoding="utf-8")
        todo_start = src.index("    def build_read_only_client(self, op: Any) -> Any:")
        todo_end = src.index("\n\n", src.index("here and return it.", todo_start))
        filled = (src[:todo_start]
                  + "    def build_read_only_client(self, op: Any) -> Any:\n"
                    "        class _C:\n"
                    "            def list_records(self):\n"
                    "                return ['r1', 'r2']\n"
                    "        return _C()"
                  + src[todo_end:])
        adapter_path.write_text(filled, encoding="utf-8")

        harness = self.root / "_gate_probe.py"
        harness.write_text(
            "import sys\n"
            "sys.path.insert(0, 'agents/lib')\n"
            "from external_write import adapters_vendor_cleanup  # registers\n"
            "from external_write import capability_runner as CR\n"
            "facade = CR.build_capability_read_facade('.', 'vendor_cleanup')\n"
            "print('READ_OK', list(facade.list_records()))\n",
            encoding="utf-8")

        result = subprocess.run([sys.executable, "_gate_probe.py"],
                                cwd=self.root, capture_output=True, text=True)
        self.assertIn("READ_OK", result.stdout,
                      "a freshly scaffolded read-dependent capability must be able to "
                      "obtain a WORKING read facade after only its documented vendor-auth "
                      f"TODO is filled in:\n{result.stdout}{result.stderr}")
        self.assertIn("r1", result.stdout)

    # --------------------------------------------- the shape that caused it

    def test_the_capability_has_nothing_to_wire(self):
        """The emitted capability names no client, no adapter, no facade class,
        and carries no hand-off note -- because the kernel injects. That
        deferral WAS the root cause, not a documentation wart."""
        src = self._capability_src()
        # AST, not grep: the docstring legitimately NAMES the adapter and facade
        # class in order to say it never imports them. Grepping raw text would
        # flag that prose -- the same text-vs-structure mistake this cut fixed
        # in the state classifier's reference detection.
        tree = ast.parse(src)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
                imported.update(f"{node.module}.{a.name}" for a in node.names)
            elif isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
        self.assertFalse([m for m in imported if "adapters_" in m],
                         f"must not import any adapter module: {sorted(imported)}")
        self.assertNotIn("external_write.capability_api.build_read_facade", imported)
        self.assertNotIn("external_write.read_facade", imported)

        # No client-building or hand-off remains in the emitted CODE.
        defined = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        self.assertNotIn("build_facade", defined)
        self.assertIn("propose_operations", defined)
        # Positive assertion instead of grepping for an absent phrase: the
        # module must TELL you it is called by the kernel. (The docstring does
        # also recount the old hand-off as history, which is why an
        # absence-of-phrase check would be self-tripping.)
        self.assertIn("capability_runner.py", src,
                      "the emitted module must name how it is actually run")

    def test_the_emitted_adapter_exposes_the_provisioner_on_the_class(self):
        """F-STEP0-1's regression guard, asserted on a REAL emit: a name-grep
        found this symbol everywhere and looked wired, while the registry's
        getattr(cls, ...) found nothing."""
        adapter_src = (self.root / "agents" / "lib" / "external_write"
                       / "adapters_vendor_cleanup.py").read_text(encoding="utf-8")
        tree = ast.parse(adapter_src)
        cls = next(n for n in ast.walk(tree)
                   if isinstance(n, ast.ClassDef) and n.name == "VendorCleanupAdapter")
        self.assertIn("build_read_only_client",
                      {b.name for b in cls.body if isinstance(b, ast.FunctionDef)})
        self.assertNotIn("\ndef build_read_only_client(", adapter_src)


if __name__ == "__main__":
    unittest.main()
