# Development

Start at the repository root with [uv](https://docs.astral.sh/uv/). Match the
toolchains in [CI](.github/workflows/ci.yml) and the platform prerequisites in
[the build action](.github/actions/build-environment/action.yml). On Windows,
use the MSVC toolchain and export the action’s vcpkg and PortAudio settings
before the first sync. On Linux, use your desktop audio session for live checks.

Run `uv run --locked python packaging/check.py` before submitting changes. CI
runs this same command on both platforms. Launch the source build with
`uv run --locked dpdfnet-mic-bridge`.

## Verify audio changes

Use the package job in [CI](.github/workflows/ci.yml) to build and test a
complete bundle on each target OS. Work in a clean checkout. Keep the folder
bundle together and test the installed program as an ordinary user.

For a Linux routing check, pass the executable to
`uv run --locked python packaging/audio_smoke.py`. This creates temporary
devices in the current session. Confirm that stopping, closing the window, and
interrupting startup leave unrelated audio devices intact.

For speech comparisons, run `uv run --locked python evals/fixtures.py`, then
follow `uv run --locked python packaging/check_audio_reference.py --help`.
Use the packaged CLI and a fresh capture directory for each run. Check both
the development and held-out clips. Preserve build identifiers and measured
results with the [evaluation data](evals/). Keep raw captures out of Git.

## Release

Review the package jobs, licenses, native dependency inventory, and matching
source archives. Keep VB-Audio’s standard package intact and driver setup
opt-in. Check upgrades, uninstall, startup with empty caches, and offline
inference. Test physical microphones and the target desktop before claiming
hardware compatibility.

Tag the tested commit with `v` followed by the version in
[pyproject.toml](pyproject.toml). Pushing that tag publishes the release
after both platforms pass CI. Verify the public downloads against
`SHA256SUMS`. Use [Publish tested packages](.github/workflows/publish-tested-candidates.yml)
only to recover an unpublished tag with matching build inputs.
