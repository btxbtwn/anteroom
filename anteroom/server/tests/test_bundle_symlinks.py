from __future__ import annotations

import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from anteroom.services.bundle_symlinks import zip_symlink_members


class ZipSymlinkMembersTest(unittest.TestCase):
    def test_detects_symlink_members_in_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "linked.zip"
            link = zipfile.ZipInfo("Anteroom.app/Contents/Current")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("Anteroom.app/Contents/Info.plist", "plist")
                zf.writestr(link, "3.12")
            self.assertEqual(zip_symlink_members(archive), [("Anteroom.app/Contents/Current", "3.12")])


class PackageMacosScriptTest(unittest.TestCase):
    def test_package_script_signs_inside_out_without_flatten(self):
        """Keep framework symlinks and sign every binary with one identity, inside-out."""
        scripts = Path(__file__).resolve().parents[2] / "scripts"
        for name in ("package-macos-app.sh", "package-connector.sh"):
            text = (scripts / name).read_text(encoding="utf-8")
            self.assertNotIn("flatten_symlinks", text)
            # Apple discourages --deep for signing; it is only used to verify.
            self.assertNotIn("codesign --force --deep", text)
            self.assertIn("scripts/sign_macos_bundle.py", text)
            self.assertIn("notarize-macos-app.sh", text)
        self.assertIn("_validate_zip_members", (scripts / "package-macos-app.sh").read_text(encoding="utf-8"))

    def test_package_script_uses_npm_ci_not_npm_install(self):
        script = (Path(__file__).resolve().parents[2] / "scripts" / "package-macos-app.sh").read_text(encoding="utf-8")
        self.assertIn("npm ci", script)
        self.assertNotIn("npm install", script)

    def test_macos_workflow_installs_before_signing_secrets_and_disables_checkout_credentials(self):
        import yaml

        workflow_path = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "studio-macos.yml"
        raw = workflow_path.read_text(encoding="utf-8")
        self.assertNotIn("pip install -U pip", raw)

        workflow = yaml.safe_load(raw)
        package_steps = workflow["jobs"]["package"]["steps"]
        names = [step.get("name", "") for step in package_steps]
        install_idx = names.index("Install dependencies and build frontend")
        certs_idx = names.index("Import signing certificates")
        notary_idx = names.index("Write the notarization key")
        package_idx = names.index("Package app")
        self.assertLess(install_idx, certs_idx)
        self.assertLess(install_idx, notary_idx)
        self.assertLess(notary_idx, package_idx)
        self.assertIn("--prebuilt", package_steps[package_idx]["run"])

        connector_steps = workflow["jobs"]["package-connector"]["steps"]
        connector_names = [step.get("name", "") for step in connector_steps]
        connector_install_idx = connector_names.index("Install locked Python dependencies")
        connector_certs_idx = connector_names.index("Import signing certificate")
        connector_notary_idx = connector_names.index("Write the notarization key")
        connector_idx = connector_names.index("Package standalone subscription connector")
        self.assertLess(connector_install_idx, connector_certs_idx)
        self.assertLess(connector_install_idx, connector_notary_idx)
        self.assertLess(connector_notary_idx, connector_idx)
        self.assertIn("--prebuilt", connector_steps[connector_idx]["run"])

        for job_name, job in workflow["jobs"].items():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    self.assertIs(
                        step.get("with", {}).get("persist-credentials"),
                        False,
                        f"{job_name} checkout must set persist-credentials: false",
                    )
