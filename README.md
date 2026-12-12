# dpdfnet-mic-bridge

Remove background noise from your microphone before it reaches a call, game,
or recording. DPDFNet processes the audio locally. Both models are included
and work offline.

[Download the latest release](https://github.com/perennialtech/dpdfnet-mic-bridge/releases/latest)

## Install

Use an x86-64 CPU with AVX2 and FMA. To verify your download, compare its
SHA-256 digest with the entry in `SHA256SUMS` from the same release.

| System | Download | Microphone to select in your calling app |
| --- | --- | --- |
| Windows 10 or 11 | `*-windows-x64-setup.exe` | `CABLE Output` |
| Linux | `*-linux-x86_64.AppImage` | `DPDFNet_Mic` |

**Windows** — Run the unsigned installer. SmartScreen may warn about the
publisher. Install the standard VB-CABLE driver during setup or choose
**Install VB-CABLE** in the app. Approve the driver installation as an
administrator and restart Windows. Open **dpdfnet-mic-bridge** from Start.

VB-CABLE is donationware by [VB-Audio](https://www.vb-cable.com). You can
donate or buy a license there. Check [VB-Audio’s licensing terms](https://vb-audio.com/Services/licensing.htm)
for business or organizational use. Uninstalling the bridge leaves this shared
driver in place.

**Linux** — Use a desktop session running PulseAudio or PipeWire with
`pipewire-pulse`. Make the AppImage executable in your file manager and open
it as your regular user. If FUSE is unavailable, run the AppImage with
`--appimage-extract-and-run`. The build targets Ubuntu 22.04 (glibc 2.35).

## Use the microphone

1. Select your physical microphone in **dpdfnet-mic-bridge** and click **Start**.
2. Choose the virtual microphone from the table in your calling or recording app.
   Leave the bridge running while you use it.
3. Click **Stop** when you finish. On Linux, the virtual microphone disappears
   when streaming stops.

## Command line

Run `dpdfnet-mic-bridge-cli.exe` from the Windows installation folder or
invoke the Linux AppImage from a terminal. Pass `--help` for the available
commands and `run --help` for input selection, model choices, and scheduling.
Use `devices` to look up current IDs after reconnecting a microphone.

## Troubleshooting

Click **Show details** to see startup and streaming errors. Use **Copy details**
for this session or **Open log folder** to find earlier messages in `bridge.log`
and its rotated copy. Review the text before sharing it. Logs can include
device names and file paths. They contain no audio.

- **Missing microphone** — Connect or enable it, stop streaming, then click
  **Refresh**.
- **Missing virtual microphone** — On Windows, check for both `CABLE Input` and
  `CABLE Output` in sound settings after restarting. On Linux, check that your
  desktop audio service allows virtual devices and start the bridge before
  opening the other app’s microphone list.
- **Gaps in speech** — Reduce CPU load or use the lighter model listed in
  `run --help`. Reinstall the app if a bundled model is missing or damaged.

## Licenses

The bridge uses the [MIT license](LICENSE). See [third-party notices](NOTICE)
for the [DPDFNet runtime and models](https://github.com/perennialtech/DPDFNet),
Qt, and audio components. Each release includes license notices and corresponding
source archives.
