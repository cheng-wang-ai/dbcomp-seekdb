import os
from pathlib import Path
import subprocess
import tempfile
import unittest


RUNNER = Path(__file__).resolve().parents[1] / "run-seekdb-diagnostics.sh"


class AuxModeTests(unittest.TestCase):
    def test_incompatible_modes_stop_before_any_runtime_is_created(self):
        cases = [
            {"CHECK_FTS_AUX_REUSE": "invalid"},
            {"CHECK_FTS_AUX_REUSE": "1"},
            {"CHECK_FTS_AUX_REUSE": "1", "RUN_FTS": "1", "PROFILE_FTS": "1"},
            {"CHECK_FTS_AUX_REUSE": "1", "RUN_FTS": "1", "RUN_FTS_CORRECTNESS": "1",
             "DIAGNOSTIC_PHASE": "fts", "FTS_DIAGNOSTICS_MODE": "pending-schema"},
        ]
        with tempfile.TemporaryDirectory() as scratch:
            for index, case in enumerate(cases):
                with self.subTest(case=case):
                    output = Path(scratch) / str(index)
                    env = {**os.environ, "RUN_FTS": "0", "PROFILE_FTS": "0",
                           "RUN_FTS_CORRECTNESS": "0", "DIAGNOSTIC_PHASE": "all",
                           "FTS_DIAGNOSTICS_MODE": "normal", **case}
                    proc = subprocess.run(["bash", str(RUNNER), scratch, str(output)],
                                          env=env, text=True, capture_output=True, timeout=5)
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertIn("aux reuse" if case["CHECK_FTS_AUX_REUSE"] == "1"
                                  else "CHECK_FTS_AUX_REUSE", proc.stderr)
                    self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
