# Synapse on a Mac

> **Nobody has run this on a Mac yet.** The code, the app and the scripts are written and tested as far as that is possible without one. [Section 5](#5-never-run-on-a-mac-yet) lists what is open. The quickest way to find out is [section 4](#4-try-it-on-somebodys-mac).

Prepared above all for macOS 27 on Apple Silicon. The oldest macOS is 13.3, because the page needs a web view from that time. Intel Macs and macOS 13.3 to 26 cost little extra, so they are supported, but nobody tests them.

## 1. Install

You need git 2.38 or newer and [uv](https://docs.astral.sh/uv/). A new Mac has neither. For git, type `xcode-select --install` in Terminal. Apple opens a window of its own for this. These tools also contain the compiler with which Synapse builds its fast permission check. Without a compiler the check still works, only slower.

**The command**, in the folder of Synapse:

```
uv tool install ".[desktop]"
synapse desktop
```

**The app**, also in that folder. It builds `dist/Synapse.app` and a disk image for the chip of this Mac:

```
uv run packaging/macos/build.py
```

Open the disk image and drag Synapse into Applications. Start it there, not from the disk image: the CLIs have to find it in the same place every time, and the app says so if you forget.

The app contains its own Python and does not touch yours. It does not add the command `synapse`. If you want that too, for example for `synapse join`, install the command as above, or put this line into `~/.zshrc`:

```
alias synapse="/Applications/Synapse.app/Contents/Resources/python/bin/python3.13 -m synapse"
```

**Remove:** drag the app into the Trash, or `uv tool uninstall synapse-orch`. Your settings and the records of your projects are in `~/.synapse`. macOS keeps a few files named `org.synapse-orch.desktop` in `~/Library`.

## 2. What is different on a Mac

| Part | On a Mac |
|---|---|
| Keys | Command instead of Ctrl, and the usual menu bar. Command and the comma open the settings |
| Closing | Command-W and Command-Q close the window. The agents go on, as everywhere |
| New Window | Opens Synapse once more, for another project. Nothing stops you from opening the same project twice. Both windows then show the same, because the background process is only one |
| An agent's window | A new window of Terminal. For another program: `export SYNAPSE_TERMINAL=iTerm`. After the agent ends, Terminal may leave the window open. That is a choice in Terminal's settings, under Profiles, Shell |
| Notifications | macOS shows them as coming from Script Editor, and asks once whether that is allowed. With an Apple developer account they could carry Synapse's own name |
| Started from the Dock | macOS gives such an app almost no `PATH`. Synapse asks your shell once for its surroundings, so it finds git and the CLIs where your terminal finds them |
| Names of files | macOS takes `Shop` and `shop` for the same file, and can write "é" in two ways. Synapse compares accordingly, so nobody gets around a lock by spelling |
| Folders | If a project is in Documents, on the Desktop or in Downloads, macOS asks once whether Synapse may read that folder |
| Staying awake | Through `caffeinate`, while agents work and the Mac is on mains power |

Synapse needs no permission to control other programs, no access to all files and no administrator password. If macOS asks for one of these, something is wrong.

## 3. Giving the app to others

An app that you build on your own Mac opens there without questions. The same app, **downloaded** by somebody else, is stopped, because no company that Apple knows has signed it:

1. macOS says that it could not check Synapse, and offers Done or Move to Trash.
2. The person clicks Done, opens **System Settings, Privacy & Security**, scrolls down to **Security** and clicks **Open Anyway**. This button is there for about an hour after the attempt.
3. They confirm with their password.

The old way, a click with the Control key, has not worked since macOS 15. For friends this may do. For everybody else the app should be signed and checked by Apple ("notarized"). That needs a membership in the Apple Developer Program, which costs money every year (99 US dollars at the time of writing), a certificate named Developer ID Application, and Xcode. Then:

```
SYNAPSE_SIGN="Developer ID Application: …" uv run packaging/macos/build.py
xcrun notarytool submit dist/Synapse-….dmg --keychain-profile … --wait
xcrun stapler staple dist/Synapse-….dmg
```

Before the first release, decide on `IDENTIFIER` in `packaging/macos/build.py`. macOS remembers permissions under this name, so it should not change later.

`.github/workflows/check.yml` runs all tests on GitHub's machines with macOS 27, macOS 26 (also Intel) and Windows, and builds both disk images. It starts to work as soon as the project is on GitHub. A machine there cannot tell whether something looks right.

### Why the app is built this way

The app is a folder with a complete Python, and a small program (`launcher.c`) that loads it. Synapse starts several programs with its own Python: the background process, the link for the CLIs and the hooks. PyInstaller, py2app and Briefcase replace that Python with a program that can only start the app, so every one of these places would need a second way. This way nothing in Synapse has to know that it is an app.

The build uses `codesign` and `hdiutil` of macOS, Apple's command line tools, and `uv` for the rest. Without the command line tools it fetches the compiler Zig for the launcher and cannot sign, so that app is only good for the Mac that built it.

## 4. Try it on somebody's Mac

```
python packaging/macos/handover.py
```

This makes `dist/Synapse-Mac-Test.zip`, on any computer. It takes only what is needed, and refuses if a file contains your name, your folders or an email address. Give it to a person with a Mac. They need no knowledge of programming and no AI account:

- `START-HERE.html` explains everything, also how to remove it all.
- `check.sh` looks at the Mac, asks, runs the tests, builds the app, opens the demo and asks about 17 questions that only a person can answer. Everything stays in one folder.
- `RESULT.txt` is what they send back, if they want to. Names are replaced, and nothing is sent by itself.

## 5. Never run on a Mac yet

| Part | What was done instead | What could still go wrong |
|---|---|---|
| Synapse without a window | All tests pass on Linux, which shares processes, rights and shells with macOS. What macOS programs print was taken from Apple's sources and manuals | Small differences in `ps`, `open`, `osascript` |
| The window | The names it uses were compared with pyobjc 13.1, which supports macOS 27.3 | pywebview 6.2.1 is older than macOS 27, and nobody states that it works there |
| Menu bar, full screen, dark and light, Tab key | Tested with stand-ins for Apple's classes | All of it, to the eye |
| The page in Apple's web view | Only features that Safari 16.2 has, according to its documentation | Fonts, scrolling, speed |
| Typing Japanese, Chinese and others | The order of keys that Safari documents | Enter could send too early |
| Synapse.app | The same build ran on Linux, also after moving the app. Launcher and hook helper were compiled for both chips, and their format checked. All packages exist for both chips | Signature, disk image, icon. Without Apple's command line tools also whether it opens at all |
| Opening after a download | Only read in Apple's documentation | The exact words and steps |
| Signing with a developer account | Prepared, never tried | Python may need more entitlements |
| Terminal windows, iTerm | The script that runs in them was tested on Linux | The window opens behind Synapse, or stays open |
| Real CLIs on a Mac | Nothing | Try each one with a small task |
| git 2.39, which Apple shipped for years | All workspace tests pass with it on Windows | |
| Intel Macs, macOS 13.3 to 26 | Compiled for them | Nobody tests them for now |
| Test versions of macOS | `check.sh` recognises them and says so in the result | A failure there may be the fault of macOS |

### Ten more minutes, with real agents

`check.sh` covers the demo. With a Mac on which the CLIs are logged in, also look at these. Every answer should be yes.

1. Open a project in your Documents folder. Does macOS ask at most once whether Synapse may read it?
2. Connect the CLIs and open a Claude Code agent. Does a Terminal window open, and does the agent join by itself?
3. Give it a small task. Does it finish, and is your own folder untouched?
4. Does an agent that wants to write into your own folder get a refusal?
5. Close the Synapse window while the agent works and open it again. Is everything still there?
6. Does `synapse doctor` find nothing to complain about?
7. Leave the Mac alone with a working agent. Does it stay awake, and does it sleep after the work is done?
8. Stop the agent in Synapse. Does its program end, and does nothing of it stay in Activity Monitor?
