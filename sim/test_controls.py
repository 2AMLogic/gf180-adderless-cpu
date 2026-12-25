"""Negative controls: deliberately wrong simulators must fail the tests."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))

MUTANTS = {
    # a taken conditional branch redirects at the end of cycle 2
    "two_cycle_taken_branch": (
        '        if taken:\n            self.phase = "branch3"\n            return False\n',
        '        if taken:\n            self.pc = self.target\n',
    ),
    # RET pops and redirects with its opcode fetch instead of at cycle 2
    "early_ret_pop": (
        '        if op == 0xE0:\n            self.phase = "ret2"\n',
        '        if op == 0xE0:\n            self.early = self._pop()\n'
        '            self.phase = "ret2"\n',
    ),
    # DR-0007 broken: MOV X,X of an unwritten register is let through
    "exempt_self_move": (
        "            value = self._read(op & 7)\n",
        "            if (op >> 3) & 7 == op & 7:\n"
        "                return True\n"
        "            value = self._read(op & 7)\n",
    ),
    # DR-0007 broken: an empty pop steps the index back
    "empty_pop_moves_index": (
        "        if value is None:\n            return 0x000",
        "        if value is None:\n            self.sp = top\n"
        "            return 0x000",
    ),
}
EXTRA = {
    "early_ret_pop": ("        self.pc = self._pop()\n",
                      "        self.pc = self.early\n"),
}


def run_copy(edits):
    with tempfile.TemporaryDirectory() as scratch:
        copy = os.path.join(scratch, "sim")
        shutil.copytree(HERE, copy, ignore=shutil.ignore_patterns(
            "__pycache__", "test_controls.py"))
        path = os.path.join(copy, "adderless_sim.py")
        with open(path) as handle:
            source = handle.read()
        for old, new in edits:
            if source.count(old) != 1:
                raise AssertionError(f"mutation anchor not unique: {old!r}")
            source = source.replace(old, new)
        with open(path, "w") as handle:
            handle.write(source)
        return subprocess.run(
            [sys.executable, "-I", "-B", "-m", "unittest", "discover",
             "-s", copy, "-t", copy],
            capture_output=True, text=True, timeout=600, cwd=scratch)


class Controls(unittest.TestCase):
    def test_unmutated_copy_passes(self):
        result = run_copy([])
        self.assertEqual(result.returncode, 0, result.stderr)

    def check(self, name, *must_fail):
        edits = [MUTANTS[name]] + ([EXTRA[name]] if name in EXTRA else [])
        result = run_copy(edits)
        self.assertNotEqual(result.returncode, 0, f"{name} survived")
        for test in must_fail:
            self.assertRegex(result.stderr, rf"(FAIL|ERROR): {test} ")

    def test_two_cycle_taken_branch_fails(self):
        self.check("two_cycle_taken_branch", "test_taken_jz", "test_helper_ret")

    def test_early_ret_pop_fails(self):
        self.check("early_ret_pop", "test_wrapping_call_and_ret", "test_helper_ret")

    def test_exempt_self_move_fails(self):
        self.check("exempt_self_move", "test_mov_r0_r0_before_any_write")

    def test_empty_pop_moving_the_index_fails(self):
        self.check("empty_pop_moves_index",
                   "test_push_after_empty_pop_fills_the_same_entry")


if __name__ == "__main__":
    unittest.main()
