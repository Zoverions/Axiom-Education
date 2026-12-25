import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent


GRADLE_FILE = Path("android/app/build.gradle.kts")
WORKFLOW_FILE = Path(".github/workflows/rebuild.yml")
RELEASE_WORKFLOW_FILE = Path(".github/workflows/android-release-candidate.yml")


def test_android_release_signing_fails_closed_without_complete_credentials():
    config = GRADLE_FILE.read_text(encoding="utf-8")

    assert "dummy.jks" not in config
    assert "releaseSigningRequiredKeys" in config
    assert "releaseSigningReady" in config
    assert "releaseTaskRequested" in config
    assert "GradleException(" in config
    assert "keyAlias" in config
    assert "keyPassword" in config
    assert "storeFile" in config
    assert "storePassword" in config


def test_debug_configuration_does_not_require_release_credentials():
    config = GRADLE_FILE.read_text(encoding="utf-8")

    assert "if (releaseTaskRequested && !releaseSigningReady)" in config
    assert "if (releaseSigningReady)" in config


def test_android_launch_verification_uses_bounded_process_start_evidence():
    workflow = WORKFLOW_FILE.read_text(encoding="utf-8")

    assert 'launch_deadline=$((SECONDS + 30))' in workflow
    assert 'if (( SECONDS >= launch_deadline ))' in workflow
    assert 'Application process did not start within 30 seconds' in workflow
    assert 'grep -F "Status: ok"' not in workflow


def test_android_preview_evidence_is_strict_json():
    workflow = WORKFLOW_FILE.read_text(encoding="utf-8")
    step = workflow.split("name: Write exact-head Android development-preview evidence", 1)[1]
    writer = dedent(step.split("python - <<'PY'\n", 1)[1].split("\n          PY\n", 1)[0])

    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "pubspec.yaml").write_text("version: 0.5.0-rc.1\n", encoding="utf-8")
        apk = root / "build/app/outputs/flutter-apk/app-debug.apk"
        apk.parent.mkdir(parents=True)
        apk.write_bytes(b"abc")
        subprocess.run(
            [sys.executable, "-c", writer],
            cwd=root,
            env={
                **os.environ,
                "SOURCE_SHA": "1" * 40,
                "GITHUB_SHA": "2" * 40,
                "GITHUB_REPOSITORY": "example/education",
                "GITHUB_WORKFLOW": "Android preview",
                "GITHUB_RUN_ID": "123",
                "GITHUB_RUN_ATTEMPT": "1",
            },
            check=True,
        )
        payload = apk.with_name("app-debug.evidence.json").read_text(encoding="utf-8")
        try:
            evidence = json.loads(payload)
        except json.JSONDecodeError as error:
            raise AssertionError("preview evidence must be one complete JSON document") from error
    assert evidence["artifact"]["sha256"] == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
    assert evidence["source_sha"] == "1" * 40
    assert evidence["workflow_sha"] == "2" * 40
    assert evidence["release_ready"] is False


def test_android_release_candidate_is_manual_exact_head_and_fail_closed():
    workflow = RELEASE_WORKFLOW_FILE.read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "pull_request:" not in workflow
    assert "push:" not in workflow
    assert "schedule:" not in workflow
    assert "permissions:\n  contents: read" in workflow
    assert "ref: ${{ inputs.source_sha }}" in workflow
    assert "persist-credentials: false" in workflow
    assert 'test "$(git rev-parse FETCH_HEAD)" = "$SOURCE_SHA"' in workflow
    assert "development versions cannot be built as release candidates" in workflow
    assert "CHANGELOG.md has no exact release heading" in workflow
    assert "dummy.jks" not in workflow

    for secret in (
        "AXIOM_ANDROID_KEYSTORE_BASE64",
        "AXIOM_ANDROID_KEY_ALIAS",
        "AXIOM_ANDROID_KEY_PASSWORD",
        "AXIOM_ANDROID_STORE_PASSWORD",
    ):
        assert secret in workflow

    assert "base64 --decode" in workflow
    assert "trap cleanup EXIT" in workflow
    assert "flutter build apk --release --no-pub" in workflow
    assert '"$apksigner" verify --verbose --print-certs "$apk"' in workflow
    assert "Confirm no signing material survived the build step" in workflow


def test_android_release_candidate_never_claims_install_or_upgrade_readiness():
    workflow = RELEASE_WORKFLOW_FILE.read_text(encoding="utf-8")

    assert '"install_verification": "not-run"' in workflow
    assert '"upgrade_verification": "not-run"' in workflow
    assert '"release_ready": False' in workflow
    assert "do not prove installation" in workflow
    assert "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9" in workflow


def test_android_release_evidence_binds_one_observed_signing_certificate():
    workflow = RELEASE_WORKFLOW_FILE.read_text(encoding="utf-8")
    step = workflow.split("name: Build and verify the production-signed candidate", 1)[1]
    writer = dedent(step.split("python - <<'PY'\n", 1)[1].split("\n          PY\n", 1)[0])
    fingerprint = "ab" * 32
    observed = f"Signer #1 certificate SHA-256 digest: {fingerprint}"

    with TemporaryDirectory() as directory:
        root = Path(directory)
        apk = root / "build/app/outputs/flutter-apk/app-release.apk"
        apk.parent.mkdir(parents=True)
        apk.write_bytes(b"abc")
        sidecar = apk.with_name("app-release.evidence.json")
        env = {
            **os.environ,
            "SOURCE_SHA": "1" * 40,
            "GITHUB_SHA": "1" * 40,
            "GITHUB_REPOSITORY": "example/education",
            "GITHUB_WORKFLOW": "Android candidate",
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "1",
            "EXPECTED_VERSION": "0.5.0-rc.1",
            "APK_SIGNER_REPORT": (
                f"Verifies\nNumber of signers: 1\n"
                f"Signer #1 certificate SHA-256 digest: {fingerprint.upper()}\n"
            ),
        }
        subprocess.run([sys.executable, "-c", writer], cwd=root, env=env, check=True)
        evidence = json.loads(sidecar.read_text(encoding="utf-8"))
        assert evidence["artifact"]["signing_certificate_sha256"] == fingerprint
        assert evidence["artifact"]["sha256"] == (
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        )
        assert evidence["release_ready"] is False
        sidecar.unlink()
        for report in (
            "",
            "Number of signers: 1\nSigner #1 certificate SHA-256 digest: malformed",
            f"Number of signers: 2\n{observed}",
            f"Number of signers: 1\n{observed}\n{observed}",
            f"Number of signers: 1\n{observed}\nSigner #2 certificate SHA-256 digest: invalid",
            f"Number of signers: 1\nSigner (minSdkVersion=33, maxSdkVersion=2147483647) certificate SHA-256 digest: {fingerprint}",
            f"Number of signers: 1\n{observed}\nSigner (minSdkVersion=33, maxSdkVersion=2147483647) certificate SHA-256 digest: {fingerprint}",
        ):
            failed = subprocess.run(
                [sys.executable, "-c", writer],
                cwd=root,
                env={**env, "APK_SIGNER_REPORT": report},
                capture_output=True,
                check=False,
            )
            assert failed.returncode != 0
            assert not sidecar.exists()
