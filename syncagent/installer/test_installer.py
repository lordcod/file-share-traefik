"""Source-only safety contract tests; never call Setup, the agent or Windows registry.

Run from any folder with: python syncagent/installer/test_installer.py
The Inno compiler and disposable VM provide the actual integration checks.
"""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent
SCRIPT = (ROOT / "SwimTab-Sync.iss").read_text(encoding="utf-8-sig")


def section(name):
    match = re.search(rf"(?ims)^\[{re.escape(name)}\]\s*$\n(.*?)(?=^\[|\Z)", SCRIPT)
    if match is None:
        raise AssertionError(f"missing Inno section: {name}")
    return match.group(1)


class InstallerSafetyTests(unittest.TestCase):
    def test_release_identity_and_per_user_install(self):
        setup = section("Setup")
        for directive in (
            "AppId={{B9BEB9A6-3344-4B5E-9E2B-9B9A7F2D64C1}",
            "PrivilegesRequired=lowest",
            r"DefaultDirName={localappdata}\Programs\SwimTab Sync",
            "OutputBaseFilename=SwimTab-Sync-Setup-{#AppVersion}",
            "Uninstallable=yes",
            "CreateUninstallRegKey=yes",
            "CloseApplications=no",
            "RestartApplications=no",
            "UsePreviousTasks=no",
        ):
            self.assertIn(directive, setup)
        self.assertIn('#ifndef AppVersion', SCRIPT)
        self.assertIn('#ifndef SourceExe', SCRIPT)
        self.assertIn('#ifndef OutputDir', SCRIPT)
        self.assertIn('MessagesFile: "compiler:Languages\\Russian.isl"', section("Languages"))

    def test_files_shortcuts_and_launch_are_safe(self):
        files = section("Files")
        icons = section("Icons")
        self.assertIn('#define MaintExe "SwimTab-Sync-InstallHelper.exe"', SCRIPT)
        self.assertIn('DestName: "{#MaintExe}"; Flags: dontcopy noencryption', files)
        self.assertIn('DestName: "{#AppExe}"; Flags: ignoreversion', files)
        self.assertIn('{userprograms}', icons)
        self.assertIn('{userdesktop}', icons)
        self.assertIn('Tasks: desktopicon', icons)
        run = section("Run")
        self.assertIn('postinstall nowait skipifsilent unchecked', run)
        self.assertNotRegex(SCRIPT, r'(?m)^\[UninstallDelete\]\s*$')
        self.assertNotRegex(SCRIPT, r'(?m)^\[InstallDelete\]\s*$')

    def test_stored_pairing_never_modified_and_registry_is_narrow(self):
        code = section("Code")
        self.assertIn(r"{localappdata}\SwimTab\LiveInfo\pairing.bin", code)
        self.assertIn("FileExists(", code)
        self.assertIn("RegWriteStringValue(HKCU, RunKey, RunValueName", code)
        self.assertIn("RegDeleteValue(HKCU, RunKey, RunValueName)", code)
        self.assertIn("CompareText(Existing, InstalledStartupCommand()) = 0", code)
        self.assertIn("IsKnownSwimTabStartup", code)
        self.assertNotRegex(code, r"\bHKLM\b|\bHKCR\b|\bHKA\b")
        self.assertNotRegex(code.lower(), r"\b(del(tree|file)|remove(dir|file)|deletefile|regdeletekey)\b")
        self.assertNotRegex(code.lower(), r"taskkill|stop-process|terminateprocess|restartmanager")

    def test_running_agent_stop_requires_exact_probe_and_consent(self):
        code = section("Code")
        self.assertIn('ExtractTemporaryFile(\'{#MaintExe}\')', code)
        self.assertIn("'--installer-check'", code)
        self.assertIn("'--installer-stop'", code)
        self.assertLess(code.index('ExtractTemporaryFile(\'{#MaintExe}\')'), code.index("AgentStatus := LocalAgentStatus(ExpandConstant('{tmp}"))
        self.assertIn("if AgentStatus = 1 then", code)
        self.assertIn("if AgentStatus = 0 then", code)
        self.assertIn("if not AskToStopRunningAgent(False) then", code)
        self.assertIn("(AgentStatus = 2) and (not AskToStopRunningAgent(True))", code)
        self.assertIn("/ALLOWSTOPAGENT", code)
        self.assertIn("/RESTARTAGENT", code)
        self.assertIn("WizardSilent() and HasExplicitRestartAgent()", code)
        self.assertIn("Exec(InstallExePath(), '--no-open'", code)
        self.assertIn("UninstallSilent()", code)
        self.assertIn("WizardSilent()", code)
        self.assertNotIn("CreateOleObject", code)

    def test_startup_is_enabled_only_with_prior_consent_or_explicit_choice(self):
        code = section("Code")
        tasks = section("Tasks")
        self.assertIn('Name: "autostart"', tasks)
        self.assertIn('Name: "desktopicon"', tasks)
        self.assertRegex(tasks, r'Name: "desktopicon".*Flags: unchecked')
        self.assertIn('WizardSelectTasks(\'autostart\')', code)
        self.assertIn('WizardSelectTasks(\'!autostart\')', code)
        self.assertIn("/TASKS=", code)
        self.assertIn("WizardSilent()", code)
        self.assertIn("CurrentRunCommand(Existing) and IsKnownSwimTabStartup(Existing)", code)
        self.assertIn("InstalledStartupCommand()", code)
        self.assertIn("'\" --no-open'", code)


if __name__ == "__main__":
    unittest.main(verbosity=2)
