"""Installer behavior checks using isolated user directories; no live configuration writes."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def snapshot(directory):
    return {
        p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in directory.rglob('*') if p.is_file()
    }


class InstallerChecks:
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='evo-dev-install-')
        self.addCleanup(self.temporary.cleanup)
        self.user = Path(self.temporary.name) / 'user with spaces'
        self.user.mkdir()
        self.codex = self.user / '.codex'
        self.skill = self.user / '.agents/skills/project-setup'
        self.environment = os.environ.copy()
        self.environment.pop('CODEX_HOME', None)
        self.environment.pop('CLAUDE_CONFIG_DIR', None)

    def run_setup(self, expected=0, profile_only=False, client=None):
        options = ([self.profile_only_option] if profile_only else [])
        if client:
            options += [self.client_option, client]
        result = subprocess.run(
            self.command + [str(self.user)] + options, cwd=self.temporary.name,
            env=self.environment, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def write(self, path, contents):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding='utf-8')

    def test_fresh_install_and_repeat_preserve_unrelated_configuration(self):
        self.write(self.codex / 'config.toml', 'model = "my-existing-model"\n')
        self.write(self.codex / 'auth.json', 'existing credential sentinel')
        self.write(self.user / '.agents/skills/other/SKILL.md', 'existing other skill')
        before = snapshot(self.user)
        self.run_setup()
        for path, digest in before.items():
            self.assertEqual(snapshot(self.user)[path], digest)
        self.assertEqual((self.codex / 'AGENTS.md').read_bytes(), (ROOT / 'profile/AGENTS.md').read_bytes())
        self.assertEqual(snapshot(self.skill), snapshot(ROOT / 'skills/project-setup'))
        installed = snapshot(self.user)
        self.assertIn('UNCHANGED:', self.run_setup())
        self.assertEqual(installed, snapshot(self.user))

    def test_differing_profile_and_customized_skill_are_preserved(self):
        self.write(self.codex / 'AGENTS.md', 'My existing rules\n')
        shutil.copytree(ROOT / 'skills/project-setup', self.skill)
        self.write(self.skill / 'SKILL.md', 'Locally customized skill\n')
        self.write(self.skill / 'local-notes.md', 'Keep extra files too\n')
        before = snapshot(self.user)
        self.assertIn('REVIEW:', self.run_setup(expected=1))
        self.assertEqual(before, snapshot(self.user))

    def test_empty_existing_profile_is_preserved(self):
        self.write(self.codex / 'AGENTS.md', '')
        self.run_setup(expected=1)
        self.assertEqual((self.codex / 'AGENTS.md').read_bytes(), b'')
        self.assertTrue((self.skill / 'SKILL.md').is_file())

    def test_empty_existing_skill_directory_is_preserved(self):
        self.skill.mkdir(parents=True)
        self.assertIn('REVIEW:', self.run_setup(expected=1))
        self.assertEqual(list(self.skill.iterdir()), [])

    def test_codex_home_is_respected(self):
        alternate = Path(self.temporary.name) / 'custom codex home'
        self.environment['CODEX_HOME'] = str(alternate)
        self.run_setup()
        self.assertTrue((alternate / 'AGENTS.md').is_file())
        self.assertFalse(self.codex.exists())
        self.assertTrue((self.skill / 'SKILL.md').is_file())

    def test_profile_only_installs_no_standalone_skills(self):
        self.run_setup(profile_only=True)
        self.assertEqual((self.codex / 'AGENTS.md').read_bytes(), (ROOT / 'profile/AGENTS.md').read_bytes())
        self.assertFalse((self.user / '.agents').exists())
        before = snapshot(self.user)
        self.run_setup(profile_only=True)
        self.assertEqual(before, snapshot(self.user))

    def test_profile_only_preserves_differing_preferences_and_existing_skills(self):
        self.write(self.codex / 'AGENTS.md', 'My existing personal rules')
        self.write(self.skill / 'SKILL.md', 'My customized skill')
        self.write(self.codex / 'skills/project-setup/SKILL.md', 'My legacy skill')
        before = snapshot(self.user)
        self.run_setup(expected=1, profile_only=True)
        self.assertEqual(before, snapshot(self.user))

    def test_claude_installs_only_its_profile_and_preserves_codex_configuration(self):
        self.write(self.codex / 'AGENTS.md', 'Existing Codex preferences')
        self.write(self.codex / 'AGENTS.override.md', 'Existing Codex override')
        self.write(self.codex / 'config.toml', 'Existing Codex settings')
        self.write(self.user / '.claude/settings.json', '{"existing":true}')
        before = snapshot(self.user)
        self.run_setup(client='claude')
        for path, digest in before.items():
            self.assertEqual(snapshot(self.user)[path], digest)
        self.assertEqual((self.user / '.claude/CLAUDE.md').read_bytes(), (ROOT / 'profile/AGENTS.md').read_bytes())
        self.assertFalse((self.user / '.agents').exists())
        installed = snapshot(self.user)
        self.run_setup(client='claude')
        self.assertEqual(installed, snapshot(self.user))

    def test_claude_preserves_existing_preferences(self):
        self.write(self.user / '.claude/CLAUDE.md', 'Existing Claude preferences')
        before = snapshot(self.user)
        self.run_setup(expected=1, client='claude')
        self.assertEqual(before, snapshot(self.user))
        self.assertFalse(self.codex.exists())

    def test_claude_config_directory_overrides_default_and_ignores_codex_home(self):
        target = Path(self.temporary.name) / 'custom Claude config'
        self.environment['CLAUDE_CONFIG_DIR'] = str(target)
        self.environment['CODEX_HOME'] = str(Path(self.temporary.name) / 'separate Codex config')
        self.run_setup(client='claude')
        self.assertEqual((target / 'CLAUDE.md').read_bytes(), (ROOT / 'profile/AGENTS.md').read_bytes())
        self.assertFalse((self.user / '.claude').exists())
        self.assertFalse(Path(self.environment['CODEX_HOME']).exists())

    def test_alternate_skill_installation_prevents_duplicate(self):
        self.write(self.codex / 'skills/project-setup/SKILL.md', 'Legacy installation')
        self.run_setup(expected=1)
        self.assertFalse(self.skill.exists())
        self.assertEqual((self.codex / 'skills/project-setup/SKILL.md').read_text(), 'Legacy installation')

    def test_override_is_reported_and_preserved(self):
        self.write(self.codex / 'AGENTS.override.md', 'My temporary override')
        self.assertIn('AGENTS.override.md', self.run_setup(expected=1))
        self.assertEqual((self.codex / 'AGENTS.override.md').read_text(), 'My temporary override')

    def test_unexpected_destination_type_is_preserved(self):
        self.write(self.codex / 'AGENTS.md/AGENTS.md', 'A directory, not a profile')
        self.write(self.skill, 'A file, not a skill directory')
        before = snapshot(self.user)
        self.run_setup(expected=1)
        self.assertEqual(before, snapshot(self.user))

    def test_matching_symlink_is_preserved(self):
        self.skill.parent.mkdir(parents=True)
        try:
            self.skill.symlink_to(ROOT / 'skills/project-setup', target_is_directory=True)
        except OSError:
            self.skipTest('Symlink creation unavailable for this user')
        self.run_setup()
        self.assertTrue(self.skill.is_symlink())
        self.assertEqual(self.skill.resolve(), ROOT / 'skills/project-setup')

    def test_broken_symlink_is_preserved(self):
        self.skill.parent.mkdir(parents=True)
        try:
            self.skill.symlink_to(self.user / 'missing-skill', target_is_directory=True)
        except OSError:
            self.skipTest('Symlink creation unavailable for this user')
        self.run_setup(expected=1)
        self.assertTrue(self.skill.is_symlink())
        self.assertFalse((self.user / 'missing-skill').exists())


@unittest.skipUnless(shutil.which('sh'), 'POSIX shell unavailable')
class ShellInstallerTests(InstallerChecks, unittest.TestCase):
    command = ['sh', str(ROOT / 'setup.sh'), '--user-directory']
    profile_only_option = '--profile-only'
    client_option = '--client'


@unittest.skipUnless(shutil.which('pwsh') or shutil.which('powershell'), 'PowerShell unavailable')
class PowerShellInstallerTests(InstallerChecks, unittest.TestCase):
    command = [shutil.which('pwsh') or shutil.which('powershell') or 'pwsh',
               '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ROOT / 'setup.ps1'), '-UserDirectory']
    profile_only_option = '-ProfileOnly'
    client_option = '-Client'


if __name__ == '__main__':
    unittest.main()
