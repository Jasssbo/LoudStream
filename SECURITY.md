# Security

## Report a problem

Please do not open a public issue. Use [Report a vulnerability](https://github.com/Jasssbo/LoudStream/security/advisories/new) on GitHub: only the maintainer can read it. Describe the version, the steps and what an attacker could gain. Leave out real passwords and private stream addresses.

LoudStream is maintained by one person, so no response time is guaranteed. Fixes are made for the latest version only.

## What to know before you use it

- LoudStream contacts only your streams, the servers they redirect to, and your mail server.
- The SMTP password is encrypted for your Windows user account, or kept in the system keyring on Linux. Programs that run under the same account can read it. If no protection is available, LoudStream asks before saving it unencrypted.
- Presets and `last_session.csv` contain the full stream addresses, with any login or token. Treat them as secrets.
- Windows talk to the monitoring program through a port that is open only inside the PC (127.0.0.1). Both sides must prove that they know a key, which changes at every start and is in a file that only your user account can read.
- Emails, logs and the window leave out logins and tokens. A key inside the path of an address, like `/live/abc123`, cannot be recognised.
- While you listen to a stream, its full address is visible in the process list of the PC.
- For HLS streams the certificate of the playlist is verified, not that of the audio segments. In the audio preview, an `http` address that redirects to `https` is not verified.
- Security mode "None" sends the password and the emails unencrypted. Use it only inside a network you trust.
- The Windows installer is not signed. Download it only from the [Releases](https://github.com/Jasssbo/LoudStream/releases/) page.
