# Benchmarks

Each browser on the same Mac on Apple silicon on the same day, December 2026: no proxy, a new
profile per run, the bench of this repository. ABS and Google Chrome are profiles of this app, the
other tools run with their defaults. ✅ passes, ⚠️ a warning, ❌ caught.

| Detector | ABS | Google Chrome | Camoufox | SeleniumBase | Playwright |
|---|:-:|:-:|:-:|:-:|:-:|
| Own probe, 37 checks | ✅ 0 fail | ✅ 0 fail | ✅ 0 of 26 fail† | ✅ 0 fail | ❌ 3 fail |
| [bot.sannysoft.com](https://bot.sannysoft.com/) | ✅ | ✅ | ✅ | ✅ | ❌ webdriver |
| [CreepJS](https://abrahamjuliot.github.io/creepjs/) | ✅ | ✅ | ⚠️ canvas | ✅ | ❌ 33 % headless |
| [rebrowser bot-detector](https://bot-detector.rebrowser.net/) | ✅ | ✅ | ✅ | ❌ Runtime.enable | ❌ 4 red |
| [BrowserScan](https://www.browserscan.net/bot-detection) | ✅ normal | ✅ normal | ✅ normal | ✅ normal | ❌ robot |
| [Pixelscan](https://pixelscan.net/fingerprint-check) | ✅ consistent | ✅ consistent | ❌ masking | ✅ consistent | ❌ automation |
| [deviceandbrowserinfo.com](https://deviceandbrowserinfo.com/are_you_a_bot) | ✅ human | ✅ human | ✅ human | ❌ bot | ❌ bot |
| [Fingerprint Pro playground](https://demo.fingerprint.com/playground) | ✅ | ✅ | ✅ | ✅ | ❌ bad bot |
| [iphey.com](https://iphey.com/) | ✅ trustworthy | ✅ trustworthy | ✅ trustworthy | ❌ unreliable | ❌ unreliable |
| [bot.incolumitas.com](https://bot.incolumitas.com/) | ✅\* | ✅\* | ❌ 1 fail | ✅\* | ❌ 3 fail |
| [Brotector](https://ttlns.github.io/brotector/) | ✅ | ✅ | ✅ | ❌ runtime.enabled | ❌ tab crashed |
| [fingerprint-scan.com](https://fingerprint-scan.com/) | ✅ person, score 15 | ✅ person, score 15 | ✅ person, score 10 | ❌ bot, score 75 | ❌ bot, score 100 |
| [BrowserScan fingerprint](https://www.browserscan.net/) | ✅ 100 % | ✅ 100 % | ❌ 90 % | ✅ 100 % | ❌ 95 %, bot |
| [Pixelscan bot check](https://pixelscan.net/bot-check) | ✅ human | ✅ human | ✅ human | ❌ CDP | ❌ webdriver, CDP |
| [Selenium Detector](https://hmaker.github.io/selenium-detector/) | ✅ | ✅ | ✅ | ✅ | ✅ |
| **Passed** | **14 of 14** | **14 of 14** | **10 of 14** | **8 of 14** | **1 of 14** |

<sub>\* 35 of 36 tests pass. The 36th, the old fpscanner `WEBDRIVER`, checks whether
`navigator.webdriver` exists, and every Chrome has it, also without automation. † Firefox has no
Client Hints and no `window.chrome`: 11 checks do not apply. Passed does not count the own probe.
ABS ran on the device of the Mac. Camoufox 0.5.9 with its default
fingerprint, which reports a GPU it does not have; SeleniumBase 4.59.2 in its Stealthy Playwright
Mode; Playwright 1.65.3 with Google Chrome 158. The start time is the median of 7 headless starts
of an ABS profile without a proxy, from the call to the local API until ABS is ready.</sub>

ABS and Google Chrome pass the same 14: each detector looks at one browser at a time. What only ABS
gives, a device of its own per profile, shows when a site compares profiles: see
[ABS or Google Chrome](abs.md#abs-or-google-chrome). How ABS does with a device of another OS:
[Other devices](#other-devices).

## On Windows

A desktop PC with Windows 11 and an RTX 4060, ABS 159.0.8154.113-3 and Google Chrome from one IP without a proxy, one
visit to each site, December 2026. ABS ran twice, with this PC and with the device `windows-rtx-3060`:

| Site | Google Chrome, ABS as this PC, ABS as a PC with an RTX 3060 |
|---|---|
| bot.sannysoft.com, Brotector, Selenium Detector | ✅ 0 fail |
| CreepJS | ✅ 0 % headless, 0 % stealth |
| rebrowser bot-detector | ✅ 0 red |
| BrowserScan, Pixelscan | ✅ normal, consistent and human; 90 % in the fingerprint of BrowserScan |
| deviceandbrowserinfo.com, iphey.com | ✅ human, trustworthy |
| bot.incolumitas.com | ✅ 35 of 36 |
| fingerprint-scan.com | ✅ person, score 16 |
| Cloudflare, DataDome, Akamai, HUMAN, AWS WAF | ✅ passed |

Fingerprint Pro found no bot, no tampering and no antidetect browser in 14 visits, and gave Google Chrome and ABS the
same suspect score. It told PCs apart by the number of threads, not by the graphics card, see
[Links between profiles](abs.md#links-between-profiles).

Not measured: AMD and Intel graphics cards, laptops, other Windows PCs.

## Other devices

The table above has ABS with the device of that Mac. ABS 159.0.8154.113 without a window, on the same Mac in
December 2026:

| Detector | As a Mac | As a Windows PC | As a Linux PC |
|---|:-:|:-:|:-:|
| Fingerprint Pro playground | ✅ | ✅ | ✅ |
| iphey.com | ✅ trustworthy | ✅ trustworthy | ✅ trustworthy |
| bot.incolumitas.com | ✅ | ✅ | ✅ |
| fingerprint-scan.com | ✅ person, score 15 | ✅ person, score 15 | ✅ person, score 20 |
| The other 10 sites | ✅ | ✅ | ✅ |
| **Passed** | **14 of 14** | **14 of 14** | **14 of 14** |
| Bot protections, table below | 5 of 5 | 5 of 5 | 5 of 5 |

As a Linux PC ABS passed bot.incolumitas.com in four of five runs.

On a Mac Fingerprint Pro usually sees no tampering: in five of six Windows profiles made by the app and in the Linux one. We picked
the sixth because it scored high before. It was flagged with canvas noise and passed without it.
The picture comes with the fingerprint, so **New fingerprint** gives another one.

## In Docker

The image of the app 5.0 on a computer without a graphics card for it, ABS 159.0.8154.113-5, a new profile for each run,
the IP of a home, December 2026. A Windows and a Linux profile, each with a window on the virtual display and without one:

| Site | Result |
|---|---|
| Own probe, bot.sannysoft.com, rebrowser bot-detector, Brotector, Selenium Detector | ✅ 0 fail |
| CreepJS | ✅ 0 % headless, 0 % stealth |
| BrowserScan, Pixelscan, deviceandbrowserinfo.com | ✅ normal, consistent, human |
| Fingerprint Pro playground | ✅ no bot, no tampering |
| iphey.com, BrowserScan fingerprint | ✅ trustworthy, 100 % |
| bot.incolumitas.com | ✅ 35 of 36 |
| fingerprint-scan.com | ✅ person, score 15 for Windows and 20 for Linux |
| Cloudflare Turnstile, Akamai, HUMAN, AWS WAF | ✅ passed |
| Cloudflare challenge | ⚠️ passed in three of four, a checkbox in one |

After some twenty more visits within half an hour the Cloudflare challenge showed its checkbox to every browser in the
image, Google Chrome included. ABS on the Mac itself still passed from the same IP. The image ran in emulation there:
the processor of that Mac is not an x64 one.

## Bot protections of sites

The same Mac and connection, a new profile per run. These services judge the IP address as well as
the browser. ABS passes them with the device of the Mac and with a Windows or a Linux device.

| Protection | ABS | Google Chrome | Camoufox | SeleniumBase | Playwright |
|---|:-:|:-:|:-:|:-:|:-:|
| [Cloudflare challenge](https://www.scrapingcourse.com/cloudflare-challenge) | ✅ | ✅ | ✅ | ✅ | ❌ challenge |
| [Cloudflare Turnstile](https://peet.ws/turnstile-test/non-interactive.html) | ✅ token | ✅ token | ✅ token | ✅ token | ✅ token |
| [Akamai Bot Manager](https://www.fedex.com/en-us/home.html) | ✅ | ✅ | ✅ | ✅ | ✅ |
| [HUMAN](https://www.zillow.com/) | ✅ | ✅ | ✅ | ✅ | ✅ |
| [AWS WAF](https://www.imdb.com/) | ✅ | ✅ | ✅ | ✅ | ❌ 405 |

<sub>[DataDome](https://datadome.co/) let Google Chrome and Playwright through on the first visits
of the day and then showed its captcha to every browser on the address, Google Chrome included,
so the bench reports it but the table leaves it out.</sub>

On 24 December 2026 we also opened 31 phone shops of 20 countries from one home IP without a proxy: ABS got into 27, Google
Chrome in this app into 26, plain Playwright into 5.

## Run it yourself

In a checkout:

```bash
python -m bench --target current --browser abs --out bench/out/abs
python -m bench --target current --browser chrome --out bench/out/chrome
python -m bench.report abs chrome    # markdown table of the runs
```

`bench` opens a profile, visits the detector sites of
[bench/sites.py](../bench/sites.py),
reads their verdicts from an isolated world the page cannot see, saves screenshots and runs its
own probe: 41 checks that the User-Agent, Client Hints, headers, workers, WebGL and `navigator`
agree. The bot protections above are sites of the bench too. `--target camoufox`, `seleniumbase`
or `playwright` runs that tool with its defaults from a Python that has it installed, and
[bench/compare.Dockerfile](../bench/compare.Dockerfile)
runs them all in one Linux image.
