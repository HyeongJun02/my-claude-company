# Claude Company

[한국어](README.md) | English

A dashboard that shows **the Claude Code sessions running on your computer as a pixel-art office**.
You are the boss and every session is an employee. Busy employees sit at their desks, raise a hand when they need you, and head to the lounge once you've checked their work.

[![Latest version](https://img.shields.io/github/v/tag/HyeongJun02/my-claude-company?style=for-the-badge&label=latest&color=5eead4&labelColor=1b1b1f)](CHANGELOG.md)
[![Download](https://img.shields.io/badge/download-zip-5eead4?style=for-the-badge&labelColor=1b1b1f)](https://github.com/HyeongJun02/my-claude-company/archive/refs/heads/main.zip)

![Claude Company full screen](docs/screenshot.png)

- **Every** session in one place: the desktop app, VS Code and the terminal
- Nothing to install: the Python standard library plus one HTML file
- Only opens on your own computer (127.0.0.1)
- Korean and English UI: switch with the **EN / KO** button in the header (follows your browser language at first)

Changes are listed in [CHANGELOG.md](CHANGELOG.md) (in Korean).

## Getting started

**You need**: Python 3.8 or later, on a computer where you use Claude Code

1. Click **Download** above to get the zip. Unzip it anywhere and you get a `my-claude-company-main` folder.
   (`git clone` works just as well.)
2. Run the file for your OS.

| OS | How |
|---|---|
| Windows | Double-click `start-windows.bat` |
| Mac | Double-click `start-mac.command` (the first time: right-click → Open) |
| Linux | `./start-linux.sh` in a terminal |

After a moment your browser opens **http://localhost:8787**. Close the window that opened to stop it.
To start it by hand, run `python claude_monitor.py` and open the address.

> If the Mac says it has no permission to run, run `chmod +x start-mac.command` once in a terminal.

## The office

![Office](docs/office.png)

Each project gets a room, and employees sit at partitioned desks in groups of four. The plaque by the door shows how many are working, need review and are resting.

| Employee state | Looks like |
|---|---|
| Working | Sits at the desk with a blinking `>_` in a black bubble; the current task is shown under the name tag |
| Waiting on delegated work | Hands behind the head, with an hourglass of falling sand |
| Needs review | Raises a hand with **!** and shows up in the inbox |
| Asking · awaiting approval | Yellow name tag with **?**, and a yellow ? in the list on the left |
| Idle | Rests in the lounge |
| Trouble | A red **!** overhead when tools keep failing or there's been no news for a long time |

**Controls**: work whenever the office is on screen (if you turn off "WASD anywhere" in the boss settings, click the map once first)

| Key | Does |
|---|---|
| WASD · arrow keys | Walk the boss |
| E | Talk to the employee next to you (opens their details) |
| Space | Swing the swat (you can mash it) |
| + − · mouse wheel | Zoom in · out (the wheel zooms around the cursor) |
| Drag the empty floor | Pan the view (the camera follows the boss again once you walk) |

Clicking an employee or their computer also opens the details. Drag an employee to another seat in the same room to move them (swapping if the seat is taken). Click the list on the left or a plaque to jump to that room. Drag a room's plaque onto another room to swap the two, or onto a "Move here" slot at the end of a row to move it between the rows above and below the hallway. Click the pushpin on a plaque to keep the room in place, empty, even after everyone goes home. Switch to "List" to see cards instead of the map.

## Screen layout

| Area | Shows |
|---|---|
| **Header** | 5-hour · weekly · per-model usage limits and when you'll run out at this pace, the inbox, alerts, language |
| **01 Live feed** | What every session just did |
| **02 Office** | The map above |
| **03 Details** | Last answer · recent work · tokens today · model and effort · context (how close it is to auto-summary) |
| **04 Review log** | What you've acknowledged |
| **05 Usage** | Who used how much in the previous or current 5-hour window (since the reset) or the last hour, and what share of the 5-hour limit that is; daily token usage |
| **06 Roster** | A table of every session: state · last-hour usage · tokens today |
| **07 Work log** | Summaries sessions left when they finished, by date and project |

## Settings

- **Company** (above the office): company name · interior · props
- **Boss** (bottom right of the office): name · outfit (from a suit to a swimsuit or Santa) · outfit colors (presets or your own) · hair · sunglasses · walking speed · walk through walls · WASD anywhere
- **Employee** (Settings in the details, or double-click an employee): employee name · project name · uniform colors
- **Send home**: take sessions you're not using off the screen with Send home in the details (or Send all idle home in 06 Roster). Transcripts are not deleted, and the employee comes back when you use the session again.
- **Language**: the EN / KO button in the header. Names you typed and what the sessions wrote stay as they are.

## Privacy

- **Reads**: the Claude Code transcripts on this computer (`~/.claude/projects`)
- **Stores**, inside this folder: `prefs.json` (nicknames · colors · review log), `daily.json` (daily usage), `limits_cache.json` (limit %)
  → Delete these three files before handing the folder to someone else. (They're in `.gitignore`, so they never go to git.)
- **Sends out**: your Claude Code login token, only to `api.anthropic.com`, to read your usage limits. The token never appears in the browser.
- The server only listens on 127.0.0.1, so other devices on the same Wi-Fi can't connect.

## Good to know

- **The usage limit bars** use an API Anthropic hasn't published. If it changes or gets blocked you'll see "No limit info", and everything else keeps working. Asking too often can get you blocked for about an hour, so it checks only once every 3 minutes.
- **On a Mac** the login lives in the Keychain, so the first time it reads the limits you may get a "Keychain access" prompt. If you deny it, only the limit bars disappear.
- The choice box, the work log, and seating sub-sessions at their parent's desk only apply to sessions opened in the Claude **desktop app**.
- States (working · needs review · awaiting approval) are guessed from the transcripts, so they're occasionally wrong.
- The server window prints its messages in Korean.
- This is not an official Anthropic tool.

## Updating

Copy the files from the new zip over the old folder (or `git pull`). `prefs.json` and `daily.json` aren't in the zip, so your names, settings and history stay.
If the server is running, it restarts by itself and the page reloads. The current version shows on the first line of the server window, or when you hover over the title.

## Stopping · removing

Close the window that opened (Ctrl+C in a terminal). Delete this folder and you're done; nothing is installed anywhere else.

## License

[MIT](LICENSE): use, change and share it freely. Just keep the copyright notice.
