import importlib.util
import os
from pathlib import Path
import plistlib
import shutil
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch


ROOT: Path = Path(__file__).resolve().parents[1]


class ProjectInterface:

    def info(self, message: str) -> None:
        pass

    def success(self, message: str) -> None:
        pass

    def fail(self, message: str) -> None:
        raise AssertionError(message)


class IOSProjectTests(unittest.TestCase):
    """Check both plist producers through the project creation interface."""

    create: ModuleType

    @classmethod
    def setUpClass(cls) -> None:
        dependency = ROOT / os.environ.get("RENPY_BUILD_TMP", "tmp") / "source" / "xcodeprojer-master"
        spec = importlib.util.spec_from_file_location("renios_create", ROOT / "renios/buildlib/renios/create.py")
        assert spec is not None and spec.loader is not None
        cls.create = importlib.util.module_from_spec(spec)

        with patch.object(sys, "path", [str(dependency), *sys.path]):
            spec.loader.exec_module(cls.create)

    def assert_scene_configuration(self, plist: dict) -> None:
        manifest = plist["UIApplicationSceneManifest"]
        self.assertIs(manifest["UIApplicationSupportsMultipleScenes"], False)
        configurations = manifest["UISceneConfigurations"]["UIWindowSceneSessionRoleApplication"]
        self.assertEqual(len(configurations), 1)
        self.assertEqual(configurations[0]["UISceneConfigurationName"], "SDLSceneConfiguration")
        self.assertEqual(configurations[0]["UISceneDelegateClassName"], "SDLUIKitSceneDelegate")
        self.assertNotIn("UISceneStoryboardFile", configurations[0])
        self.assertEqual(plist["UILaunchStoryboardName"], "Launch Screen")
        self.assertIs(plist["UIRequiresFullScreen"], True)
        self.assertEqual(
            set(plist["UISupportedInterfaceOrientations"]),
            {"UIInterfaceOrientationLandscapeRight", "UIInterfaceOrientationLandscapeLeft"},
        )

    def test_prototype_adopts_single_scene_lifecycle(self) -> None:
        with (ROOT / "renios/prototype/Info.plist").open("rb") as source:
            self.assert_scene_configuration(plistlib.load(source))

    def test_generated_project_adopts_scenes_and_preserves_customization(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            staging = Path(directory)
            prototype = staging / "prototype"
            project = prototype / "prototype.xcodeproj"
            project.mkdir(parents=True)
            shutil.copyfile(
                ROOT / "renios/prototype/prototype.xcodeproj/project.pbxproj", project / "project.pbxproj"
            )
            shutil.copyfile(ROOT / "renios/prototype/Info.plist", prototype / "Info.plist")
            environment = os.environ.copy()
            environment.pop("RENPY_TEST_IOS", None)

            with patch.object(self.create, "RENIOS", str(staging)), patch.dict(os.environ, environment, clear=True):
                destination = staging / "generated"
                self.create.create_project(ProjectInterface(), str(destination), name="Scene Game", version="2.3")

            with (destination / "Info.plist").open("rb") as source:
                plist = plistlib.load(source)

            self.assert_scene_configuration(plist)
            self.assertEqual(plist["CFBundleShortVersionString"], "2.3")
            self.assertEqual(plist["CFBundleIdentifier"], "$(PRODUCT_BUNDLE_IDENTIFIER)")
            with (destination / "SceneGame.xcodeproj/project.pbxproj").open() as source:
                root, _ = self.create.xcodeprojer.parse(source.read())

            settings = [
                item["buildSettings"] for item in root["objects"].values()
                if item.get("isa") == "XCBuildConfiguration"
            ]
            self.assertTrue(any(item.get("PRODUCT_BUNDLE_IDENTIFIER") == "com.domain.SceneGame" for item in settings))
            self.assertTrue(any(item.get("PRODUCT_NAME") == "Scene Game" for item in settings))

            # The Python framework and the phase that installs its modules survive the rewrite of the project.
            objects = root["objects"]
            targets = [item for item in objects.values() if item.get("isa") == "PBXNativeTarget"]
            phases = [objects[i] for i in targets[0]["buildPhases"]]
            kinds = [i["isa"] for i in phases]
            script = kinds.index("PBXShellScriptBuildPhase")

            self.assertEqual(
                phases[script]["shellScript"], 'set -e\n/bin/bash "$PROJECT_DIR/install_python_modules.sh"\n'
            )
            self.assertGreater(script, kinds.index("PBXResourcesBuildPhase"))
            self.assertLess(script, kinds.index("PBXCopyFilesBuildPhase"))
            self.assertTrue(
                any(
                    item.get("isa") == "PBXFileReference" and item.get("path") == "Frameworks/Python.xcframework"
                    for item in objects.values()
                )
            )

    def parse_prototype(self) -> dict:
        """Returns the objects of the prototype Xcode project, by id."""

        with (ROOT / "renios/prototype/prototype.xcodeproj/project.pbxproj").open() as source:
            root, _ = self.create.xcodeprojer.parse(source.read())

        return root["objects"]

    def test_prototype_links_and_embeds_python_framework(self) -> None:
        objects = self.parse_prototype()

        references = [
            key for key, item in objects.items()
            if item.get("isa") == "PBXFileReference" and item.get("path") == "Frameworks/Python.xcframework"
        ]
        self.assertEqual(len(references), 1)

        def list_phase_files(isa: str) -> set[str]:
            """Returns the file references of the files in the target's build phases of type `isa`."""

            return {
                objects[build_file]["fileRef"]
                for item in objects.values() if item.get("isa") == isa
                for build_file in item["files"]
            }

        self.assertIn(references[0], list_phase_files("PBXFrameworksBuildPhase"))
        self.assertIn(references[0], list_phase_files("PBXCopyFilesBuildPhase"))

    def test_prototype_installs_modules_before_embedding_frameworks(self) -> None:
        """The modules become frameworks in the app, so the script runs after resources and before signing."""

        objects = self.parse_prototype()
        targets = [item for item in objects.values() if item.get("isa") == "PBXNativeTarget"]
        self.assertEqual(len(targets), 1)

        phases = [objects[i] for i in targets[0]["buildPhases"]]
        kinds = [i["isa"] for i in phases]
        script = kinds.index("PBXShellScriptBuildPhase")

        self.assertGreater(script, kinds.index("PBXResourcesBuildPhase"))
        self.assertLess(script, kinds.index("PBXCopyFilesBuildPhase"))
        self.assertIn("$PROJECT_DIR/install_python_modules.sh", phases[script]["shellScript"])
        self.assertTrue((ROOT / "renios/prototype/install_python_modules.sh").is_file())

    def test_prototype_target_settings_match_prebuilt_python(self) -> None:
        """
        Python comes from the framework, so no static Python or the libraries only it used are linked, and the
        script that installs the modules is allowed to write into the app.
        """

        objects = self.parse_prototype()
        settings = [
            item["buildSettings"] for item in objects.values()
            if item.get("isa") == "XCBuildConfiguration" and "OTHER_LDFLAGS" in item["buildSettings"]
            and isinstance(item["buildSettings"]["OTHER_LDFLAGS"], list)
        ]
        self.assertEqual(len(settings), 2)

        for item in settings:
            flags = item["OTHER_LDFLAGS"]
            self.assertEqual([i for i in flags if i.startswith("-lpython")], [])
            self.assertEqual(sorted(set(flags) & {"-lssl", "-lcrypto", "-llzma", "-lbz2"}), [])
            self.assertIn("-lrenpython", flags)
            self.assertIn("-lffi", flags)
            self.assertEqual(item["ENABLE_USER_SCRIPT_SANDBOXING"], "NO")


if __name__ == "__main__":
    unittest.main()
