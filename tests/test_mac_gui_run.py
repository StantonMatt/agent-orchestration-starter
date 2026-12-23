"""mac-gui-run refuses commands that open a dialog on the Mac, before it starts a job."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / 'bin/mac-gui-run'


class MacGuiRun(unittest.TestCase):
    def test_prompting_commands_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A line that opens a password dialog.
            Path(tmp, 'stage.py').write_text("text=call('/usr/bin/sfltool','dumpbtm')\n")
            Path(tmp, 'build.sh').write_text('codesign --verify app\n')
            # "true" stands in for uname, so an allowed command stops at the platform check.
            os.symlink('/usr/bin/true' if os.path.exists('/usr/bin/true') else '/bin/true', Path(tmp, 'uname'))
            for args, ok, code in [
                (['python3', '-IBu', 'stage.py'], '', 4),
                (['osascript', '-e', 'beep'], '', 4),
                (['bash', '-c', 'osascript -e beep'], '', 4),
                (['python3', '-IBu', 'stage.py'], '1', 2),
                (['bash', 'build.sh'], '', 2),
            ]:
                with self.subTest(args=args, ok=ok):
                    run = subprocess.run([str(TOOL), *args], cwd=tmp, capture_output=True, text=True,
                                         env={**os.environ, 'PATH': f'{tmp}:{os.environ["PATH"]}', 'MAC_PROMPT_OK': ok})
                    self.assertEqual(run.returncode, code, run.stderr)


if __name__ == '__main__':
    unittest.main()
