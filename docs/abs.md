# ABS

ABS is Chromium with patches of this project, built from the source of a Google Chrome release, with
the version number of that release, and the way Google builds Chrome, with ThinLTO and profile-guided
optimization. The User-Agent, Client Hints and brand list are the ones of Google Chrome of the same
version.

The app and the library are open source under the MIT license. The patches of ABS are not published;
ABS itself is free for any use, [see the license](../readme.md#license).

- [Get ABS](#get-abs), [install from a file](#install-from-a-file), [Widevine](#widevine)
- [Devices](#devices)
- [What a Windows profile answers](#what-a-windows-profile-answers)
- [Links between profiles](#links-between-profiles)
- [Logins bound to the browser](#logins-bound-to-the-browser-experimental)
- [Proxy and location](#proxy-and-location)
- [Automation](#automation)
- [Headless](#headless)
- [ABS or Google Chrome](#abs-or-google-chrome)
- [Limits](#limits)

## Get ABS

ABS runs on macOS with Apple silicon, on Windows 11 and on Linux with an x64 processor. The
[Docker image](app.md#docker) has it.

The app offers ABS first and downloads it with the first profile. From a terminal:

```bash
antidetect abs install   # the newest build
antidetect abs           # the build in use, a newer one
```

Builds go to `~/.antidetect-browser-solution/abs/`. Every four hours the app asks GitHub for a new
build and downloads it by itself. Profiles start on the new build, and the ones that still run keep
the previous build.

### Install from a file

`antidetect abs install ~/Downloads/abs-<version>-macos-arm64.tar.xz` installs an archive from the
[releases](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases). An archive
unpacked by a double click keeps the download mark of macOS, and macOS refuses to start ABS until
you allow it in System Settings → Privacy & Security. For a copy of ABS in another place,
Settings → **Use another binary** takes abs.app, its folder or its binary.

On Windows the archive is `abs-<version>-windows-x64.tar.xz`, and the binary is its `chrome.exe`. Install it with
the command rather than by unpacking: the app lets the sandboxes of the browser read the folder, as the installer
of Chrome does. Without that a page finds no PlayReady, which Chrome on Windows 11 has.

ABS has no signature. With
[Smart App Control](https://learn.microsoft.com/windows/apps/develop/smart-app-control/overview) on, Windows 11 can
refuse to start such a program and has no exception for a single one. `antidetect abs install` and Settings say when
it is on. Google Chrome has a signature: pick it for the profiles there.

The app has no signature either, nor do the Python that uv installs for it and most of its libraries, so Windows can
block it too: `install.ps1` warns before it installs anything. We have not tried the app or ABS with Smart App Control
on.

### Install on Linux

The archive is `abs-<version>-linux-x64.tar.xz`, for x64 processors. ABS needs the libraries of Google Chrome: the package of
Chrome brings them.

Ubuntu since 23.10 lets a browser in your home folder make its sandbox only after an administrator allows it. Save this as
`/etc/apparmor.d/antidetect-abs`:

```
abi <abi/4.0>,
include <tunables/global>

profile antidetect-abs @{HOME}/.antidetect-browser-solution/abs/*/chrome flags=(unconfined) {
  userns,
}
```

Then run `sudo apparmor_parser -r /etc/apparmor.d/antidetect-abs`. It is needed once, later versions of ABS start too. The
permission belongs to the path: any program that somebody puts there gets it.

A server without a desktop has few fonts: pages show no emoji and no Chinese, and a site such as Pixelscan does not find
the fonts of Ubuntu in a Linux profile. The Docker image has them, on a server of your own install them:

```bash
sudo apt install fonts-dejavu fonts-droid-fallback fonts-freefont-ttf fonts-indic fonts-kacst-one fonts-lao \
  fonts-liberation fonts-lklug-sinhala fonts-noto-cjk fonts-noto-color-emoji fonts-noto-core fonts-noto-mono \
  fonts-opensymbol fonts-sarai fonts-sil-abyssinica fonts-sil-padauk fonts-thai-tlwg fonts-tibetan-machine \
  fonts-ubuntu fonts-urw-base35
```

In Debian `fonts-ubuntu` is in the `non-free` part. A Windows profile carries its own fonts.

### Widevine

Google does not let others share its Widevine module and on-device AI library, so ABS copies them
from your Google Chrome. Without them protected video does not play, and sites see a browser unlike
Chrome: install Google Chrome, then press **Add from Google Chrome** under ABS in Settings.

On Linux and in Docker protected video plays in Linux profiles only. Widevine there tells each site in plain words that it
runs on Linux, so ABS offers it to no site in a profile of another system.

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

An update of ABS keeps the canvas of a profile and the widths of its letters, by which sites know it. **New fingerprint**
brings those of the newest build. A script with a `seed` and no saved profile has them at once,
`fingerprint_config={'revision': 1}` keeps the old ones and `2` those of ABS 159.0.8154.113-6.

On the OS of your computer:

- On a Mac a profile shows another Mac: chip, cores, memory and macOS version. The GPU is of the same
  generation and the cores are about as many, so pixels and speed are close to yours: your GPU draws the
  pixels, and the name of the GPU has to match them. Its canvas and WebGL have no noise: real Macs with one chip draw the same
  pictures, and a hash that nobody else has would mark the profile. This
  needs ABS 159.0.8154.113-1 or later, and profiles from before keep your real Mac.
- A new profile takes a Mac that your other profiles do not show yet, and among the profiles on one IP
  another number of cores first. After the last free one a Mac comes again with another version of macOS or
  another Dock. How many there are depends on your Mac, see [Links between profiles](#links-between-profiles).
- `device='host'` shows your real Mac with noise of its own per profile on canvas and WebGL. The M3 Ultra, the
  MacBook Neo and Intel Macs have no such double, ABS shows them as they are.
- On Windows a new profile shows another PC in place of yours: its graphics card, cores and memory, with noise
  of its own. The screen, fonts and version of Windows stay real, with a window and without one. The app takes only
  PCs close enough to yours: a card of the same vendor and not a newer one, because video codecs that
  your card does not have cannot be added, and a laptop only on a laptop. When the app does not know your card or
  has no such PC, a new profile shows yours.
- A new Windows profile takes a number of cores that the fewest of your profiles on its IP show, and of these PCs
  one that the fewest profiles show. It keeps this PC, also when you change the graphics card or the list changes.
  **Change device** picks another one from the same list, or **This PC**: your real PC with noise of its own.
- `device='windows-rtx-3060'` does the same in a script and takes any PC. When a site can tell it from yours, the
  library warns, and the app shows the reason under the device and at each start. `device='host'` shows your real PC.
- On Linux and in Docker a new profile shows a PC of its own, Linux or Windows, in place of your computer.
  `device='host'` shows the real hardware.
- When the language of a profile is not that of your Windows, sites get the voices and the names of the
  microphone and speakers of a Windows in that language. An installed voice speaks for them.

## What a Windows profile answers

A detector does not stop at the name of the graphics card. It looks at what comes with it:

| A site reads | A Windows profile answers with |
|---|---|
| **WebGL** | The limits and extensions of Direct3D 11 for this card |
| **WebGPU** | The features, limits and subgroup sizes that Chrome has on it under D3D12 |
| **Shader source** | HLSL, as Chrome on Windows returns, not the Metal of your Mac |
| **Sines, powers, logarithms** | The last digits of such a PC in `Math.pow()`, `DOMMatrix`, `rotate()` of a canvas, CSS and Web Audio |
| **Video codecs** | The ones Chrome on Windows has with this card, in playback, WebCodecs and WebRTC |
| **Raw video frames** | The byte order, colors and size in memory of this card, for a canvas, a video and a call |
| **Width of text** | The widths and line heights of the fonts of Windows, also of Cyrillic, Greek and Korean letters |
| **Installed fonts** | `local()` finds Segoe UI and Calibri and no Helvetica Neue |
| **Emoji** | The widths of Segoe UI Emoji, and the letters DE in place of a flag |
| **Audio** | The sums of an x86 processor, 124.04347776696522 in FingerprintJS, not those of an Arm Mac |
| **Voices, camera** | The voices of Windows in the language of the profile, the camera name of such a PC |
| **Time zone** | The zone that Windows has for the place, `America/New_York` in Detroit |
| **Microphone, speakers** | Their names in the language of the profile, such as `Mikrofon (Realtek(R) Audio)` |
| **Keyboard and mouse** | Your Cmd+C arrives as Ctrl+C, a notch of the wheel scrolls by 100, the middle button scrolls |
| **Picked files** | A zip is `application/x-zip-compressed` |
| **Window** | The frame of Windows in `outerWidth`, the taskbar in the free height of the screen |

Pages, frames, workers and HTTP headers all report the same device. A Linux profile answers as Mesa or
the NVIDIA driver does and has no Web Bluetooth. It carries Liberation and DejaVu, the fonts of a common
Linux desktop, and draws text with the shapes and the shades of Chrome on Debian and Ubuntu. A new one has the
panel of Linux Mint at the bottom of its screen. Its version of Chrome is the one that Google released for Linux.

## Links between profiles

Profiles share no cookies, files or cache. A site can still take two of them for one visitor by their IP and
device.

### On one IP

Fingerprint Pro compares a visitor with those that it has seen on the same IP. Some sixty visits to its public
[playground](https://demo.fingerprint.com/playground) from one address, each with a new profile, December 2026:

| Two profiles differ in | The playground sees |
|---|---|
| **CPU cores**: 12, 14 and 16 on a Mac, 8 and 12 on a PC | Two visitors |
| **Language**: English, German, French | Two visitors |
| **Colors of the display**: 30-bit P3 and 24-bit sRGB | Two visitors |
| **Several parts of a PC at once**: screen, canvas, memory or graphics card | Two visitors, in nine cases of eleven |
| **One of these parts of a PC**, or only the noise of the canvas | One visitor |
| **All else of a Mac at once**: chip, memory, macOS, Dock, scroll bars, keyboard, camera, theme, battery, sound | One visitor |

The playground runs an older model with fewer signals than the paid service, which can see more.

So on one IP macOS profiles with the same number of cores are usually one visitor. New profiles take another
number first, and your Mac decides how many there are:

| Your Mac | Other Macs to show | Numbers of cores, 11 and 12 as one |
|---|---|---|
| MacBook Pro 14 or Mac mini, M4 Pro | 11 to 13 | 3 or 4 |
| MacBook Pro 16, M4 Pro | 7 | 3 |
| MacBook Pro 14 or Mac mini, M4 | 9 | 3 |
| MacBook Air, M3 or M4 | 3 | 2 |
| MacBook Air, M1, M2 or M5 | 1 | 1 |

- On a Mac, for more profiles on one IP take Windows and Linux devices. They have 4 to 32 threads, and their other
  parts differ too.
- On Windows the PCs that stand in for yours have a few numbers of threads too. On a PC with an RTX 4060 there are
  17 of them with 12, 16, 20, 24 or 32 threads. In 14 visits from one IP an RTX 4070 and the real RTX 4060, both with
  16 threads, were one visitor, and PCs with 12, 16 and 20 threads were three. So one IP gives at most as many
  visitors as there are numbers of threads in the list, here five. Profiles with the same number need different
  proxies, and your usual Chrome takes the number of your PC on your own IP.
- Better, give each profile an exit IP of its own, see
  [One proxy for many profiles](app.md#one-proxy-for-many-profiles).
- Profiles on Google Chrome and Chromium all show this computer.

### By a hash of the device

Scripts such as the open FingerprintJS make one hash of what a page reads, and compare it on any IP. One other
value gives another hash: the chip, cores, memory, version of macOS, Dock, colors or screen, and on a Windows
device the canvas, which every profile draws in its own way. New profiles differ in at least one of them: over a
hundred macOS profiles on a MacBook Pro 16 with M4 Pro, about 25 on a MacBook Air with M1. On 23 December 2026 100 Windows
profiles on one Mac got 100 different numbers from FingerprintJS, ThumbmarkJS, fpscanner and CreepJS.

### On one computer

Without cookies and with another IP a site can still find out that two profiles run on one computer:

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
- Wireless headphones add to the audio delay that every page can read. ABS has code that leaves this part
  out, not yet checked with real headphones.

## Logins bound to the browser (experimental)

In Chrome on a Mac and on Windows 11 a site can bind a login to the computer
([Device Bound Session Credentials](https://developer.chrome.com/docs/web-platform/device-bound-session-credentials)):
Chrome makes a key, the login cookie lives for minutes, and the site gives a new one only for a signature
with this key. ABS does not answer such an offer, and the server of the site can see that.

`"bound_keys": true` makes a profile with a macOS or a Windows 11 device answer as Chrome does. Put it into
**More settings** → **Fingerprint keys**, or into `fingerprint_config` of the library and the local API.
Windows 10 and Linux devices stay silent: many Windows 10 PCs have no chip for such keys, and Chrome on Linux
has no bound logins. It needs ABS 159.0.8154.113-1.

On Windows a profile that shows your own PC, or a `device` in place of it, binds logins without this key, as
Chrome does: the key lies in the TPM of the PC. Such a login does not leave the PC. Neither do the cookies in the
profile folder, Windows encrypts them for its user. To take a login to another PC, export the cookies, and sign in
again on the sites that the app names as tied to the profile.

On a Mac and for a device of another system it is off by default, because a bound login belongs to its profile:

- Its cookies work outside the profile only until the short one ends, for a few minutes. That goes for
  exported cookies and for [`http_identity()`](library.md#http-requests-with-the-identity-of-the-browser).
- The site asks you to sign in when you take `bound_keys` away or open the profile with an older ABS. With the
  key back the login goes on, if the site still keeps it.
- One start in Google Chrome ends it for good. A login that Chrome bound ends for good in ABS.
- **Reset browser data** deletes the keys with the cookies. A restart, an update of ABS, **New fingerprint**
  and another device keep the login. A copy of the profile starts without the login and without `bound_keys`.

The key lies unencrypted in the profile folder, Chrome keeps it in the Secure Enclave or the TPM. Whoever
copies the folder copies the login, as with the cookies.

Turn it on when a site signs you out or checks you more often because the browser cannot bind the login.
Leave it off when you copy the cookies to other programs.

## Proxy and location

- The time zone, languages and geolocation follow the exit IP of the profile.
- Without a proxy a site that you allow to see your location gets the error `POSITION_UNAVAILABLE`, as from a
  computer that cannot find its place. An ABS before 159.0.8154.113-2 gives no answer at all there. With
  **Follows the proxy** off at **Geolocation** the site gets the place of your computer, once macOS has asked you.
- ABS logs in to a SOCKS5 proxy by itself. When the proxy carries UDP, WebRTC goes through it: STUN and
  TURN servers see the exit IP, and their answers reach the page.
- Some proxies send UDP from another IP than pages. The app compares the two at each start. When they differ, or
  the UDP does not answer in 2 seconds, WebRTC works as behind a proxy without UDP: a site never sees the second
  IP. For this the app asks `stun.cloudflare.com`, `stun.nextcloud.com` and `api64.ipify.org` through the proxy:
  they see its IP, not yours.
- Behind any other proxy WebRTC works as in a home whose network blocks UDP: no packet goes past the proxy,
  a leak test finds no IP, and the error of a STUN server comes after 40 seconds. Two connections of one page
  still meet. An ABS before 159.0.8154.113-6 gives the page the exit IP there, but the STUN server of a site
  knows that it got no request.
- Sites open over HTTP/3 through a SOCKS5 proxy whose UDP leaves from the same IP as its TCP, as in Chrome at
  home: the first requests to a site over HTTP/2, the next over HTTP/3. The app compares the two IPs at each
  start. WebTransport works there too. No packet goes past the proxy.
- Behind any other proxy, and with [Keep one IP](app.md#keep-one-ip), sites open over HTTP/2, and WebTransport
  fails after 4 seconds, as in a network that blocks UDP. An ABS before 160 has HTTP/2 behind
  every proxy, and WebTransport fails there at once.
- A page with access to the microphone sees a home network behind the proxy, such as `192.168.1.37`, never
  the one of your computer.
- Host names are looked up at the proxy, those of WebRTC servers too. A proxy that has never
  answered stops the start instead of showing your real IP.
- One proxy with ports or sessions gives [every profile an exit IP of its own](app.md#one-proxy-for-many-profiles).

## Automation

- ABS injects nothing into the page: `Function.prototype.toString` is the one of Chrome, there is no
  `__pwInitScripts`, and `navigator.webdriver` is false.
- A script run over CDP is no click for the page: `navigator.userActivation` changes only on real input,
  and the helpers of Playwright run in a world of their own. A few calls still run in the page, see
  [docs/library.md](library.md#calls-that-run-in-the-page).
- Plain Playwright and Puppeteer connect to a profile of the app through a filter, see
  [docs/api.md](api.md#cdp-relay).
- `humanize=True` plans mouse paths, clicks with a hold, the wheel and typing, in the rhythm of the
  profile, see [docs/library.md](library.md#input-like-a-person).

## Headless

`headless=True` on ABS gives the page the screen of the device with its menu bar, Dock or taskbar
and a window that fits in it, also when maximized or in fullscreen, not the 800×600 screen of
headless Chrome. The User-Agent has no `HeadlessChrome`. A profile starts in 0.5 s
([how it was measured](benchmarks.md)).

Nobody sits at a browser without a window, and a page can notice that by what happens too fast. ABS
leaves a permission prompt open, as a window in which nobody clicks does, and closes a file dialog after
1.5 to 4 seconds. `window.print()` waits as long, as if somebody cancelled the preview, and `page.pdf()` ends
the wait at once. A popup opens in the size that the page asked for. A script gives permissions with
`grant_permissions`, see [docs/library.md](library.md#permission-prompts-and-file-dialogs).

The real device of your Mac shows the displays of your Mac. On a Mac without a display, such as a
session over SSH, it shows the display of a Mac with the chip of yours. On Windows a profile with the OS of your
computer shows the displays of your PC, also when it shows another PC.

## ABS or Google Chrome

| | ABS | Google Chrome |
|---|---|---|
| **What runs** | Chromium with the patches of this project, downloaded by the app | The Google Chrome of your computer, through patchright |
| **Device that sites see** | Another Mac, a Windows or a Linux PC per profile, or your computer with noise of its own | Your computer as it is |
| **Operating system** | The one of your computer, or Windows, macOS or Linux per profile | The one of your computer |
| **IP, timezone, language, geolocation, WebRTC** | Follow the proxy, set inside the browser | Follow the proxy of the profile |
| **Runs on** | macOS on Apple silicon, Windows 11 and Linux on x64 | Windows, macOS and Linux |

Only ABS gives a profile a device of its own. Google Chrome cannot report another graphics card,
canvas or audio, and a script that changes them in the page can be
detected itself. Profiles on Google Chrome draw the canvas, audio and WebGL of your computer, and a site that
keeps device fingerprints can link them as one computer.

Google Chrome with this app still makes sense: on the device of your computer it passes the same
14 detectors as ABS. A third browser, Chromium of patchright, is there for servers with an ARM processor.

## Limits

- The OS of your computer is the safest choice. ABS passes all 14 [detector sites](benchmarks.md) as a Mac, as a
  Windows PC and as a Linux PC on a Mac. As a Linux PC bot.incolumitas.com failed it in one of five runs. On
  Windows 11 it got the [verdicts of Google Chrome](benchmarks.md#on-windows).
- On Windows take only Windows devices. Sites see through a macOS or a Linux one there: a macOS profile has no WebGPU
  and the audio sums of Windows, a Linux one has the font Segoe UI. The app does not offer them, a script gets a warning.
- On Linux take Windows or Linux devices. Sites see through a macOS one there: it has the fonts of Linux and none of a
  Mac. The app does not offer it, a script gets a warning.
- On Windows your graphics card draws for the one that the profile names. A site that measures the speed of the card, or
  how many workers run at once, can find less than an RTX 4090 with 32 threads has.
- On Windows ABS was checked on one desktop PC with an NVIDIA card. AMD and Intel cards and laptops were not.
- Another OS than yours also shows to some sites in the TCP/IP of the connection. Behind a proxy, sites
  see the TCP/IP of the proxy server.
- macOS draws the text of a Windows profile, so its canvas picture is not the one of a Windows PC. The box of a letter
  in `measureText()` can differ by one to three pixels, and one rare character in ten has another width. In a profile
  made before ABS 160 there are more of them, such as ★ in Arial. The noise makes the picture another one in each profile.
- A Windows or Linux profile still runs on the processor of your Mac: a function can call itself 12 to 25 % fewer times
  than in Chrome on a PC. In a profile made before the app 5.1 a few colors of a canvas differ by one step.
- Bot protections judge the IP address as well as the browser: ABS does not repair a bad proxy.
- On one IP Fingerprint Pro usually takes profiles with the same number of cores for one visitor. A Mac has one to
  four numbers to show, take Windows or Linux devices there for more. A Windows PC with an RTX 4060 has five. An exit
  IP for each profile helps on both, see [Links between profiles](#links-between-profiles).
- Pages run as fast as in Chrome: Speedometer 3.1 gives 55 in a Windows profile and 54 in Chrome. Only WebAssembly
  with relaxed SIMD dot products takes a third to a half longer in a Windows or Linux profile: ABS computes them as
  an x86 processor does.
- Extensions that programs of the computer add to Google Chrome do not get into a new ABS profile. Add yours with
  **Add extension…** in the editor of the profile or from the Chrome Web Store.
- In a window all macOS profiles share your real display. On Windows all profiles do, also without a window.
- A window of a Windows or Linux profile is never larger than the screen of the profile: on a bigger monitor the
  green button and stretching by hand stop there, a second click on the button brings the old size back. Full screen
  from the menu, the keyboard or a page fills the monitor, and a page sees the size of the monitor then. When the
  screen of the profile is larger than your monitor, a popup stops at the edge of the monitor.
- A site can offer to bind a login to the browser. On a Mac ABS answers only with
  [`bound_keys`](#logins-bound-to-the-browser-experimental), and the key then lies unencrypted in the
  profile folder. On Windows it lies in the TPM of the PC, and the login stays on that PC.
- On a Mac the component updater, which brings Widevine and certificate lists, tells the update server of Google that it
  runs on a Mac with an Apple processor, also in a Windows or Linux profile: the server picks the files by that.
  The memory and the version of macOS in the request are those of the profile. Sites do not see this request.
- Google can tell ABS from Google Chrome. Chrome adds five headers, such as `x-browser-validation`, to its requests to
  the sites of Google, reCAPTCHA among them, and ABS does not. The other sites of our check got them from neither.
- Speech recognition gives no text: the service of Google serves only Google Chrome.
- A Google voice starts a long text later than in Google Chrome: ABS makes the whole speech first.
- After a click a page can start the download of the language model of Chrome, 3 to 4 GB through the proxy of the
  profile. Chrome does the same, but in ABS the model does not run.
- Playwright and Puppeteer add switches of their own when you launch ABS without this package. With
  `--disable-component-update` the model of `LanguageDetector` and the hyphenation dictionaries do not arrive. With
  `--disable-ipc-flooding-protection` a page can call `history.replaceState()` more than 200 times in ten seconds, and a
  site can see by that that it is a script: Chrome ignores the 201st call. Leave both out with `ignore_default_args`.
- Launched without this package, a macOS profile shows the real battery of your Mac, the same in every profile. The app
  and the library hide it.
- Protected video needs the Widevine module of your own Google Chrome, and on Linux a Linux profile, see
  [Widevine](#widevine).
