from __future__ import annotations

import json
import hashlib
import io
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import tomllib
import unittest
import zipfile
from email.parser import BytesParser
from pathlib import Path
from unittest import mock

import yaml


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
TAPL_ROOT = REPOSITORY_ROOT / "tapl"
PYPROJECT = TAPL_ROOT / "pyproject.toml"
RELEASE_WORKFLOW = REPOSITORY_ROOT / ".github" / "workflows" / "release-ctl.yml"
FORMULA_UPDATER = REPOSITORY_ROOT / ".github" / "scripts" / "update_homebrew_formula.rb"
VSCODE_PACKAGE = REPOSITORY_ROOT / "vscode-extension" / "package.json"
VSCODE_IGNORE = REPOSITORY_ROOT / "vscode-extension" / ".vscodeignore"
VSCODE_BUNDLE_SCRIPT = REPOSITORY_ROOT / "vscode-extension" / "scripts" / "bundle-extension.mjs"


class PythonPackagingContractTests(unittest.TestCase):
    def test_mcp_is_pinned_core_dependency_and_semantic_stack_is_optional(self) -> None:
        with PYPROJECT.open("rb") as pyproject_file:
            project = tomllib.load(pyproject_file)["project"]

        self.assertEqual(project["dependencies"], ["mcp==2.0.0"])
        self.assertEqual(
            project["optional-dependencies"]["semantic"],
            ["numpy>=2,<3; python_version < '3.12'", "numpy>=2.5.5,<3; python_version >= '3.12'",
             "onnxruntime>=1.32,<1.33", "sqlite-vec>=0.1.9,<0.2", "tokenizers>=0.23.3,<0.24"],
        )

    def test_management_cli_entrypoint_reports_its_version(self) -> None:
        result = self._run_python(
            "import taplctl.cli as cli; raise SystemExit(cli.main(['--version']))",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(
            result.stdout.strip(),
            r"^taplctl \d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$",
        )

    def test_dedicated_mcp_entrypoint_creates_a_server(self) -> None:
        result = self._run_python(
            "from taplctl.mcp_server import create_server; assert create_server() is not None",
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_built_distributions_include_runtime_resources_and_standalone_smoke(self) -> None:
        uv = shutil.which("uv")
        if uv is None:
            self.skipTest("uv is required to build the release wheel")

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "wheel"
            environment = os.environ.copy()
            environment.setdefault("UV_CACHE_DIR", str(Path(tmp) / "uv-cache"))
            build = subprocess.run(
                [uv, "build", "--out-dir", str(output), str(TAPL_ROOT)],
                cwd=REPOSITORY_ROOT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            wheels = list(output.glob("taplctl-*.whl"))
            self.assertEqual(len(wheels), 1)
            sources = list(output.glob("taplctl-*.tar.gz"))
            self.assertEqual(len(sources), 1)
            with tarfile.open(sources[0]) as source:
                files = {item.name.split("/", 1)[-1]: item for item in source if item.isfile()}
                self.assertEqual({name for name in files if name.startswith("tests/")},
                                 {"tests/test_package_smoke.py"})
                source_info = source.extractfile(files["PKG-INFO"]).read()

            with zipfile.ZipFile(wheels[0]) as wheel:
                names = set(wheel.namelist())
                entry_points = next(name for name in names if name.endswith(".dist-info/entry_points.txt"))
                scripts = wheel.read(entry_points).decode("utf-8")
                wheel_info = wheel.read(next(name for name in names if name.endswith(".dist-info/METADATA")))

        for info in (source_info, wheel_info):
            metadata = BytesParser().parsebytes(info)
            self.assertEqual(metadata["Name"], "taplctl")
            self.assertCountEqual(metadata.get_all("Project-URL"), [
                "Homepage, https://github.com/qkdxorjs1002/tapl",
                "Repository, https://github.com/qkdxorjs1002/tapl",
            ])

        self.assertNotIn("taplctl/importer.py", names)
        self.assertIn("taplctl/_viewer/assets/index.js", names)
        self.assertIn("taplctl/_viewer/assets/index.css", names)
        for package in (files, names):
            self.assertIn("taplctl/_skills/tapl-subagents/SKILL.md", package)
        from taplctl import behavior

        self.assertIn("taplctl/_behavior/common.md", names)
        for profile in behavior.PROFILE_IDS:
            self.assertIn(f"taplctl/_behavior/{profile}.md", names)
            self.assertIn(f"taplctl/_behavior/{profile}.short.md", names)
        self.assertIn("taplctl/mcp_catalog.json", names)
        self.assertIn("tapl-mcp = taplctl.mcp_proxy:main", scripts)
        self.assertIn("tapl-hook = taplctl.hook_cli:main", scripts)

    def test_fallback_config_inherits_default_behavior_profiles(self) -> None:
        from taplctl import behavior, config, install

        with mock.patch.object(install, "template_text", return_value=None):
            parsed = tomllib.loads(install.default_config_text())
        self.assertNotIn("behavior", parsed)
        self.assertEqual(config.from_mapping(parsed, path=Path("unused.toml"), exists=False).behavior.profiles,
                         behavior.DEFAULT_PROFILES)

    def test_vscode_package_bundles_the_mcp_client_runtime(self) -> None:
        package = json.loads(VSCODE_PACKAGE.read_text(encoding="utf-8"))
        self.assertEqual(package["dependencies"]["@modelcontextprotocol/sdk"], "1.30.0")
        self.assertEqual(package["dependencies"]["zod"], "4.4.3")
        compile_script = package["scripts"]["compile:extension"]
        self.assertIn("node scripts/bundle-extension.mjs", compile_script)
        self.assertIn("--no-dependencies", package["scripts"]["package"])
        bundle_script = VSCODE_BUNDLE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("external: ['vscode']", bundle_script)
        self.assertIn("node_modules/ajv/dist/runtime/uri.js", bundle_script)
        self.assertIn("node_modules/ajv-formats/dist/formats.js", bundle_script)

        ignored_paths = {
            line.strip()
            for line in VSCODE_IGNORE.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertIn("node_modules/**", ignored_paths)

    def _run_python(self, statement: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(TAPL_ROOT)
        return subprocess.run(
            [sys.executable, "-c", statement],
            cwd=Path.cwd(),
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )


class VsCodeMarketplaceAssetTests(unittest.TestCase):
    def test_manifest_icon_is_a_png_within_marketplace_dimensions(self) -> None:
        package = json.loads(VSCODE_PACKAGE.read_text(encoding="utf-8"))
        icon = VSCODE_PACKAGE.parent / package["icon"]
        with icon.open("rb") as icon_file:
            header = icon_file.read(24)

        self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(header[12:16], b"IHDR")
        self.assertEqual(len(header), 24)
        width, height = struct.unpack(">II", header[16:24])
        for dimension in (width, height):
            self.assertGreater(dimension, 0)
            self.assertLessEqual(
                dimension, 1024, "Marketplace icon dimensions must not exceed 1024 pixels"
            )


class HomebrewFormulaUpdaterTests(unittest.TestCase):
    BASE_FORMULA = textwrap.dedent(
        """\
        class Taplctl < Formula
          include Language::Python::Virtualenv

          desc "Fixture"
          homepage "https://example.invalid"
          url "https://example.invalid/taplctl-1.5.0.whl"
          version "1.5.0"
          sha256 "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

          depends_on "python@3.12"

          def install
            venv = virtualenv_create(libexec, "python3.12", system_site_packages: false)
            venv.pip_install_and_link buildpath
          end

          service do
            run [opt_bin/"taplctl", "searchd", "run"]
            keep_alive true
          end

          def caveats
            <<~EOS
              Semantic search dependencies are not installed by this formula.
            EOS
          end

          test do
            assert_match(/taplctl/, shell_output("#{bin}/taplctl --version"))
          end
        end
        """
    )

    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name)
        formula_dir = self.base / "Formula"
        formula_dir.mkdir()
        self.base_formula = formula_dir / "taplctl.rb"
        self.semantic_formula = formula_dir / "taplctl-semantic.rb"
        self.base_formula.write_text(self.BASE_FORMULA, encoding="utf-8")
        self.semantic_formula.write_text(
            self.BASE_FORMULA.replace("class Taplctl <", "class TaplctlSemantic <").replace(
                "  def install\n",
                "  resource \"numpy\" do\n"
                "    url \"https://example.invalid/numpy.whl\"\n"
                "    sha256 \"ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff\"\n"
                "  end\n\n"
                "  def install\n",
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_updater_adds_runtime_offline_install_and_smoke_test_idempotently(self) -> None:
        renames = self.base / "formula_renames.json"
        renames.write_text('{"older-tool":"current-tool"}', encoding="utf-8")
        first = self._run_updater()
        self.assertEqual(first.returncode, 0, first.stderr)
        base_after_first = self.base_formula.read_text(encoding="utf-8")
        self.assertFalse(self.semantic_formula.exists())
        self.assertEqual(json.loads(renames.read_text()), {"older-tool": "current-tool", "taplctl-semantic": "taplctl"})
        rename_text = renames.read_text()

        second = self._run_updater()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.base_formula.read_text(encoding="utf-8"), base_after_first)
        self.assertFalse(self.semantic_formula.exists())
        self.assertEqual(renames.read_text(), rename_text)

        self.assertIn('version "1.5.1"', base_after_first)
        self.assertEqual(base_after_first.count("  preserve_rpath\n"), 1)
        self.assertEqual(base_after_first.count('resource "mcp-runtime" do'), 4)
        self.assertEqual(base_after_first.count("# taplctl-mcp-runtime-begin"), 1)
        self.assertIn('resource("mcp-runtime").stage', base_after_first)
        self.assertIn('"--no-index", "--no-deps", "--no-compile"', base_after_first)
        self.assertIn('bin.install_symlink libexec/"bin/tapl-mcp"', base_after_first)
        self.assertIn('bin.install_symlink libexec/"bin/tapl-hook"', base_after_first)
        self.assertIn('assert_path_exists bin/"tapl-hook"', base_after_first)
        self.assertIn('from taplctl.mcp_server import create_server', base_after_first)
        self.assertIn('run [opt_bin/"taplctl", "viewer", "--service"]', base_after_first)
        self.assertIn('run_at_load true', base_after_first)
        self.assertIn('keep_alive successful_exit: false', base_after_first)
        self._assert_running_service_restart_contract(base_after_first)

        self.assertEqual(
            self._conflict_lines(base_after_first),
            [
                'conflicts_with "taplctl-pre", because: "both install the taplctl executable"',
            ],
        )
        self.assertEqual(base_after_first.count('resource "semantic-runtime" do'), 3)
        self.assertNotIn('resource "numpy" do', base_after_first)
        self.assertNotIn("Semantic search dependencies are not installed", base_after_first)
        self.assertIn('resource("semantic-runtime").stage', base_after_first)
        self.assertIn('import numpy, onnxruntime, sqlite_vec, tokenizers', base_after_first)
        self.assertIn('MacOS.version >= :sonoma', base_after_first)
        self.assertIn('CS_GNU_LIBC_VERSION', base_after_first)

        syntax = subprocess.run(
            ["ruby", "-c", str(self.base_formula)],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_generated_formula_keeps_base_and_service_on_optional_failures(self) -> None:
        result = self._run_updater()
        self.assertEqual(result.returncode, 0, result.stderr)

        # Run the generated methods with local fixture wheels and a recording
        # Homebrew DSL. Formula#system raises on a nonzero subprocess exit.
        harness = """
            require "fileutils"
            require "pathname"
            module Language
              module Python
                module Virtualenv; end
              end
            end
            module OS
              def self.mac?; true; end
            end
            class Pathname
              def install(files)
                FileUtils.cp(files, self)
              end
              def install_symlink(entry)
                mkpath
                src, dest = entry.is_a?(Hash) ? entry.first : [entry, entry.basename]
                (self/dest).make_symlink(src)
              end
            end
            class Formula
              ROOT = Pathname.pwd
              %i[desc homepage url version sha256 depends_on conflicts_with preserve_rpath
                 on_macos on_linux service test].each { |name| define_singleton_method(name) { |*| } }
              def buildpath; ROOT; end
              def libexec; ROOT/"libexec"; end
              def bin; ROOT/"bin"; end
              def var; ROOT/"var"; end
              def virtualenv_create(*); libexec.mkpath; end
              def resource(name)
                @archive = ROOT/name
                self
              end
              def stage(&block); Dir.chdir(@archive, &block); end
              def system(*args)
                puts args.join(" ")
                raise "simulated failure" if File.basename(args.last) == ARGV[1]
              end
              def opoo(message); warn message; end
              def plist_name; "test"; end
              def quiet_system(*args); puts args.join(" "); end
            end
            load ARGV[0]
            formula = Taplctl.new
            def formula.semantic_supported?; ARGV[1] != "unsupported"; end
            formula.install
            formula.post_install
        """
        for case in ("success", "unsupported", "empty", "semantic.whl", "taplctl.semantic_setup",
                     "mcp.whl", "taplctl.whl"):
            with self.subTest(case=case):
                root = self.base / case
                root.mkdir()
                (root / "taplctl.whl").touch()
                (root / "mcp-runtime").mkdir()
                (root / "mcp-runtime/mcp.whl").touch()
                (root / "semantic-runtime").mkdir()
                if case != "empty":
                    (root / "semantic-runtime/semantic.whl").touch()
                run = subprocess.run(
                    ["ruby", "-e", harness, str(self.base_formula), case],
                    cwd=root, capture_output=True, text=True, check=False,
                )
                if case in {"mcp.whl", "taplctl.whl"}:
                    self.assertNotEqual(run.returncode, 0)
                    self.assertIn("simulated failure", run.stderr)
                    self.assertNotIn("semantic.whl", run.stdout)
                    continue

                self.assertEqual(run.returncode, 0, run.stderr)
                commands = run.stdout.splitlines()
                self.assertIn("/bin/launchctl kill SIGTERM", commands[-1])
                pip = [cmd for cmd in commands if " -m pip " in cmd]
                wheels = ["mcp.whl", "taplctl.whl"]
                if case not in {"unsupported", "empty"}:
                    wheels.append("semantic.whl")
                self.assertEqual([Path(cmd.split()[-1]).name for cmd in pip], wheels)
                for cmd in pip:
                    self.assertIn("--no-index --no-deps --no-compile", cmd)
                for exe in ("taplctl", "tapl-mcp", "tapl-hook"):
                    self.assertTrue((root / "bin" / exe).is_symlink())
                if case in {"success", "taplctl.semantic_setup"}:
                    self.assertEqual((root / "libexec/tapl-models").resolve(strict=True),
                                     (root / "var/tapl/models").resolve())
                    self.assertIn("/libexec/bin/python -I -B -m taplctl.semantic_setup", commands[-2])
                else:
                    self.assertNotIn("taplctl.semantic_setup", run.stdout)
                if case == "success":
                    self.assertEqual(run.stderr, "")
                else:
                    self.assertIn("Text search remains available", run.stderr)

    @staticmethod
    def _conflict_lines(formula: str) -> list[str]:
        return [line.strip() for line in formula.splitlines() if line.lstrip().startswith("conflicts_with ")]

    def _assert_running_service_restart_contract(self, formula: str) -> None:
        self.assertEqual(formula.count("# taplctl-service-restart-begin"), 1)
        self.assertEqual(formula.count("# taplctl-service-restart-end"), 1)
        self.assertEqual(formula.count("def post_install"), 1)
        self.assertIn(
            'quiet_system "/bin/launchctl", "kill", "SIGTERM", "gui/#{Process.uid}/#{plist_name}"',
            formula,
        )
        self.assertIn('quiet_system systemctl, "--user", "daemon-reload"', formula)
        self.assertIn(
            'quiet_system systemctl, "--user", "try-restart", service_name',
            formula,
        )

    def test_updater_rejects_incomplete_service_restart_marker(self) -> None:
        self.base_formula.write_text(
            self.BASE_FORMULA.replace(
                "  def install\n",
                "  # taplctl-service-restart-begin\n\n  def install\n",
                1,
            ),
            encoding="utf-8",
        )

        result = self._run_updater()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Incomplete marked block # taplctl-service-restart-begin", result.stderr)

    def test_updater_rejects_unmanaged_post_install(self) -> None:
        self.base_formula.write_text(
            self.BASE_FORMULA.replace(
                "  service do\n",
                "  def post_install\n  end\n\n  service do\n",
                1,
            ),
            encoding="utf-8",
        )

        result = self._run_updater()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to overwrite unmanaged post_install block", result.stderr)

    def test_older_releases_do_not_retire_the_installed_formula(self) -> None:
        before = self.semantic_formula.read_bytes()
        result = self._run_updater(version="1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.semantic_formula.read_bytes(), before)
        self.assertFalse((self.base / "formula_renames.json").exists())

    def _run_updater(self, version="1.5.1") -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            {
                "RELEASE_VERSION": version,
                "WHEEL_URL": "https://example.invalid/taplctl-1.5.1.whl",
                "WHEEL_SHA256": "1" * 64,
                **{
                    f"SEMANTIC_RUNTIME_{target}_{field}": ("a" * 64 if field == "SHA256" else
                                                            f"https://example.invalid/semantic-{target}.tar.gz")
                    for target in ("MACOS_ARM64", "LINUX_ARM64", "LINUX_X86_64")
                    for field in ("URL", "SHA256")
                },
                "MCP_RUNTIME_MACOS_ARM64_URL": "https://example.invalid/macos-arm64.tar.gz",
                "MCP_RUNTIME_MACOS_ARM64_SHA256": "2" * 64,
                "MCP_RUNTIME_MACOS_X86_64_URL": "https://example.invalid/macos-x86_64.tar.gz",
                "MCP_RUNTIME_MACOS_X86_64_SHA256": "3" * 64,
                "MCP_RUNTIME_LINUX_ARM64_URL": "https://example.invalid/linux-arm64.tar.gz",
                "MCP_RUNTIME_LINUX_ARM64_SHA256": "4" * 64,
                "MCP_RUNTIME_LINUX_X86_64_URL": "https://example.invalid/linux-x86_64.tar.gz",
                "MCP_RUNTIME_LINUX_X86_64_SHA256": "5" * 64,
            }
        )
        return subprocess.run(
            ["ruby", str(FORMULA_UPDATER), "--retire-semantic", str(self.base), str(self.base_formula)],
            cwd=REPOSITORY_ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )


class WindowsInstallerAssetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        self.source = self.workspace / 'scripts'
        self.source.mkdir()
        self.output = self.workspace / 'release-dist'
        for extension in ('ps1', 'cmd'):
            shutil.copyfile(
                REPOSITORY_ROOT / f'.github/scripts/install-windows.{extension}',
                self.source / f'install-windows.{extension}',
            )

    def _prepare(self, tag: str = '3.2.1', python_version: str = '3.2.1',
                 *, check: bool = False) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(REPOSITORY_ROOT / '.github/scripts/prepare_windows_installers.py'),
                   '--tag', tag, '--python-version', python_version,
                   '--source-dir', str(self.source), '--output-dir', str(self.output)]
        if check:
            command.append('--check')
        return subprocess.run(command, text=True, capture_output=True, check=False)

    def test_stable_and_prerelease_assets_are_bound_to_their_own_version(self) -> None:
        template = (self.source / 'install-windows.ps1').read_bytes()
        for tag, version in (('3.2.1', '3.2.1'), ('3.2.1-alpha2', '3.2.1a2'),
                             ('3.2.1-beta3', '3.2.1b3'), ('3.2.1-rc4', '3.2.1rc4')):
            with self.subTest(tag=tag):
                result = self._prepare(tag, version)
                self.assertEqual(result.returncode, 0, result.stderr)
                published = (self.output / 'install.ps1').read_bytes()
                expected = template.replace(b'__TAPL_RELEASE_TAG__', tag.encode()).replace(
                    b'__TAPL_RELEASE_PYTHON_VERSION__', version.encode())
                self.assertEqual(published, expected)
                self.assertNotRegex(published, rb'__TAPL_[A-Z0-9_]+__')
                self.assertIn(f'$ReleaseTag = "{tag}"'.encode(), published)
                self.assertIn(f'$ReleasePythonVersion = "{version}"'.encode(), published)
                for extension in ('ps1', 'cmd'):
                    self.assertNotEqual((self.output / f'install.{extension}').read_bytes(),
                                        (REPOSITORY_ROOT / f'install.{extension}').read_bytes())
                self.assertEqual((self.output / 'install.cmd').read_bytes(),
                                 (self.source / 'install-windows.cmd').read_bytes())
                validation = self._prepare(tag, version, check=True)
                self.assertEqual(validation.returncode, 0, validation.stderr)
        self.assertEqual((self.source / 'install-windows.ps1').read_bytes(), template)

    def test_rejects_malformed_and_mismatched_tag_versions_without_writing_assets(self) -> None:
        for tag, version in (('v3.2.1', '3.2.1'), ('3.2.1-beta', '3.2.1b1'),
                             ('03.2.1', '3.2.1'), ('3.2.1', '3.2.2'),
                             ('3.2.1-beta1', '3.2.1'), ('3.2.1-rc1', '3.2.1b1'),
                             ('3.2.1', '3.2.1;exit 0')):
            with self.subTest(tag=tag, version=version):
                result = self._prepare(tag, version)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.output.exists())

    def test_rejects_missing_duplicate_and_unresolved_template_tokens(self) -> None:
        template_path = self.source / 'install-windows.ps1'
        template = template_path.read_bytes()
        for token in (b'__TAPL_RELEASE_TAG__', b'__TAPL_RELEASE_PYTHON_VERSION__'):
            for invalid in (template.replace(token, b''), template + b'\n# ' + token):
                with self.subTest(token=token, duplicate=invalid.endswith(token)):
                    template_path.write_bytes(invalid)
                    result = self._prepare()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('exactly once', result.stderr)
                    self.assertFalse(self.output.exists())
        template_path.write_bytes(template + b'\n# __TAPL_UNKNOWN_TOKEN__')
        result = self._prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unresolved template token', result.stderr)
        self.assertFalse(self.output.exists())

    def test_check_rejects_tampered_or_missing_assets_without_rewriting(self) -> None:
        result = self._prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        for extension in ('ps1', 'cmd'):
            asset = self.output / f'install.{extension}'
            original = asset.read_bytes()
            asset.write_bytes(original + b'\nREM changed')
            validation = self._prepare(check=True)
            self.assertNotEqual(validation.returncode, 0)
            self.assertIn('does not match', validation.stderr)
            self.assertEqual(asset.read_bytes(), original + b'\nREM changed')
            asset.write_bytes(original)
        (self.output / 'install.cmd').unlink()
        self.assertNotEqual(self._prepare(check=True).returncode, 0)
        self.assertFalse((self.output / 'install.cmd').exists())


class ReleaseWorkflowContractTests(unittest.TestCase):
    def test_producers_run_concurrently_and_publication_requires_every_gate(self) -> None:
        workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding='utf-8'))
        jobs = workflow['jobs']
        producers = {'windows-installer-fixtures', 'windows-installer-preflight',
                     'build-packages', 'linux-runtime', 'macos-runtime'}
        self.assertEqual(set(jobs), producers | {'semantic-model-files', 'release', 'homebrew'})
        self.assertEqual(set(jobs['release']['needs']), producers)
        model_consumers = {'windows-installer-preflight', 'linux-runtime', 'macos-runtime'}
        for name in model_consumers:
            self.assertEqual(jobs[name]['needs'], 'semantic-model-files')
            download = next(step for step in jobs[name]['steps'] if step['name'] == 'Download verified semantic model files')
            self.assertEqual(download['with']['name'], 'verified-semantic-model-files')
        for name in (producers - model_consumers) | {'semantic-model-files'}:
            self.assertNotIn('needs', jobs[name], f'{name} must start independently')
        for name, job in jobs.items():
            self.assertNotIn('continue-on-error', job)
            if name == 'homebrew':
                self.assertEqual(job['if'], "success() && !startsWith(needs.release.outputs.version, '3.')")
            else:
                self.assertNotIn('if', job, f'{name} must require successful dependencies')
            for step in job['steps']:
                self.assertNotIn('continue-on-error', step)
                self.assertNotIn('always()', step.get('if', ''))
        self.assertEqual(workflow['concurrency'], {
            'group': 'release-${{ github.ref }}', 'cancel-in-progress': False,
        })
        steps = {step['name']: step for step in jobs['release']['steps']}
        names = list(steps)
        self.assertLess(names.index('Require Homebrew tap token'), names.index('Publish GitHub Release'))
        self.assertIn('exit 1', steps['Require Homebrew tap token']['run'])
        for before, after in zip(
            ('Prepare release assets', 'Validate release assets', 'Smoke-test isolated MCP runtime'),
            ('Validate release assets', 'Smoke-test isolated MCP runtime', 'Publish GitHub Release'),
        ):
            self.assertLess(names.index(before), names.index(after))
        self.assertNotIn('Build Python wheel', steps)
        self.assertNotIn('Build MCP runtime wheelhouses', steps)

    def test_versioned_artifact_handoffs_preserve_viewer_build_order(self) -> None:
        jobs = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding='utf-8'))['jobs']
        build_steps = {step['name']: step for step in jobs['build-packages']['steps']}
        names = list(build_steps)
        ordered = ['Resolve release version', 'Sync Python package version', 'Build shared Viewer assets',
                   'Build Python wheel', 'Verify versioned wheel', 'Verify settings upgrades against the built wheel',
                   'Upload versioned wheel']
        self.assertEqual(sorted(ordered, key=names.index), ordered)
        self.assertIn('release_version.py', build_steps['Resolve release version']['run'])
        self.assertEqual(build_steps['Sync Python package version']['env'], {
            'PYTHON_VERSION': '${{ steps.version.outputs.python_version }}',
        })
        viewer = build_steps['Build shared Viewer assets']
        self.assertEqual(viewer['env'], {'VITE_TAPL_CTL_VERSION': '${{ steps.version.outputs.version }}'})
        self.assertLess(viewer['run'].index('npm run test:host'), viewer['run'].index('npm run compile:webview'))
        packages = build_steps['Upload versioned wheel']['with']
        self.assertEqual(packages['name'], 'release-wheel-${{ steps.version.outputs.version }}')
        self.assertEqual(packages['path'],
                         'release-dist/taplctl-${{ steps.version.outputs.python_version }}-py3-none-any.whl')
        self.assertEqual(packages['if-no-files-found'], 'error')
        verification = build_steps['Verify versioned wheel']['run']
        self.assertIn('set -euo pipefail', verification)
        self.assertIn('test -f "release-dist/taplctl-${PYTHON_VERSION}-py3-none-any.whl"', verification)
        for job_name, upload_name, artifact_name in (
            ('linux-runtime', 'Upload Linux runtime', 'runtime-${{ matrix.target }}'),
            ('macos-runtime', 'Upload signed macOS runtime', 'signed-runtime-${{ matrix.target }}'),
        ):
            upload = next(step for step in jobs[job_name]['steps'] if step['name'] == upload_name)
            self.assertEqual(upload['with']['name'], artifact_name)
            self.assertEqual(upload['with']['path'],
                             'release-dist/taplctl-*-runtime-${{ steps.version.outputs.version }}-${{ matrix.target }}.tar.gz')
            self.assertEqual(upload['with']['if-no-files-found'], 'error')
        downloads = [step['with'] for step in jobs['release']['steps']
                     if step.get('uses') == 'actions/download-artifact@v4']
        self.assertEqual(downloads, [{'name': name, 'path': 'release-dist'} for name in (
            packages['name'], 'signed-runtime-macos-arm64', 'signed-runtime-macos-x86_64',
            'runtime-linux-arm64', 'runtime-linux-x86_64',
        )])

    def test_downstream_channels_use_exact_validated_release_outputs(self) -> None:
        jobs = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding='utf-8'))['jobs']
        expected_outputs = {
            key: '${{ steps.version.outputs.' + key + ' }}'
            for key in ('version', 'python_version', 'prerelease')
        }
        asset_keys = ['wheel_url', 'wheel_sha256'] + [
            f'mcp_runtime_{target}_{field}'
            for target in ('macos_arm64', 'macos_x86_64', 'linux_arm64', 'linux_x86_64')
            for field in ('url', 'sha256')
        ]
        asset_keys.extend(f'semantic_runtime_{target}_{field}'
                          for target in ('macos_arm64', 'linux_arm64', 'linux_x86_64')
                          for field in ('url', 'sha256'))
        expected_outputs.update({key: '${{ steps.assets.outputs.' + key + ' }}' for key in asset_keys})
        self.assertEqual(jobs['release']['outputs'], expected_outputs)
        homebrew = jobs['homebrew']
        self.assertEqual(homebrew['needs'], 'release')
        self.assertEqual(homebrew['if'], "success() && !startsWith(needs.release.outputs.version, '3.')")
        token = next(step for step in jobs['release']['steps'] if step['name'] == 'Require Homebrew tap token')
        self.assertEqual(token['if'], "success() && !startsWith(steps.version.outputs.version, '3.')")
        steps = {step['name']: step for step in homebrew['steps']}
        self.assertEqual(list(steps), ['Checkout source', 'Checkout Homebrew tap', 'Update taplctl Homebrew package'])
        self.assertEqual(steps['Checkout Homebrew tap']['with']['token'], '${{ secrets.HOMEBREW_TAP_TOKEN }}')
        update = steps['Update taplctl Homebrew package']
        for key in asset_keys:
            self.assertEqual(update['env'][key.upper()], '${{ needs.release.outputs.' + key + ' }}')
        self.assertEqual(update['env']['RELEASE_VERSION'], '${{ needs.release.outputs.python_version }}')
        self.assertEqual(update['env']['RELEASE_PRERELEASE'], '${{ needs.release.outputs.prerelease }}')
        for check in ('ruby -c .github/scripts/update_homebrew_formula.rb',
                      'ruby -c homebrew-tap/Formula/taplctl-pre.rb', 'git -C homebrew-tap diff --cached --quiet'):
            self.assertIn(check, update['run'])
        stable_branch = update['run'].split('if [[ "${RELEASE_PRERELEASE}" == "false" ]]; then', 1)[1].split('\nfi', 1)[0]
        self.assertIn('--retire-semantic homebrew-tap', stable_branch)
        self.assertIn('tap_paths+=(formula_renames.json)', update['run'])
        self.assertIn('stable_brew_files+=("${PRE_FORMULA_TEMPLATE}")', stable_branch)
        self.assertIn('--pre-alias homebrew-tap/Aliases/taplctl@pre', update['run'])
        self.assertNotIn('id-token', jobs['release']['permissions'])
        self.assertEqual(yaml.safe_load(RELEASE_WORKFLOW.read_text())['permissions'], {'contents': 'read'})

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "Requires Bash")
    def test_maintenance_and_prerelease_publication_never_move_latest(self) -> None:
        jobs = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
        publish = next(step for step in jobs["release"]["steps"] if step["name"] == "Publish GitHub Release")
        # Run the actual create and edit paths. No access to a real release or credentials.
        commands = """
            gh() {
              case "$1 $2" in
                "release view") [[ "$EXISTS" == yes ]] ;;
                "api --paginate") printf '[]' ;;
                "release create"|"release edit") printf '%s\\n' "$@" ;;
                "release upload") return 0 ;;
                *) return 1 ;;
              esac
            }
            jq() { cat >/dev/null; }
        """
        for major in (3, 10, 30):
            for pre in (True, False):
                tag = f"{major}.7.1" + ("-beta1" if pre else "")
                for exists in ("yes", "no"):
                    with self.subTest(tag=tag, exists=exists), tempfile.TemporaryDirectory() as temp:
                        env = dict(PATH=os.environ["PATH"], EXISTS=exists, TAG_VERSION=tag, RELEASE_TAG=tag,
                                   RELEASE_PRERELEASE=str(pre).lower(), GITHUB_REPOSITORY="example/tapl")
                        result = subprocess.run(["bash", "-c", commands + publish["run"]], cwd=temp,
                                                env=env, check=True, capture_output=True, text=True)
                        args = result.stdout.splitlines()
                        self.assertEqual(args[:3], ["release", "edit" if exists == "yes" else "create", tag])
                        self.assertEqual("--latest=false" in args, major == 3 or pre)
                        self.assertNotIn("--latest", args)
                        self.assertEqual("--prerelease" in args, pre)
                        self.assertEqual("--prerelease=false" in args, not pre and exists == "yes")

    def test_asset_validation_rejects_missing_extra_or_tampered_artifacts(self) -> None:
        jobs = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding='utf-8'))['jobs']
        validation = next(step for step in jobs['release']['steps'] if step['name'] == 'Validate release assets')
        source = validation['run'].split("<<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]
        for tag, version in (('3.2.1', '3.2.1'), ('3.2.1-beta1', '3.2.1b1')):
            with self.subTest(tag=tag), tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                assets = root / 'release-dist'
                assets.mkdir()
                wheel_name = f'taplctl-{version}-py3-none-any.whl'
                wheel = assets / wheel_name
                wheel.write_bytes(b'wheel fixture')
                wheel_hash = hashlib.sha256(wheel.read_bytes()).hexdigest()
                base_url = f'https://github.com/example/tapl/releases/download/{tag}/'
                wheel_url = base_url + wheel_name
                manifest = assets / 'taplctl-install-manifest.json'
                manifest.write_text(json.dumps({
                    'schema_version': 1, 'version': version,
                    'wheel': {'url': wheel_url, 'sha256': wheel_hash},
                }))
                for name in ('install.ps1', 'install.cmd'):
                    (assets / name).write_bytes(b'fixture')
                env = dict(os.environ, GITHUB_REPOSITORY='example/tapl', GITHUB_REF_NAME=tag, TAG_VERSION=tag)
                for kind, targets, distributions in (
                    ("mcp", ("macos-arm64", "macos-x86_64", "linux-arm64", "linux-x86_64"),
                     ("mcp", "mcp_types", "pydantic", "pydantic_core", "cryptography")),
                    ("semantic", ("macos-arm64", "linux-arm64", "linux-x86_64"),
                     ("numpy", "onnxruntime", "sqlite_vec", "tokenizers")),
                ):
                    for target in targets:
                        name = f'taplctl-{kind}-runtime-{tag}-{target}.tar.gz'
                        archive = assets / name
                        with tarfile.open(archive, 'w:gz') as output:
                            for distribution in distributions:
                                content = b'runtime fixture'
                                info = tarfile.TarInfo(f'./{distribution}-1.0-py3-none-any.whl')
                                info.size = len(content)
                                output.addfile(info, io.BytesIO(content))
                        key = f'{kind}_runtime_{target}'.upper().replace('-', '_')
                        env[f'{key}_URL'] = base_url + name
                        env[f'{key}_SHA256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
                self.assertEqual(len(list(assets.iterdir())), 11)

                def validate() -> subprocess.CompletedProcess[str]:
                    return subprocess.run(
                        [sys.executable, '-c', source, str(manifest), str(wheel), version, wheel_url, wheel_hash],
                        cwd=root, env=env, capture_output=True, text=True, check=False,
                    )

                result = validate()
                self.assertEqual(result.returncode, 0, result.stderr)
                extra = assets / f'tapl-workflow-viewer-{tag}.vsix'
                extra.write_bytes(b'extra')
                self.assertIn('release asset set mismatch', validate().stderr)
                extra.unlink()
                missing = assets / 'install.cmd'
                missing.unlink()
                self.assertIn('release asset set mismatch', validate().stderr)
                missing.mkdir()
                self.assertIn('release asset set mismatch', validate().stderr)
                missing.rmdir()
                missing.write_bytes(b'fixture')
                wheel.write_bytes(b'tampered wheel')
                self.assertIn('wheel SHA-256 mismatch', validate().stderr)
                wheel.write_bytes(b'wheel fixture')
                env['MCP_RUNTIME_LINUX_ARM64_SHA256'] = '0' * 64
                self.assertIn('MCP runtime SHA-256 mismatch', validate().stderr)
                env['MCP_RUNTIME_LINUX_ARM64_URL'] = base_url + 'wrong-runtime.tar.gz'
                self.assertIn('unexpected MCP runtime URL', validate().stderr)

    def test_windows_matrix_and_release_preflight_use_actual_wheel_lifecycle(self) -> None:
        windows = yaml.safe_load(
            (REPOSITORY_ROOT / '.github/workflows/windows.yml').read_text(encoding='utf-8')
        )
        release = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding='utf-8'))
        ci_job = windows['jobs']['windows-installer-tests']
        preflight = release['jobs']['windows-installer-preflight']
        fixtures = release['jobs']['windows-installer-fixtures']
        setup_names = {'Checkout source', 'Set up Python', 'Download verified semantic model files'}
        ci_checks = {step['name']: step for step in ci_job['steps'] if step['name'] not in setup_names}
        icon_check = ci_checks.pop('Validate Marketplace icon dimensions')
        lock_check = ci_checks.pop('Test cross-process configuration writes')
        self.assertIn('pytest -q tapl/tests/test_config_lock.py', lock_check['run'])
        viewer_workflow = yaml.safe_load(
            (REPOSITORY_ROOT / '.github/workflows/release.yml').read_text(encoding='utf-8')
        )
        viewer_steps = {step['name']: step for step in viewer_workflow['jobs']['build']['steps']}
        self.assertIn(icon_check['run'].splitlines()[-1].strip(),
                      viewer_steps['Validate Marketplace icon dimensions']['run'])
        release_checks = [dict(step) for job in (fixtures, preflight) for step in job['steps']
                          if step['name'] not in setup_names]
        semantic = next(step for step in release_checks if step['name'] == 'Verify Windows x64 semantic wheel on CPU')
        self.assertEqual(semantic.pop('env'), {'TAPL_MODEL_CACHE': '${{ runner.temp }}/tapl-semantic-models'})
        self.assertEqual(len(release_checks), len(ci_checks), 'Every CI check must run exactly once')
        self.assertEqual({step['name']: step for step in release_checks}, ci_checks)
        for job in (ci_job, fixtures, preflight):
            self.assertEqual(job['steps'][:2], ci_job['steps'][:2])
            self.assertEqual(job['runs-on'], 'windows-latest')
            self.assertEqual(job['strategy']['matrix']['python-version'], ['3.11', '3.12'])
        fixture_steps = {step['name']: step for step in fixtures['steps']}
        runtime_steps = {step['name']: step for step in preflight['steps']}
        self.assertEqual(set(fixture_steps) - setup_names, {
            'Parse installer and lifecycle smoke with Windows PowerShell 5.1',
            'Test standalone Windows bootstrap', 'Run Windows installer tests (stdlib-only fixtures)',
        })
        parser = fixture_steps['Parse installer and lifecycle smoke with Windows PowerShell 5.1']
        self.assertEqual(parser['shell'], 'powershell')
        self.assertIn('Language.Parser]::ParseFile', parser['run'])
        for script in ('install.ps1', '.github/scripts/install-windows.ps1',
                       '.github/scripts/windows_install_smoke.ps1'):
            self.assertIn(f"'{script}'", parser['run'])
        installer_tests = fixture_steps['Run Windows installer tests (stdlib-only fixtures)']['run'].split()
        self.assertEqual(installer_tests[:4], ['python', '-m', 'unittest', '-v'])
        self.assertIn('tapl.tests.test_installer_windows', installer_tests)
        self.assertIn('python -m unittest -v tapl.tests.test_installer_bootstrap',
                      fixture_steps['Test standalone Windows bootstrap']['run'])
        self.assertIn('pip install "./tapl[test]"', runtime_steps['Test Windows runtime regressions']['run'])
        self.assertIn('pytest -q tapl/tests/test_windows_runtime.py tapl/tests/test_upgrade_refresh.py',
                      runtime_steps['Test Windows runtime regressions']['run'])
        self.assertIn('tapl.tests.test_release_packaging.WindowsInstallerAssetTests',
                      runtime_steps['Test version-bound Windows release assets']['run'])
        self.assertNotIn('Validate Marketplace icon dimensions', runtime_steps)
        self.assertIn('pip wheel --no-deps', runtime_steps['Build actual TAPL wheel']['run'])
        smoke = runtime_steps['Test actual wheel install, update, reinstall, uninstall and CLI/MCP runtime']
        self.assertEqual(smoke['shell'], 'powershell')
        self.assertIn('windows_install_smoke.ps1 -Wheel $wheel -Python', smoke['run'])
        runtime_names = list(runtime_steps)
        self.assertLess(runtime_names.index('Test Windows runtime regressions'),
                        runtime_names.index('Test version-bound Windows release assets'))
        self.assertLess(runtime_names.index('Build actual TAPL wheel'), runtime_names.index(smoke['name']))
        self.assertTrue({'windows-installer-fixtures', 'windows-installer-preflight'} <=
                        set(release['jobs']['release']['needs']))
        release_steps = {step['name']: step for step in release['jobs']['release']['steps']}
        preparation = release_steps['Prepare release assets']['run']
        validation = release_steps['Validate release assets']['run']
        helper = 'python .github/scripts/prepare_windows_installers.py'
        for command in (preparation, validation):
            self.assertIn(helper, command)
            self.assertIn('--tag "${TAG_VERSION}" --python-version "${PYTHON_VERSION}"', command)
            self.assertIn('--output-dir release-dist', command)
        self.assertNotIn('--check', preparation)
        self.assertIn('--check', validation)
        self.assertNotIn('cp install.ps1', preparation)
        self.assertNotIn('cp install.cmd', preparation)
        self.assertIn('release-dist/*', release_steps['Publish GitHub Release']['run'])

    def test_windows_wheel_smoke_stages_release_wrapper_with_adjacent_payload(self) -> None:
        smoke = (REPOSITORY_ROOT / '.github/scripts/windows_install_smoke.ps1').read_text(encoding='utf-8')
        for extension in ('ps1', 'cmd'):
            self.assertIn(
                f"Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'install-windows.{extension}') "
                f"-Destination (Join-Path $installerRoot 'install.{extension}')",
                smoke,
            )
        self.assertIn("& (Join-Path $installerRoot 'install.cmd') @InstallerArguments", smoke)
        self.assertNotIn("& (Join-Path $repoRoot 'install.cmd')", smoke)
        self.assertIn("prepare_windows_installers.py') --tag $pinnedVersion", smoke)
        self.assertIn("Pinned release accepted a different manifest version.", smoke)

    def test_release_builds_validates_and_installs_all_runtime_archives(self) -> None:
        workflow_text = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        workflow = yaml.safe_load(workflow_text)
        steps = workflow["jobs"]["release"]["steps"]
        named_steps = {step.get("name"): step for step in steps if step.get("name")}

        linux_job = workflow["jobs"]["linux-runtime"]
        linux_steps = {step['name']: step for step in linux_job['steps']}
        runtime_step = linux_steps["Build MCP runtime wheelhouses"]["run"]
        self.assertEqual(linux_job['strategy']['matrix']['include'], [
            {'target': 'linux-arm64', 'platform': 'manylinux2014_aarch64', 'runner': 'ubuntu-24.04-arm'},
            {'target': 'linux-x86_64', 'platform': 'manylinux2014_x86_64', 'runner': 'ubuntu-24.04'},
        ])
        self.assertEqual(linux_job["runs-on"], "${{ matrix.runner }}")
        semantic_step = linux_steps["Build and exercise the native semantic wheelhouse"]["run"]
        self.assertIn("--no-index", semantic_step)
        self.assertIn("build_semantic_wheelhouse.py", semantic_step)
        self.assertIn("semantic_runtime_smoke.py", semantic_step)
        self.assertIn("semantic_runtime_smoke.py", next(step["run"] for step in
                      workflow["jobs"]["windows-installer-preflight"]["steps"]
                      if step["name"] == "Verify Windows x64 semantic wheel on CPU"))
        self.assertIn('--platform "${platform}"', runtime_step)
        self.assertIn('--python-version 3.12', runtime_step)
        self.assertIn('--implementation cp', runtime_step)
        self.assertIn('required = {"mcp", "mcp_types", "pydantic", "pydantic_core", "cryptography"}', runtime_step)
        self.assertIn('unexpected MCP runtime asset', runtime_step)
        self.assertNotIn("macos-", runtime_step)
        self.assertIn("--only-binary=:all:", runtime_step)
        self.assertIn("mcp==", runtime_step)
        self.assertIn("--sort=name", runtime_step)

        macos_job = workflow["jobs"]["macos-runtime"]
        self.assertEqual(macos_job["runs-on"], "${{ matrix.runner }}")
        self.assertEqual(
            {item["target"]: item["runner"] for item in macos_job["strategy"]["matrix"]["include"]},
            {"macos-arm64": "macos-15", "macos-x86_64": "macos-15-intel"},
        )
        self.assertEqual(
            {item["target"] for item in macos_job["strategy"]["matrix"]["include"]},
            {"macos-arm64", "macos-x86_64"},
        )
        self.assertIn("macos-runtime", workflow["jobs"]["release"]["needs"])
        macos_steps = {step["name"]: step for step in macos_job["steps"]}
        signer = macos_steps["Sign and verify macOS runtime wheels"]
        self.assertNotIn("if", signer)
        self.assertNotIn("continue-on-error", signer)
        self.assertIn("sign_macos_runtime.sh", signer["run"])
        self.assertEqual(signer["env"]["APPLE_TEAM_ID"], "${{ vars.APPLE_TEAM_ID }}")
        self.assertEqual(
            signer["env"]["MACOS_CERTIFICATE_P12_BASE64"],
            "${{ secrets.MACOS_CERTIFICATE_P12_BASE64 }}",
        )
        macos_names = list(macos_steps)
        install_check = macos_steps["Verify signatures after Homebrew install and reinstall"]
        self.assertNotIn("if", install_check)
        self.assertNotIn("continue-on-error", install_check)
        self.assertIn("verify_homebrew_macos.py", install_check["run"])
        self.assertEqual(install_check["env"]["APPLE_TEAM_ID"], "${{ vars.APPLE_TEAM_ID }}")
        self.assertLess(
            macos_names.index("Archive signed macOS runtime"),
            macos_names.index("Verify signatures after Homebrew install and reinstall"),
        )
        self.assertLess(
            macos_names.index("Verify signatures after Homebrew install and reinstall"),
            macos_names.index("Upload signed macOS runtime"),
        )
        self.assertLess(
            macos_names.index("Sign and verify macOS runtime wheels"),
            macos_names.index("Archive signed macOS runtime"),
        )
        names = [step.get("name") for step in steps]
        for target in ("arm64", "x86_64"):
            download_name = f"Download signed macOS {target} runtime"
            download = named_steps[download_name]
            self.assertEqual(download["with"]["name"], f"signed-runtime-macos-{target}")
            self.assertEqual(download["with"]["path"], "release-dist")
            self.assertNotIn('pattern', download['with'])
            self.assertLess(names.index(download_name), names.index("Prepare release assets"))

        validation_step = named_steps["Validate release assets"]
        for env_name in (
            "MCP_RUNTIME_MACOS_ARM64_URL",
            "MCP_RUNTIME_MACOS_X86_64_URL",
            "MCP_RUNTIME_LINUX_ARM64_URL",
            "MCP_RUNTIME_LINUX_X86_64_URL",
        ):
            self.assertIn(env_name, validation_step["env"])
        self.assertIn("required_runtime_distributions", validation_step["run"])

        smoke_step = named_steps["Smoke-test isolated MCP runtime"]["run"]
        self.assertIn("--no-index --no-deps --no-compile", smoke_step)
        self.assertIn("Client(server)", smoke_step)
        self.assertIn('call_tool("tapl_get_status"', smoke_step)

        homebrew = workflow['jobs']['homebrew']
        self.assertEqual(homebrew['needs'], 'release')
        update_step = next(step for step in homebrew['steps'] if step['name'] == 'Update taplctl Homebrew package')
        self.assertIn("update_homebrew_formula.rb", update_step["run"])
        self.assertIn("MCP_RUNTIME_MACOS_ARM64_SHA256", update_step["env"])
        self.assertNotIn('Update taplctl Homebrew package', named_steps)


class ReleaseMcpSmokeTests(unittest.TestCase):
    def _run_smoke(self) -> None:
        from taplctl import db

        workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
        smoke_step = next(
            step for step in workflow["jobs"]["release"]["steps"]
            if step.get("name") == "Smoke-test isolated MCP runtime"
        )
        source = smoke_step["run"].split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        with tempfile.TemporaryDirectory() as temporary_directory:
            workspace = Path(temporary_directory) / "workspace"
            (workspace / ".git").mkdir(parents=True)
            db.initialize_workspace(workspace)
            with mock.patch.object(sys, "argv", ["-", str(workspace)]):
                exec(compile(source, str(RELEASE_WORKFLOW), "exec"), {})

    def test_smoke_accepts_current_mcp_tools(self) -> None:
        self._run_smoke()

    def test_smoke_accepts_new_registered_tools(self) -> None:
        from taplctl.mcp_server import create_server

        def extended_server(**kwargs):
            server = create_server(**kwargs)

            @server.tool(name="tapl_future_tool")
            def future_tool() -> dict[str, bool]:
                return {"ok": True}

            return server

        with mock.patch("taplctl.mcp_server.create_server", side_effect=extended_server):
            self._run_smoke()

    def test_smoke_rejects_missing_tool_even_when_count_matches(self) -> None:
        from mcp import Client

        original_list_tools = Client.list_tools

        async def renamed_tool(client, *args, **kwargs):
            result = await original_list_tools(client, *args, **kwargs)
            for tool in result.tools:
                if tool.name == "tapl_configure_subagents":
                    tool.name = "tapl_unexpected_tool"
                    break
            return result

        with mock.patch.object(Client, "list_tools", renamed_tool):
            with self.assertRaises(BaseExceptionGroup) as raised:
                self._run_smoke()
        self.assertRegex(
            repr(raised.exception.subgroup(SystemExit)),
            "missing=.*tapl_configure_subagents.*unexpected=.*tapl_unexpected_tool",
        )


if __name__ == "__main__":
    unittest.main()
