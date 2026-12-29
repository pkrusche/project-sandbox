import importlib.util
import io
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "update-pins.py"

sys.path.insert(0, str(ROOT / "src"))

from project_sandbox import config_agents


def _load_module():
    spec = importlib.util.spec_from_file_location("update_pins", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Register before exec so dataclass resolution works under
    # `from __future__ import annotations`.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


update_pins = _load_module()


class PypiProgressTests(TestCase):
    def test_latest_version_reports_package_before_request(self) -> None:
        output = io.StringIO()

        def fake_request_json(url: str) -> object:
            self.assertEqual(
                output.getvalue(), "Checking PyPI for example-package...\n"
            )
            return {
                "info": {"version": "2.0.0"},
                "releases": {
                    "2.0.0": [{"upload_time_iso_8601": "2020-01-01T00:00:00Z"}]
                },
            }

        with (
            patch.object(update_pins, "request_json", side_effect=fake_request_json),
            redirect_stdout(output),
        ):
            version = update_pins.latest_pypi_version("example-package")

        self.assertEqual(version, "2.0.0")


class ReleaseAgeTests(TestCase):
    def test_release_younger_than_minimum_age_is_skipped(self) -> None:
        release = update_pins.UpstreamRelease(
            "2.0.0", datetime.now(UTC) - timedelta(hours=23)
        )
        with redirect_stdout(io.StringIO()):
            eligible = update_pins.release_is_old_enough(
                release, timedelta(hours=24), source="test"
            )
        self.assertFalse(eligible)

    def test_release_at_least_minimum_age_is_eligible(self) -> None:
        release = update_pins.UpstreamRelease(
            "2.0.0", datetime.now(UTC) - timedelta(hours=25)
        )
        self.assertTrue(
            update_pins.release_is_old_enough(
                release, timedelta(hours=24), source="test"
            )
        )

    def test_selects_latest_release_that_is_old_enough(self) -> None:
        releases = [
            update_pins.UpstreamRelease("3.0.0", datetime.now(UTC) - timedelta(days=2)),
            update_pins.UpstreamRelease("2.0.0", datetime.now(UTC) - timedelta(days=3)),
            update_pins.UpstreamRelease(
                "5.0.0", datetime.now(UTC) - timedelta(hours=2)
            ),
            update_pins.UpstreamRelease(
                "4.0.0-alpha.1", datetime.now(UTC) - timedelta(hours=1)
            ),
        ]
        output = io.StringIO()
        with redirect_stdout(output):
            selected = update_pins.latest_old_enough_release(
                releases, timedelta(hours=24), source="test"
            )
        self.assertIsNotNone(selected)
        self.assertEqual(selected.version, "3.0.0")
        self.assertIn("5.0.0 is newer", output.getvalue())
        self.assertNotIn("alpha", output.getvalue())

    def test_prerelease_and_dev_versions_are_not_stable(self) -> None:
        self.assertIsNone(update_pins.version_key("1.2.3-alpha.1"))
        self.assertIsNone(update_pins.version_key("1.2.3-dev-202609161748"))
        self.assertEqual(update_pins.version_key("1.2.3"), (0, (1, 2, 3), 0))
        self.assertGreater(
            update_pins.comparable_version_key("1.2.3-alpha.1"),
            update_pins.comparable_version_key("1.2.2"),
        )

    def test_returns_no_release_when_all_releases_are_too_new(self) -> None:
        releases = [
            update_pins.UpstreamRelease("3.0.0", datetime.now(UTC) - timedelta(hours=2))
        ]
        output = io.StringIO()
        with redirect_stdout(output):
            selected = update_pins.latest_old_enough_release(
                releases, timedelta(hours=24), source="test"
            )
        self.assertIsNone(selected)
        self.assertIn("Skipping test", output.getvalue())

    def test_does_not_move_a_pin_backward_to_an_eligible_release(self) -> None:
        current = update_pins.UpstreamRelease(
            "3.0.0", datetime.now(UTC) - timedelta(hours=2)
        )
        target = update_pins.UpstreamRelease(
            "2.0.0", datetime.now(UTC) - timedelta(days=2)
        )
        with redirect_stdout(io.StringIO()):
            can_move = update_pins.pin_can_move_forward(
                current.version, target, source="test"
            )
        self.assertFalse(can_move)


class UvImagePinTests(TestCase):
    def test_regex_matches_contiguous_form(self) -> None:
        text = (
            "COPY --from=ghcr.io/astral-sh/uv:0.11.23@sha256:"
            + "a" * 64
            + " /uv /usr/local/bin/uv"
        )
        match = update_pins.UV_IMAGE_RE.search(text)
        self.assertIsNotNone(match)
        self.assertEqual(match.group("version"), "0.11.23")
        self.assertEqual(match.group("digest"), "a" * 64)
        self.assertIsNone(match.group("sep"))

    def test_regex_matches_split_string_literal_form(self) -> None:
        # dockerfile.py splits the tag and digest across adjacent Python string
        # literals; the pin must still be recognised there.
        text = (
            '        "FROM ghcr.io/astral-sh/uv:0.11.23"\n'
            '        "@sha256:' + "b" * 64 + '"\n'
            '        " AS uv-bin",'
        )
        match = update_pins.UV_IMAGE_RE.search(text)
        self.assertIsNotNone(match)
        self.assertEqual(match.group("version"), "0.11.23")
        self.assertEqual(match.group("digest"), "b" * 64)
        self.assertIsNotNone(match.group("sep"))

    def test_substitution_preserves_split_literal_layout(self) -> None:
        text = (
            '        "FROM ghcr.io/astral-sh/uv:0.11.23"\n'
            '        "@sha256:' + "b" * 64 + '"\n'
            '        " AS uv-bin",'
        )
        new_version, new_digest = "0.99.0", "c" * 64

        def repl(match):
            sep = match.group("sep") or ""
            return f"ghcr.io/astral-sh/uv:{new_version}{sep}@sha256:{new_digest}"

        updated = update_pins.UV_IMAGE_RE.sub(repl, text)
        # The two-literal layout (version on one line, digest on the next) is
        # preserved so the helper remains readable and diffs stay minimal.
        self.assertIn(f'"FROM ghcr.io/astral-sh/uv:{new_version}"', updated)
        self.assertIn(f'"@sha256:{new_digest}"', updated)
        self.assertIn('" AS uv-bin"', updated)

    def test_pin_is_found_in_both_dockerfile_and_helper(self) -> None:
        # Regression: the uv pin lives in both the committed Dockerfile and the
        # dockerfile.py helper that generates it. Both must be matched so they
        # stay in sync; previously the helper's split form was silently skipped.
        # The build-proxy e2e fixture must track the same pin.
        for path in (
            update_pins.DOCKERFILE,
            update_pins.DOCKERFILE_HELPER,
            update_pins.BUILD_PROXY_FIXTURE,
        ):
            with self.subTest(path=path.name):
                matches = list(update_pins.UV_IMAGE_RE.finditer(path.read_text()))
                self.assertEqual(len(matches), 1, f"no uv pin matched in {path}")

    def test_dockerfile_helper_and_fixture_pins_agree(self) -> None:
        pins = set()
        for path in (
            update_pins.DOCKERFILE,
            update_pins.DOCKERFILE_HELPER,
            update_pins.BUILD_PROXY_FIXTURE,
        ):
            match = update_pins.UV_IMAGE_RE.search(path.read_text())
            pins.add((match.group("version"), match.group("digest")))
        self.assertEqual(len(pins), 1, pins)


class NpmPinUpdateTests(TestCase):
    def test_collect_npm_updates_requires_openai_sdk_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            template = Path(tmp) / "Dockerfile.j2"
            text = update_pins.DOCKERFILE_TEMPLATE.read_text(encoding="utf-8")
            match = next(
                match
                for match in update_pins.NPM_PIN_RE.finditer(text)
                if match.group("package") == "@ai-sdk/openai"
            )
            text = text.replace(match.group(0), "npm install -g @ai-sdk/openai")
            template.write_text(text, encoding="utf-8")

            with (
                patch.object(update_pins, "DOCKERFILE_TEMPLATE", template),
                self.assertRaisesRegex(RuntimeError, "@ai-sdk/openai"),
            ):
                update_pins.collect_npm_updates()

    def test_collect_npm_updates_can_update_openai_sdk_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            template = Path(tmp) / "Dockerfile.j2"
            template.write_text(
                update_pins.DOCKERFILE_TEMPLATE.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            current_versions = {
                match.group("package"): match.group("version")
                for match in update_pins.NPM_PIN_RE.finditer(
                    template.read_text(encoding="utf-8")
                )
            }
            package = "@ai-sdk/openai"
            latest = "999.0.0"

            def fake_latest_npm_releases(
                name: str,
            ) -> list[update_pins.UpstreamRelease]:
                version = latest if name == package else current_versions[name]
                return [
                    update_pins.UpstreamRelease(
                        version,
                        datetime.now(UTC) - timedelta(days=2),
                    )
                ]

            with (
                patch.object(update_pins, "DOCKERFILE_TEMPLATE", template),
                patch.object(
                    update_pins,
                    "latest_npm_releases",
                    side_effect=fake_latest_npm_releases,
                ),
            ):
                updates = update_pins.collect_npm_updates()

                self.assertEqual(len(updates), 1)
                self.assertEqual(updates[0].label, f"npm {package}")
                self.assertEqual(updates[0].current, current_versions[package])
                self.assertEqual(updates[0].latest, latest)

                updates[0].apply()

            self.assertIn(
                f"npm install -g {package}@{latest}",
                template.read_text(encoding="utf-8"),
            )

    def test_collect_npm_updates_can_update_pi_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            template = Path(tmp) / "Dockerfile.j2"
            config_agents_path = Path(tmp) / "config_agents.py"
            template.write_text(
                update_pins.DOCKERFILE_TEMPLATE.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            config_agents_path.write_text(
                update_pins.CONFIG_AGENTS.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            current_versions = {
                match.group("package"): match.group("version")
                for match in update_pins.NPM_PIN_RE.finditer(
                    template.read_text(encoding="utf-8")
                )
            }
            package = "@earendil-works/pi-coding-agent"
            latest = "999.0.0"

            def fake_latest_npm_releases(
                name: str,
            ) -> list[update_pins.UpstreamRelease]:
                version = latest if name == package else current_versions[name]
                return [
                    update_pins.UpstreamRelease(
                        version,
                        datetime.now(UTC) - timedelta(days=2),
                    )
                ]

            with (
                patch.object(update_pins, "DOCKERFILE_TEMPLATE", template),
                patch.object(update_pins, "CONFIG_AGENTS", config_agents_path),
                patch.object(
                    update_pins,
                    "latest_npm_releases",
                    side_effect=fake_latest_npm_releases,
                ),
            ):
                updates = update_pins.collect_npm_updates()

                self.assertEqual(len(updates), 1)
                self.assertEqual(updates[0].label, f"npm {package}")
                self.assertEqual(updates[0].current, current_versions[package])
                self.assertEqual(updates[0].latest, latest)

                updates[0].apply()

            self.assertIn(
                f"npm install -g {package}@{latest}",
                template.read_text(encoding="utf-8"),
            )
            self.assertIn(
                f'_PI_NPM_VERSION_PIN = "{latest}"',
                config_agents_path.read_text(encoding="utf-8"),
            )

    def test_collect_npm_updates_requires_copilot_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            template = Path(tmp) / "Dockerfile.j2"
            text = update_pins.DOCKERFILE_TEMPLATE.read_text(encoding="utf-8")
            match = next(
                match
                for match in update_pins.NPM_PIN_RE.finditer(text)
                if match.group("package") == "@github/copilot"
            )
            text = text.replace(match.group(0), "npm install -g @github/copilot")
            template.write_text(text, encoding="utf-8")

            with (
                patch.object(update_pins, "DOCKERFILE_TEMPLATE", template),
                self.assertRaisesRegex(RuntimeError, "@github/copilot"),
            ):
                update_pins.collect_npm_updates()

    def test_collect_npm_updates_can_update_copilot_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            template = Path(tmp) / "Dockerfile.j2"
            template.write_text(
                update_pins.DOCKERFILE_TEMPLATE.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            current_versions = {
                match.group("package"): match.group("version")
                for match in update_pins.NPM_PIN_RE.finditer(
                    template.read_text(encoding="utf-8")
                )
            }
            package = "@github/copilot"
            self.assertIn(package, current_versions)
            latest = "999.0.0"

            def fake_latest_npm_releases(
                name: str,
            ) -> list[update_pins.UpstreamRelease]:
                version = latest if name == package else current_versions[name]
                return [
                    update_pins.UpstreamRelease(
                        version,
                        datetime.now(UTC) - timedelta(days=2),
                    )
                ]

            with (
                patch.object(update_pins, "DOCKERFILE_TEMPLATE", template),
                patch.object(
                    update_pins,
                    "latest_npm_releases",
                    side_effect=fake_latest_npm_releases,
                ),
            ):
                updates = update_pins.collect_npm_updates()
                self.assertEqual([u.label for u in updates], [f"npm {package}"])
                updates[0].apply()

            self.assertIn(
                f"RUN npm install -g {package}@{latest}\n",
                template.read_text(encoding="utf-8"),
            )

    def test_config_agents_pi_pin_matches_dockerfile_template(self) -> None:
        # Regression: config_agents._PI_NPM_VERSION_PIN is a second, manually
        # maintained copy of the pi-coding-agent npm pin (used to populate
        # settings.json's lastChangelogVersion). Keep this assertion as a
        # repository-level guard in addition to testing the updater callback.
        package = update_pins.PI_NPM_PACKAGE
        text = update_pins.DOCKERFILE_TEMPLATE.read_text(encoding="utf-8")
        match = next(
            m
            for m in update_pins.NPM_PIN_RE.finditer(text)
            if m.group("package") == package
        )
        self.assertEqual(match.group("version"), config_agents._PI_NPM_VERSION_PIN)


class SquidSidecarPinTests(TestCase):
    DIGEST = "4bcff63911fcb4448bd4fdacec207030997caf25e9bea4045fa6c8c44de311d1"

    def test_regex_matches_split_and_contiguous_forms(self) -> None:
        split = '    "alpine:3.22.1"\n    "@sha256:' + "a" * 64 + '"\n'
        contiguous = "FROM alpine:3.22.1@sha256:" + "b" * 64 + "\n"
        for text, digest in ((split, "a" * 64), (contiguous, "b" * 64)):
            with self.subTest(text=text):
                match = update_pins.ALPINE_IMAGE_RE.search(text)
                self.assertEqual(match.group("version"), "3.22.1")
                self.assertEqual(match.group("digest"), digest)
        self.assertEqual(
            update_pins.SQUID_APK_RE.search("apk add squid~6.12 socat").group(
                "version"
            ),
            "6.12",
        )

    def test_sidecar_and_fixture_pins_agree(self) -> None:
        # current_squid_sidecar_pins raises when the pin files disagree. Check
        # shape, not literal values, so update-pins bumps keep this passing.
        version, digest, squid = update_pins.current_squid_sidecar_pins()
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertRegex(squid, r"^\d+\.\d+$")

    def test_disagreeing_pins_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for name, version in (("a", "3.22.1"), ("b", "3.24.3")):
                path = Path(tmp) / name
                path.write_text(
                    f"FROM alpine:{version}@sha256:{self.DIGEST}\n"
                    "RUN apk add squid~6.12\n",
                    encoding="utf-8",
                )
                files.append(path)
            with patch.object(update_pins, "SQUID_SIDECAR_PIN_FILES", files):
                with self.assertRaisesRegex(RuntimeError, "disagree"):
                    update_pins.current_squid_sidecar_pins()

    def test_parse_apkindex(self) -> None:
        index = (
            b"C:Q1abc=\nP:socat\nV:1.8.0.3-r1\n\n"
            b"C:Q1def=\nP:squid\nV:6.12-r1\nA:x86_64\n\n"
        )
        self.assertEqual(update_pins.parse_apkindex_version(index, "squid"), "6.12-r1")
        with self.assertRaises(RuntimeError):
            update_pins.parse_apkindex_version(index, "nginx")
        self.assertEqual(update_pins.squid_release("6.12-r1"), "6.12")
        self.assertEqual(update_pins.squid_release("7.0.1-r0"), "7.0")

    def _temp_pin_files(self, tmp: Path) -> tuple[Path, Path]:
        sidecar = tmp / "sidecar_image.py"
        sidecar.write_text(
            'BASE_IMAGE = (\n    "alpine:3.22.1"\n    "@sha256:'
            + self.DIGEST
            + '"\n)\n'
            'SQUID_PACKAGE = "squid~6.12"\n'
        )
        fixture = tmp / "Dockerfile"
        fixture.write_text(
            "FROM alpine:3.22.1@sha256:" + self.DIGEST + "\n"
            "RUN apk add --no-cache squid~6.12 openssl su-exec\n"
        )
        return sidecar, fixture

    def test_collector_updates_both_files(self) -> None:
        old = datetime.now(UTC) - timedelta(days=10)
        with tempfile.TemporaryDirectory() as tmp:
            sidecar, fixture = self._temp_pin_files(Path(tmp))
            with (
                patch.object(
                    update_pins, "SQUID_SIDECAR_PIN_FILES", (sidecar, fixture)
                ),
                patch.object(
                    update_pins,
                    "latest_alpine_releases",
                    return_value=[
                        update_pins.UpstreamRelease("3.22.1", old),
                        update_pins.UpstreamRelease("3.23.0", old),
                    ],
                ),
                patch.object(
                    update_pins, "registry_manifest_digest", return_value="c" * 64
                ) as digest,
                patch.object(
                    update_pins, "alpine_package_version", return_value="6.14-r0"
                ) as package,
            ):
                updates = update_pins.collect_squid_sidecar_update(timedelta(hours=24))
                self.assertEqual(len(updates), 1)
                self.assertIn("squid~6.14", updates[0].latest)
                updates[0].apply()
            digest.assert_called_once_with(
                "registry-1.docker.io", "library/alpine", "3.23.0"
            )
            package.assert_called_once_with("3.23", "squid")
            sidecar_text = sidecar.read_text()
            self.assertIn(
                '"alpine:3.23.0"\n    "@sha256:' + "c" * 64 + '"', sidecar_text
            )
            self.assertIn("squid~6.14", sidecar_text)
            fixture_text = fixture.read_text()
            self.assertIn("FROM alpine:3.23.0@sha256:" + "c" * 64, fixture_text)
            self.assertIn("squid~6.14 openssl", fixture_text)

    def test_collector_is_noop_when_current(self) -> None:
        old = datetime.now(UTC) - timedelta(days=10)
        with tempfile.TemporaryDirectory() as tmp:
            sidecar, fixture = self._temp_pin_files(Path(tmp))
            with (
                patch.object(
                    update_pins, "SQUID_SIDECAR_PIN_FILES", (sidecar, fixture)
                ),
                patch.object(
                    update_pins,
                    "latest_alpine_releases",
                    return_value=[update_pins.UpstreamRelease("3.22.1", old)],
                ),
                patch.object(
                    update_pins, "registry_manifest_digest", return_value=self.DIGEST
                ),
                patch.object(
                    update_pins, "alpine_package_version", return_value="6.12-r3"
                ),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    update_pins.collect_squid_sidecar_update(timedelta(hours=24)), []
                )

    def test_collector_rejects_disagreeing_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sidecar, fixture = self._temp_pin_files(Path(tmp))
            fixture.write_text(fixture.read_text().replace("squid~6.12", "squid~6.11"))
            with patch.object(
                update_pins, "SQUID_SIDECAR_PIN_FILES", (sidecar, fixture)
            ):
                with self.assertRaisesRegex(RuntimeError, "disagree"):
                    update_pins.current_squid_sidecar_pins()


class AntigravityPinTests(TestCase):
    def test_update_verifies_both_linux_downloads_before_replacing_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Dockerfile.j2"
            path.write_text(update_pins.DOCKERFILE_TEMPLATE.read_text())
            release = update_pins.UpstreamRelease(
                "99.0.0", datetime.now(UTC) - timedelta(days=2)
            )

            def download(url):
                self.assertIn(
                    "/google-antigravity/antigravity-cli/releases/download/99.0.0/", url
                )
                return ("a" if url.endswith("linux_arm64.tar.gz") else "b") * 64

            with (
                patch.object(update_pins, "DOCKERFILE_TEMPLATE", path),
                patch.object(
                    update_pins, "latest_github_releases", return_value=[release]
                ),
                patch.object(update_pins, "download_sha256", side_effect=download),
            ):
                (update,) = update_pins.collect_agy_update()
                update.apply()
                self.assertEqual(update_pins.collect_agy_update(), [])
            text = path.read_text()
            self.assertIn('AGY_VERSION="99.0.0"', text)
            self.assertIn(f'AGY_SHA256="{"a" * 64}"', text)
            self.assertIn(f'AGY_SHA256="{"b" * 64}"', text)
