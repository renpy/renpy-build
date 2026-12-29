"""Runs the script that installs Python's extension modules into an iOS app, with stand-ins for Xcode's tools."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT: Path = Path(__file__).resolve().parents[1]

SCRIPT: Path = ROOT / "renios/prototype/install_python_modules.sh"

SIMULATOR: str = "ios-arm64_x86_64-simulator"
"""The XCframework slice used for simulator builds."""


class InstallPythonModulesTests(unittest.TestCase):
    """
    The script only uses plutil, lipo and codesign from Xcode. Here each is a shell script that logs its arguments
    (lipo also concatenates its inputs), so the files and directories the script produces can be checked on Linux.
    What the real tools do with them is not covered.
    """

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        # The space is deliberate: project and app names often have one.
        self.project: Path = Path(temporary.name) / "My Game"
        self.app: Path = Path(temporary.name) / "Build Products" / "My Game.app"
        self.tools: Path = Path(temporary.name) / "tools"
        self.log: Path = Path(temporary.name) / "tools.log"

        framework = self.project / "Frameworks/Python.xcframework"
        (framework / "build").mkdir(parents=True)
        (framework / "build/iOS-dylib-Info-template.plist").write_text("template")

        for directory, tag in (
            ("ios-arm64/lib-arm64", "iphoneos"),
            (f"{SIMULATOR}/lib-arm64", "iphonesimulator"),
            (f"{SIMULATOR}/lib-x86_64", "iphonesimulator"),
        ):
            modules = framework / directory / "python3.15/lib-dynload"
            modules.mkdir(parents=True)

            for module in ("zlib", "_ssl"):
                (modules / f"{module}.cpython-315-{tag}.so").write_text(f"{module} from {directory}\n")

            (modules / "_ssl.xcprivacy").write_text("privacy")

        (self.app / "base/lib/python3.15").mkdir(parents=True)

        self.tools.mkdir()
        # Each tool logs one line per run, with a tab between arguments, so that an argument split at the space
        # in the app's path shows up as extra arguments.
        record = 'printf "%s\\t" "$(basename "$0")" "$@" >> "$TOOL_LOG"; echo >> "$TOOL_LOG"\n'

        self.write_tool("plutil", record)
        self.write_tool("codesign", record)
        self.write_tool(
            "lipo",
            record
            + 'inputs=()\n'
            'while [ $# -gt 0 ] && [ "$1" != "-output" ]; do [ "$1" != "-create" ] && inputs+=("$1"); shift; done\n'
            '[ $# -eq 2 ] || exit 2\n'
            'cat "${inputs[@]}" > "$2"\n',
        )

    def write_tool(self, name: str, body: str) -> None:
        """Creates the stand-in tool `name`, a bash script with `body`."""

        path = self.tools / name
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(0o755)

    def run_script(self, platform: str, archs: str, identity: str = "-") -> subprocess.CompletedProcess[str]:
        """Runs the script as Xcode would for `platform` (an EFFECTIVE_PLATFORM_NAME) and `archs`."""

        environment = {
            "PATH": f"{self.tools}:{os.environ['PATH']}",
            "PROJECT_DIR": str(self.project),
            "CODESIGNING_FOLDER_PATH": str(self.app),
            "EFFECTIVE_PLATFORM_NAME": platform,
            "ARCHS": archs,
            "PLATFORM_FAMILY_NAME": "iOS",
            "PRODUCT_BUNDLE_IDENTIFIER": "com.domain.MyGame",
            "EXPANDED_CODE_SIGN_IDENTITY": identity,
            "RENPY_CODESIGN": str(self.tools / "codesign"),
            "TOOL_LOG": str(self.log),
        }

        return subprocess.run(
            ["/bin/bash", str(SCRIPT)], env=environment, capture_output=True, text=True, timeout=60
        )

    def read_log(self) -> list[list[str]]:
        """Returns the commands the stand-in tools were run with, each a list of the tool's name and arguments."""

        if not self.log.exists():
            return []

        return [line.split("\t")[:-1] for line in self.log.read_text().splitlines()]

    def test_device_build_makes_a_framework_for_each_module(self) -> None:
        # A certificate's name rather than "-", the ad-hoc identity, so that the identity passed on is checked.
        identity = "Apple Development: Some Person (ABCDE12345)"

        result = self.run_script("-iphoneos", "arm64", identity=identity)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        frameworks = self.app / "Frameworks"
        dynload = self.app / "base/lib/python3.15/lib-dynload"

        self.assertEqual(sorted(i.name for i in frameworks.iterdir()), ["_ssl.framework", "zlib.framework"])
        self.assertEqual((frameworks / "zlib.framework/zlib").read_text(), "zlib from ios-arm64/lib-arm64\n")
        self.assertEqual((frameworks / "zlib.framework/Info.plist").read_text(), "template")

        # Python finds the module through the .fwork file, and the module's location through the .origin file.
        self.assertEqual(
            sorted(i.name for i in dynload.iterdir()),
            ["_ssl.cpython-315-iphoneos.fwork", "zlib.cpython-315-iphoneos.fwork"],
        )
        self.assertEqual(
            (dynload / "zlib.cpython-315-iphoneos.fwork").read_text(), "Frameworks/zlib.framework/zlib\n"
        )
        self.assertEqual(
            (frameworks / "zlib.framework/zlib.origin").read_text(),
            "base/lib/python3.15/lib-dynload/zlib.cpython-315-iphoneos.fwork\n",
        )

        # Only the module that has a privacy manifest gets one.
        self.assertEqual((frameworks / "_ssl.framework/PrivacyInfo.xcprivacy").read_text(), "privacy")
        self.assertFalse((frameworks / "zlib.framework/PrivacyInfo.xcprivacy").exists())

        log = self.read_log()
        plist = str(frameworks / "_ssl.framework/Info.plist")
        self.assertIn(["plutil", "-replace", "CFBundleExecutable", "-string", "_ssl", plist], log)
        self.assertIn(["plutil", "-replace", "CFBundleIdentifier", "-string", "com.domain.MyGame.-ssl", plist], log)

        # The framework is the last argument, whole, and the identity follows --sign.
        signed = [i for i in log if i[0] == "codesign"]
        self.assertEqual(
            [i[-1] for i in signed], [str(frameworks / "_ssl.framework"), str(frameworks / "zlib.framework")]
        )

        for command in signed:
            self.assertEqual(command[command.index("--sign") + 1], identity)

    def test_nothing_is_signed_without_an_identity(self) -> None:
        result = self.run_script("-iphoneos", "arm64", identity="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.assertTrue((self.app / "Frameworks/zlib.framework/zlib").is_file())
        self.assertEqual([i for i in self.read_log() if i[0] == "codesign"], [])

    def test_simulator_build_uses_its_architecture(self) -> None:
        result = self.run_script("-iphonesimulator", "x86_64")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.assertEqual(
            (self.app / "Frameworks/zlib.framework/zlib").read_text(), f"zlib from {SIMULATOR}/lib-x86_64\n"
        )

    def test_two_architectures_are_merged(self) -> None:
        result = self.run_script("-iphonesimulator", "arm64 x86_64")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.assertEqual(
            (self.app / "Frameworks/zlib.framework/zlib").read_text(),
            f"zlib from {SIMULATOR}/lib-arm64\nzlib from {SIMULATOR}/lib-x86_64\n",
        )

    def test_rebuild_replaces_what_an_earlier_build_installed(self) -> None:
        """Frameworks and .fwork files of a module that is gone, or of another platform, do not stay in the app."""

        self.assertEqual(self.run_script("-iphonesimulator", "arm64").returncode, 0)

        frameworks = self.app / "Frameworks"
        other = frameworks / "Other.framework"
        other.mkdir()
        (other / "Other").write_text("not a Python module")

        for directory in (self.project / "Frameworks/Python.xcframework").glob("*/lib-*/python3.15/lib-dynload"):
            for module in directory.glob("_ssl.*"):
                module.unlink()

        result = self.run_script("-iphoneos", "arm64")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        self.assertEqual(sorted(i.name for i in frameworks.iterdir()), ["Other.framework", "zlib.framework"])
        self.assertEqual(
            [i.name for i in (self.app / "base/lib/python3.15/lib-dynload").iterdir()],
            ["zlib.cpython-315-iphoneos.fwork"],
        )

    def assert_refused(self, result: subprocess.CompletedProcess[str], message: str) -> None:
        """Checks that the script stopped with an error containing `message` and installed nothing."""

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("error: ", result.stdout)
        self.assertIn(message, result.stdout)
        self.assertFalse((self.app / "Frameworks").exists())

    def test_architecture_without_modules_is_refused(self) -> None:
        self.assert_refused(self.run_script("-iphoneos", "x86_64"), "no modules for x86_64")

    def test_project_without_the_framework_is_refused(self) -> None:
        shutil.rmtree(self.project / "Frameworks")

        self.assert_refused(self.run_script("-iphoneos", "arm64"), "Python.xcframework is missing")

    def test_app_without_the_standard_library_is_refused(self) -> None:
        shutil.rmtree(self.app / "base/lib/python3.15")

        self.assert_refused(self.run_script("-iphoneos", "arm64"), "no base/lib/python3.15")


if __name__ == "__main__":
    unittest.main()
