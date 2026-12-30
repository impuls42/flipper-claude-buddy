# Flipper Bridge.app (macOS, optional)

A small background app that owns the USB/Bluetooth link to the Flipper and types
its button presses into the Claude desktop app. With it installed, Claude needs
neither Accessibility nor Bluetooth permission for Claude Buddy.

```bash
./build.sh Pixelo ~/Applications   # your Flipper's name; needs Xcode or its command line tools
```

The session hook opens the app when it is in `~/Applications`. It quits after
10 minutes without a session. Remove it to go back to the plain Python bridge.
macOS ties the permissions to the exact build, so it asks again after a rebuild.
On macOS 27.3 and later, allow it to control only Claude rather than the entire Mac.

**What it enforces**
- Keys are typed only for messages that arrive from the Flipper. The local socket
  the Python bridge uses cannot request typing.
- Keys go only to the Claude app, checked by its code signature, and only while
  it is in front. Claude Code in a terminal is not supported.
- It connects only to the Flipper whose name was given at build time.

**What it does not**
- It is not a defence against malware already running as you, or against someone
  who can forge your Flipper's name over Bluetooth.

Log: `$(getconf DARWIN_USER_TEMP_DIR)claude-flipper-helper.log` (button names, never text).
Tests: `cd plugin/host-bridge && python -m unittest tests.test_mac_helper`
