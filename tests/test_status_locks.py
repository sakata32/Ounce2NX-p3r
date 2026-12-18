"""The supervisor's status lines take no lock a thread may hold while it waits for memory."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def cut(name, first, last):
    """The source from the line that starts with first up to the one that starts with last."""
    text = '\n' + (ROOT / name).read_text(encoding='utf-8')
    a = text.index('\n' + first) + 1
    return text[a:text.index('\n' + last, a) + 1]


def body(text, name):
    """The function's definition, up to its closing brace."""
    a = re.search(r'^[a-z][^\n;]*\b' + name + r'\([^;{]*\)\n\{', text, re.M)
    return text[a.start():text.index('\n}\n', a.start())]


@unittest.skipUnless(shutil.which('cc'), 'host C compiler required')
class StatusLocks(unittest.TestCase):
    def test_a_thread_that_waits_for_memory_gets_it(self):
        with tempfile.TemporaryDirectory() as directory:
            d = Path(directory)
            (d / 'raw_summary.inc').write_text(
                cut('src/runtime/nvn.c', 'static void raw_summary(bool final)',
                    '/* --- Switch 2 tiled data already in CPU-inaccessible storage'))
            (d / 'pend_back.inc').write_text(
                cut('src/runtime/nvn.c', 'static void pend_summary(bool final)',
                    '/* Supervisor thread: re-checks the tracked storage'))
            (d / 'gb_status.inc').write_text(
                cut('src/runtime/nvn_dk.c', 'static void gb_status(void)',
                    '/* --- gpu_block_reuse (o2n/blockkeep.h)'))
            binary = d / 'status_locks'
            subprocess.run(['cc', '-O2', '-g', '-Wall', '-Wno-unused-variable', '-pthread', '-I',
                            str(ROOT / 'include'), '-I', directory,
                            str(ROOT / 'tests/status_locks.c'), '-o', str(binary)], check=True)
            r = subprocess.run([str(binary)], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('status locks passed', r.stdout)

    def test_the_package_and_memory_status_name_no_spinlock(self):
        for name, functions in {
                'src/runtime/nvn.c': ['raw_summary', 'pend_summary', 'back_summary',
                                      'o2n_nvn_pkg_status'],
                'src/runtime/nvn_dk.c': ['gb_status', 'top_log', 'o2n_nvn_mem_status']}.items():
            text = (ROOT / name).read_text(encoding='utf-8')
            for f in functions:
                self.assertNotIn('o2n_spin_lock', body(text, f), f)


if __name__ == '__main__':
    unittest.main()
