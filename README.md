# 📱 Phone Display: turn your old Android phone into a live PC stats screen

**Got an old phone in a drawer?** Put it on your desk and watch your PC's **CPU, GPU, RAM, SSD, network and top apps**, live, every second.

No cloud. No account. No ads. A **tiny Android app** plus one Python script on your PC.

![Dashboard on an old Oppo A5](docs/dashboard.png)

<p align="center">
  <img alt="Android 8+" src="https://img.shields.io/badge/Android-8.0%2B-3DDC84?logo=android&logoColor=white">
  <img alt="Windows" src="https://img.shields.io/badge/PC-Windows%2010%2F11-0078D6?logo=windows&logoColor=white">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white">
  <img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-yellow">
</p>

---

## ✨ Features

- 🧠 **CPU**: total %, clock speed, a live bar for every core, 1-minute graph
- 🧮 **RAM**: used / free, graph
- 🎮 **GPU** (NVIDIA, AMD, Intel): usage and memory, plus temperature and power draw on NVIDIA
- 💾 **SSD**: space used / free, live read & write speed, drive health
- 🌐 **Network**: live download / upload speed, data used since boot
- 📋 **Top apps**: what's eating your CPU and RAM right now
- 🚦 **Status at a glance**: *All good / Busy / Working hard / Running hot*
- 🎛️ **Controls tab** *(new in v1.1)*: see what's playing (Spotify, YouTube…), play / pause / skip, volume slider, mute, plus Lock · Screenshot · Sleep · Shut down · Restart buttons
- ✋ **Hold an app to close it** *(v1.1)*: long-press a frozen app in *Top apps* → **Close app**. Windows system processes are protected.
- 🔔 **Alerts** *(v1.1)*: beep + vibrate + red banner when the GPU runs hot, RAM is full, the SSD is low or the laptop battery is low. Pick the limits in the Alerts tab.
- 👾 **Crew tab** *(new in v1.2)*: your CPU, graphics card and Claude or Codex as little characters. They nap when idle, speed up under load and catch fire at full power. AMD, Intel and NVIDIA each get their own, and graphics built into the CPU get a mini one. Tap them!
- 🤖 **Claude tab** *(new in v1.2, optional)*: see how much of your Claude 5-hour and weekly limits is left, with a little animated bot. It only appears if [Claude Code](https://claude.com/claude-code) is installed and signed in on the PC. It uses Claude Code's own `/usage` command, so PC Monitor never reads your Claude password or login key. Not an official Anthropic feature.
  - 📝 **The bot copies what Claude Code is doing on your PC**: he writes at a desk with a towel on his head while Claude works, waves when it needs your answer, plays football when it's finished and naps when it's closed. It only uses each session's busy / idle status, never your chats.
  - 🎧 He also dances to whatever is playing on the PC, sweats when it runs hot, changes hats through the day, and throws a party (with an optional beep) when a job is done.
- 🔵 **Codex tab** *(new in v1.3, optional)*: the same for ChatGPT Codex (app, terminal or VS Code), with its own bot and the limits of your plan. The sidebar has room for one: it shows Claude or Codex, whichever is open on the PC. If both are open, the one that is working.
  - 🔒 It only picks the limits and the "task started / finished" lines out of Codex's logs. Chat lines are skipped, your login file is never opened, and Codex is never started. So the numbers are from your last Codex use on that PC.
- 🔍 **Finds your PC automatically** on Wi-Fi. No IP addresses to type.
- 🔌 Works over **USB cable** too (no Wi-Fi needed)
- 🔒 **Private**: stats never leave your network. Every time it starts, the PC asks which phone to allow. Nothing is saved.
- 🪶 **Runs on old phones**: Android 8.0+, tested on a 2018 Oppo A5

---

## 🚀 Quick start (3 steps)

### 1. On your PC (Windows)

You need [Python 3](https://www.python.org/downloads/) (tick **"Add Python to PATH"** when installing).

```
git clone https://github.com/ManasTarare/Phone-display.git
```
or **Code → Download ZIP** and unzip it.

Then open the `pcmonitor` folder:
- Double-click **`Allow Wi-Fi (firewall).bat`** (once; click **Yes** on the Windows popup)
- Double-click **`Start PC Monitor.bat`**

A **PC Monitor** window opens. Keep it open (close it to stop).

### 2. On your phone

Download **`PC-Monitor.apk`** from **[Releases](https://github.com/ManasTarare/Phone-display/releases/latest)** and install it.

- Android will ask you to allow installing from your browser or file manager. Tap **Settings → Allow**.
- If **Play Protect** warns about an unknown app, tap **More details → Install anyway**. That's normal for apps outside the Play Store, and the full source code is right here.

### 3. Allow your phone

Connect the phone to the **same Wi-Fi** as your PC and open **PC Monitor**. The PC window asks:

```
A phone wants to connect:
  1  OPPO CPH1809  (192.168.1.20)
Allow it?  Type Y and press Enter (or N to refuse)
```

Press **Y** + **Enter**. Done! 🎉 No codes or passwords. If several phones are waiting, type the **number** of the one you want.

Allowed phones are never saved: the PC asks again each time you start PC Monitor. (A phone on a USB cable connects without asking.)

**Several PCs and phones on the same Wi-Fi?** It's one phone per PC. A connected phone stays with its PC and never asks another one, and a PC with a phone takes no new requests until that phone closes the app. To let several phones share one PC, run `python server.py --many-phones`.

> 💡 **Tip:** the app keeps the screen on while it's open, so stand the phone sideways and keep it on a charger. It looks great as a desk gadget.

---

## 🔌 USB mode (no Wi-Fi)

1. On the phone, enable **Developer options → USB debugging**.
2. Install [ADB](https://developer.android.com/tools/releases/platform-tools) on the PC (`winget install Google.PlatformTools`).
3. Plug in the phone, and on the phone tap **Allow** on *"Allow USB debugging?"* (tick *Always allow*).
4. Run `Start PC Monitor.bat`, then open the app. It links through the cable automatically, with no approval needed.

---

## 🛠️ How it works

```
PC: server.py ──(every second: CPU, RAM, GPU, SSD, network, apps)──┐
      │                                                            │
      └── says "I'm here" on Wi-Fi (UDP 8766) ──► Phone app finds the PC
                                                      │
          Phone app ◄──── HTTP 8765 (approved token) ─┘  shows the dashboard
```

- **`pcmonitor/server.py`**: reads stats with [`psutil`](https://github.com/giampaolo/psutil) and `nvidia-smi` (Windows' own GPU counters for AMD and Intel), serves them on port 8765 (or a spare, 18765 / 28765, if Windows blocks it).
- **`pcmonitor/index.html`**: the dashboard (plain HTML/JS, works on old WebViews).
- **`pcmonitor/android/`**: a ~20 KB Android app (no Android Studio needed to build it).

---

## 🏗️ Build the app yourself (optional)

Needs **JDK 17** and the Android SDK command-line tools:

```powershell
winget install Microsoft.OpenJDK.17
# Android SDK command-line tools: https://developer.android.com/studio#command-tools
sdkmanager "build-tools;34.0.0" "platforms;android-27"
powershell -ExecutionPolicy Bypass -File pcmonitor\android\build.ps1
```

The APK appears as `pcmonitor/PC-Monitor.apk`.

---

## 🎁 Extras

- **[`extras/robot-face.html`](extras/robot-face.html)**: animated robot eyes for your old phone. It blinks, gets happy when tapped, angry when poked, dizzy when shaken, and falls asleep when ignored. Open it in the phone's browser.
- **[`extras/debloat-list.txt`](extras/debloat-list.txt)**: safe-to-remove bloatware list for Oppo / ColorOS phones (reversible).

---

## ❓ Troubleshooting

| Problem | Fix |
|---|---|
| App says *"Looking for your PC…"* forever | Same Wi-Fi? Newest phone app? Ran **Allow Wi-Fi (firewall).bat**? Run **Check connection.bat** on the PC: it says what is blocking the phone. Some guest / office networks block devices from seeing each other, so use USB mode. |
| No *"Allow it?"* question on the PC | Click into the PC Monitor window, then reopen the app on the phone. |
| Pressed **N** by mistake | Tap **Ask again** on the phone. |
| Phone connects to the wrong PC | Press **N** on that PC, and the phone tries the next one. Already connected? Close PC Monitor on that PC, then tap **Use another PC** on the phone. |
| Disconnect all phones | Close the PC Monitor window and start it again. It asks which phone to allow. |
| GPU shows *Idle* | PC Monitor can't read your GPU. Update its driver, then restart PC Monitor. AMD and Intel show usage and memory, but no temperature. |
| `Port 8765 is blocked…` | Windows (often Hyper-V, Docker or WSL) or another program is using that port. PC Monitor moves to 18765 or 28765 by itself. For Wi-Fi, install the newest phone app and run **Allow Wi-Fi (firewall).bat** once more. |
| `PC Monitor is already running` | It's open in another window. Use that one, or close it first. |
| Controls tab shows *Nothing playing* / no volume | Close PC Monitor and start it again: **Start PC Monitor.bat** installs the extras (`pycaw`, `winrt`) the first time. |
| New tabs don't show up | Close the old PC Monitor window and run **Start PC Monitor.bat** again (the dashboard comes from your PC). |

---

## 🗺️ Roadmap

- [x] 🎛️ Remote buttons: lock, sleep, volume, media controls *(v1.1)*
- [x] 🔔 Alerts when the PC runs hot or RAM is full *(v1.1)*
- [x] 🤖 Claude usage tab *(v1.2)*
- [x] 🔵 ChatGPT Codex tab *(v1.3)*
- [x] 👾 Crew tab with animated characters *(v1.2)*
- [ ] 🎹 Stream Deck–style macro pad
- [x] 🟥 AMD / Intel GPU stats *(v1.2)*
- [ ] 🐧 Linux & macOS support

Ideas and PRs are welcome. Open an issue!

---

## ⭐ Like it?

If this gave your old phone a second life, **please star the repo**. It helps other people find it!

MIT License © ManasTarare

<sub>AMD and the AMD Arrow logo are trademarks of Advanced Micro Devices, Inc. NVIDIA and the NVIDIA logo are trademarks of NVIDIA Corporation. Claude is a trademark of Anthropic. OpenAI, ChatGPT, Codex and the OpenAI logo are trademarks of OpenAI. They are used here only to show which hardware or service is in your PC, and are not covered by this project's MIT license. This is a fan project, not affiliated with or endorsed by any of these companies.</sub>
