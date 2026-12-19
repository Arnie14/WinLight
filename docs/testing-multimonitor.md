# Testing Winlight with several monitors

For a PC with two or more external monitors: about an hour. Each step says what should happen; note anything that doesn't, and send a report at the end (step 7). The [installer test plan](testing-installer.md) covers the rest of Winlight.

## Before you start

- [ ] Install the latest Winlight from [Releases](https://github.com/Arnie14/WinLight/releases/latest). Over an installed one, the installer says it updates it and keeps your settings.
- [ ] Turn on **DDC/CI** in each monitor's own on-screen menu (often under System, Setup or Other). Note each monitor's model, and how it is connected: straight to the graphics card, through a dock or USB-C hub, daisy-chained over DisplayPort, or through a KVM switch. Docks, hubs and KVM switches often don't pass DDC/CI.
- [ ] Quit other brightness and night light tools (Twinkle Tray, Monitorian, f.lux, the monitor maker's own app), and turn off Windows Night Light.
- [ ] Right-click the tray icon > Settings > General > Welcome screen > **Show**. Under "Your displays", note what it says for each monitor. "DDC/CI" means Winlight sets the monitor's own brightness; "Doesn't answer DDC/CI" means it can only darken the picture.

## 1. Each monitor on its own

- [ ] Click the tray icon: the panel has one slider per monitor. Two monitors of the same model are told apart (Settings > Displays shows the end of each one's serial number).
- [ ] Move one slider: only that monitor changes. A few seconds later, the monitor's own menu shows the same brightness. Note any monitor that stops short (for example, set to 100%, its menu says 74%).
- [ ] Settings > Displays > Names and visibility: give each monitor a name (Left, Right) and hide one. The panel shows the names; the hidden one has no slider and keeps its brightness. Show it again.
- [ ] Brightness > **Change all displays together**: drag one slider: every monitor goes to the same level, and the other sliders follow it smoothly, not in jumps. Turn it off again.

## 2. Plugging, moving and switching

- [ ] With Winlight running, unplug one monitor's cable: its slider goes within a few seconds. Plug it back in: it returns with its name and its brightness.
- [ ] Swap the two monitors' cables between the graphics card's outputs: names and brightness follow each monitor, not the port.
- [ ] Press Win+P: Duplicate, then Extend again. Make the other monitor the main one (Windows Settings > System > Display). Sliders and names stay right.
- [ ] Turn one monitor off with its power button and on again; switch one to another input and back. It comes back at its brightness.

## 3. Night light on every monitor

- [ ] Night Light page: **Always on**, at about 3500 K. Every monitor gets the same warmth. If one stops less warm, Settings says Windows limits it: click **Unlock…** (Windows asks for administrator approval; it takes effect after signing out and in), and then every monitor goes warmer.
- [ ] Night Light > Pause night light > **Fullscreen apps** on. Play a video fullscreen on one monitor: only that monitor goes back to normal colors; the other stays warm. Leave fullscreen: it warms again.
- [ ] Turn on Windows Night Light: Winlight says it is on, in the panel and in Settings. Turn it off again.
- [ ] Schedule: **Custom times**, starting two minutes from now and ending five minutes later, with a 1-minute transition. Every monitor warms at the start and comes back at the end.

## 4. Screens off, sleep and away

- [ ] Brightness > When I'm away: on, **Dim after** 1 min, **Dim to** 20%. Click **Screen timeout…** and set Windows to turn the screen off after 3 minutes. Leave the PC alone: the monitors dim after a minute, brighten again a few seconds before the screens go dark, and when you move the mouse they come back at their usual brightness at once.
- [ ] Do it again, and press Win+L while dimmed: they brighten before the lock screen turns the screens off, about a minute later.
- [ ] Sleep the PC for a few minutes and wake it: every monitor is found again within about 10 seconds, at its brightness, with night light back if it was on.

## 5. Shortcuts

- [ ] Shortcuts > **Add the usual** (Ctrl+Alt+Up and Down): every monitor changes together, and a note shows each one's level. Add a shortcut for one monitor only: only that one changes.

## 6. Windows on several monitors

- [ ] The panel opens next to the tray icon, on the monitor with the taskbar. Settings opens whole on one monitor, not across two.
- [ ] With Winlight running, open it from Start a few times: the panel opens every time.
- [ ] A game or video in fullscreen on one monitor: Winlight never opens a window over it.

## 7. Send it back

- [ ] Tray icon > **Report a Problem…** and send the **whole zip**, not files taken out of it: its Logs folder shows why a monitor doesn't answer DDC/CI. Add your notes from the steps above, the monitors' models and how each is connected.
- [ ] If a monitor shows "Software dimming" although DDC/CI is on in its menu: quit Winlight (tray icon > Quit), run this in PowerShell, start Winlight again, and then make the report (it then includes `probe.txt`):

  ```powershell
  & "$env:LOCALAPPDATA\Programs\Winlight\Winlight.exe" --probe
  ```

- [ ] If the report says "Windows Night Light: unknown", run this in PowerShell once with Windows Night Light on and once with it off, and send both outputs. It is only Windows' own on/off setting:

  ```powershell
  reg query 'HKCU\Software\Microsoft\Windows\CurrentVersion\CloudStore\Store\DefaultAccount\Current\default$windows.data.bluelightreduction.bluelightreductionstate\windows.data.bluelightreduction.bluelightreductionstate' /v Data
  ```
