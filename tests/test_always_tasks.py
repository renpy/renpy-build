import inspect
import re
import unittest

import renpybuild.task
import tasks as tasks

# Template variables and attributes that name paths inside the renpy/ directory. ({{ dist }} and {{ distlib }} are
# outside it on the web, but tasks using them are held to the same rule.)
RENPY_PATH: re.Pattern[str] = re.compile(
    r"\{\{\s*(renpy|dist|distlib|dlpa|rapt|renios|jniLibs|jni_unstripped|ac|acm)\s*\}\}|\bc\.renpy\b"
)

# Run-once tasks that name a path inside renpy/ without writing there, with the reason.
READ_ONLY: dict[str, str] = {
    "prism.download": "Runs a script that ships with Ren'Py, with its output sent to the build tree.",
}


class AlwaysTaskTests(unittest.TestCase):
    """Check which tasks are allowed to touch the renpy/ directory."""

    def test_tasks_using_renpy_paths_always_run(self) -> None:
        """
        A task that runs once is skipped in later builds, so a file it put into renpy/ stays missing after
        renpy/ is cleaned or replaced. Every task whose body names a path inside renpy/ must be always=True.

        This reads the source of each task function. It does not follow helpers the task calls.
        """

        self.assertTrue(renpybuild.task.tasks, "No tasks are registered.")

        offenders = [
            f"{task.name}.{task.task}"
            for task in renpybuild.task.tasks
            if not task.always
            and f"{task.name}.{task.task}" not in READ_ONLY
            and RENPY_PATH.search(inspect.getsource(task.function))
        ]

        self.assertEqual(offenders, [], "Run-once tasks that name a path inside renpy/.")


if __name__ == "__main__":
    unittest.main()
