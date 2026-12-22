# abs

abs is Chromium with patches of this project, built from the source of a Google Chrome release, with
the version number of that release, and the way Google builds Chrome, with ThinLTO and profile-guided
optimization. The User-Agent, Client Hints and brand list are the ones of Google Chrome of the same
version.

The app and the library are open source under the MIT license. The patches of abs are not published;
abs itself is free for any use, [see the license](../readme.md#license).

- [Get abs](#get-abs), [install from a file](#install-from-a-file), [Widevine](#widevine)
- [Devices](#devices)
- [What a Windows profile answers](#what-a-windows-profile-answers)
- [Links between profiles](#links-between-profiles)
- [Logins bound to the browser](#logins-bound-to-the-browser-experimental)
- [Proxy and location](#proxy-and-location)
- [Automation](#automation)
- [Headless](#headless)
- [abs or Google Chrome](#abs-or-google-chrome)
- [Limits](#limits)

## Get abs

abs runs on macOS with Apple silicon. Builds for Windows and Linux are planned.

The app offers abs first and downloads it with the first profile. From a terminal:

```bash
antidetect abs install   # the newest build
antidetect abs           # the build in use, a newer one
```

Builds go to `~/.antidetect-browser-solution/abs/`. Once a day the app asks GitHub for a new build
and downloads it by itself. Profiles start on the new build, and the ones that still run keep the
previous build.

### Install from a file

`antidetect abs install ~/Downloads/abs-<version>-macos-arm64.tar.xz` installs an archive from the
[releases](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases). An archive
unpacked by a double click keeps the download mark of macOS, and macOS refuses to start abs until
you allow it in System Settings → Privacy & Security. For a copy of abs in another place,
Settings → **Use another binary** takes abs.app, its folder or its binary.

### Widevine

Google does not let others share its Widevine module and on-device AI library, so abs copies them
from your Google Chrome. Without them protected video does not play, and sites see a browser unlike
Chrome: install Google Chrome, then press **Add from Google Chrome** under abs in Settings.

## Devices

Three profiles on one computer, what the seed drew and what one page read:

| | `os='windows', seed=3` | `os='linux', seed=10` | `os='windows', seed=38` |
|---|---|---|---|
| **Computer** | Laptop, Core i3-1115G4 | Laptop, Core i7-13700H | Desktop, Ryzen 5 5600 |
| **WebGL** | Intel UHD Graphics, Direct3D 11 | Intel Iris Xe, Mesa, OpenGL ES 3.2 | GeForce RTX 4060, Direct3D 11 |
| **WebGPU** | `intel`, `gen-12lp` | `intel`, `gen-12lp` | `nvidia`, `lovelace` |
| **CPU cores, memory** | 4, 8 GB | 20, 32 GB | 12, 16 GB |
| **Screen, scale** | 1280 × 720, 150 % | 1920 × 1080, 100 % | 2560 × 1440, 100 % |
| **Canvas and WebGL images** | hash of its own | hash of its own | hash of its own |

There are over 19 000 Windows PCs and 700 Linux ones, none older than seven years, with 99 graphics
cards for Windows and 32 for Linux. A profile keeps its device, and `seed=` brings it back in a script.

`os` picks the operating system, and the seed puts a PC together: a graphics card as Chrome names
it, then a processor, memory, a screen with its scale and a version of Windows, each one out of
those that PCs with this card have. The parts and their weights are in
[antidetect/device_axes.json](../antidetect/device_axes.json):
common ones come more often, by their share in the Chrome traffic that
[fingerprint-suite](https://github.com/apify/fingerprint-suite) collects, the Steam survey and
StatCounter. The names of the camera, the microphone and the speakers, the voices of the language
and the fonts of Microsoft Office on a share of the PCs come with it.

`device` takes a ready model instead, such as `windows-iris-xe-i5-1135g7` or
`windows-rtx-4060-i5-12400f`: 101 Windows and 39 Linux PCs of
[antidetect/devices.json](../antidetect/devices.json).
A profile keeps its device when the lists change.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-abs-device-dark.png">
  <img width="420" alt="What sites see of a profile, with the lists that change its device" src="screenshots/gui-abs-device-light.png">
</picture>
</p>

In the app the editor of a profile shows what sites see. **New fingerprint** draws the device anew, and
**Change device** picks a model or changes the graphics card, cores, memory or screen of any device.
The menu of a profile has **New fingerprint…** and **Reset browser data…** too, see
[Start over with a profile](app.md#start-over-with-a-profile).

On the OS of your computer:

- On a Mac a profile shows another Mac: chip, cores, memory and macOS version. The GPU is of the same
  generation and the cores are about as many, so pixels and speed are close to yours: your GPU draws the
  pixels, and the name of the GPU has to match them. Its canvas and WebGL have no noise: real Macs with one chip draw the same
  pictures, and a hash that nobody else has would mark the profile. This
  needs abs 159.0.8154.113-1 or later, and profiles from before keep your real Mac.
- A new profile takes a Mac that your other profiles do not show yet, as long as there is one, see
  [Limits](#limits). On an M4 Pro there are seven to thirteen by chip, cores and memory. After them a model
  comes again with another version of macOS or another Dock.
- `device='host'` shows your real Mac with noise of its own per profile on canvas and WebGL. The M3 Ultra, the
  MacBook Neo and Intel Macs have no such double, abs shows them as they are.
- On Windows and Linux a profile with the OS of your computer shows the real hardware, and profiles
  differ by their noise.

## What a Windows profile answers

A detector does not stop at the name of the graphics card. It looks at what comes with it:

| A site reads | A Windows profile answers with |
|---|---|
| **WebGL** | The limits and extensions of Direct3D 11 for this card |
| **WebGPU** | The features, limits and subgroup sizes that Chrome has on it under D3D12 |
| **Shader source** | HLSL, as Chrome on Windows returns, not the Metal of your Mac |
| **Sines and cosines** | The last digits of such a PC in `DOMMatrix`, `rotate()` of a canvas and CSS |
| **Video codecs** | The ones Chrome on Windows has with this card, in playback, WebCodecs and WebRTC |
| **Width of text** | The widths and line heights of Calibri, Cambria, Consolas and Segoe UI |
| **Installed fonts** | `local()` finds Segoe UI and Calibri and no Helvetica Neue |
| **Emoji** | The widths of Segoe UI Emoji, and the letters DE in place of a flag |
| **Audio** | The sums of an x86 processor, 124.04347776696522 in FingerprintJS, not those of an Arm Mac |
| **Voices, camera** | The voices of Windows in the language of the profile, the camera name of such a PC |
| **Time zone** | The zone that Windows has for the place, `America/New_York` in Detroit |
| **Microphone, speakers** | Their names in the language of the profile, such as `Mikrofon (Realtek(R) Audio)` |
| **Keyboard and mouse** | Your Cmd+C arrives as Ctrl+C, a notch of the wheel scrolls by 100 |
| **Picked files** | A zip is `application/x-zip-compressed` |
| **Window** | The frame of Windows in `outerWidth`, the taskbar in the free height of the screen |

Pages, frames, workers and HTTP headers all report the same device. A Linux profile answers as Mesa or
the NVIDIA driver does and has no Web Bluetooth.

## Links between profiles

Without cookies a site can still find out that two profiles run on one computer:

- macOS keeps one cache of compiled shaders for all profiles of a browser. A shader that another profile
  has compiled is ready in 13 ms, a new one in 368 ms, so a page can mark a computer with a set of them.
  Profiles of the app share no such cache: 371 ms for a shader that another profile has compiled, 372 ms
  for a new one.
- Video frames carry the time since the last boot of the computer, the same in every profile. A profile
  of the app does not show the one of your computer.
- The events of a page count from the last boot too. Each profile has a boot time of its own, days away
  from yours.
- macOS corrects the clock of your computer all the time, and a page can read the correction in seconds.
  All macOS and Linux profiles that are open at the same moment show the same one, as two windows of
  Chrome do. In a Windows profile a page needs more than a minute for it.
- `PressureObserver` tells any page how busy the processor is. A profile reports its own browser, not
  your other profiles.
- Wireless headphones add to the audio delay that every page can read. abs has code that leaves this part
  out, not yet checked with real headphones.

## Logins bound to the browser (experimental)

In Chrome on a Mac and on Windows 11 a site can bind a login to the computer
([Device Bound Session Credentials](https://developer.chrome.com/docs/web-platform/device-bound-session-credentials)):
Chrome makes a key, the login cookie lives for minutes, and the site gives a new one only for a signature
with this key. abs does not answer such an offer, and the server of the site can see that.

`"bound_keys": true` makes a profile with a macOS or a Windows 11 device answer as Chrome does. Put it into
**More settings** → **Fingerprint keys**, or into `fingerprint_config` of the library and the local API.
Windows 10 and Linux devices stay silent: many Windows 10 PCs have no chip for such keys, and Chrome on Linux
has no bound logins. It needs abs 159.0.8154.113-1.

It is off by default, because a bound login belongs to its profile:

- Its cookies work outside the profile only until the short one ends, for a few minutes. That goes for
  exported cookies and for [`http_identity()`](library.md#http-requests-with-the-identity-of-the-browser).
- The site asks you to sign in when you take `bound_keys` away or open the profile with an older abs. With the
  key back the login goes on, if the site still keeps it.
- One start in Google Chrome ends it for good. A login that Chrome bound ends for good in abs.
- **Reset browser data** deletes the keys with the cookies. A restart, an update of abs, **New fingerprint**
  and another device keep the login. A copy of the profile starts without the login and without `bound_keys`.

The key lies unencrypted in the profile folder, Chrome keeps it in the Secure Enclave or the TPM. Whoever
copies the folder copies the login, as with the cookies.

Turn it on when a site signs you out or checks you more often because the browser cannot bind the login.
Leave it off when you copy the cookies to other programs.

## Proxy and location

- The time zone, languages, geolocation and WebRTC address follow the exit IP of the profile.
- abs logs in to a SOCKS5 proxy by itself and sends WebRTC through it: a STUN server sees the exit
  IP, and the page sees a network at the exit, not yours.
- Behind a SOCKS5 proxy that carries UDP, a page with access to the microphone sees a home network
  behind the exit IP, such as `192.168.1.37`. Behind other proxies it sees an mDNS name.
- Host names are looked up at the proxy, those of WebRTC servers too. A dead proxy stops the start
  instead of showing your real IP.
- One proxy with ports or sessions gives [every profile an exit IP of its own](app.md#one-proxy-for-many-profiles).

## Automation

- abs injects nothing into the page: `Function.prototype.toString` is the one of Chrome, there is no
  `__pwInitScripts`, and `navigator.webdriver` is false.
- A script run over CDP is no click for the page: `navigator.userActivation` changes only on real input,
  and the helpers of Playwright run in a world of their own. A few calls still run in the page, see
  [docs/library.md](library.md#calls-that-run-in-the-page).
- Plain Playwright and Puppeteer connect to a profile of the app through a filter, see
  [docs/api.md](api.md#cdp-relay).
- `humanize=True` plans mouse paths, clicks with a hold, the wheel and typing, in the rhythm of the
  profile, see [docs/library.md](library.md#input-like-a-person).

## Headless

`headless=True` on abs gives the page the screen of the device with its menu bar, Dock or taskbar
and a window that fits in it, also when maximized or in fullscreen, not the 800×600 screen of
headless Chrome. The User-Agent has no `HeadlessChrome`. A profile starts in 0.5 s
([how it was measured](benchmarks.md)).

Nobody sits at a browser without a window, and a page can notice that by what happens too fast. abs
leaves a permission prompt open, as a window in which nobody clicks does, and closes a file dialog after
1.5 to 4 seconds. A popup opens in the size that the page asked for. A script gives permissions with
`grant_permissions`, see [docs/library.md](library.md#permission-prompts-and-file-dialogs).

The real device of your Mac shows the displays of your Mac. On a Mac without a display, such as a
session over SSH, it shows the display of a Mac with the chip of yours.

## abs or Google Chrome

| | abs | Google Chrome |
|---|---|---|
| **What runs** | Chromium with the patches of this project, downloaded by the app | The Google Chrome of your computer, through patchright |
| **Device that sites see** | Another Mac, a Windows or a Linux PC per profile, or your computer with noise of its own | Your computer as it is |
| **Operating system** | The one of your computer, or Windows, macOS or Linux per profile | The one of your computer |
| **IP, timezone, language, geolocation, WebRTC** | Follow the proxy, set inside the browser | Follow the proxy of the profile |
| **Runs on** | macOS on Apple silicon, for now | Windows, macOS and Linux |

Only abs gives a profile a device of its own. Google Chrome cannot report another graphics card,
canvas or audio, and a script that changes them in the page can be
detected itself. Profiles on Google Chrome draw the canvas, audio and WebGL of your computer, and a site that
keeps device fingerprints can link them as one computer.

Google Chrome with this app still makes sense: on the device of your computer it passes the same
14 detectors as abs. Take it on Windows, Linux and servers, where abs has no build yet. A third
browser, Chromium of patchright, is there for servers and unpacked extensions.

## Limits

- The OS of your computer is the safest choice. abs passes all 14 [detector sites](benchmarks.md) as a Mac, as a
  Windows PC and as a Linux PC on a Mac. As a Linux PC bot.incolumitas.com failed it in one of five runs.
- Another OS than yours also shows to some sites in the TCP/IP of the connection. Behind a proxy, sites
  see the TCP/IP of the proxy server.
- Bot protections judge the IP address as well as the browser: abs does not repair a bad proxy.
- Fingerprint Pro takes two profiles with the same Mac on one IP for one visitor, with or without noise
  on the canvas and with another screen size. A MacBook with M1, M2 or M5 has only one other Mac to show, so there every
  macOS profile looks alike in a window: give the profiles other devices by hand.
- Pages run as fast as in Chrome: Speedometer 3.1 gives 55 in a Windows profile and 54 in Chrome. Only WebAssembly
  with relaxed SIMD dot products takes a third to a half longer in a Windows or Linux profile: abs computes them as
  an x86 processor does.
- In a window all macOS profiles share your real display.
- A site can offer to bind a login to the browser. abs answers only with
  [`bound_keys`](#logins-bound-to-the-browser-experimental), and the key then lies unencrypted in the
  profile folder.
- The component updater, which brings Widevine and certificate lists, tells the update server of Google the
  real system with any identity: macOS, its version, the processor type and the amount of memory. The server
  picks the files by the system. Sites do not see this request.
- Protected video needs the Widevine module of your own Google Chrome, see [Widevine](#widevine).
