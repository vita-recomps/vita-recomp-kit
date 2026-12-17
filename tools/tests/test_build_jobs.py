"""Offline unit tests for the build's parallel-compile choice and its failure messages (ss-delta #84):
the setup caps the compiles by the memory the PC has, and a compiler that stops without a message
says so instead of looking like a compile error."""
import io
import os
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import setup as setup_mod  # noqa: E402
import setupgui  # noqa: E402
import toolchain  # noqa: E402


class MemAvailableTests(unittest.TestCase):
    def test_returns_zero_or_a_positive_number(self):
        avail = toolchain.mem_available()
        self.assertGreaterEqual(avail, 0)
        if sys.platform == 'win32':
            self.assertGreater(avail, 0)  # GlobalMemoryStatusEx always answers

    def test_job_memory_is_two_gibibytes(self):
        self.assertEqual(toolchain.JOB_MEMORY, 2 * 1024 ** 3)


class CompileJobsTests(unittest.TestCase):
    def test_explicit_jobs_wins(self):
        self.assertEqual(setup_mod.compile_jobs({'--jobs': '3'}), '3')

    def test_capped_by_memory(self):
        with mock.patch.object(toolchain, 'mem_available', return_value=5 * 1024 ** 3), \
             mock.patch.object(os, 'cpu_count', return_value=16), \
             redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup_mod.compile_jobs({}), '2')  # 5 GiB, about 2 GiB per job
        self.assertIn('compiling with up to 2 jobs', out.getvalue())

    def test_many_gigabytes_uses_the_cpu_cap(self):
        with mock.patch.object(toolchain, 'mem_available', return_value=64 * 1024 ** 3), \
             mock.patch.object(os, 'cpu_count', return_value=16), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(setup_mod.compile_jobs({}), '6')

    def test_unknown_memory_still_builds(self):
        with mock.patch.object(toolchain, 'mem_available', return_value=0), \
             mock.patch.object(os, 'cpu_count', return_value=2), \
             redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup_mod.compile_jobs({}), '2')
        self.assertIn('available memory unknown', out.getvalue())


class JobsArgsTests(unittest.TestCase):
    def test_windows_pass_the_jobs_on(self):
        self.assertEqual(setupgui.Window.jobs_args(types.SimpleNamespace(jobs='2')), ['--jobs', '2'])
        self.assertEqual(setupgui.Window.jobs_args(types.SimpleNamespace(jobs=None)), [])


class CompileFailureTests(unittest.TestCase):
    @staticmethod
    def run_work(work):
        """compile_all's exit message for work, or None when it succeeded."""
        try:
            with redirect_stdout(io.StringIO()):
                toolchain.compile_all(work, dict(os.environ), 1)
        except SystemExit as e:
            return str(e.code)
        return None

    def test_failure_names_the_exit_code_and_hints_when_silent(self):
        msg = self.run_work([[sys.executable, '-c', 'raise SystemExit(3)']])
        self.assertIn('compile failed (exit 3)', msg)
        self.assertIn(toolchain.STOPPED_HINT, msg)

    def test_failure_shows_the_tool_output(self):
        msg = self.run_work([[sys.executable, '-c',
                              'import sys; print("bad line", file=sys.stderr); sys.exit(1)']])
        self.assertIn('compile failed (exit 1)', msg)
        self.assertIn('bad line', msg)
        self.assertNotIn(toolchain.STOPPED_HINT, msg)

    def test_success_is_quiet(self):
        self.assertIsNone(self.run_work([[sys.executable, '-c', 'pass']]))


if __name__ == '__main__':
    unittest.main()