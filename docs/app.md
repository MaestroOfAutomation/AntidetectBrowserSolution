# The app

- [Install](#install), [the first profile](#the-first-profile), [other ways to install](#other-ways-to-install),
  [updates](#updates)
- [Profiles](#profiles), [wall](#wall-of-running-profiles), [from another browser or a file](#import-profiles),
  [trash](#deleted-profiles),
  [check](#check-a-profile), [move cookies](#move-cookies),
  [browsing history](#import-browsing-history), [warm up](#warm-up-a-profile), [extensions](#extensions),
  [same device](#profiles-with-the-same-device), [without a window](#start-without-a-window),
  [questions before a start](#questions-before-a-start), [connect a script](#connect-a-script)
- [Logins](#logins), [sign in](#sign-in), [passkeys](#passkeys), [where they are](#where-the-logins-are)
- [AI automation](#ai-automation), [connect an AI](#connect-an-ai), [write a task](#write-a-task),
  [values for many runs](#values-for-many-runs), [schedule](#start-by-a-schedule),
  [start from a script](#start-from-a-script), [watch and answer](#watch-and-answer), [take control](#take-control),
  [results](#compare-the-results), [what it learns](#what-it-learns), [share a task](#share-a-task),
  [codes by SMS](#codes-by-sms), [what the AI gets](#what-the-ai-gets)
- [Use with your AI agent](#use-with-your-ai-agent)
- [Proxies](#proxies), [proxy formats](#proxy-formats), [links of your own VPN server](#links-of-your-own-vpn-server)
- [One proxy for many profiles](#one-proxy-for-many-profiles), [new IP](#new-ip), [keep one IP](#keep-one-ip)
- [Start over with a profile](#start-over-with-a-profile)
- [Move to another computer](#move-to-another-computer), [profiles with their logins](#profiles-with-their-logins)
- [Command line](#command-line)
- [Docker](#docker)
- [Good to know](#good-to-know)

## Install

The [install script](../readme.md#install) installs [uv](https://docs.astral.sh/uv/) with a Python 3.13 of its own,
then the app, and adds it to the Start menu and the desktop, Applications or the app menu. Without
Google Chrome it downloads Chromium. Start the app from there or with `antidetect`: the GUI opens in
its own window on Windows and macOS, and at http://127.0.0.1:8188 on Linux. Profiles live in
`~/.antidetect-browser-solution`, and `ANTIDETECT_HOME` moves them.

### The first profile

The first page of the app asks only for a browser and a proxy. Paste the proxy in [any format](#proxy-formats), or leave
it out: sites see your own IP then. **Download ABS, create and start** downloads ABS once and opens the profile, its row
shows how much is done. Sign in to your sites in that window. After **Stop** and **Start** the same tabs open again,
with the logins in place.

### Other ways to install

The package is [antidetect on PyPI](https://pypi.org/project/antidetect/):

```bash
uv tool install "antidetect[native]"   # or: pipx install "antidetect[native]"
antidetect shortcut                    # Start menu, Applications or app menu
uvx antidetect                         # run without installing
```

`[native]` adds pywebview for the window of its own on Windows and macOS. Without Google Chrome
run `antidetect browsers --install` once.

From the source, with `git pull` on every start:

```bash
git clone https://github.com/MaestroOfAutomation/AntidetectBrowserSolution.git
cd AntidetectBrowserSolution
./run.sh      # macOS, Linux
run.bat       # Windows
```

A checkout keeps profiles in `user_data/` and extensions in `extensions/`. To switch to the
installed app, move them to `~/.antidetect-browser-solution/` and
`~/.antidetect-browser-solution/extensions/`.

### Updates

Every four hours the app asks PyPI for a new version and then shows **Update to** in its sidebar,
**Settings → Check now** asks at once.
**Update and restart** there quits the app, updates it and opens it again with the profiles that had a
window; the output goes to `logs/update.log` of the data folder. Or quit the app and run the install
script again, or the command of your install:

```bash
uv tool upgrade antidetect    # pipx upgrade antidetect, pip install -U antidetect
```

On Windows quit the AI agents and the terminals that use the app before this command: uv cannot replace a program
that runs, stops halfway, and the app does not start. Then quit them and run the command again.
**Update and restart** checks this by itself and says what to quit.

An app installed with a fixed version, such as `antidetect==2.10.0`, stays on it:
`uv tool install --upgrade "antidetect[native]"` or the install script takes the newest one.

The window of an update lists what the versions since yours bring. **What is new…** in the menu of **ABS** at the top
left, in Settings → About and in the message after an update has every version. The text is `CHANGELOG.md` of this
repository. The app takes it from `raw.githubusercontent.com` once a new version is out, and when you open the window
and the text is older than four hours. Without an answer it shows the last text that it has.

Before the first start of a new release the app copies profiles, proxies, settings and the tasks of AI automation with
their lists, without the runs, into `backups/before-<version>` of the data folder. `README.txt` there says how to take
them back. The copy has the passwords of your proxies, the keys of your AIs and the values of your tasks, and no
cookies and no [logins](#logins): delete it when everything works. Versions before 3.0.2 do not know that profiles of
one pasted login have session ids of their own: after a return to one of them they share one IP again. Update, and
each profile gets its IP back.

The log is `logs/app.log` of the data folder, **Logs** in the menu of **ABS** at the top left shows its last lines.
Versions before 3.0 could write proxy passwords into `logs/gui.log`: the app offers once to delete the old logs, and
**Logs** does it later.

Something does not work? **Problem report…** in the menu of **ABS** at the top left checks this computer, starts ABS
once without a window and shows a text for your message to the [Telegram group](https://t.me/maestroofautomation). The
names of your profiles, logins, proxies, IPs, the time zone and your folders are not in it. The app sends it to nobody:
read it, press **Copy** and add what went wrong. `antidetect doctor` makes the same checks in a terminal and prints the
folders.

A checkout updates itself on start. The check is one request to `pypi.org/simple/antidetect/`
and one to the releases of this repository on GitHub, without your profiles or settings.
A switch in Settings → Behaviour turns it off, the text about the versions then loads by a button.

## Profiles

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-profiles-dark.png">
  <img alt="The list of profiles: name with tags and note, location, device, what each one does now or did last" src="screenshots/gui-profiles-light.png">
</picture>
</p>

- A profile has its own cookies, logins, visited pages, tabs, proxy, time zone, language, geolocation and
  WebRTC policy, and on ABS its own device. Time zone, language and geolocation follow the exit IP
  unless you set them. A new profile has the languages that Chrome itself starts with in the country of the IP:
  `ja, en-US, en` in Japan, `es-419, es` in Mexico, `en-GB, en-US, en` in Australia.
- Many sites keep a login in a cookie that Chrome deletes at its next start. Profiles keep it, with the
  open tabs.
- A new profile starts on ABS where it has a build. Google Chrome and Chromium are one click away, for
  one profile or for all new ones in Settings.
- Every change saves itself. When a running browser has to start again for it, the page of the profile offers
  **Restart**. A profile that runs on an older ABS than the installed one offers **Restart to update**
  in its row.
- A row says where sites see the profile, on which device and what it does: **Open** and for how long, an **AI task**,
  **Needs you**, **Warming up**, **Did not open** with the reason, or when it was open last and what for. Those that need
  you stand first, then the open ones, then the rest by their last start. A click on the title of a column sorts by it,
  the third click brings this order back. The words above the list show only some: **Open**, **Needs you**, a tag.
  A click anywhere in the row opens the page of the profile.
- **⋮** in the row of a profile has what people do every day. **Copy** in it has the clone, the template, the export and
  the addresses of the proxy and of CDP, **More** has the rest. The arrow keys open and close both.
  A right click on the row opens the same menu, also on the **Proxies** page. On selected text the menu of the
  system stays.
- The bar of selected profiles at the bottom has **Start**, **AI task…**, **Proxy…** and **Tag…**, and under **More** **Stop**,
  **Start without a window**, **Check proxies**, **Browser…**, **Warm up…**, **Export with logins…**,
  **New fingerprint…**, **Reset browser data…** and **Delete…**. A click with `Shift` selects or clears all rows between
  the last one and this one, as they stand on the screen.
- **AI task…** opens a new task of AI automation with the selected profiles. **Browser…** gives them another browser:
  their fingerprint changes from the next start, **Undo** in the notice brings the old one back.
- **Tag…** lists the tags of the selected profiles. A tick gives a tag to all of them, an empty box takes it away, a dash
  leaves it to the ones that have it.
- The tags stand above the list with their counts, after **All**, **Open** and **Needs you**. A click shows the
  profiles of a tag, a second one shows all again. **+7** at the end lists every tag, there you pick several.
- When several profiles start and some fail, **Show** in the message lists only those.
- **Save memory** is a switch per profile: tabs of one site share a process and a new profile skips the
  payment app of Google, about a fifth less memory with several tabs of a site. Pages see no difference,
  unlike low-end or battery-saver modes.
- Every profile has a color in the table, on the wall and in the frame of its browser. In the next ABS, 160, its name stands
  on this color in the toolbar, and the icon of the browser in the Dock or on the taskbar of Windows has the number of the
  profile, `17` for `Shop 17`, or its first letters. In other browsers the profile menu shows the name. A click on the
  name on the page of the profile changes the name and the color, the browser follows at its next start. Sites see none
  of it.
- `Ctrl+K`, on a Mac `⌘K`, or **Find** on the left finds a profile, a proxy, an extension, a task, an action or a setting
  by any word for it and does it: `start shop 1`, `import`, `own ip`, `dark`. Without a word it shows what you did last.
  `delete`, `stop`, `restart` and `new ip` without the whole name of a profile ask first.
- `/` searches, `N` adds a profile or proxies, `--native` opens an own window. There is a light and a
  dark theme and no warning bar about command-line flags.
- The own window opens in the size and at the place where you closed it. When that monitor is gone, it comes up whole on
  another one.

A click on a profile opens its page. Three cards at the top say what sites see: the place, the device with the browser,
the language with the time. The links in them change the proxy, the device and the rest. Below stand the logins with
their 2FA codes, the first pages, extensions, cookies, warm-up, AI tasks, the window and what developers need, a click
opens a row. On the right is the live screen of an open profile and what happened in it before. `Esc` or **‹** brings
the list back, and the address of the page opens the same profile again:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-editor-dark.png">
  <img alt="The page of an open profile: a Windows laptop in Berlin with its language and time, its logins, extensions and AI tasks, the live page of a shop with the button Take control, and what happened in the profile before" src="screenshots/gui-editor-light.png">
</picture>
</p>

### Wall of running profiles

The button with four squares at the right above the list shows the running profiles as a wall of their pages, live. A
card
says who works in the profile: the AI with its step, or a warm-up. A click brings the window of the profile to the
front, or opens the live page of one without a window: press **Take control** there and
[use it yourself](#take-control). The search and the tags work here too.

- **Arrange windows** puts the open windows in a grid or in a row. Their size stays, as sites see it: windows that do not
  fit lie over each other. A minimized or full screen window stays where it is.
- The pictures renew every 5 seconds, every 20 seconds during a warm-up. Nothing is taken while you look at another tab.
  A page that does not answer keeps its last picture and is asked again every 15 seconds: a message of its own,
  `alert()`, holds it until somebody closes the message.

### Import profiles

**Import profiles…** under the arrow of **New profile** takes profiles from everywhere: from another antidetect browser,
from a file or from a folder. The browsers that are installed on this computer are the first. Pick yours and follow the
two or three steps on the screen:

| Browser | What it needs | What comes |
| --- | --- | --- |
| Dolphin{anty} | A token, a paid plan for the cookies | Name, folder, tags, notes, proxy, start pages, cookies, system, language |
| AdsPower | The open app, a paid plan | Name, group, notes, proxy, start page, cookies |
| Octo Browser | A token and the open app | Name, folder, tags, notes, proxy, start pages, cookies, system, language |
| GoLogin | A token, a paid plan | Name, folder, tags, notes, proxy, start page, cookies, system, language |
| Multilogin | A token, the open app for the cookies | Name, folder, notes, proxy, start pages, cookies, system, language |
| MoreLogin | The open app | Name, group, tags, notes, proxy, start pages, cookies, system |
| Vision | A token | Name, folder, tags, notes, proxy, cookies, system |
| Undetectable | The open app | Name, folder, tags, notes, proxy, cookies, system, language |

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-import-dark.png">
  <img alt="The window Import profiles: eight antidetect browsers to choose from, and a place for files" src="screenshots/gui-import-light.png">
</picture>
</p>

- **Beta** beside a browser: the import is made by its documentation, nobody has tried it with a real account yet. Look at
  a few profiles before you delete anything there. **Take a file instead** goes to the files when it does not work.
- You see the profiles first and tick those that you want. Nothing changes in the other browser.
- Folders and groups become tags. Every profile gets a new fingerprint of this app, so some sites ask you to sign in
  again. The system of a profile comes along when you use ABS. A profile of a phone becomes a computer.
- A proxy that works only inside the other browser cannot come: one that it rents to you, SSH, SOCKS4. Such a profile is
  not ticked, as it would show your own IP. The same goes for a proxy that the app cannot read.
  When you take such a profile anyway, its first start asks you.
- No cookies on the free plan of Dolphin{anty}: **Continue without cookies** takes the rest.
- Extensions that you have here come along. The end of the import lists the others: **Add** takes one from the Chrome Web
  Store and loads it in the profiles that had it.
- The token goes only to that browser, over its official API. The app forgets it with the window.
- After a stop or a break run the import again: profiles that are here already are left alone, also under a new name.

Another browser, or no token? Drop files or a folder into the same window, or choose them. The app sees by the content
what they are, the name of a file does not matter:

| File | What comes |
| --- | --- |
| Excel or CSV | A profile for each line |
| Text file that AdsPower exports | A profile for each part |
| JSON or cookies.txt with cookies | A profile that is called like the file: `Shop 7.json` → Shop 7 |
| `.absprofiles` and `.absconfig` of this app | What you have [exported on another computer](#move-to-another-computer), it asks for the password |
| Folder | All its files together. Cookies go to the profile of a table with the name of their file, `shop 7.json` → Shop 7 |

- **Paste text…** takes the cells that you have copied, or a list of accounts.
- Upper and lower case, spaces, `_`, `-` and the word `cookies` in the name of a file do not matter. Beside a table with
  proxies a file with cookies that fits no line stays out: nobody knows its proxy, and without one it would show your own
  IP. Choose this file alone to add it.
- The first line has the titles: `name`, `proxy`, `tags`, `notes`, `cookies`, `start pages`. The titles of AdsPower fit,
  and those in any language of the window. A proxy can also be in the columns `ip`, `port`, `login` and `password` side
  by side. In AdsPower export as a text file: a table cuts long cookies.
- Before anything is saved you see which profiles will be added, how many of them have no proxy, and which stay out with
  the reason. A profile whose proxy cannot be read or has no title stays out, as it would show your own IP. One without
  readable cookies is added without them.
- A profile whose name is taken stays out too, so after a stop you can import the same file again. A switch adds it with
  a number.
- A list of accounts without titles works too: `login:password:203.0.113.31:8000:user:pass` gives the profile `login` with
  its proxy. Without titles a name is one word: a line where it is not clear what the name is stays out, and its text is
  not shown, as it can have a password in it.
- Passwords of accounts are not taken, profiles have no place for them.

**⋮ → Save the list as CSV** writes the names, tags, proxies, countries and notes of all profiles for a spreadsheet,
without passwords and cookies.

### One-time profile

**One-time** beside **New profile** opens a clean browser at once. When you close it, its cookies, logins, history and
settings are gone: it does not go into the trash either. Files that you downloaded stay in your downloads folder.

- With saved proxies the first click asks which one to take, the next ones take the same. The arrow beside the button
  changes the proxy and the [template](#templates). When that proxy is deleted, the next click asks again.
- **Keep** in the row of an open one makes it a usual profile with everything that is in it.
- A script that works in it over [`/cdp/<name>`](api.md) leaves it open. **Quit** closes it: the question names what
  vanishes.
- When its browser crashes, the profile stays for 10 minutes: the row says so, **Start** opens it again with its logins,
  **Keep** leaves it for good. One that did not start, or that a crash of the app has left, goes after 10 minutes too.

### Templates

**Save as a template…** under **Copy** in the menu of a profile keeps its settings under a name: browser, system, tags,
start pages, extensions, language, time zone, window size. Cookies, logins, notes and the proxy stay out of it, and each
profile made from a template gets a device of its own.

- **Several new profiles…** under the arrow of **New profile** makes up to 500 of them at once, with a template or
  without one. With **Paste a list of proxies** each profile gets the next proxy of the list. The window names the lines
  that are not proxies, and when the proxies are too few, you say what the other profiles get. It names the browser of the
  new profiles: the one of the template, or the one picked in Settings or for your first profile. It deletes a template
  too, the profiles made from it stay.
- The panel **New profile**, **Create profiles** on the **Proxies** page and the import of a table offer the saved
  templates. A line of a table keeps its own proxy, notes and start pages, and its tags join those of the template.
- A login in the address of a start page stays out too: `https://shop.example/?lang=de&token=ab12` becomes
  `https://shop.example/?lang=de`.

### Shared bookmarks

**⋮ → Shared bookmarks…** keeps one list of sites for all profiles, or for those with a tag. Each profile shows them in
a folder on its bookmarks bar, from its next start.

- One link per line, with a title before it if you like: `Amazon https://amazon.example`. A line without a link starts
  a folder, `Shops / Germany` is a folder inside another one.
- **Add from a browser file…** takes the page that **Export bookmarks** of Chrome or another browser saves.
- Bookmarks that a profile already has stay as they are, also those that you put into the shared folder. A shared
  bookmark that you change or delete in one profile comes back at its next start: change the list.
- A line whose link is not understood stays in the window, which says its number, and nothing is saved until it is right.
- An empty list takes the folder out of every profile.

### Deleted profiles

**Delete** puts a profile into the trash with its cookies, logins, extensions and settings, and **Undo** in the notice
brings it back at once. **⋮ → Trash** beside **New profile** lists the deleted ones with the days that are left:
**Restore** or **Delete forever**, and **Restore all** brings every one back. After 30 days the app deletes them for good.
On Windows a profile stays there while another program holds one of its files, and the app names it.
Deleted logins, tasks of AI automation, their runs and lists wait in the same place, also under **⋮ → Trash** of AI
automation. A task comes back with its runs, results, notes and schedule, a list with its lines.
The cache of the browser goes at once, so a deleted profile takes little space. Before it deletes five profiles or more the
app asks.

A task of [AI automation](#ai-automation) that works or waits in a deleted profile ends and says *The profile was
deleted*, the question before names it. A restored profile does not start it again: open its run and press **Go on**.

Deleted logins and passkeys of the page [Logins](#logins) lie there too.

When another profile has the name or the port of the proxy by then, the restored one gets the next free one, and the
notice says so.

### The first tab

A window without saved tabs opens with the page of its profile. The first line says that the profile is ready
to use, or what is wrong and what to do: a proxy that does not work, another IP or country than last time, an
IP of a data center, a time zone that does not fit the IP. Below it is what sites see: the place, the IP, the
local time, the language and the device. Beside it are the proxy, the saved cookies, the last start and your
notes about the profile.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-start-dark.png">
  <img alt="The first tab of a profile: it is ready to use, sites see New York, its local time and a Windows desktop, the proxy works, 48 cookies are saved" src="screenshots/gui-start-light.png">
</picture>
</p>

The app draws it in the blank tab, writes nothing of it to the disk and loads nothing from the network. Sites
and usual extensions cannot read it. An extension with the `debugger` permission can, as it reads any tab. Two
links open browserleaks.com, where a site tells what it sees.
**Settings → Behaviour → New window** opens the new tab page or your own pages instead.

### Files that you download

A file of a site goes into your downloads folder under its own name, as in any Chrome, and stays there when you close the
profile. **Settings → Downloads** of the browser picks another folder for one profile. What is still on its way when
the profile closes is dropped.

While a [script](#connect-a-script) of Playwright or Puppeteer is connected, it can send the files of the profile to a
folder of its own. Once it has left, they land in your downloads folder again.

### Check a profile

**Check profile…** in the menu of a profile or on its page opens a copy of the profile without a
window and reads what a page sees: the device, the time zone, the languages, WebRTC and the exit IP. A problem
has a link to the setting that fixes it. Below the problems it names what is good to know, such as a missing
proxy or a second profile with the same device.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-check-dark.png">
  <img alt="The check of a profile: a time zone that is not the one of the proxy, an extension that a page can notice and a second profile with the same device" src="screenshots/gui-check-light.png">
</picture>
</p>

The copy opens no site and has no cookies, logins or extensions of the Chrome Web Store. An open profile keeps
running, and the check then leaves its proxy alone. The check says when the exit IP is from a data center: sites
block such an IP or ask for a captcha more often. How else a site rates the IP and what you do there, it cannot
tell.

### History of a profile

When a site suddenly asks to confirm a login, **History of starts…** under **More** in the menu of the
profile says what changed for it:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-history-dark.png">
  <img alt="The history of a profile: today it went out in Warsaw instead of New York, three days ago it got another device after a reset" src="screenshots/gui-history-light.png">
</picture>
</p>

Every start is in it, also from a script, the terminal or the API, with its exit IP, device, browser and
extensions. `before: PL Warsaw` under one of them is what sites saw at the start before. Resets, warm-ups,
imported cookies and browsing history, and another IP of an open browser have lines of their own.

The app keeps up to 200 events of the last 90 days in `history.jsonl` in the folder of the profile, without the
names of sites, the logins of proxies and your own IP. A reset leaves the history, a copy of the profile starts a
new one. Another IP of an open browser gets into it after **New IP** and with **Keep one IP**, otherwise the next
start shows it. Starts before version 3.0.2 are missing.

### Move cookies

**Cookies…** in the menu of a profile takes logins out of it, or brings them in from another browser:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-cookies-dark.png">
  <img alt="Cookies of another browser before the import: how many of which sites, two left out, and a switch that deletes the old ones" src="screenshots/gui-cookies-light.png">
</picture>
</p>

- **Export** copies or saves the cookies of all sites or of one: JSON for Cookie-Editor, EditThisCookie and
  most other browsers, `storage_state` of Playwright, or `cookies.txt` for curl and yt-dlp. Cookies are logins:
  whoever has the file is in your accounts. Delete it after use.
- **Import** takes the same formats and sees by itself which one it is. Paste the text, or drop a file on the
  window. Before anything changes it says how many cookies of which sites there are, which ones no browser takes,
  and which sites the profile has cookies of already.
- A closed profile stays closed. Its own browser reads and writes the cookies in a copy, without a window and
  without a request to the network. An open one takes them at once: reload its tabs.

Sites see a moved login from another device and IP and can ask to confirm it. A proxy in the old country helps.
Some logins do not move with cookies: a site can keep them in localStorage, or tie them to the browser where you
logged in. The export names the tied ones.

### Import browsing history

**Import browsing history…** under **More** in the menu of a closed profile brings in the pages that another browser
remembers:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-visits-dark.png">
  <img alt="The browsing history of another browser before the import: how many visits of which sites" src="screenshots/gui-visits-light.png">
</picture>
</p>

- Pick a browser of this computer: Google Chrome, Edge, Brave, Opera, Vivaldi, Yandex Browser, Chromium or
  Firefox. It can stay open.
- Or drop a file on the window: `History` from the folder that `chrome://version` calls Profile Path,
  `places.sqlite` of Firefox, or the export of Google Takeout or Safari. Close Firefox before you take its file:
  an open one keeps the last pages in another file.
- Before anything changes the window says how many visits of which sites there are. Visits older than 90 days are
  left out, the browser keeps nothing older. The same file again adds nothing.

`chrome://history` then lists the pages with their old dates, and the address bar suggests those that you typed,
opened often or in the last days. Sites cannot read any of it, so a profile does not look older to them. They know
you by your cookies: [move those](#move-cookies) too.

### Warm up a profile

A new profile has no cookies and no history. **Warm up…** in its menu gives it both while you do something else: the
browser searches Google for everyday things, opens what it finds and reads it, visits sites that people in its country
read, and watches something on YouTube. Then it closes, and the cookies and the history stay in the profile.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-warm-up-dark.png">
  <img alt="The window Warm up Shop FR: the country with its sites, the time with the traffic, YouTube and the window of the browser" src="screenshots/gui-warm-up-light.png">
</picture>
</p>

- **Time** is 10 minutes, you can type up to 120. 10 minutes load about 250 MB, or 130 MB without videos. The window
  shows the number for your choice: look at it when you pay for the traffic of your proxy.
- **Videos** turns YouTube off. **Window** lets you watch the browser, and you can minimize it while it works. It is off
  on ABS and on Linux, as sites cannot notice there that a window is missing.
- **Your own searches and sites** take one line each, and each needs about a minute. They come first, in between the
  profile does things of its own.

Every profile has habits: what it searches for and which sites it comes back to. They fit the country of its IP and the
language of its browser. The next warm-up keeps them, **New fingerprint…** gives it other ones. The browser moves the
mouse, types and scrolls like a person, stays longer on a long text, accepts cookies where a site asks, skips the ads of
YouTube and plays without sound.

It signs in nowhere, buys nothing, likes and comments on nothing, clicks no ads, downloads no files and solves no
captchas. Of the search results it leaves out social networks: they show a guest nothing but their login.

The row of the profile says how far it is, such as `4 of 10 min: chefkoch.de` under **Warming up**. A click on it opens
the journal with every search, site and video:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-warm-up-journal-dark.png">
  <img alt="The journal of a warm-up that has ended: what the profile searched for, which sites it read and what it watched" src="screenshots/gui-warm-up-journal-light.png">
</picture>
</p>

The journal stays until you close the app. **History of starts…** keeps the numbers without the names, such as
`Warmed up: 4 searches, 6 sites, 2 videos, 38 new cookies`.

| The app says | What to do |
| --- | --- |
| `Skipped google.com: asks for a captcha` | Nothing. The browser goes on with Bing or DuckDuckGo and leaves Google alone for 6 hours. When it happens each time, see in **Check profile…** whether the IP is from a data center |
| `Skipped shop.example: does not answer` or `does not let the browser in` | Nothing, the browser goes on with another site. Four places in a row that do not open end the warm-up |
| `Skipped shop.example: no time left` | Give it more minutes, or fewer lines of your own |
| `Not warmed up`, `The proxy does not answer` | Check the proxy or pick another one, then warm up again |
| `Shop 1 is open` | Press **Stop the browser** there: a warm-up opens the browser itself |

- **You need the profile now?** Press **Stop**, then **Start**. A script or an AI task that opens the profile ends the
  warm-up by itself. What the profile has got until then stays, and so do its saved tabs.
- **Many profiles:** select them and take **More → Warm up…**. **At once** is how many browsers work together, 3 unless
  you change it, the others wait for their turn. You can open one that waits: its warm-up is left out unless you close
  the browser before its turn. A line above the table counts them and has **Stop all**. Behind one IP all profiles
  together make at most 30 searches an hour, then they go on with sites and videos.
- **By schedule** in the row **When** starts the warm-up by itself on the days and at the time that you choose, up to 20
  minutes later. Monday, Wednesday and Friday are ticked at first, and the window shows the traffic of a whole week.
  The menu of the profile names the next time beside **Warm up…**, and **⋮ → Planned warm-ups…** has all of them, each
  with a switch. The app has to be open then. When it was not, a line above the table offers **Start now** and **Skip**.
- **A profile that is signed in to Google** leaves the searches and videos in the history of that account. The window
  says so before the start.
- After you make or copy a profile the app offers a warm-up, until you have started the first one. **Quit** names the
  profiles that still warm up before it stops them.

A warm-up does not repair a bad proxy: sites judge the IP address too.

A script does the same over [the local API](api.md#warm-up-a-profile), with [Python](library.md#warm-up-profiles) or in
[the command line](#command-line).

### Extensions

The page **Extensions** has each extension once, and every profile keeps its own data in it, such as a wallet or a
login. **Add extension** opens the Chrome Web Store in a window of its own: press **Add to Chrome** there, and the
app takes the extension. It takes a link of the store, a `.zip`, a `.crx` or a folder with a `manifest.json` too, and
a file can be dropped on the page. The same dialog has known ones, such as uBlock Origin Lite or MetaMask, each with
**Add** beside it. Before it adds one, it shows what the extension can do and asks where to load it.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-extensions-dark.png">
  <img alt="The page Extensions: three extensions, what each one can do and where it loads, in the profiles with a tag, in every profile or in one" src="screenshots/gui-extensions-light.png">
</picture>
</p>

The button of an extension says where it loads: in every profile, in those with a tag, in those that you choose or
in none. Later profiles with the tag load it too. **Extensions** on the page of a profile turns
each one on or off for this profile alone.

**Updates.** The app asks the Chrome Web Store once a day, over your own IP and not through your proxies, and puts a new
version in when no open profile uses the extension. It checks the signature and the id. A version that wants new rights
waits for your answer, and so does one that sites can see in several profiles when they could not see the old one. When
a browser does not open a new version, the old one comes back at the same start. The data of the extension stays. The
menu of an extension stops its updates, and the switch *Check for updates and download new builds of ABS* in **Settings
→ Behaviour** stops all of them. An extension from a file or added before 6.0 does not update by itself: the page says
when the store has a newer version, and its menu turns updates on.

- A folder that you put into `extensions` of the data folder loads in every profile, as before.
- An extension keeps its id. A `.crx` has the id of the Chrome Web Store, one from a `.zip` gets an id of its own. Add
  a newer file and choose **Replace**: the id and the data stay.
- A `.crx` whose signature does not match its files is refused. A `.zip` and a folder have no signature, so the
  window warns before one replaces an extension.
- ABS loads old extensions with Manifest V2 too, Google Chrome and Chromium only those with V3.
- Many extensions have files that any site can ask for, so a site can find out that they are installed. An extension
  that few people have links the profiles that load it. The window says so before such an extension goes into
  several profiles: load it only where you need it.
- Right after an update a menu that an extension adds to the right click can be missing until the next start.
- In Google Chrome and Chromium an extension with the `proxy` permission can switch the proxy off, and one
  with `privacy` can open WebRTC past it: both show your real IP. Calls and other WebRTC in the own pages of any
  extension go past the proxy too, as Chrome limits only sites. The app warns about all three. ABS lets an
  extension do none of this.

### Profiles with the same device

On one IP Fingerprint Pro usually takes macOS or Windows profiles with the same number of cores for one visitor, see
[Links between profiles](abs.md#links-between-profiles). New profiles take a device that no other profile shows,
on Windows first of all another number of cores than the profiles on the same IP have. Older ones can share one:
on a Mac, macOS profiles from before 3.0.0 all show your real Mac, and on Windows the profiles with **This PC** all
show your PC. **Same device** above the list shows the profiles with one device, while this computer has other devices to
give. Under the device of each stands whose device it is, such as `Same as Shop FR`.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-alike-dark.png">
  <img alt="The filter Same device and the question which profiles get a new device: the oldest one of each device and those with browser data are not picked" src="screenshots/gui-alike-light.png">
</picture>
</p>

**New devices…** changes the profiles you pick, cookies stay. Sites see a login from a new computer and can ask to
confirm it: profiles with browser data are not picked, keep the device of an account that works. **Undo** puts
the old devices back. Later **Bring it back** in **New fingerprint…** of a profile does the same. Google Chrome and
Chromium always show this computer.

### Start without a window

On ABS, and on Linux in Google Chrome and Chromium too, a profile can run without a window: **Start without a
window** in its menu, or under **More** for all selected ones. **Stop** closes it as usual, a restart keeps it
without a window.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-headless-dark.png">
  <img alt="Two profiles that run without a window and the menu of a third one" src="screenshots/gui-headless-light.png">
</picture>
</p>

A profile of ABS shows sites one screen with a window and without. For a profile that shows another Mac the first
start chooses it: the screen of this computer in a window, the screen of that Mac without one. **New
fingerprint…** and **Reset browser data…** let the next start choose again. A window with the screen of that Mac
is never larger than it, only full screen fills your monitor. Google Chrome and Chromium get a screen of their
own without a window, use one way for one account there. On macOS and Windows sites can [notice](library.md#google-chrome-and-chromium-without-a-window) that Google Chrome
and Chromium have no window, so there they always get one.

### Questions before a start

The app asks before a profile with browser data starts in a way that sites would see as another place
than the last time:

- with your own IP instead of a proxy;
- from another country.

It also asks before an older browser opens the data of a newer one: you went from Google Chrome 160 to ABS 159, or
took an older version. Chrome itself says nothing and can delete the cookies and logins for good. The main button does
what keeps them: it opens the profile in a browser that is new enough, or updates the one that it has.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-country-dark.png">
  <img alt="The question before a profile starts from Berlin, the last time it was in Warsaw" src="screenshots/gui-country-light.png">
</picture>
</p>

Several selected profiles get one question for each reason. If you did not change the proxy, cancel and check
it: sites can ask to log in again. The API, the command line and the library cannot ask. They refuse a profile
that has lost its proxy until you add `allow_own_ip=true`, `--allow-own-ip` or `allow_own_ip=True`, an older browser
until you add `allow_older_browser=true`, `--allow-older-browser` or `allow_older_browser=True`, and a
[warm-up](#warm-up-a-profile) until you allow the new exit. A task that starts by the clock skips such a profile and
its run says why. A profile from another program or a table that had a proxy there and has none here counts as one that
has lost it. A profile that never had a proxy opens as it always did.

### Never your own IP

**Settings → Behaviour → Never open a profile with my own IP** keeps every profile without a proxy closed: in the
window, in AI automation, in the warm-up, for the API, the command line and the library. No parameter of a script gets
around it. One profile can be an exception: **Can use my own IP** below its proxy, only the window has that switch.

### Connect a script

**Connect a script…** under **More** in the menu of a profile shows its CDP address and the code that opens it from
Playwright, Puppeteer or curl. More in [the local API](api.md).

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-connect-dark.png">
  <img alt="The CDP address of a profile, and the code for Playwright that starts it, opens a page and closes it" src="screenshots/gui-connect-light.png">
</picture>
</p>

## Logins

The page **Logins** keeps the accounts of all profiles: site, login, password, 2FA key, backup codes and passkeys. One
press copies any of them, and the 2FA code is there with the seconds that it lives. The key beside the name of a
profile, under the pointer, copies its code at once, and so does **Copy the 2FA code** in its menu.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-logins-dark.png">
  <img alt="The page Logins: accounts of several profiles with their 2FA codes, each with the button Sign in" src="screenshots/gui-logins-light.png">
</picture>
</p>

- **Add login** takes the site and the login, the rest is up to you. The 2FA key comes from its QR code: from a picture,
  from the clipboard or from the open page of a profile, or as the letters beside it, such as `JBSW Y3DP EHPK 3PXP`.
- **Import…** takes pasted lines, a table, the password file of Chrome, Firefox, Bitwarden, 1Password, KeePass or
  AdsPower, and the QR codes that Google Authenticator shows for a move. Before anything changes it says what is new and
  what replaces a login that is here. Lines like `login:password` get one question about their site, and a table with
  other columns asks what is in them.
- Every profile can use a login unless you name profiles or tags in it. The card says where it was used. A site can tie
  two profiles together when both sign in to one account: the app says so once.
- The codes depend on the clock of the computer, the page warns when it is wrong.

### Sign in

**Sign in** opens the site in a profile and types the login, the password and the 2FA code by the hand of that profile.
It types only at the address of this login, over `https`, and each of them once: a refused password does not go in a second
time, the app says what the site still asks for. When the page changes or another site opens meanwhile, the rest is not
typed, and the app says why. A captcha, a code from a mail or an SMS and the last yes stay with you.

### Passkeys

Create a passkey on a site as usual: the app shows a window with the site and the account, and nothing happens until you
press the button. The passkey then signs you in from every profile that may use the login. **Use a phone or a security
key** in that window gives the site the usual window of the browser, on a Mac only for a security key.

The next ABS, 160, will have it on. In ABS 159 and other browsers sites can notice that the browser keeps passkeys in its
own way, so it is off there, and the switch at the end of the page Logins turns it on. A passkey of the app says what it
is: made by software, without the name of another maker. A site that wants only keys of hardware refuses it.

### Passwords that you save in ABS

Press **Save** when ABS offers to save a password: the login appears on the page Logins at once, only for the profile where
you have saved it. A new password of the same login replaces the old one there, a password that you delete in the browser
stays. Sites do not notice any of this. The switch at the end of the page Logins turns it off. The next ABS, 160, does all this, ABS 159 does not.
One-time profiles, Google Chrome and Chromium keep their passwords to themselves, **Import…** takes the file that their
password manager exports.

### Where the logins are

They are encrypted in the folder `logins` of the data folder. The key is in the Keychain of macOS, in the data protection of
Windows or in the keyring of the Linux desktop. Without a keyring, as on a server, the key lies in a file beside them, and
the page says so.

- **Set a recovery password.** Without it the logins open only on this computer: a copy of the data folder does not open on
  another one, or after the system is installed again. Type the password there once.
- In Docker and on a server the variable `ANTIDETECT_LOGINS_PASSWORD` sets and gives this password, and no key lies beside
  the logins then.
- A deleted login or passkey waits in the [trash](#deleted-profiles) for 30 days, encrypted as before. No site and no AI
  task gets it there. **Delete forever** takes it out of the copies too.
- The app keeps a copy of the last 14 days on which something changed. **⋮ → Bring back a copy…** says when each was made
  and how many logins it has. What is here now becomes a copy first, and logins that you have added later stay.
- No log, no answer of the API and no copy in `backups/` has any of it. **Clone** and **Reset browser data…** leave the
  logins alone.

Whoever has your computer unlocked, or the exported file with its password, gets into the accounts. Keep the backup codes
of important ones somewhere else too.

## AI automation

**AI automation** in the menu on the left does a task that you write in plain words. An AI sees the page and its
screenshot, says what to click and type, and the app does it in the browser of the profile with human input. No
script to record or to repair: when a site changes, the AI looks again. The number beside **AI automation** says how many
runs work now. When some of them need you, it is orange and counts only those.

### Connect an AI

**Settings → AI → Connect an AI…** Connect as many as you like, each task picks its own AI and model. Once one is there,
**Change** in the row **AI** opens the list with this button.

| Provider | What you need |
| --- | --- |
| **OpenRouter** | A key. The list shows only models that see pictures, with their prices, the recommended first |
| **Venice** | A key. The list says which models are private |
| **This computer** | Ollama or LM Studio with a model that sees pictures. The app finds them on their usual ports, or type the address. Nothing leaves the computer. In Docker the address is `http://host.docker.internal:11434/v1`, on Linux add `--add-host=host.docker.internal:host-gateway` to `docker run` |
| **Other** | The address and the key of any provider with the chat API of OpenAI. A server in your own network, such as `http://192.168.1.10:11434/v1`, needs no key |

The app asks the AI from the IP of this computer, not through the proxy of a profile: the provider sees one address for
all your profiles.

**Check** sends one small request: it says whether the model works, sees pictures, and how long it takes. We tested
tasks with models of OpenRouter. The others get the same requests, but no task of ours has run on them yet: tell us
when one does not work.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-connect-dark.png">
  <img alt="Connect an AI: Venice, OpenRouter, this computer or another provider, the key and the model" src="screenshots/gui-ai-connect-light.png">
</picture>
</p>

**Ask me after** is the money for one run, $0.5 at first. A run that costs more stops and asks whether to go on. The
tasks of our tests cost $0.001 to $0.01 a run with small models.

**Limit** in the row **AI, window** of a task is the money for a whole start with all its runs, without a number there is
none. Once it is spent, no new run begins: the page says how many wait, with **Allow $2.00 more** and **Stop them**. The
runs that work already go on to their end, and a start by the schedule has the same limit.

### Write a task

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-task-dark.png">
  <img alt="A task with the value {city} in its text, and the four profiles that do it" src="screenshots/gui-ai-task-light.png">
</picture>
</p>

Without tasks the page asks what the AI shall do for you: say it in your words or take an example, then **Next**. Say
what to do and what to write down. A word in {braces} is a value, and the form marks it in the text. Most values have a
row of their own, where you choose where they come from:

- **you type it**, for each run in a [table](#values-for-many-runs) or in one field for a single run;
- **a list**, one line for each run. A line that a run takes leaves the list, so no email is used twice. A list can hold
  `email:password`, and each value takes its part of the line. **Put back into the list** in the run returns it. The run
  keeps the whole line, a password and a 2FA key too, until you delete the run: the list no longer has it. **Paste
  lines** puts more lines into the list in the form itself, **New list…** makes another one. **Lists** says under each list
  which tasks take from it and how much. A task whose list you have deleted takes no other one in its place;
- **the AI makes it up** from your words, such as *a random home address in London*, another one for each run;
- **a password**, a new one for each run. You set the shortest and the longest length and the symbols that it may have;
- **a phone number from 5sim**, and **the code** that the site sends to it, see [codes by SMS](#codes-by-sms);
- **a login of the page [Logins](#logins)**: its login, password or 2FA code. The task gets only the accounts that you
  choose, or the one that each profile has used;
- **the AI finds it** in the run: `{price}` in “Write down {price}” needs no value, the form chooses this by itself. The
  AI gets the word without the braces. Such names stand together in the row **The AI finds**. Press a name to take it
  from another place when the words mean something else;
- **a 2FA code** of an authenticator app: its key comes from a login of that page, or from a part of a line of a list. The code is made at the moment of typing. When it has only a few seconds left, the run waits for the
  next one.

The AI only names a value, the app types it and then looks at the field. A word or a phone number that has lost a letter
or a digit is typed once more. When the field still holds something else, the AI hears of it and tries another form. A
value that the AI has copied by hand with a slip is not typed at all.

**Profiles → Mine** runs the task once in each profile that you pick. **New ones** makes them for the task: how many,
the browser, the system that sites see and a proxy. A range of ports or a login with a session id gives each its own IP.
The name can have values of the task: `Shop {email}` becomes *Shop ann@mail.example* as soon as the run has its email.
Passwords and codes stay out of it.

The row **AI, window** says in one line which model works, how many runs at once and what happens to the window.
**Change** opens its fields.

**At once** is how many run at the same time, for all tasks together. A run that waits for you gives its place to the
next one, until 20 browsers wait. A profile does one task at a time: the run of another task in it waits and says for
which one.

**Work without a window** hides the browsers. Where sites can notice it, the form names the profiles: start them with a
window. With a window you choose what stays open after the run, for example only the ones without success, 20 of them at
most. A window that was open before the run, or has a tab of yours, stays open in any case.

The card on the right says before the start which profile gets what, and about how much money and time the start takes.
The numbers come from the earlier runs of the task with the same model: a task that has never run has none yet, and an
AI that does not tell its prices has **Price unknown**.

**Try one first** starts the first run alone. When it has ended, its page has the button for the others with the money
and the time that they need, such as *Start the other 29: about $0.03, 4 min*.

**Tasks** is a table of all tasks, also of those that you have not started yet: the last page, how the last start went
and why it failed, when the next one begins and what it has cost. Each line has one button, the one that fits now:
**Answer**, **Watch** or **Start**. The rest is under **⋮** in the line: edit it, turn its schedule off, earlier starts,
results, share, delete. Tasks that need you stand first, then those at work and those with failures. Above the table are
the runs that wait for you, the next start and the money of 30 days. A list of more than twelve tasks also has the words
**Needs you**, **Working**, **With failures** and **On a schedule**.

### Values for many runs

A task with several runs shows a table under the profiles: a line for each run, a column for each value that you type.
Copy cells in Excel or Google Sheets and paste them into a cell of the table: they fill it down and to the right.
**open a CSV…** takes a whole file.

| profile | email | city |
| --- | --- | --- |
| Shop DE | ann@mail.example | Berlin |
| Shop PL | bob@mail.example | Warsaw |

- A first line with the names of the values finds the columns by them, in any order.
- A column `profile` picks the profiles by their names. With **New ones** the task makes as many as there are lines,
  up to 500.
- A run does not start with an empty cell, and the table marks such cells. The app names the columns and the profiles
  that it has not found, and **Undo** brings the values back.
- The app does not guess the letters of a file from another computer: it asks you to save it as “CSV UTF-8”.

### Start by a schedule

The switch in the row **Schedule** of the form starts a task by a schedule, **Change** opens its days and times:

- **Every N minutes** and **Every N hours**, on the days that you tick, all day or only within some hours, such as
  `09:00–21:00`. Hours over midnight belong to the day on which they begin: `22:00–06:00` on Friday ends on Saturday
  morning;
- **Every day** and **On chosen days**, at one time or at several, such as `09:00, 18:30`.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-schedule-dark.png">
  <img alt="A task that starts every 45 minutes from Monday to Friday between 09:00 and 21:00, each time up to 10 minutes later. Its next start is today at 16:21" src="screenshots/gui-ai-schedule-light.png">
</picture>
</p>

The switch beside *Every day at 09:00* above the runs turns the schedule off and on with one press. The days and times
stay.

*Up to 20 min later* adds a random delay to each start, so it does not come at the same minute every time. The list of
the tasks shows the next start.

- The app has to be open, and the computer awake. While a task or a warm-up works, the app does not let the computer fall
  asleep by itself. Between the starts, and with the laptop closed, it sleeps as always.
- When it was asleep or the app was closed, a task with times of the day waits for you: the page says which one has missed
  its time, with **Start now**. A task with an interval starts once, as soon as the app is open again.
- **New ones** makes new profiles at every start. A task that has to go on in the same account needs **Mine**.
- A start is left out while the runs of the one before still work or wait for your answer. A task with an interval tries
  again at its next time.
- A deleted profile is left out, the others start as before, and once you restore it, it starts again too. A task without
  any profile left says so on the page.
- When a list has run out of lines or a proxy is gone, the page says why the task did not start. The table of tasks, the
  page and the form say it before too: *would not start*, *It could not start now*.

### Start from a script

**⋮ → Start from a script…** of a task shows the code that starts it, for Python and curl. A script can also give a task
of its own, wait for the result and answer the questions: [Python library](library.md#ai-tasks),
[API](api.md#let-an-ai-do-a-task). The app has to be open, and such runs show up in it as all others do. A script never
changes the profiles, the values and the schedule of a task that you have made.

### Watch and answer

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-run-dark.png">
  <img alt="A run at work in Madrid: the page of the shop live, the button Take control, and the steps of the AI with what it saw, clicked and typed" src="screenshots/gui-ai-run-light.png">
</picture>
</p>

The page of a run shows its browser **live**: the tabs, the address and the page, as the AI works in them. The pointer
shows where its mouse is and a ring shows each click. The arrows in the corner of the page make it as large as the window.
Below are the values of the task and what the AI has found so far. The app takes these pictures only while you look at
them, and the page does not notice it.

**Steps** go from the last one down, with the time of the run, what the AI did and what it saw. Click a step and its
screenshot takes the place of the live page, the arrow keys go to the next one. **Details** has the values, the exit IP,
the model, the cost and **The whole talk with the AI**. All screenshots and files are in **⋮ → Files and pictures…**

The AI asks you for a code from a letter, a captcha, a choice that costs money, and before a payment, unless the task
itself says to pay. Type the answer beside the page, Enter sends it. After the end the same field takes what to do next,
in the same browser if it is still open. A file that a site gives stays in the folder of the run, the downloads folder has
it too. A program that Chrome asks you about before it keeps it is no reason for the task to wait.

A task that finds a thing by its look, "my stolen bike: blue frame, flat handlebar", is decided by photos. The AI looks
closer at the photo of each ad before it writes to somebody, and the step shows this photo with what the AI saw on it.
It can still miss a mark that only a small photo shows, and a photo with several bikes can mislead it.

Away from the computer? **Settings → Messages about AI tasks** takes the address of an incoming webhook: Slack, Discord,
n8n or your own server. The app writes there when a task ends, fails, does not start by its schedule or waits for you.
It sends the names of the profile and of the task and the state, never the question, the results, the sites or the
pictures. A task without a name is "AI task" there: its text can have passwords. **Check** sends a message at once. The
messages go from your computer with your own IP, not through the proxy of the profile. Slack and Discord get a line of
text, any other address gets JSON:

```json
{
  "event": "ended",
  "task": "Check prices",
  "profiles": [{"name": "Berlin", "state": "success"}],
  "text": "Berlin, Check prices: Success"
}
```

`event` is `question`, `paused` (the AI needs a key or money, or the start has cost as much as you allow), `not_started`, `ended` or `check`. `state` is
`success`, `failed`, `unclear`, `stopped`, `asking`, `waiting` or `working`. An address that is busy or silent gets two
more tries. One that answers with a redirect gets nothing: write the address that it leads to. Keep the address to
yourself: whoever has it can write to your chat. The file for another computer does not have it.

The orange line on a screenshot is the way of the mouse, a ring is a click, and the arrow is where the mouse stands. In
the window of a profile an orange dot moves with the mouse of the AI. Sites do not see it.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-screenshots-dark.png">
  <img alt="The screenshots of one run with the way of the mouse and what the AI saw on each page" src="screenshots/gui-ai-screenshots-light.png">
</picture>
</p>

A run asks before it starts when the proxy comes out in another country than the last time or the profile has lost its
proxy. A proxy that does not answer ends the run at once, without a question to the AI.

A click on a task opens its page with the last start. At the top are the outcomes so far, the time that is left, the
money and the next start with the switch of the schedule. Below are the pages of the runs that work, live. A run that
waits for you comes first with its question, and you answer right there. When others ask the same, **Send your answer
there too** answers them all.

The table below has a line for each run: the profile, the values that differ between the runs, the outcome and a column
for each thing that the run has found. In place of what it has not found stands the step or the reason. The runs that
need you stand first, then those at work and the failed ones. The button of a line is what it needs: **Answer**, **Try
again** or **Is it right?** for an unclear one. A click on the line opens the run.

After the end the reasons that several runs share stand above the table, each with **Try 3 again**, and a proxy that
does not work has **Change proxy…**, then **Try again**. **30 starts** beside the time opens any start before the last one.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-board-dark.png">
  <img alt="Six runs of one task. New York asks which colour to take, as lavender is sold out, with a field for the answer. Madrid still works, the other four are a success with their prices" src="screenshots/gui-ai-board-light.png">
</picture>
</p>

You need not watch. The title of the tab counts what waits for you, such as *(2) ABS*, and so does the menu. After a
start the app offers messages: a run asks something, its AI needs money or another key, a start has ended or did not
happen at its time. A click on a message of the browser opens the run. The app window on macOS and Linux shows messages
of the system. When you open the app of another computer by plain `http`, the browser shows no messages of it, the
title still counts.

The page of profiles marks the ones where the AI works, and **Stop** there asks first. When the app was closed in the
middle of runs, it offers to go on with them once it is open again.

An AI can stop to answer: its money is spent, it does not take the key any more, it has a limit or the connection is
gone. Its runs then stand where they are with their pages open, and a line above the tasks says why and how many wait:

- **Go on** asks the AI again once you have added the money, **Change the key…** takes another key;
- after a limit or a lost connection the app tries again by itself, the line shows when, and **Try now** does not wait;
- **Choose another AI…** lets these runs go on with another one. The task keeps its own AI, unless you turn on *Also for
  the next starts of the task*.

When the AI says that it is done, a second question checks the last page against the task: **Success**, **Failed** or
**Unclear**, with the reason. When the AI is not sure, **It is right** and **It failed** beside the reason let you
decide. It can be wrong: **⋮ → Mark as…** sets another outcome, and yours stays.
On 24 December 2026 we ran 22 test tasks twice each, and all 44 runs ended right. Earlier runs of the same tasks got 40
and 43.

**Try again** starts a run that did not succeed once more, in the same profile and with the same values. Correct a wrong
password or another value right there, those that you have typed into the task change in the task too. The run keeps its
line of a list and its number of 5sim: it takes no second line, and it rents another number only when the first one got
no message and you say yes. An **Unclear** run may have sent its form already, so the app says it first. The new try
takes the place of the earlier one, and a line above it leads to the tries before.

**Try 3 failed again** does the same for all failed runs of a start. The unclear ones wait in **⋮ → Try 2 unclear
again…**. When a task makes new profiles, **In new profiles…** opens the form with only these runs.

After a success **Try again** on the page of a run begins it anew, **Start 12 runs** on the page of its task starts all
of them. **Edit task** opens the task. **Run in them again** there takes the profiles that the runs have made, in place
of new ones.

### Take control

A login that only you can do, a captcha, a wrong turn of the AI: press **Take control** on the page of the run and use its
browser right there, in the live picture. It works without a window, in Docker and from another computer too.

- **You see and do what the page needs**: click, double-click, drag, scroll, type, paste and copy, go back, open an
  address, change the tab. Lists, questions of the site and the choice of a file open over the picture.
- **Sites see the usual mouse and typing of this profile.** The app does not send your own movements: the hand of the
  profile goes to the place that you click, so a press in a new place comes about a second later. It types at its own pace.
- **The AI waits and sees nothing.** It gets no screenshots and no questions, the time of the run stands still, and what
  you type is in no step and no log. Only an answer that the model has already begun can still add its price. Write beside
  the page what the AI should know, such as *I signed in, go on with the price*, and press **Give back to the AI**. It then
  reads the page as you left it, so close what it should not see.
- **The hand finishes what you have typed.** It types slower than you: after **Give back to the AI** it first types the
  rest, the window says *Finishing your typing…* and takes no new keys. **Stop the run** in the menu **⋮** ends it at once.
- **One person drives.** Another window of the app sees *Another window drives*. When you close the tab or the connection
  is lost, the app types the rest for up to a minute, lets go of the mouse and the keys, and the AI waits until somebody
  presses **Give back to the AI**. The steps of the run say if all of the typing was done.

Without a task it is the same: open the page of a running profile, or the card of one without a window on
the [wall](#wall-of-running-profiles), press **Take control** in the live screen, and **Done** at the end.

What does not work in the picture: questions of the browser itself, such as *shop.example wants to know your location*,
a right click in a profile with a window, and its tabs. Use **⋮ → Show the window** for them.

### Compare the results

**Results** holds the runs that have ended and says of each what it has found or why it did not succeed. Runs that still
work are on the page of their task. Pick one task, and its table has a column for each thing that its text asks to write
down and for the values that differ from run to run. Prices and other numbers of one unit stand and sort as numbers. The
words above the table pick the outcomes, and at their right is how often the shown runs were started and what the AI has
cost. **Values**, **Cost** and **Time** are hidden at first: right-click the titles of the columns to show them.
Passwords are dots in the app, a button beside them in the run shows or copies one.

The outcome is a button: press **Unclear** in a line to mark the run as a success or as failed. Select several runs, and
the bar at the bottom marks, exports, tries again or deletes them together.

A form can ask for what your task does not say, a favourite flavour or a size. **Remark** then names the answers that
the AI has typed by itself, and the run lists them in **Filled in by the AI itself**. *Maybe your words in another form*
stands under a text that can be a translation or a date of your task. What the AI picks from a list of the page is not
there.

**Export 12…** writes the runs that you see, **Export…** in the bar at the bottom only those that you have selected. The
page of a task has it above its runs. When a profile has done the task several times, the file has only its last run:
switch **Only the last run of each profile** off for all of them, it is off by itself for a task with a schedule. Each
run has its outcome and the reason. Press the fields that you need, the number on a field is its place, **More fields**
has the rest, such as the IP, the cost and the last page. CSV and Excel are for tables, JSON is for scripts, and
**Lines** gives a line for each run, such as `ann@mail.example:Kq7-secret`. **Copy** takes the same text without a file.
The task remembers the fields and the format. Passwords in the file are in plain text.

Runs stay with their screenshots until you delete them, most take less than 1 MB, a long one up to 8 MB. Select the ones
that you do not need and press **Delete…**, the question says how much space they take.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-export-dark.png">
  <img alt="Export of two selected runs: the fields profile, city, price, delivery cost, delivery day, outcome and reason with their places, the formats CSV, Excel, JSON and Lines, and the first lines of the file" src="screenshots/gui-ai-export-light.png">
</picture>
</p>

### What it learns

After a success the app remembers the way. The next run of the task follows it without the AI as long as the
pages are the same, which is faster and cheaper, and asks the AI where they are not. It forgets the way when one of
its steps no longer works, when you change the rules for all tasks or the notes of the AI, or after three failures in a
row. The AI writes short notes about the task and about each site. **Experience** shows the notes of sites, and you can
correct or delete them. **Rules for all tasks** there go into every task, such as *Never subscribe to newsletters*.

Five pairs of a first run and its repeat on our test site, 24 December 2026: on average the first took 9.4 questions to
the AI and 35 seconds, the second 4 and 26.

### Share a task

**⋮ → Share…** of a task, in the list, on its page or in its form, gives the task to another person: **Copy** makes a
text for a messenger, **Download** makes a file. The other person presses **⋮ → Import a task…** beside **New task**,
pastes the text or drops the file there and has the same task with its experience: your rules for all tasks, the notes
about the task and its sites, and the steps of the last good run.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-share-dark.png">
  <img alt="A task before it goes to another person: a switch for its experience, all texts that go out and what the other person chooses" src="screenshots/gui-ai-share-light.png">
</picture>
</p>

Your keys, proxies, profiles and runs stay with you, and the window shows every text that goes out. Lists and typed
values go only with **With its values and lists**, the accounts and passwords in them too. The other person chooses the
rest, such as the profiles, a proxy or the operator at 5sim, and nothing starts before that.

Import only from a person that you trust: the AI does what the text says, with your values.

### Codes by SMS

Write the phone number and its code into the task as two values, such as *Sign up with {mobile} and type {code}*.
Choose **5sim number** for the first one: a panel opens, and the second one turns into **5sim code** by itself.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-ai-number-dark.png">
  <img alt="Phone number from 5sim: the key with the balance, then the service, the country and the operator with prices, the share of delivered messages, the stock and how many numbers the money is enough for" src="screenshots/gui-ai-number-light.png">
</picture>
</p>

You pick the service, the country and the operator, the AI has no say in it. **Delivered** is the share of numbers of
an operator that got their message, **Enough for** is how many of them your balance pays. The key of a 5sim account goes
into the panel or into **Settings → Phone numbers**.

The app rents the number when the AI types it into the site, and waits when it types the code. When no message comes,
the AI asks the site to send it again. Then the app cancels the number, 5sim returns the money, and the AI goes on with
another one. You set the highest price, both times and how many numbers a run may try. The app asks you before it pays
more, and when the operator has no numbers left. When 5sim does not answer at the end of a run, the app gives the number
back later: it tries every minute until the number expires.

A start in one profile rents by itself, a start in several profiles asks you before each number. We tested this against
a copy of the 5sim API with its real prices, not with a paid number.

### What the AI gets

- The text of the page, its screenshot, your task and the values, except the secret ones: a value with a name like
  `{password}` or `{token}` goes to the AI as its name, and the screenshot has it painted over, also where the page
  shows it in its text. Passwords that the app makes are secret under any name. Give such names to all else that is
  secret.
- **Payment cards are unsafe for now.** A card number can be typed wrong or reach the AI. Leave cards out of tasks, let
  the task stop before the payment and pay by hand.
- A 2FA key, its codes and the passwords of the page [Logins](#logins) never go to the AI, only their names. On another
  site than their own the run asks you first. A passkey is used only after your press. The codes of a key from a list
  follow the rule for passwords.
- A password is typed only on a site that your task names. On another one, also in a frame of another site, the run asks
  you first. It remembers a yes for the task and a no to the end of the run. A frame that does not say which site it is
  from needs a yes of its own, and so does a page that takes the keyboard away while a password is typed. Into an
  address a password goes only when the task has that address.
- A page on this computer or in its network, and a file that a site asks for, need your yes too when the task does not
  name them.
- The provider sees everything else on the page, such as your name or an order. For private accounts take a model on
  this computer.
- Runs stay in `ai/` of the data folder, for your user only. These files and the exports have the passwords in
  plain text. **Delete this run…** and **Delete the task…** move them with the screenshots to the [trash](#deleted-profiles),
  **Delete forever** there removes them from the disk at once. Deleting a profile does not touch them.
- The keys of the AI and of 5sim are in `settings.json` in the data folder, for your user only, and in its copies in
  `backups/`. They are in no log and no run, and in no file but the one for
  [another computer](#move-to-another-computer).

An AI makes mistakes, and a page can try to mislead it. Do not give a task more than it needs, and look at the first
runs before you start many. Follow the rules of the sites that you use it on.

## Use with your AI agent

If you already have Claude Code, Codex, Cursor or a similar program, it can work in your profiles by itself: you write
what you want there, and it opens the pages, reads them, clicks and types. No key of an AI in the app is needed.

1. Press **AI agents** on the left, then **Connect** beside your program: Claude Desktop, Claude Code, Codex,
   Cursor, OpenCode or Gemini CLI. Not there yet? **Get it** opens its page.
2. Close the program and start it again.
3. Tell it what to do: «Make a profile "Test", open google.com in it and find the weather in Berlin.»

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-agents-dark.png">
  <img alt="Programs with an AI agent on this computer: Claude Code can use the profiles, Claude Desktop, Codex, Cursor and OpenCode have the button Connect" src="screenshots/gui-agents-light.png">
</picture>
</p>

- The table of profiles shows where it works now: **Claude Code works here**.
- When it needs you, for a captcha or a code from an SMS, a line above the profiles says so. Do it in the browser and
  press **Done, go on**.
- **Disconnect** works at once, also in a program that is open.
- It can do what you can in your profiles, also where you are logged in. It does not see cookies and proxy passwords.
- Sites get files from it only out of the folder where you have started it and out of the folder in
  **Settings → For developers**, where you can add more. It opens websites and `localhost`, your router and disks only when you allow it
  there.
- What it downloads is in your downloads folder. The copy that it works with stays with the profile and is deleted with
  it.
- A page can try to mislead it, as any AI. Watch the first tasks, and keep logins that matter in a profile that it does
  not need.

Something does not work? `antidetect doctor` says what to repair. Any other program with MCP and an app on another
computer: [the local API](api.md).

## Proxies

**Add proxies** takes a list in any format. Each proxy is checked through itself: exit IP, country, city,
time zone, latency, and whether the IP belongs to a known data center. A rotation link of a mobile proxy can
follow its address in the same line.

One row is one address. The arrow opens the profiles that use it, here three with a port and an exit IP of
their own:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-proxies-dark.png">
  <img alt="The Proxies page: a proxy with a range of ports, and under it three profiles, each with its own port and exit IP" src="screenshots/gui-proxies-light.png">
</picture>
</p>

A pasted list in five formats, the last line has 50 ports:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/gui-proxies-add-dark.png">
  <img alt="A pasted list of proxies in five formats and what IPs they give to profiles" src="screenshots/gui-proxies-add-light.png">
</picture>
</p>

### Proxy formats

`http`, `https` and `socks5`, with or without a password:

```text
socks5://user:pass@host:port      http://host:port        host:port (http)
host:port:user:pass               user:pass@host:port     user:pass:host:port
host port user pass               # a row of a table, also with tabs, commas or semicolons
socks5://host:port:user:pass      socks5h://...           # comments and blank lines are skipped
host:10000-10099:user:pass        # a range of ports, one for each profile
curl -x host:port -U user:pass https://ip.example     # the command that a provider shows
Host: ... Port: ... Username: ... Password: ...       # on one line or on several
host:port:user:pass https://provider.example/rotate?key=...    # with a rotation link
```

The same field takes a [link of a VPN server](#links-of-your-own-vpn-server), such as `vless://...`.

Before a start the proxy is checked through itself. When it does not answer and its place is not known yet,
the start stops. Otherwise the browser opens with the last known place, and its row says that pages will not
load until the proxy answers. Google Chrome cannot log in to a SOCKS5 proxy, so a small local relay does it;
ABS logs in by itself.

A new profile of Google Chrome downloads about 41 MB through its proxy in its first minute, models and
components of Google. Chrome without the app does the same, ABS downloads none.

### Links of your own VPN server

Paste the link of a server where you paste a proxy. From then on it is a proxy like any other: the timezone, languages
and location follow its exit IP, **Keep one IP** and the checks work, and each profile can have a server of its own.

| Paste | What works |
|---|---|
| `vless://` | TLS and Reality, over TCP, WebSocket, gRPC, HTTPUpgrade and XHTTP |
| `vmess://`, `trojan://` | TLS, over TCP, WebSocket and gRPC |
| `ss://` | Shadowsocks, also 2022, with the plugins obfs and v2ray-plugin |
| `hysteria2://`, `hy2://` | With obfs and a pinned certificate |
| A WireGuard file | The whole text of the `.conf` file, also one of AmneziaWG. One server in a file |
| `https://sub.example/s/...` | The address of a subscription, on the Proxies page. The app loads all its servers |

- The first link needs [Mihomo](https://github.com/MetaCubeX/mihomo), a free open source program of 23 to 25 MB. The app
  offers it on the Proxies page, in the profile and in the row of one that did not start without it. It comes from the
  releases on GitHub, and the app checks its SHA-256. Or run `antidetect tunnel install`. Without such links the app never
  asks for it.
- One Mihomo runs for each server that open profiles use, about 40 MB of memory, and ends with the last of them. It
  listens only on this computer, behind a password, and gets the keys of the link in no argument and no file.
- **When the tunnel falls, sites do not open.** Nothing goes past it with your own IP, and the app starts it again.
- Your VPN app and the settings of the system stay as they are: only the profile goes through the server.
- **Update servers** on the Proxies page loads the subscriptions again. A server that moved takes its profiles along, and
  one that is gone stays while a profile uses it. The app asks the provider with the IP of this computer.
- A subscription in the format of Clash or sing-box does not work: ask the provider for the link of v2rayN or a plain one.
- The app shows the server and hides the key. The button beside the address copies the whole link.

### One proxy for many profiles

Paste the address of a provider once. How its profiles get their IPs stands in its row:

| Proxy | Exit IP of a profile |
|---|---|
| A range of ports | Its own. Every profile gets a free port |
| A login of a [known provider](#keep-one-ip), **Keep one IP** on | Its own. Every profile gets a session id |
| An address with a session id in it | The first profile keeps that IP, every other gets its own id |
| A mobile proxy with a rotation link | One for all its profiles, the link changes it |
| Any other | The one that the proxy gives. A check says when it changes with each request |

A profile keeps its port or session id after a restart, and a copy of a profile gets another one. How long the
IP behind it stays, the provider decides.

- **Use for profiles…** gives one or several proxies to many profiles: those with a tag, those without a
  proxy, or all. It names the profiles, says whether each gets its own IP, and how many lose another proxy.
- **Proxy…** on the Profiles page asks the same for the selected profiles.
- A profile whose proxy does not work has the repair in its row. **New IP** stands there where another IP helps, else
  **Fix the proxy…** with the address in the field: correct it, press Enter, and the profile starts. A click on the
  location itself takes another proxy. Under **Needs you** there is **Check again** too.
- **Create profiles…** makes one profile per selected proxy, or as many as you ask for from one proxy.
  It warns when several of the proxies lead to one exit IP. On ABS you choose their system: this
  computer, Windows, macOS, Linux, or Windows and macOS together. A Windows PC offers only Windows,
  and Linux offers no macOS: sites see there that such a profile is not what it says.

### New IP

The arrows beside the IP of a profile, or **New IP** in its menu, take another port or session id. The old exit
stays until the new one works. The app does not take an IP that another profile of the proxy has. A running
browser gets the new IP after a restart: the row names the new IP and has the button for it. On the **Proxies**
page **New IP** stands next to each profile of a proxy, and when some have failed or share an IP, **New IP for 2**
above the list takes new ones for them. For a proxy without ports, session ids and a link the app says what to add.

On a mobile proxy **New IP** opens the rotation link. That changes the IP of all its profiles, so the app names
the open ones and asks first.

### Keep one IP

Residential and mobile providers change the exit IP with each request or after some minutes, unless the
proxy login has a session id. Paste the address as the provider shows it: the app knows the provider by the
host and adds an id of its own for each profile. The switch **Keep one IP** under the proxy is on then, turn
it off for a new IP with each request. A profile from a script or a terminal needs it turned on. While the
browser runs, the app checks the exit IP and says when the provider has changed it, the pages go on with the new
one. An IP whose home connection has gone offline does not answer: wait for it or press **New IP**.

- **An address with a session id in it**, `user-session-abc123`, works with any provider. The first profile
  keeps it, the next ones get their own id in the same place. **New IP** puts a new id there.
- **A provider that the app does not know:** switch on sticky sessions in the dashboard of the provider and
  paste the address it shows. Or write the form of its login into **Session template** in the settings of
  the proxy.
- **A provider that refuses the id:** the window goes back to the login you pasted and says so. A script
  or a terminal gets the reason as the error of the start: turn the sticky session off there.

```bash
antidetect sticky shop-1 on        # also: status, off, new-ip
antidetect sticky shop-1 on --template '{user}-session-{session}'
```

In Python `sticky_session=True` does the same and `new_ip=True` takes another IP. How long an IP
stays depends on the provider and on the home connection behind it.

Some providers, such as ProxyEmpire, give a session one IPv4 but take its IPv6 from other homes. Such a profile goes
out by IPv4 only and asks for the addresses of sites through the proxy. A site that has only IPv6 does not open in it.

Known providers: 2Captcha, 711Proxy, Bright Data, Byteful, Cliproxy, DataImpulse, Decodo, Evomi,
FloppyData, Geonode, Infatica, IPFoxy, IPRoyal, Kookeey, MarsProxies, Massive, NaProxy, NetNut, Nimble,
NodeMaven, Novada, Oxylabs, PacketStream, Plain Proxies, Proxidize, Proxy-Seller, ProxyEmpire, ProxyRack,
ProxyScrape, ProxyWing, PYPROXY, Rayobyte, Shifter, SOAX, Thordata and Webshare. Most of the login
formats come from the documentation of the providers, not from tests with their accounts.

### Start over with a profile

- **Reset browser data…** deletes cookies, logins, visited pages, saved tabs and what extensions keep, such as a
  wallet. The next start has a new exit IP where the proxy has another one. Settings, proxy, tags and **History of starts…** stay. In a terminal it is `antidetect reset shop-1`, and `--keep-ip` keeps the IP.
- **New fingerprint…** draws the device of an ABS profile anew. **Also delete cookies and logins** and **Also
  take a new IP** are switches in its dialog: with the old cookies or the old IP, sites can link the two devices.
  **Change fingerprint** remembers both for the next time.
  With the cookies kept, sites see a login from a new computer and can ask to confirm it. A screen, a battery or
  another value of the device that you have set goes back to **Auto**: the dialog names it. **Bring it back** in
  the same dialog returns the fingerprint that sites saw before, with those values, until you delete the browser data.
  Before the first start it returns the one that you have set.

Both dialogs say when a profile gets no new IP: its proxy has one IP or a rotation link, the login has a session id
of your own, every port is taken, or **Keep one IP** is off.

## Move to another computer

**Settings → Another computer → Export…** writes one file under one password: the profiles with their logins, the
proxies, the AI tasks, their results and the settings. Untick what stays at home. On the other computer **Import…** takes
the file, asks for the password and shows what is inside before anything changes.

| Part | What goes along |
| --- | --- |
| Profiles with their logins | Everything from [the list below](#profiles-with-their-logins), and all accounts of the page Logins |
| Proxies | All of them, with their links and tags |
| AI tasks | With what the AI has learned in them, their lists and notes about sites |
| Results | Every run with its screenshots and files. They go only together with their tasks |
| Settings | Your AIs with their keys, the rules, the key of 5sim and the extensions of all profiles |

- The app on the other computer has to be 7.0 or newer: an older one does not open this file. Files of older versions
  open in the new app as before, also two of them together, each with its own password.
- Nothing that is there gets lost. A profile or a changed task with a name that is taken comes beside it with a number,
  such as *Shop 2*. A proxy, an account or a task that is there already does not come twice. Only the settings of the
  file replace those there. What was there before is in `backups/before-import-….json` of the data folder, and you can
  import it too.
- Open profiles stay out: the window names them, **Close them** takes them along. One-time profiles never go.
- A task with a schedule does not start there by itself, unless you turn it on before the import: else both computers
  would do it.
- When the other computer has no browser for the profiles, the app downloads it first.
- The paths of the browsers, the address for messages, the keys of AI agents, templates, common bookmarks and plans of
  the warm-up stay on the old computer.

The app asks for a password of 8 characters or more. **Whoever has the file and its password gets into your accounts.**
Nobody can open the file without the password, and nobody can restore it. Delete the file after the import. A file of a
version before 6.2 has no password and keeps yours in plain text.

### Profiles with their logins

**Export with logins…** under **Copy** in the menu of a closed profile, or under **More** for the selected ones, writes
only them into one file under a password. On the other computer **Import profiles…** under the arrow of **New profile**
takes it, also on another system: from a Mac to Windows or Linux and back. **Settings → Another computer → Import…**
takes it too.

- The file has the settings of the profile, its device, proxy, tags, note, cookies, what sites keep in the browser
  (localStorage, IndexedDB and files), extensions with their data, visited pages, bookmarks, open tabs and its accounts
  of the page [Logins](#logins). It has no caches. The window asks about the other logins. The page Logins has an export
  of the logins alone: **⋮ → Export…**
- On ABS sites see the same device there. The picture that a page draws comes from the graphics card and the fonts of
  the computer: on another system or graphics card it can differ. A profile on Google Chrome or Chromium shows the new
  computer. Then a site can notice the change and ask you to confirm the login.
- Profiles that are there already stay as they are. When the name is taken, the new profile gets a number, such as
  *Shop 2*.
- Passwords that you have saved in the browser itself stay: each computer encrypts them with a key of its own. The app
  says how many there are, and the browser exports them at `chrome://password-manager/settings`. A site that ties a
  login to the computer asks to sign in again, and the app names those that it knows of.
- An extension of the Chrome Web Store comes with its data and updates by itself there.
- The browser on the other computer has to be as new as here, or newer: data of a newer one it cannot read.

**Whoever has the file and its password gets into your accounts.** Nobody can open the file without the password, and
nobody can restore it. Delete the file after the import. Use a profile on one computer at a time: with two, sites see
one login in two places and can block it.

## Command line

```bash
antidetect                                   # GUI, same as: antidetect gui
antidetect gui --port 8188 --native          # own window, needs: antidetect[native]
antidetect abs install                       # download ABS (Apple silicon, Windows 11, Linux x64)
antidetect browsers                          # which browsers are ready
antidetect proxies add proxies.txt --tag mobile
antidetect proxies check                     # exit IP, country, timezone of every proxy
antidetect proxies update                    # load the subscriptions of VPN servers again
antidetect tunnel install                    # Mihomo, for links of your own VPN server
antidetect create shop-1 --proxy socks5://user:pass@1.2.3.4:1080 --tag shop
antidetect create shop-2 --browser abs --proxy user:pass@1.2.3.4:8080 --sticky
antidetect create shop-3 --os windows        # sites see a Windows PC, on ABS
antidetect create shop-4 --color red         # its mark in the app and the frame of its browser
antidetect sticky shop-2 new-ip              # another exit IP of a rotating proxy
antidetect reset shop-1 shop-2               # delete cookies and logins, take new exit IPs
antidetect cookies export shop-1 shop.txt --site shop.example   # .txt: cookies.txt, else JSON
antidetect cookies import shop-2 shop.txt    # --replace deletes the old ones of these sites first
antidetect profiles export shops.absprofiles shop-1 shop-2   # with their logins, asks for a password
antidetect profiles import shops.absprofiles   # on the other computer
antidetect logins import passwords.csv       # of Chrome or a password manager, --site for lines without one
antidetect logins export all.json            # every login of the page Logins, asks for a password
antidetect browsing-history import shop-2 places.sqlite   # pages of Firefox, or the file History of Chrome
antidetect warm-up shop-1 shop-2 --headless  # search, read, watch YouTube for 10 minutes
antidetect connect                           # let Claude Code, Codex, Cursor, OpenCode and Gemini CLI use the profiles
antidetect doctor                            # what to repair when they do not get through
antidetect start shop-1 --cdp                # print the CDP address of the browser, no filter
antidetect list
antidetect import dolphin --dry-run          # profiles of another antidetect browser, asks for the token
antidetect table import profiles.xlsx --dry-run   # Excel, CSV or the text file of AdsPower
antidetect table export profiles.csv         # all profiles for a spreadsheet, without passwords
antidetect delete shop-1                     # into the trash for 30 days, --forever: at once
antidetect trash                             # deleted profiles, also: trash empty
antidetect trash restore shop-1              # take it back with its cookies and logins
antidetect shortcut --remove                 # delete the shortcuts
```

`create` takes the browser that you have picked in Settings. Without a pick it takes ABS once that is downloaded, before
that Google Chrome or Chromium: run `antidetect abs install` first. An open app shows the new profile by itself.

`profiles export` and `profiles import` take the password from `ANTIDETECT_FILE_PASSWORD` where nobody can type it. It is
no option of the command: other programs could read it there.

`warm-up` prints what each profile does and ends with code 1 unless all of them are done. Its other options, such as
`--minutes 20`, `--no-videos` and `--site shop.example`, are in `antidetect warm-up --help`. For Google Chrome and
Chromium on macOS and Windows leave `--headless` out: sites can notice it.

In a checkout the same commands run as `python main.py ...`.

## Docker

```bash
docker run -d --name antidetect -p 127.0.0.1:8188:8188 --shm-size 2g \
  -v antidetect-data:/data ghcr.io/maestroofautomation/antidetect-browser-solution
```

The GUI and the API are at http://127.0.0.1:8188, profiles stay in the volume `antidetect-data`.
To update, pull the image, stop and remove the container, and run it again:

```bash
docker pull ghcr.io/maestroofautomation/antidetect-browser-solution
docker stop -t 60 antidetect && docker rm antidetect
```

An ABS that the app downloads inside the container goes away with the container, a new image has the newer one.
Mihomo, for [links of your own VPN server](#links-of-your-own-vpn-server), stays in the volume. The app offers it on the
Proxies page, a script gets it with `docker exec antidetect python -m antidetect tunnel install`.

`docker stop` closes the browsers first: they write their last cookies. One profile opens in one
container at a time, a second container on the same volume gets an error with the name of the first.
In a checkout `docker compose up --build` builds the image and keeps profiles in `./docker-data`. On Linux make this
folder first, Docker would make it for root: `mkdir docker-data && sudo chown 1000 docker-data`.

Each profile has a window on a virtual display of its own, as large as the screen that its sites see. The image
has ABS, Google Chrome and Chromium. The published image is for amd64: on arm64 build it in a checkout, without ABS.
For scripts without the window there is [a smaller image](code.md#docker) with ABS alone.

Without a GPU Google Chrome and Chromium have no WebGL. ABS has the WebGL of its device and draws it on the
processor, slower than a graphics card. A site that compares the picture or measures the speed can tell that no
graphics card drew it. New profiles take PCs with graphics inside the processor first. For many profiles on a server
choose Windows as their system: ABS has 194 such PCs for Windows and 60 for Linux.

Without a proxy the clock of the container is UTC, and sites take that for a server. The window says so: set `TZ` to the
time zone of the server's IP, such as `-e TZ=Europe/Berlin`, or give profiles a proxy.

## Good to know

- Profiles of earlier versions convert on the first start, and their files stay untouched
  ([details](../antidetect/legacy/README.md)).
- Google Chrome ignores `--load-extension` since version 137, so the app loads the `extensions` folder in other
  ways. In a profile that also has extensions from the Chrome Web Store, an unpacked one keeps its storage and
  loses its dynamic `declarativeNetRequest` rules at each start. Chromium and ABS keep both.
- Ubuntu since 23.10 and Docker do not let ABS and Chromium make their sandbox, and the profile does not start. On
  Ubuntu allow it for ABS [with one file](abs.md#install-on-linux). In a container of your own set
  `ANTIDETECT_NO_SANDBOX=1`, the image of the app has it.
- A login by NTLM or Kerberos, as some company networks have it, does not work in profiles. Chrome would tell every
  site that asks for it the name of your computer.
- On macOS Google Chrome and Chromium keep the system UI language for `Intl`. `navigator.languages` and
  `Accept-Language` follow the proxy, always with `en-US, en` in them. On ABS `Intl` follows the proxy too.
- A profile from before version 5.1 keeps the languages that sites have seen, `ja-JP, ja, en-US, en` in Japan. On
  ABS **New fingerprint…** and another device give it those of a new profile.
- Keep the data folder on a disk of the computer. On a Mac Chrome saves no cookies and no site data on a
  network drive (SMB). One computer at a time opens a profile: a second one says which computer has it
  open, but not on every network drive.
- On a Mac with Apple silicon, run the app on an arm64 Python, as the install script does. On a Python for Intel
  the app starts its browsers slower. **Update and restart** moves an app that uv installed to an arm64 Python.
