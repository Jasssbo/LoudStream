# LoudStream quick guide

For people who install and use LoudStream on Windows. [Versione italiana](GUIDE_ita.md)

## 1. Install

1. Download `LoudStream_installer.exe` from [Releases](https://github.com/Jasssbo/LoudStream/releases/) and run it. It needs administrator rights and 64-bit Windows 10 or later.
2. The installer is not signed, so Windows may show "Windows protected your PC". If you downloaded it from the page above, choose **More info**, then **Run anyway**.
3. Open LoudStream.

**Update:** close LoudStream (with **Go on without a window**: open it, close it and answer **No**), run the new installer, then **open LoudStream again**. Nothing is monitored until you do. Your presets and settings are kept.

## 2. Add your streams

1. Paste one or more `http://` or `https://` addresses into the field at the top and press **+ Add Stream**. The limit is 124 streams.
2. Click the name on a card to change it.
3. Press **💾 Save as…** and call the preset `Default`: LoudStream opens that one when it starts. If `Default` is already in the list, select it and press **💾 Overwrite**.

To set a contact for each station, write the list as a CSV file and load it with **📂 Open file…**:

```csv
name,url,email
Radio One,https://stream.example.com/one.mp3,tech@example.com
Radio Two,https://stream.example.com/two.aac,
```

Files saved by Excel with `;` work too. LoudStream tells you about every row it cannot use.

**See them all:** press **▦ Overview**. Every stream is a tile with its name, its short-term loudness in LUFS and a small fader from -60 to -6. A dark tile with a green fader is on air, red with `⚠` is down or unstable, yellow with `?` has a problem that is not confirmed yet or one silent channel, grey is not monitored right now. Click a tile for the waveform (left), the spectrum (right), the reason and the song title. The title is what the station sends beside the audio, and follows each new song within a few seconds.

**See the details:** press **▤ Meters**. It shows 16 streams at a time; choose the others with the page buttons, or with Page Up and Page Down. A red button with `⚠ 2` means that two streams on that page are down or unstable.

**Two windows:** press **⧉ New window** or open LoudStream again, for example with the overview on one screen and the meters on the other. All windows show the same streams and the same options. The streams are received only once.

## 3. Turn on the emails

Press **⚙** to open the options.

1. **Global recipients**: who hears about every stream. Always fill this in. Messages about the monitoring PC itself go only to them.
2. Fill in **SMTP Host**, **Port**, **Security**, **Username** and **Password** as given by your mail provider. Some providers, Gmail among them, want an "app password" instead of the normal one.
3. Press **✉ Send test email** and check that it **arrives**, also in the spam folder.
4. Tick **Send alerts by email** and **Enable alerts (only while LoudStream is monitoring)**, then press **✓ Apply**.

The main window must now say **✉ Email alerts: ON while LoudStream is open**.

Last check: add a wrong address, for example `http://example.com/test`. An alert must arrive after about 30 seconds. Then remove it.

## 4. A PC that nobody watches

- [ ] Tick **Keep LoudStream running (start after login and after a crash)** in the options.
- [ ] Turn off sleep in the Windows power settings.
- [ ] Turn on automatic login in Windows, or LoudStream waits at the login screen after a restart. Use an account without administrator rights: anyone at the PC finds it open.
- [ ] Restart the PC once and check that LoudStream comes back with your streams.

**While the PC is off or without a connection, nobody is warned.** LoudStream reports the interruption when it is back.

## 5. Without a window

For a PC without a screen, or to save computing time. Monitoring and emails are the same.

**Windows**

1. Open LoudStream once, for example over Remote Desktop. Load your streams with **📂 Open file…**, save them as `Default`, and set up the emails (parts 2 and 3).
2. In the options tick **Go on without a window (when the window is closed)**. Also tick **Keep LoudStream running (start after login and after a crash)**: it then starts without a window. Windows must still log in by itself.
3. Close the window and answer **Yes**.
4. Restart the PC and check with the overview that all streams are back.

To see or change the streams, open LoudStream at any time: monitoring goes on without interruption. To end it, close the last window and answer **No**, or run `LoudStreamHeadless.exe --stop`.

**Linux server**

Copy `settings.json` and `presets/Default.csv` from `~/.config/LoudStream` of a PC with a window. At its start the program monitors `Default.csv`. If the server has a desktop, a window of the same user shows and changes the streams; press **💾 Overwrite** to keep a change after a restart. The password cannot be copied: write `LOUDSTREAM_SMTP_PASS=…` into `~/.config/LoudStream/smtp.env` and protect the file with `chmod 600`. This service starts it at boot and after a crash; adapt the paths:

```ini
# ~/.config/systemd/user/loudstream.service
[Service]
ExecStart=%h/LoudStream/.venv/bin/python %h/LoudStream/src/LoudStreamHeadless.py
EnvironmentFile=-%h/.config/LoudStream/smtp.env
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now loudstream
sudo loginctl enable-linger $USER
```

Problems at the start, such as an unusable row of the preset or a typing error in `settings.json`, are sent to the global recipients. After such an error the last good settings are used; if there are none yet, the program ends with an error. Everything else is in `logs/loudstream.log`.

## 6. Read a card

| You see | Meaning |
|---|---|
| Green dot, `LUFS -18.2` | Audio is fine. The number is the loudness of the last 3 seconds |
| `Φ +0.85` | Stereo correlation: near +1 is safe in mono, below 0 parts of the sound cancel out |
| `CONN…` | Connecting for the first time |
| `DOWN 01:20` | Not connected, since 1 minute and 20 seconds |
| `STALL 00:15` | Connected, but no audio arrives |
| `SILENCE 00:40` | Audio arrives, but it is below the silence threshold |
| `⚠ NO LEFT` or `⚠ NO RIGHT` | One stereo channel is silent |

A yellow dot means that the problem is not confirmed yet. A red dot means that the stream is down or unstable. Hold the mouse over the name to read the reason. **▶** plays the stream on this PC.

## 7. If something is wrong

| Problem | What to do |
|---|---|
| **⚠ ALERT EMAILS ARE FAILING** in red | Read the reason after it, then use **✉ Send test email**. Waiting emails are kept for up to 24 hours and sent when the server works again |
| A stream is DOWN but plays in a browser | Read the reason on the card. Often the certificate has expired or the login in the address is missing |
| A corrected stream stays DOWN | Wait up to 5 minutes, or remove it and add it again |
| Alerts for quiet music | Lower **Silence threshold (LUFS)** or raise **Report after a continuous problem of (seconds)** |
| A station uses only one channel on purpose | Untick **Also report if one stereo channel is silent for a minute**. This applies to all streams |
| LoudStream does not come back after a restart | Check the option in part 4 and that Windows logs in by itself |

The log files are in `%LOCALAPPDATA%\LoudStream\logs`: `loudstream.log` for the monitoring, `window.log` for the windows. `usage.csv` there records memory and threads every 10 minutes; it holds only numbers and times. For help, open an [issue](https://github.com/Jasssbo/LoudStream/issues) with the version number and the relevant log lines. Issues are public: remove private addresses first. Never post `settings.json`, its copy `settings.last-good.json` or your presets.

## 8. What LoudStream is not

- It is not a certified EBU Mode meter, and it does not measure peaks or integrated loudness.
- It checks what this PC receives. A listener elsewhere may have a problem that it cannot see.

All alert rules are in the [README](../README.md#alerts).
