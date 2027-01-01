"""Exercise only synthetic logs; no Mac tools or real build inputs required."""
import contextlib
import io
from pathlib import Path
import runpy
import unittest

pack = runpy.run_path(str(Path(__file__).with_name('fang-pack.py')))


class PackDiagnostics(unittest.TestCase):
    def report(self, text):
        log = io.BytesIO()
        log.write(text.encode())
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = pack['diagnose'](log, pack=True)
        report = output.getvalue() + result
        self.assertNotIn('PRIVATE', report)
        return report

    def test_kernel_early_error_and_nested_trace(self):
        report = self.report('CI-PACK: kernel\n== kernel: bootstrap pass for compile records and kernel headers\n'
                             'Undefined symbols for architecture arm64\n'
                             '== kernel: archive-14-build-liuqin-gop-display-27\n'
                             '/PRIVATE/LiuqinPenService.cpp:217:8: error: PRIVATE [-Werror,-Wunused-function]\n'
                             + 'progress PRIVATE\n' * 10000 +
                             '  File "/PRIVATE/build-liuqin-gop-display-27.py", line 798, in PRIVATE\n'
                             'subprocess.CalledProcessError: PRIVATE\n')
        for word in ('build-liuqin-gop-display-27.py:798', 'LiuqinPenService.cpp:217:8',
                     'unused-function', 'calledprocesserror', 'archive-14'):
            self.assertIn(word, report)
        self.assertNotIn('undefined', report.lower())

    def test_sdk_failure_and_command_redaction(self):
        report = self.report('CI-PACK: kernel\n== kernel: archive-14-build-liuqin-gop-display-27\n'
                             "/PRIVATE/IOHIDEventService.h:41:5: fatal error: 'IOKit/hidsystem/IOLLEvent.h' file not found\n"
                             "subprocess.CalledProcessError: Command '['/PRIVATE/clang++', '-DPRIVATE', "
                             "'/PRIVATE/LiuqinPenService.cpp', '/PRIVATE/PRIVATETouchProbe.cpp']' returned non-zero exit status 1.\n")
        self.assertIn('IOLLEvent.h', report)
        self.assertIn('IOHIDEventService.h:41:5', report)
        self.assertIn('LiuqinPenService.cpp', report)
        self.assertNotIn('TouchProbe', report)

    def test_final_link(self):
        report = self.report('CI-PACK: kernel\n== kernel: archive-15-build-fileset-release-reference\n'
                             '== kernel: final XNU\nld: Undefined symbols: PRIVATE\n' + 'noise\n' * 100)
        self.assertIn('final XNU', report)
        self.assertIn('undefined symbols', report)

    def test_untrusted_paths_and_diagnostics(self):
        report = self.report('CI-PACK: kernel\n== kernel: archive-40-PRIVATE\n'
                             'InteractionPRIVATE.h:4:1: error: PRIVATE [-WPRIVATE]\n'
                             '/PRIVATE/PRIVATETouchProbe.cpp:7:2: fatal error: PRIVATE file not found\n'
                             '  File "PRIVATE.py", line 6, in PRIVATE\n')
        self.assertNotIn('TouchProbe', report)
        self.assertIn('file not found', report)

    def test_limit(self):
        errors = ''.join(f'/PRIVATE/TouchProbe.cpp:{i}:1: error: PRIVATE\n' for i in range(1, 1000))
        report = self.report('CI-PACK: kernel\n' + errors)
        self.assertIn('TouchProbe.cpp:1:1', report)
        self.assertLessEqual(report.count('TouchProbe.cpp'), 12)

    def test_short_tail_excludes_bootstrap_and_flags(self):
        report = self.report('CI-PACK: kernel\n== kernel: bootstrap pass for compile records and kernel headers\n'
                             'Undefined symbols for architecture arm64\n== kernel: archive-14-build-liuqin-gop-display-27\n'
                             "subprocess.CalledProcessError: Command '['clang', '-Wno-unused-parameter']' failed\n")
        self.assertNotIn('undefined', report.lower())
        self.assertNotIn('unused-parameter', report)
        self.assertIn('calledprocesserror', report)

    def test_warning_belongs_to_diagnostic_not_runner_output(self):
        report = self.report('CI-PACK: kernel\n== kernel: archive-15-build-liuqin-gop-display-27\n'
                             'flags: -Wimplicit-int-conversion\n'
                             '/PRIVATE/TouchReload.h:32:58: error: PRIVATE [-Werror,-Wdeprecated-volatile]\n')
        self.assertIn('TouchReload.h:32:58 [deprecated-volatile]', report)
        self.assertNotIn('implicit-int-conversion', report)

    def test_failure_scope(self):
        report = self.report('CI-PACK: kernel\nTouchProbe.cpp:1:2: error: PRIVATE\n'
                             'CI-PACK: firmware EDK II\nerror 7000 PRIVATE\n' + 'noise\n' * 50)
        self.assertNotIn('TouchProbe', report)
        self.assertIn('first firmware signal: error 7000', report)
