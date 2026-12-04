# Upgrading from 1.x

Version 1.x kept profiles in `user_data/profiles.pkl` and the browser data of each profile in
`user_data/<profile name>/`. Version 2.0 converts them on the first start of the GUI, the CLI or
`AsyncAntidetect(profile=...)`. Nothing to run by hand.

| 1.x | 2.0 |
| --- | --- |
| profile name | the same name (a suffix if a 2.0 profile has it already) |
| `user_data/<name>/` with cookies, logins, history | used in place as the profile's browser data |
| proxy `socks5:host:port:user:pass` | a proxy in the pool, tagged `1.x`, attached to the profile; a type 2.0 has no support for, such as `socks4`, goes into the notes of the profile |
| open tabs (`page_urls`) | restored on the next start |
| browserforge fingerprint | kept for reference in `legacy`; the browser now shows its real fingerprint |

1.x faked the user agent, screen and headers with JavaScript, which detectors catch. 2.0 shows
your real Chrome with the location of the proxy. Sites that tied a session to the old fake user
agent may ask you to log in again.

Start your old `run.sh` or `run.bat` as always. It runs `git pull` and gets 2.0. On macOS and
Linux the old `run.sh` then starts the new `main.py`, which hands over to the new `run.sh`. On
Windows the old `run.bat` reads on in the new file. The new script makes the venv of 1.x again
with Python 3.11 or newer and opens the GUI in the same run. Without Python 3.11+ it says where to
get it and keeps the old venv.

`git pull` stops when you changed files of 1.x: the old script then starts 1.x as before. Run
`git stash`, then the script again.

Downloaded a ZIP instead of `git clone`? Unpack 2.0 over the 1.x folder, or copy its `user_data`
folder into the new one.

The conversion never changes or deletes 1.x files: `profiles.pkl` stays as it is, and 1.x opens
its profiles again if you go back to it. The browser data folders are used in place, as 1.x used
them. `user_data/legacy.json` lists the converted names, so a profile is converted once, and a
profile you delete in 2.0 does not come back.
