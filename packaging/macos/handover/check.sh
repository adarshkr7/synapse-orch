#!/bin/bash
# Tries Synapse on a Mac: looks at this Mac, asks, runs the tests, builds the app, opens the demo.
#
#   bash check.sh             the whole test
#   bash check.sh demo        open the demo again
#   bash check.sh questions   answer the questions again
#   bash check.sh remove      remove everything that this test made
#
# Everything it downloads or makes goes into one folder, Synapse-Test in your home folder.
# It never asks for a password, changes no setting of the Mac and sends nothing to anybody.
# Written for the bash of macOS, which is version 3.2.

set -u
HERE="$HOME/Synapse-Test"
MARK="$HERE/.made-by-synapse-test"
FROM="$(cd "$(dirname "$0")" && pwd)"
RESULT="$HERE/RESULT.txt"
LOGS="$HERE/logs"
APP="$HERE/app/Synapse.app"
IDENTIFIER="org.synapse-orch.desktop"

UV=0.14.0
UV_ARM=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1
UV_INTEL=07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45
GIT=v2.56.1-1/dugite-native-v2.56.1-43cd244-macOS # the git that GitHub Desktop brings along
GIT_ARM=50d3cc0c2370304a137f52083912607b458fd05b2e1fed323379a8d264b5582a
GIT_INTEL=4522e2bdcc52c8f205f5fe561d337a24fa0a16d190ac47eb85fcc09a5fdb9da4

say() { printf '%s\n' "$*"; }
title() { printf '\n== %s\n' "$*"; }
note() { [ -d "$HERE" ] && printf '%s\n' "$*" >> "$HERE/notes.txt"; }
both() { say "$*"; note "$*"; }
stop() { say ""; both "STOPPED: $*"; exit 1; }

yes_or_no() { # question. True for yes. Without a person at the keyboard the answer is no
    local answer
    while :; do
        printf '%s [y/n] ' "$1"
        read -r answer || return 1
        case "$answer" in
            [Yy] | [Yy][Ee][Ss]) return 0 ;;
            [Nn] | [Nn][Oo]) return 1 ;;
        esac
    done
}

# ---- the result, with nothing in it that says whose Mac this is ----------------------------------

SCRUB=""
hide() { # word, what to write instead
    local word
    word="$(printf '%s' "$1" | sed 's/[][\.*^$()+?{}|/&]/\\&/g')"
    [ "${#1}" -ge 3 ] && SCRUB="$SCRUB
s/(^|[^A-Za-z0-9])$word([^A-Za-z0-9]|\$)/\\1$2\\2/g
s/(^|[^A-Za-z0-9])$word([^A-Za-z0-9]|\$)/\\1$2\\2/g"
}
private_words() {
    local word
    SCRUB="s/$(printf '%s' "$HOME" | sed 's/[][\.*^$()+?{}|/&]/\\&/g')/~/g"
    hide "$(scutil --get ComputerName 2> /dev/null)" "<computer>"
    hide "$(scutil --get LocalHostName 2> /dev/null)" "<computer>"
    hide "$(hostname -s 2> /dev/null)" "<computer>"
    hide "$(id -F 2> /dev/null)" "<name>"
    for word in $(id -F 2> /dev/null); do hide "$word" "<name>"; done
    hide "$(id -un)" "<user>"
    SCRUB="$SCRUB
s/[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)+/<address>/g"
}
scrub() { LC_ALL=C sed -E "$SCRUB"; }

write_result() {
    [ -f "$MARK" ] || return 0
    private_words
    {
        say "Result of the Synapse test on a Mac"
        say "Your name, user name, home folder and the name of the Mac are replaced. Read it before you send it to anybody."
        say ""
        cat "$HERE/notes.txt" 2> /dev/null
        if [ -f "$HERE/answers.txt" ]; then
            printf '\n== What you saw\n'
            cat "$HERE/answers.txt"
        fi
        for log in "$LOGS"/*.log "$HERE/synapse/desktop.log"; do
            [ -s "$log" ] || continue
            printf '\n== End of %s\n' "$(basename "$log")"
            case "$log" in
                */tests.log) tail -n 250 "$log" ;;
                *) tail -n 60 "$log" ;;
            esac
        done
    } | scrub > "$RESULT"
}

finish() {
    local code=$?
    trap - EXIT
    write_result
    if [ -f "$RESULT" ]; then
        say ""
        say "The result is in this file:  $RESULT"
        say "Nothing was sent. Read it, and if you are fine with what it says, send it to the person who gave you this."
        [ "$code" = 130 ] || open -R "$RESULT" 2> /dev/null
    fi
    exit "$code"
}

# ---- long steps ------------------------------------------------------------------------------------

quiet() { # name of the log, most minutes, command. Shows dots, and ends it if it hangs
    local log="$LOGS/$1.log" most=$(($2 * 60)) began=$SECONDS pid code
    shift 2
    set -m # a group of its own, so that everything it started can be ended too
    "$@" > "$log" 2>&1 < /dev/null &
    pid=$!
    set +m
    BUSY=$pid
    while kill -0 "$pid" 2> /dev/null; do
        if [ $((SECONDS - began)) -gt "$most" ]; then
            say "" >> "$log"
            say "It took longer than $((most / 60)) minutes and was ended." >> "$log"
            kill -TERM "-$pid" 2> /dev/null
            sleep 3
            kill -KILL "-$pid" 2> /dev/null
        fi
        printf '.'
        sleep 2
    done
    wait "$pid" 2> /dev/null
    code=$?
    BUSY=""
    TOOK=$((SECONDS - began))
    say " $TOOK seconds"
    return "$code"
}

fetch() { # address, checksum, file
    curl --proto '=https' --tlsv1.2 -fL --retry 2 --connect-timeout 20 -sS -o "$3" "$1" 2> "$LOGS/download.log" ||
        stop "The download did not work: $1. Is this Mac online?"
    [ "$(shasum -a 256 "$3" | cut -d ' ' -f 1)" = "$2" ] || stop "The download is not the expected file, so it was not used: $1"
}

surroundings() { # everything that would otherwise go into your home folder goes into the test's
    export PATH="$HERE/bin:$PATH"
    export UV_CACHE_DIR="$HERE/cache/uv" UV_PYTHON_CACHE_DIR="$HERE/cache/python" UV_PYTHON_INSTALL_DIR="$HERE/python" UV_PYTHON_INSTALL_BIN=0
    export UV_PROJECT_ENVIRONMENT="$HERE/environment" UV_PYTHON_PREFERENCE=only-managed UV_PYTHON=3.13 UV_NO_CONFIG=1 UV_NO_PROGRESS=1
    export SYNAPSE_HOME="$HERE/synapse" PYTHONDONTWRITEBYTECODE=1
}

# ---- 1. this Mac ------------------------------------------------------------------------------------

look() {
    local system build model major minor rest
    title "This Mac"
    system="$(sw_vers -productVersion)"
    build="$(sw_vers -buildVersion)"
    model="$(sysctl -n machdep.cpu.brand_string 2> /dev/null)"
    CHIP="$(uname -m)"
    FREE=$(($(df -Pk "$HOME" | awk 'NR == 2 { print $4 }') / 1024 / 1024))
    major="${system%%.*}"
    rest="${system#*.}"
    [ "$rest" = "$system" ] && rest=0
    minor="${rest%%.*}"
    KIND=""
    # Apple numbers test versions from 5000 on, for example 26C5035r
    printf '%s' "$build" | grep -Eq '^[0-9]+[A-Z]5[0-9]{3,4}[a-z]?$' && KIND=" (a BETA, so something that fails here may be the fault of macOS)"
    FACTS="macOS $system, build $build$KIND
Chip: $model ($CHIP)
Free space: $FREE GB"
    TOOLS=no
    xcode-select -p > /dev/null 2>&1 && TOOLS=yes
    GIT_FOUND="none"
    if [ "$TOOLS" = yes ] || [ "$(command -v git)" != /usr/bin/git ]; then # without the tools, /usr/bin/git only opens a window
        GIT_FOUND="$(git --version 2> /dev/null || say none)"
    fi
    FACTS="$FACTS
Apple's command line tools: $TOOLS
git: $GIT_FOUND
Node, for the tests of OpenCode: $(node --version 2> /dev/null || say none)
Terminal: ${TERM_PROGRAM:-unknown}"
    say "$FACTS"
    OLD=""
    if [ "$major" -lt 13 ] || { [ "$major" = 13 ] && [ "$minor" -lt 3 ]; }; then
        OLD=yes
        say ""
        say "This macOS is older than 13.3, the oldest one that the app is made for. The tests can still run."
    elif [ "$major" -lt 27 ]; then
        say "Synapse was prepared above all for macOS 27. Older ones from 13.3 on should work, but nobody has tried."
    elif [ "$major" -gt 27 ]; then
        say "This macOS is newer than the one that Synapse was prepared for, which was 27."
    fi
    [ "$CHIP" = arm64 ] || say "This Mac has an Intel chip. Synapse is prepared for it, but nobody has tried."
}

git_is_enough() { # 2.38 or newer
    local number
    number="$(printf '%s' "$GIT_FOUND" | awk '{ print $3 }')"
    case "$number" in
        [3-9].* | 2.3[89].* | 2.[4-9][0-9].* | 2.[1-9][0-9][0-9].*) return 0 ;;
    esac
    return 1
}

# ---- 2. what it needs --------------------------------------------------------------------------------

agree() {
    local size=80
    title "What happens if you say yes"
    [ "$TOOLS" = yes ] || size=$((size + 100))
    git_is_enough || size=$((size + 65))
    say "- One new folder: $HERE. Nothing is installed anywhere else, and no password is needed."
    say "- Downloads into it, about $size MB: uv and Python (from GitHub) and the packages that Synapse uses (from pypi.org)"
    git_is_enough || say "  and git, as GitHub Desktop uses it (from GitHub), because this Mac has none that is new enough. Only this test uses it."
    say "- The tests run and the app is built: a few minutes, in which you can do something else."
    say "- A demo opens, and you answer some questions about what you see: about 10 minutes."
    say "- At the end there is a file with the result. Nothing is sent."
    say ""
    [ "$FREE" -ge 3 ] || stop "There are only $FREE GB free on this Mac. The test needs 3."
    yes_or_no "Go on?" || { say "Nothing was changed."; trap - EXIT; exit 0; }
}

prepare() {
    local file
    if [ -e "$HERE" ] && [ ! -f "$MARK" ]; then
        trap - EXIT
        say "There is already a folder $HERE that this test did not make. Please rename it, then start again."
        exit 1
    fi
    mkdir -p "$HERE" || exit 1
    : > "$MARK"
    rm -rf "$LOGS" "$HERE/notes.txt" "$HERE/answers.txt" "$RESULT" "$HERE/project"
    mkdir -p "$LOGS" "$HERE/bin" "$HERE/cache"
    note "Test version: $(cat "$FROM/version.txt" 2> /dev/null || say unknown)"
    note "$FACTS"
    note ""
    cp -R "$FROM/project" "$HERE/project" || stop "The files could not be copied. If macOS asked whether Terminal may use this folder, start again and click Allow."
    cp "$FROM/check.sh" "$HERE/check.sh"
    title "Downloads"
    file="uv-$([ "$CHIP" = arm64 ] && say aarch64 || say x86_64)-apple-darwin"
    if [ ! -x "$HERE/bin/uv" ]; then
        fetch "https://github.com/astral-sh/uv/releases/download/$UV/$file.tar.gz" "$([ "$CHIP" = arm64 ] && say $UV_ARM || say $UV_INTEL)" "$HERE/cache/uv.tar.gz"
        tar -xzf "$HERE/cache/uv.tar.gz" -C "$HERE/bin" --strip-components 1 || stop "uv could not be unpacked."
    fi
    if ! git_is_enough && [ ! -x "$HERE/bin/git" ]; then
        fetch "https://github.com/desktop/dugite-native/releases/download/$GIT-$([ "$CHIP" = arm64 ] && say arm64 || say x64).tar.gz" "$([ "$CHIP" = arm64 ] && say $GIT_ARM || say $GIT_INTEL)" "$HERE/cache/git.tar.gz"
        mkdir -p "$HERE/git"
        tar -xzf "$HERE/cache/git.tar.gz" -C "$HERE/git" || stop "git could not be unpacked."
        { # it was built for another place, so it has to be told where its parts are
            say '#!/bin/sh'
            say "export GIT_EXEC_PATH='$HERE/git/libexec/git-core' GIT_TEMPLATE_DIR='$HERE/git/share/git-core/templates'"
            say "exec '$HERE/git/bin/git' \"\$@\""
        } > "$HERE/bin/git"
        chmod +x "$HERE/bin/git"
    fi
    hash -r
    rm -f "$HERE/bin/install_name_tool"
    if [ "$TOOLS" = no ]; then # uv asks for this one, and then macOS would open a window that offers Apple's tools
        printf '#!/bin/sh\nexit 0\n' > "$HERE/bin/install_name_tool"
        chmod +x "$HERE/bin/install_name_tool"
    fi
    printf 'Python and packages '
    cd "$HERE/project" || exit 1
    quiet packages 15 uv sync --frozen --extra desktop || stop "Python and the packages could not be fetched. See the end of the result."
    both "uv: $(uv --version)"
    both "Python: $(uv run --no-sync python -VV | tr '\n' ' ')"
    both "git for the test: $(git --version)"
}

# ---- 3. the tests and the app ----------------------------------------------------------------------------

test_it() {
    local tests="${TMPDIR:-/tmp}/synapse-test-files"
    title "Tests"
    printf 'This takes a few minutes. A window may appear for a moment '
    if quiet tests 25 uv run --no-sync python -m pytest -q -n 4 -rfEs -p no:cacheprovider --basetemp "$tests"; then
        both "TESTS: all passed"
    else
        both "TESTS: some failed"
    fi
    both "$(grep -E '^[0-9]+ (passed|failed|skipped)|(passed|failed|error).* in [0-9.]+' "$LOGS/tests.log" | tail -n 1)"
    grep -E '^(FAILED|ERROR|SKIPPED)' "$LOGS/tests.log" | cut -c 1-200 | while read -r line; do both "  $line"; done
    chmod -R u+w "$tests" 2> /dev/null
    rm -rf "$tests"
}

build_it() {
    local image
    title "Synapse.app"
    printf 'Building '
    if ! quiet build 15 uv run --no-project packaging/macos/build.py --out "$HERE/app"; then
        both "APP: it could not be built"
        return 1
    fi
    both "APP: built, $(du -sh "$APP" | cut -f 1)"
    image="$(ls "$HERE"/app/*.dmg 2> /dev/null | head -n 1)"
    [ -n "$image" ] || { both "DISK IMAGE: missing"; return 0; }
    both "DISK IMAGE: $(basename "$image"), $(du -h "$image" | cut -f 1)"
    mkdir -p "$HERE/mounted"
    if hdiutil attach -nobrowse -readonly -mountpoint "$HERE/mounted" "$image" > "$LOGS/image.log" 2>&1; then
        both "  inside it: $(ls "$HERE/mounted" | tr '\n' ' ')"
        both "  the app in it says: $("$HERE/mounted/Synapse.app/Contents/MacOS/Synapse" --version 2>&1 | tail -n 1)"
        hdiutil detach "$HERE/mounted" >> "$LOGS/image.log" 2>&1 || hdiutil detach -force "$HERE/mounted" >> "$LOGS/image.log" 2>&1
    else
        both "  it could not be opened"
    fi
    rmdir "$HERE/mounted" 2> /dev/null
    { # what macOS would say if somebody downloaded it. Without an Apple developer account it has to be a no
        codesign -dvv "$APP"
        spctl --assess --type execute --verbose "$APP"
    } > "$LOGS/signature.log" 2>&1
    both "  signature: $(grep -E '^Signature' "$LOGS/signature.log" || say unknown), Gatekeeper for a download: $(grep -Eo '(accepted|rejected)' "$LOGS/signature.log" | tail -n 1)"
    return 0
}

# ---- 4. what only a person can see ---------------------------------------------------------------------------

ours() { pgrep -f "$APP/Contents/$1" > /dev/null 2>&1; }

open_demo() {
    [ -d "$APP" ] || { both "DEMO: not opened, there is no app"; return 1; }
    [ -z "$OLD" ] || { both "DEMO: not opened, this macOS is too old"; return 1; }
    title "The demo"
    [ "$TOOLS" = yes ] || say "If the app says that git is missing, click Not now. The demo does not need it."
    say "Synapse opens now, with simulated agents. They use no AI account and cost nothing."
    open -n "$APP" --env "SYNAPSE_HOME=$SYNAPSE_HOME" --args demo > "$LOGS/open.log" 2>&1 || { both "DEMO: macOS did not open it: $(tail -n 1 "$LOGS/open.log")"; return 1; }
    sleep 8
    ours MacOS/Synapse && { both "DEMO: the app is running"; return 0; }
    both "DEMO: the app ended by itself"
    return 1
}

ask() { # question. "No" asks what was seen instead
    local answer
    while :; do
        printf '\n%s\n  y = yes, n = no, s = skip: ' "$1"
        read -r answer || answer=s
        case "$answer" in
            [Yy]*) say "yes   $1" >> "$HERE/answers.txt"; return 0 ;;
            [Ss]*) say "-     $1" >> "$HERE/answers.txt"; return 0 ;;
            [Nn]*)
                printf '  What did you see instead? One line, or just Return: '
                read -r answer || answer=""
                say "NO    $1" >> "$HERE/answers.txt"
                [ -z "$answer" ] || say "      $answer" >> "$HERE/answers.txt"
                return 0
                ;;
        esac
    done
}

# Two things Synapse does with real agents, which the demo does not show
from_synapse() { (cd "$HERE/project" && uv run --no-sync python -c "$1" >> "$LOGS/windows.log" 2>&1); }

questions() {
    title "Questions"
    say "Each question takes a moment, and there are no wrong answers."
    : > "$HERE/answers.txt"
    [ "$1" = no ] || about_the_window
    about_the_rest
}

about_the_window() {
    say "Keep this window next to Synapse."
    ask "Is there a window named Synapse, with a list of agents in it?"
    ask "Is the text sharp, and is nothing cut off or on top of something else?"
    ask "Are the red, yellow and green buttons at the top left of the window, with nothing behind or under them?"
    ask "Click into the box at the bottom, type  Fix the login page  and press Return. Does a task appear, and does an agent start on it?"
    ask "Type a few words with an accent or an emoji (Control-Command-Space opens the emoji). Do they arrive in the box correctly?"
    ask "Select some text in Synapse, press Command-C, click into the box, press Command-V. Is the text there?"
    ask "Does Command-Z take the last typing back?"
    ask "Does the bar at the very top of the screen say Synapse, File, Edit, View, Window, Help?"
    ask "Press Command and the comma key. Do the settings open? (The Esc key closes them.)"
    ask "Press Command and + twice, then Command and 0. Does everything get bigger and then normal again?"
    ask "Click the green button. Does Synapse fill the screen, and does it come back when you click it again? (Move the pointer to the top to see the button.)"
    ask "Is the logo in the Dock dark blue with a white and yellow drawing, as large as the other icons there?"
    say ""
    say "Now open System Settings, then Appearance, and change between Light and Dark."
    ask "Did Synapse change too, and can you read everything in both? (Then set it back as you like it.)"
    ask "Go back to Synapse and press Command-W. Is the window gone?"
    if ours MacOS/Synapse; then note "After Command-W the app was still running"; else note "After Command-W the app had ended"; fi
    if ours Resources/python/bin/python; then note "The agents went on in the background, as they should"; else note "Nothing went on in the background, which is WRONG"; fi
}

about_the_rest() {
    local answer
    say ""
    say "A notification comes now. Look at the top right corner of the screen."
    from_synapse "from synapse.host import processes; processes.notify('Synapse', 'An agent has a question for you.')"
    ask "Did a notification with the word Synapse appear? (If macOS asked whether Script Editor may send some: click Allow, and say no here and what it asked.)"
    say ""
    say "Synapse opens a new Terminal window now, as it does for a real agent."
    from_synapse "
import os, tempfile
from pathlib import Path
from synapse.host import processes
print('window of process', processes.open_terminal(['/bin/sh', '-c', 'echo; echo This window was opened by Synapse. You can close it.; sleep 5'], Path.home(), dict(os.environ), 'Synapse', Path(tempfile.mkdtemp())))"
    ask "Did a Terminal window open that says: This window was opened by Synapse?"
    say ""
    say "Did macOS show any other question or warning during all this? Write what it said, or just press Return."
    printf '  '
    read -r answer || answer=""
    say "Questions or warnings of macOS: ${answer:-none}" >> "$HERE/answers.txt"
    printf '  Anything else that looked wrong or was hard to understand? '
    read -r answer || answer=""
    say "Anything else: ${answer:-nothing}" >> "$HERE/answers.txt"
}

end_demo() {
    [ -d "$SYNAPSE_HOME/demo" ] || return 0
    [ -x "$APP/Contents/Resources/python/bin/python3.13" ] || return 0
    (cd "$SYNAPSE_HOME/demo" && "$APP/Contents/Resources/python/bin/python3.13" -m synapse shutdown) > "$LOGS/shutdown.log" 2>&1
    sleep 2
    pkill -f "$APP/Contents/MacOS/Synapse" 2> /dev/null
    if ours ""; then both "END: something of Synapse is still running"; else both "END: everything of Synapse has ended"; fi
}

# ---- away with it ----------------------------------------------------------------------------------------------

remove() {
    local path list=()
    [ -f "$MARK" ] || { say "There is nothing to remove: $HERE does not exist, or this test did not make it."; exit 0; }
    for path in "$HERE" "$HOME/Library/WebKit/$IDENTIFIER" "$HOME/Library/Caches/$IDENTIFIER" "$HOME/Library/HTTPStorages/$IDENTIFIER" \
        "$HOME/Library/HTTPStorages/$IDENTIFIER.binarycookies" "$HOME/Library/Preferences/$IDENTIFIER.plist" "$HOME/Library/Saved Application State/$IDENTIFIER.savedState"; do
        [ -e "$path" ] && list[${#list[@]}]="$path"
    done
    say "This deletes:"
    for path in "${list[@]}"; do say "  $(du -sh "$path" 2> /dev/null | cut -f 1)  $path"; done
    say "If you want to keep the result, move RESULT.txt somewhere else first."
    yes_or_no "Delete it?" || { say "Nothing was deleted."; exit 0; }
    mkdir -p "$LOGS"
    end_demo > /dev/null
    cd "$HOME" || exit 1
    chmod -R u+w "$HERE" 2> /dev/null
    for path in "${list[@]}"; do rm -rf "$path"; done
    if [ -e "$HERE" ]; then say "Something in $HERE could not be deleted. Drag that folder into the Trash."; else say "Done. You can also delete the folder and the zip that you were given."; fi
    exit 0
}

# ---- start -------------------------------------------------------------------------------------------------------

main() {
    [ "$(uname -s)" = Darwin ] || { say "This test is for a Mac."; exit 1; }
    [ "$(id -u)" != 0 ] || { say "Please start this without sudo. It needs no special rights."; exit 1; }
    if [ "$(sysctl -n sysctl.proc_translated 2> /dev/null)" = 1 ]; then # this Terminal runs as if on an Intel Mac
        exec arch -arm64 /bin/bash "$0" "$@"
    fi
    BUSY=""
    CHIP="" TOOLS="" OLD="" FACTS="" GIT_FOUND="" FREE=0 TOOK=0
    surroundings
    case "${1:-}" in
        remove) remove ;;
        "" | demo | questions) ;;
        *) say "Use: bash check.sh, or with one of these words after it: demo, questions, remove"; exit 1 ;;
    esac
    trap finish EXIT
    trap '[ -z "$BUSY" ] || kill -TERM "-$BUSY" 2> /dev/null; note "You stopped the test"; exit 130' INT TERM HUP
    look
    if [ -n "${1:-}" ]; then
        [ -f "$MARK" ] || { trap - EXIT; say "Start it once without a word after it first."; exit 1; }
        note ""
        note "Once more: $1"
        if [ "$1" = demo ]; then
            open_demo && { say "When you have seen enough, quit Synapse with Command-Q and press Return here."; read -r _; }
        elif open_demo; then questions yes; else questions no; fi
        end_demo
        exit 0
    fi
    agree
    command -v caffeinate > /dev/null && caffeinate -i -w $$ & # do not fall asleep meanwhile
    prepare
    test_it
    build_it
    write_result
    if open_demo; then questions yes; else questions no; fi
    end_demo
}

main "$@"
