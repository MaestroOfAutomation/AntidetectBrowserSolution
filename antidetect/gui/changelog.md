# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[Semantic Versioning](https://semver.org/).

## [7.0.0] - 2027-01-02

A new, calmer look of the whole app, and you watch the AI work live. Take control in the picture, sign in or help, and
give the browser back.

### Added

- **Watch the AI work, live.** The page of a run in AI automation shows its browser as it is now: the tabs, the address,
  the page, the pointer and a ring at each click. It works for browsers without a window too, and a click makes it as
  large as the window. The cards of a start with many runs are live as well. A site gets no events from it, and no
  pictures are taken while nobody looks.
- **Take control.** Press it in the live picture and use the browser right there: click, drag, scroll, type, paste, go
  back, open an address, change the tab. The hand of the profile does it, so sites see its usual mouse and typing. The
  AI waits and sees nothing meanwhile, the time of the run stands still and the model is not asked. Say what it should
  know and press **Give back to the AI**. The hand types slower than you, so it first finishes what you have typed.
- The same works **for any open profile without a window**, also without a task: open it on the wall and press **Take
  control**.
- Lists, questions of the site and the choice of a file, which a browser shows outside of its page, open over the live
  picture.
- **A profile has a page of its own.** At the top are what sites see: the place, the device with the browser, the
  language with the time. Below are its logins with their 2FA codes, the first pages, extensions, cookies, warm-up and
  AI tasks, each in one line that opens in place. On the right is the live screen of an open profile and what happened
  in it: starts, tasks of the AI, warm-ups and imports.
- **Tasks** of AI automation is a table now: the last page of each task, how its last start went and why it failed, when
  the next one begins and what it has cost. Each line has the one button that fits: **Answer**, **Watch** or **Start**,
  the rest is under **⋮**.
- **A task has a page of its own.** At the top are the outcomes, the time that is left, the money and the next start
  with the switch of its schedule. Below are the pages of the runs that work, live, with the question that waits for you
  and the field for the answer.
- **The runs of a start are a table**: a column for each thing that they have found and for the values that differ,
  sorted by what needs you first. **Is it right?** in the line of an **Unclear** run keeps your word with two clicks.
- **Failed runs stand together by their reason**, with one button to try them all again. A proxy that does not work has
  **Change proxy…** right there.
- **Try again** in AI automation starts a run that did not succeed once more, in the same profile and with the same
  values. Correct a wrong password right there. The run keeps its line of a list and its paid number of 5sim. The new
  try takes the place of the earlier one, a link leads back to it. An **Unclear** run may have sent its form already, so
  the app says it first.
- **Try 3 failed again** does the same for all failed runs of a start, the unclear ones have their own line in the menu.
- **30 starts** on the page of a task opens any of them, also the thousandth one of a schedule.
- **The form of a task shows what a start does before you press it**: which profile gets what, about how much money and
  time it takes, and when it stops to ask you. The numbers come from earlier runs with the same model, without them the
  form says so and makes up nothing.
- **The AI finds it** is a new place where a value comes from: `{price}` in “Write down {price}” needs no value any
  more. The form chooses it by itself and shows it.
- Each name in **The AI finds** is a button: one press takes the value from another place.
- **Undo** in the form of a task takes the last change back, step by step. **Saved** beside it says that the task is in
  its file, or why it is not.
- **Paste lines** puts lines into a list right in the form of a task, and **New list…** makes one there.
- **A switch turns the schedule of a task off and on**, in its form and above its runs. The days and times stay, and the
  page says in words when the task starts: *Mon, Wed at 18:30*.
- **Limit of a whole start** in AI automation: once all runs of a start have cost that much, no new run begins and the
  page asks you. Runs that work go on to their end. Without a number there is no limit.
- A schedule that could not start now says so before its time: in the list of tasks, on the page of the task and in its
  form.
- **Results**: press the outcome of a run to correct it, or select several and mark, export, try again or delete them
  together. Prices stand and sort as numbers.
- **Export…** takes only the last run of each profile when a profile has done the task several times, one switch brings
  the others. It has the outcome and the reason from the start, rare fields wait under **More fields**, and the runs of
  a start go into a file right from their page.
- **The trash keeps tasks of AI automation, their results and lists too**: a task, a start, a single run or a list that
  you delete waits there for 30 days beside the profiles and logins. **Undo** in the notice brings it back at once, a
  task with its runs, notes and schedule. Scripts that delete a run or a task put it there too, `?forever=true` and
  `forever=True` delete it at once.
- Each list says which tasks take from it and how many lines one start needs, and **Undo** brings back a deleted line.
- **Everything moves to another computer in one file with one password**: profiles with their logins, proxies, AI tasks
  with what the AI has learned, and now their results with the screenshots too. Settings → Another computer →
  **Export…** lets you choose what goes along. **Import…** there shows what is inside before anything changes, and
  downloads the browser when it is missing.
- Every table has **columns that you can resize**: drag the edge of a title, double-click it to fit the text. The widths
  stay after a restart and in another language.
- A right click on the titles of Profiles, Proxies and Results **shows or hides columns** and returns them as they were.
- **A text that does not fit opens whole under the mouse**, and you can copy it.
- A note of a profile can be changed right in the table.
- A column that says the same in every profile hides by itself: with one browser everywhere there is no Browser column.
  The right-click menu brings it back.
- Selected profiles do more together: **AI task…** opens a new task with them, **Check proxies** asks the proxy of each
  one again, **Browser…** gives them another browser. It says first that the fingerprint changes, and **Undo** takes it
  back.
- A profile whose proxy does not work has the repair in its row: **New IP** where that helps, else **Fix the proxy…**
  with its old address in the field. Enter saves the address and starts the profile. The reason stands there once,
  without `407`.
- A proxy that does not work says why on the page of the profile, and another address can be pasted right there.
- **The window of the app opens where you closed it** and in the same size. When that monitor is gone, the window comes
  up whole on another one.
- **The first profile shows what sites will see** before you create it, and follows the proxy and the browser that you
  pick.
- The number beside **AI automation** says how many runs work now. When some of them need you, it is orange and counts
  only those.
- **⌘K** finds a task by its name to edit it, to share it and to read its experience.
- Without tasks AI automation opens with a field for the first one, examples and what the AI needs to start.

### Changed

- **A new, calmer look**: one light sheet without lines and frames, larger words, the same distances on every page.
- A row of profiles and of proxies has two lines of one height: the name with its tags and note, the city with the IP,
  the device with its graphics card, what the profile does now in words. Columns share the room of the window, so names
  and cities are cut less often.
- **Open**, **Needs you** and the tags are words above the table, picked rows get a bar at the bottom of the sheet and
  the search stays.
- The pages of AI automation, **Tasks**, **Results**, **Lists** and **Experience**, stand in the menu on the left.
- Help, logs, the problem report, what is new and Quit are in the menu of **ABS** at the top left.
- **Settings are half as long.** AI, phone numbers, messages about AI tasks and another computer say in one line what is
  chosen now, **Change** opens the fields right there. The files for AI agents moved to **For developers**.
- **A click anywhere in the row of a profile opens it**, as in AI automation. Checkboxes, tags, buttons and the
  selection of a text work as before.
- **What you have typed or pasted into a dialog stays** when you click beside it or press Esc: a list of twenty proxies
  is no longer gone with one click. Cancel closes such a dialog.
- The dialog of a proxy has the cursor in its field, Enter uses what you have typed.
- The browser that you pick for your first profile becomes the browser of the next ones, and **Several new profiles**
  names the browser that they get.
- The known extensions of the Chrome Web Store stand on the page of extensions only while you have none of your own,
  later they are in **Add extension**.
- The profiles of a proxy stand under it in the columns of the table: the place with the IP, the state with its time and
  the buttons.
- **History of starts** has the place and the IP in columns of their own, and the extensions show in one line each what
  they may do. The whole text is under the mouse.
- The page of a run has one main button. The steps go from the last one down in plain words, such as *Clicked “Log in”*,
  and a click on a step puts its screenshot in place of the live page. What the run has found stands under the page, the
  cost, the limit and the whole talk with the AI are in **Details**.
- A run that did not succeed says why and has the way on beside the reason: **Try again** with its values, **It is
  right** or **It failed** when the AI is not sure, **Go on** when it was stopped.
- The steps show the time of the run and not of the day, without the minutes when it waited for you.
- The form of a task is one short page: its text with the values marked, then the values, the profiles, the AI and the
  schedule as lines in words, each with **Change**. Its title is the name of the task.
- **Repeat…** in AI automation is called **Edit task**, as it opens the task.
- A click on a task opens the page of its last start, no more the only run of it. The form is one press away: **Edit
  task**.
- The arrow at the top leads from a run to its task and from there to the list. Old addresses of the window work as
  before.
- An automation is called a task everywhere: **Import a task…**, **Delete the task…**. What the AI has learned is its
  **Experience**. **Waits for you** is **Needs you**.
- **Results** holds the runs that have ended, the page of a task shows those that work. Only the columns that you need
  stand there at first, a right-click on their titles has the others, and above the table is how often the shown runs
  were started and what the AI has cost.
- Tasks that need you stand first in the list, then those at work and those with failures.
- A run that failed at its proxy says it in words, such as *The proxy does not work: timeout*, without the address of
  the proxy.
- The examples of tasks speak the language of the window.
- Files of older versions open in the same import window, several at once too: the file of the settings and the one with
  the profiles add up, each asks for its own password.
- An import replaces no task and no proxy of this computer: a changed task with the same name comes beside it with a
  number.
- The report of an import or export says a thing that holds for many profiles once, with their names.
- Every field of a list starts on one line in all rows, buttons and dates too. A length of time leaves out its zeros:
  **1 h** and not **1 h 0 min**.
- A missing Chromium is called so in the table, before it said the version that the app would download.
- The first screen says that the place is known after the check as soon as a proxy is pasted, and no longer that sites
  see your own IP.

### Fixed

- **A task whose list was deleted took the lines of another list** as soon as you opened its form, emails in place of
  products for example. It keeps its list now, says that no lines are left and takes them again when the list comes
  back.
- After you deleted one of two runs of a start in AI automation, the page of the other one did not open.
- On a full disk the form of a task said nothing and lost the last changes. It names the reason now and saves them as
  soon as there is room.
- A list of values that got 20 000 lines at once kept the window busy for a quarter of a minute.
- An AI that does not answer was called by its bare address, *127.0.0.1 does not answer*. The text says that it is the
  AI and what to do.
- The reason of a failed or unclear run was cut beside an empty place. It takes that place and a second line now.
- A message at the top of the window no longer pushes the last button or field of the page out of sight.
- While an AI agent waits for you, the bar at the top no longer pushes **Start** and the field for an answer below the
  edge of the window.
- While a script or an AI agent uses the local API, messages in a window of another language no longer turn into
  English, and the API no longer answers with a message in the language of the window.
- With two windows in different languages a message could come in the language of the other one.
- In a narrow window tables scroll sideways, and the buttons of a row stay in sight.
- In some widths the table of profiles had to be scrolled sideways. It fits every window from 760 pixels now.
- On Windows, and on a Mac with a mouse, the scrollbar moved the page to the left of its title. Now it has a place of
  its own.
- The words above a table no longer move when you pick one of them.
- **Check proxies** of selected profiles says how many work. Several starts and new IPs at once report in one message.
- The device of a profile and the prices of the 5sim list are no longer cut off, in all languages.
- The key **/** did nothing when another page with a search had been open before.

## [6.2.0] - 2026-12-31

Files that you download stay on your computer, and the list of profiles does more without extra windows.

### Added

- **Tags with their counts stand above the profiles.** A click shows the profiles of a tag. **Tag…** for several
  profiles now takes tags away too, and **Undo** brings them back.
- **Several new profiles…** takes a list of proxies: each profile gets the next one. The window names the lines that are
  not proxies and asks what to do when the proxies are too few.
- **A right click on a row** opens its menu, for profiles and proxies. A click with `Shift` selects all rows in between.
- The note of a profile stands beside its name.
- A profile whose proxy does not work has **Choose a proxy…** in its row, and under **Problems** also **Check again**.
- When several profiles start and some of them fail, **Show** in the message lists only those.
- **Help → Problem report…** checks the app and your browser and shows a text that you can send us when something does
  not work. You see all of it before you copy it. Names of profiles, logins, proxies, IPs and your folders are not in
  it, and the app sends it to nobody.
- **The computer does not fall asleep by itself while an AI task or a warm-up works.** The screen can still go off.

### Changed

- **The file of Settings → Another computer has a password.** Your proxies, keys and lists no longer lie in it in plain
  text, and lists with 2FA keys go along now. Files of older versions still work. The new file needs 6.2 on the other
  computer.
- **Logs** are in the menu **Help**, and the theme is in **Settings** under the language. Ctrl+K or ⌘K finds both.
- **Settings** are shorter: the API, the folders and the paths of the browsers are under **For developers** at the end.
- The filter **Alike** is called **Same device**.

### Fixed

- **Files that you download in a profile stay in your downloads folder under their own names.** Before, they were gone
  when the profile closed.
- An AI task leaves the files that you download yourself alone, and no longer waits 10 minutes for a program that Chrome
  asks you about.
- A profile with a download on its way closes at once. The part that has come is deleted.
- Google Chrome and Chromium: a mouse press of a script over CDP has the pressure of a real mouse.

### Removed

- The setting that stopped the pages of a profile when its IP changed. Pages go on loading, and the page of the profile
  in its first tab still marks a new IP. `pages_stopped` in the API is always `false`.

## [6.1.0] - 2026-12-29

A password that you save in the browser goes to the page Logins by itself.

### Added

- **Passwords that you save in ABS are on the page Logins at once.** Press **Save** when ABS offers to save a password,
  and the login appears there, only for the profile where you have saved it. A new password of the same login replaces
  the old one, the 2FA key and the passkeys stay. A password that you delete in the browser stays on the page. Sites do
  not notice any of this. It needs the next ABS, 160: with it the page Logins gets a switch, on at first. One-time
  profiles, Google Chrome and Chromium keep their passwords to themselves. For passwords that you have saved before,
  press **Import…** on the page Logins.

### Fixed

- **Arrange windows → In a row** put all windows in one place when one of them was as wide as the screen. Now each
  one stands a step lower and further to the right.
- On Windows **Delete forever** in the trash says in plain words that another program holds a file of the profile, and
  what to do. **Empty trash…** deletes the other profiles and names the one that stays. The API answers 409
  `open_elsewhere` in this case.

## [6.0.0] - 2026-12-29

The window speaks 13 languages. Claude Code and other AI agents can work in your profiles. Profiles move here from
Dolphin, AdsPower, Octo and five more browsers, deleted ones wait in a trash, and your logins, 2FA codes and passkeys
work in every profile. Developers get ABS in their own code with five lines.

### Added

- **The app speaks your language**: English, Russian, Ukrainian, Chinese (simplified and traditional), Spanish,
  Portuguese (Brazil), French, German, Vietnamese, Turkish, Japanese and Korean. It takes the language of your computer,
  **Settings** has the others. The local API, the command line and the log stay in English, so scripts go on working.
- **Claude Code, Codex, Cursor, OpenCode and other AI agents work in your profiles.** Press **AI agents**, then
  **Connect**. The agent makes profiles, starts them, reads pages, clicks and types, and you see its name on the
  profile. For a captcha or a code it hands the page to you and goes on after **Done, go on**. Sites get files only out
  of folders that you have opened to the agent. **Disconnect** works at once. The app is an MCP server with 13 tools:
  `antidetect mcp` for programs of this computer, `/mcp` for the others. `antidetect doctor` says what to repair, and
  `antidetect disconnect` takes the app out of them.
- **Import profiles from other antidetect browsers (Beta)**: Dolphin{anty}, AdsPower, Octo Browser, GoLogin, Multilogin,
  MoreLogin, Vision and Undetectable. Names, folders, tags, notes, proxies, cookies and start pages come, the
  fingerprint does not. A profile whose proxy cannot come is not ticked and says why. The same window, **Import
  profiles…**, takes Excel, CSV, the text file of AdsPower, files with cookies and whole folders. You see the profiles
  first and tick those that you want, and a second import adds only the new ones.
- **Deleted profiles come back for 30 days** out of the trash, with their cookies, logins and settings.
- **One place for logins, 2FA codes and passkeys: Logins.** Save a login once and press **Sign in**: any profile types
  the login, the password and the 2FA code itself and says whether the site still asks for the password. A passkey made
  in one profile signs you in from all of them. A switch on the page Logins turns that on: sites can notice it, so it is
  off at first. The next ABS, 160, will have it on, as sites do not see it there. The app warns you when a sign-in tells
  the site that two profiles are yours. Everything is encrypted on your computer, a recovery password brings it back on
  another one, and a deleted login waits in the trash for 30 days. Lists from shops, such as `login:password:2FA`, come
  in as they are, 2FA keys also from a picture of a QR code or all at once from Google Authenticator.
- **AI tasks type 2FA codes** too. The AI sees neither the code nor the key.
- **Profiles with their logins move to your other computer**, also from a Mac to Windows and back: **Export with
  logins…** writes one file under a password. Passwords saved in the browser itself stay behind.
- **A wall of running profiles.** It shows the live page of every profile, who works in it, and brings its window to the
  front with one click. **Arrange windows** puts the open windows in a grid or in a row.
- **Ctrl+K (⌘K on a Mac)** finds a profile, a proxy, a task or an action.
- **Every profile has its own color** in the list, on the wall and in the frame of its browser. Sites do not see it.
- **One-time profile**: one click opens a clean browser, and everything in it vanishes when you close it. **Keep**
  leaves it. When the browser crashes, the profile waits 10 minutes for you.
- **Templates**: save the settings of a profile and make new ones from it: one, many at once, from a table or from a
  list of proxies. Each one gets a device of its own.
- **Shared bookmarks**: one list of sites with folders for all profiles or for chosen tags. The bookmarks of a profile
  stay.
- **One library of extensions**: each extension is there once, and you choose its profiles. Add one right from the
  Chrome Web Store. Extensions update by themselves, new rights wait for your answer, and the old version comes back
  when a browser does not open the new one.
- **Links of your own VPN server work as a proxy**: paste a `vless://`, `vmess://`, `trojan://`, `ss://` or
  `hysteria2://` link, a WireGuard file or the address of a subscription with all its servers. When the tunnel falls,
  sites do not open, and nothing goes out with your own IP. The first link needs Mihomo, a free program that the app
  downloads for you.
- **Never open a profile with my own IP**, a new switch in Settings. It holds for the window, scripts, AI tasks and the
  warm-up.
- **A warm-up starts by itself** on the days and at the time that you choose. The window shows the traffic of a week.
- **Messages about AI tasks**: Slack, Discord, n8n or your own server learns when a task has ended, has not started or
  waits for you. Only the names of the profile and the task and the state leave your computer.
- **ABS in your own code.** `pip install antidetect` and five lines open a page as a Windows PC, the library downloads
  ABS by itself. `antidetect serve` gives browsers to Playwright and Puppeteer in any language, every connection has its
  own device, proxy and cookies. The Docker image `:server` has ABS alone. More in [docs/code.md](docs/code.md), with a
  table for those who come from Camoufox.
- The local API reads the page of a running profile and does steps on it: `/api/profiles/{name}/page`, `/page/steps`,
  `/page/text` and `/page/picture`.
- Save the list of your profiles as a CSV table, without the passwords of the proxies.
- Paste a proxy as the curl command or the "Host, Port, Username, Password" lines that a provider shows.

### Changed

- **For scripts: a profile that had a proxy and has none now does not start silently any more.** The API answers 409
  `lost_proxy`, the command and the library give an error. `allow_own_ip=true`, `--allow-own-ip` or `allow_own_ip=True`
  opens it with your own IP. Profiles that never had a proxy open as before.
- **For scripts:** `DELETE /api/profiles/{id}` keeps the profile in the trash for 30 days, `?forever=true` deletes it at
  once. A start can answer 409 `older_browser`, `?allow_older_browser=true` starts anyway. A request body over 50 MB is
  refused.
- The app asks before an older browser opens a profile of a newer one: Chrome can delete its cookies and logins for
  good.
- Before you delete five profiles or more the app asks.
- **New fingerprint…** also draws the screen, the battery, the cameras and the taskbar anew when they were set by hand.
  The question names them, and **Bring it back** returns them.
- On a Mac a new profile shows only a Mac that Apple sold and that runs your macOS. An M4 with macOS 14 was possible
  before. Older profiles keep their Mac.
- The first screen shows more than one way to begin, and a narrow window shows the names of the profiles.

### Fixed

- **An AI task could give a password to another site without a question**: when a frame of that site had one more frame
  inside without an address of its own, or opened a window that asks for a text. Now the app asks you before it types
  there.
- **An extension kept running its old background code after Replace.** Extensions that you replaced in earlier versions
  run their new code from the next start.
- An extension showed its "Thank you for installing" page at every start.
- One deleted profile stopped the schedule of an AI task for all its profiles. The others go on now, and a deleted
  profile ends its own unfinished tasks.
- A script that a throwaway profile on `/cdp` had refused could erase it.
- A profile of version 1.x with a proxy of an unsupported type, such as socks4, opened with your own IP after the
  upgrade.
- When the deletion of a profile was cut short, its logins stayed on the disk. The app removes them now.
- A `.crx` file whose signature does not match its files is refused.
- The window of the app does not open inside a page of another site.

## [5.4.0] - 2026-12-26

Profiles warm themselves up now: they google things, read sites and watch YouTube while you do something else. They can
take over the browsing history of another browser, and at every start they move the mouse and type in another way.

### Added

- **Automatic warm-up: a profile googles things, reads sites and watches YouTube by itself.** A new one gets cookies and
  history that way while you do something else. **Warm up…** in its menu, or under **More** for all selected ones,
  starts it, for 10 minutes or as long as you say. The sites fit the country of the profile, and you can add searches
  and sites of your own. A journal shows what each profile has done. It signs in nowhere, buys and likes nothing, clicks
  no ads and solves no captchas. When you, a script or an AI task need the profile, the warm-up ends, and what it has
  got stays. Scripts have `POST /api/profiles/<name>/warm-up`, `Profiles().warm_up()` and `antidetect warm-up`. More in
  [docs/app.md](docs/app.md#warm-up-a-profile).
- **Import the browsing history of another browser** into a closed profile: **Import browsing history…** in its menu
  takes it from Google Chrome, Edge, Brave, Opera, Vivaldi, Yandex Browser, Chromium or Firefox of this computer, from
  their files, or from the export of Google Takeout or Safari. The address bar then suggests these pages, and
  `chrome://history` lists them with their old dates. Sites cannot read them. Logins move with the cookies, and the
  window has a link to their import. Scripts have `PUT /api/profiles/<name>/browsing-history`,
  `profiles.import_browsing_history()` and `antidetect browsing-history import`.
- **The app itself shows what is new.** The window of an update lists what every version that you have missed brings, a
  few lines each, and a click opens all changes of a version. **What is new…** in the Help menu, in Settings and in the
  message after an update has every version. The text comes from GitHub, and without internet the app shows the last one
  that it has. The links led to a page of GitHub before.
- **Every profile moves the mouse and types in its own way** with `humanize=True` and in AI automation: how fast it
  moves and types, how long it presses and rests on a button, which keys it holds longer. These habits come from the
  seed of the profile. They stay the same from day to day, and another profile has other ones. Your `settings` win over
  them.

### Changed

- With `humanize` the `delay` of `click` and `press` holds the button or the key that long, for a menu that opens at a
  long press.
- Under `humanize` the hand takes its time between two actions, as a person does: about 0.3 seconds from the mouse to
  the keys and from a click to the wheel, and an arrow key takes 0.18 seconds, it was 0.11. A short script that goes
  between the mouse and the keys takes 10 to 20 percent longer, a row of many clicks up to one and a half times as long.
  `humanize={'settings': {'typing': {'pauses': {'rate': 0}}}}` turns these pauses off.

### Fixed

- **The app comes back to where you left it.** A window that had been minimized for some minutes, a tab that the browser
  had put to sleep, a reload of the page and an update opened **Profiles**. The same page, task or run is there now,
  with its search, filter, order and open panel, and a new profile that is not created yet keeps its fields through a
  reload. Each tab of a browser keeps its own place.
- **The window no longer flickers.** In the dark theme it opened white. The page and the screenshots of a running task
  went dark at every step. "Connection lost" flashed for a second after the computer woke up, now it shows after five
  seconds without the app.
- **No start repeats the one before.** With `humanize=True` and in AI automation a profile that did the same at two
  starts pressed the same pixels and typed with the same pauses, to 4 ms. A `seed` of your own, `humanize={'seed': 7}`,
  still repeats a start.
- **A click with `humanize` and in AI automation does what a click of Playwright does.** It could land on another cell
  of a row, on the link inside a label, on the arrows of a number field or beside the button that a picture or a frame
  shows in its middle.
- `humanize` and AI automation press **Accept all**, the cross of a dialog or a chat button that stands over the fixed
  header or footer of a site. They called it covered and waited until the timeout.
- The form of an AI task without a connected AI no longer jumps while it opens.
- On Windows a profile behind a proxy with a password closes at once. Its closing often took two seconds more and wrote
  `ConnectionResetError: [WinError 10054]` into the console of a script.
- The menu of a profile fits into the window: **Delete…** was below its edge in the middle of the list.
- **Stop** in the very moment when a browser opens closes it too. Its window could stay open, and the app did not know
  about it.
- **Guide**, **Telegram group** and **Source code** under **Help** open in the app window on macOS. They did nothing
  there.
- A double click on the location or the address in a row opened two windows on top of each other.
- A menu with lists inside lists stays open while the mouse goes to a line of it.
- Sliders stop where a script drags them, and cards fall into the place that Playwright gives them.
- A code with a field for each digit gets every digit into its own field.
- An arrow key or Enter after typing comes as late as from a person. It came at once, before the hints of a search field.
- Two `click()` calls in a row are two clicks. Chrome could take them for a double click.
- Two actions of one page at once, as in `asyncio.gather`, take turns. Their letters came mixed up.

## [5.3.0] - 2026-12-25

This version goes through the whole app: AI automation, proxies, the window, scripts, the installation. About a hundred
places work better or say more clearly what is wrong.

### Added

- **AI automation finds the message fields of chats and mail** on sites that build them in their own way, and sees what is
  typed there before it is sent.
- **Paste proxies as you have them**: cells of a spreadsheet, a CSV, lines of a script or JSON. A line that is no proxy
  says why, and the app says how many of the list are saved already.
- **A run of AI automation shows what the AI has filled in by itself**: the field and the text, such as `Flavour` and
  `Strawberry`, when your task, values and notes and the pages do not have it. The table of results names the number of
  such fields, and the export and the `made_up` of a run in the API list them.
- Selected runs of AI tasks can be deleted together on the page Results. The question says how much disk space they
  take.
- **Select all** takes the profiles or the proxies of every page of a long table.
- One answer goes to all runs of a start that ask the same question.
- `antidetect create` takes the id of a saved proxy, an address with a rotation link and `--os`, and says which browser
  the profile got. `PUT /api/profiles/<name>` makes a profile without a body.
- With `humanize=True` the mouse also moves for `set_checked`, `drag_to`, `drag_and_drop` and the elements of
  `query_selector`. It jumped there.
- The guide has the first profile step by step and says how to take a login to another computer.

### Changed

- **A check of a proxy says what to do**: the login or the password is wrong, a login is missing, or `socks5://` belongs
  before the address. A proxy that takes the connection and stays silent is given up after 35 seconds, it was 47.
- The steps of a run say in plain words why something did not work, such as "the site does not answer" or "a banner lies
  over it", and what a window of the site asks, such as "Delete the order?".
- A browser that does not open says why: its last output, or the folder that takes no files.
- The question before a delete names the open browser and the AI tasks with a schedule that lose the profile. A run of
  an AI task asks before it is deleted too.
- A schedule understands `9 pm`, `21` and `9-21`. A time that it does not understand stays in the field with the reason.
- The form of an AI task says that every start makes new profiles. For a task that goes on in one account pick **My
  profiles**.
- Refusals of the API and of Python say what is wrong and what to do: broken JSON, a wrong proxy, a taken name. A script
  with a wrong `timezone`, `language`, `window`, `start_urls` or `headless` stops with one line about it. It went on, and
  sites could get no time zone at all.
- `antidetect proxies add` ends with code 1 when no line is a proxy.
- The arrow keys walk through the menus, and a screen reader hears which profile a checkbox selects.

### Fixed

**Profiles and data**

- **Profiles and proxies that a script or a command makes, changes or deletes show up in the open window** within two
  seconds. They came after a restart only, and a script could make a second profile with the same name and no proxy.
- `POST …/start` and other calls take their options from JSON too: `{"headless": true}` was ignored and a window opened.
- A tag, a proxy or a proxy address typed without Enter is no longer lost when the app closes.
- After **Quit** the browser tab says that ABS is closed. It said "Trying to reconnect" for ever.
- An empty name no longer makes a profile, from the command line or from Python.
- `antidetect list` and `create` no longer fail on names in Cyrillic when Windows writes the output into a file.
- Examples that change or delete profiles use names of their own and no longer touch `shop-1` and `shop-2`.

**Installation**

- An update of ABS deleted the build that your own path in Settings named, and profiles stopped opening. With an own
  path ABS no longer updates by itself.
- Stopping the download of ABS while it unpacks and starting it again broke both: neither was installed.
- An old build of ABS that Windows could not delete made an installed update look failed, or stayed on the disk in
  pieces.
- Without internet the download of ABS or Chromium says so, also in Settings.

**Proxies**

- The check takes a SOCKS5 proxy with a login without a password, and logins and passwords in any alphabet. It called
  such a working proxy broken.
- `antidetect proxies add` keeps a password in Cyrillic from a file of Notepad. It saved question marks instead.
- Two proxies pasted into the proxy field of a profile no longer become one with a wrong password, and a rotation link
  after the address is kept.
- A quiet connection to a proxy gets a keep-alive probe after 45 seconds, as in Chrome.
- The row of an open profile stops calling its proxy dead once the proxy answers again.

**AI automation**

- A run whose proxy goes silent waits half a minute for it, then ends and says so. It paid the AI for questions about
  the error page.
- A run goes on when its tab crashes: it opens the page again.
- A hundred runs that wait for your answer or end without success leave 20 browsers open at most, not a hundred.
- A schedule with hours over midnight belongs to the day on which the night begins: `22:00–06:00` on Friday goes on
  until Saturday morning.
- Dates go into the date fields of Chrome, a country and its region are chosen in one step, and an address such as
  `/cart` opens on the site of the page.
- Pages with a clock or live prices no longer slow a run down by eight seconds a step, and their buttons are clicked.
- The 5sim number of a deleted run is given back.
- A run no longer fails when you open its profile at the same moment, and a full disk no longer leaves a run that waits
  for ever.
- Connecting an AI: the address works without `https://`, the key stays when the address is typed after it, and an AI that
  does not answer or refuses the key has a **Change this AI…** button.
- The steps of a working run stay in place: you can select and copy their text.
- The last letters of a rule, a note, the money for one run or the 5sim key were lost when the app or its tab was closed
  within a second after them.

**Scripts**

- A link that a site answers with an empty `204` no longer hangs the page of a script.
- With `humanize=True` a click waits for the page that it opens: `page.url` and `title()` right after it were those of
  the old page.
- With `humanize=True` a card dragged with `mouse.down`, `move` and `up` always arrives. It was lost 3 times of 20.
- With `humanize=True` and in AI automation a click reaches thin elements and small buttons at the very edge of the
  window. It failed with "element is outside of the viewport or covered".
- When something covers a button at the last moment, a page no longer hears a click without `mousedown`, which no person
  can make. This holds in the library and over the CDP port.
- Puppeteer: a screenshot of a tab that has just opened no longer fails with "Unable to capture screenshot".
- An error of `humanize=True` names your call and the element, such as `Locator.click: Timeout 5000ms exceeded: #buy`. A
  checkbox that does not change gives the `Error` of Playwright, it was a `RuntimeError`.
- `http_identity().session()` on a Mac opens the sites that the browser opens.

## [5.2.1] - 2026-12-25

### Fixed

- AI automation: a run that had done all right could end as **Failed** because the site asks for less than the task
  tells. The check blames a run less often now, so it can also miss more slips of the AI: look through a result that
  matters.
- AI automation: a run that sends a form with an empty field for one of your values, such as `{email}`, ends as
  **Unclear** and names the value.
- AI automation types the code from a text message as soon as the site asks for it, also into a row of fields with a
  digit each. Before that it often paused, asked for the code or tried a made-up one, which the app does not let through.
- AI automation: a run of a task with a schedule, such as "every 5 minutes look for a flat", waited and opened the page
  again and again when nothing new was there. It ends now, and the app starts the next one in time.
- On Windows a turn of the wheel by AI automation could go to the list that it had scrolled just before.

## [5.2.0] - 2026-12-24

### Changed

- A profile without a proxy on a computer whose clock is UTC, as in Docker and on many rented servers, says so in **What
  sites see** and on its first tab: people at home have no such time zone. Choose one for the profile, or set `TZ`.

### Fixed

- **Behind a SOCKS5 proxy that sends UDP from another IP than pages, WebRTC of ABS showed sites that second IP.** The app
  compares the two at each start and keeps the UDP of such a proxy off, also when it does not answer in 2 seconds.
  **Check** knows this too.
- A profile behind a SOCKS5 proxy that never answers a request for UDP starts up to 8 seconds sooner.
- AI automation: with two apps on one data folder, such as on ports 8188 and 8189, a task with a schedule started in both,
  and the second app gave back the number of 5sim that a run of the first one waited on.
- A profile or a proxy that a script makes, changes or deletes over the local API shows in the open window at once. It
  took up to 30 seconds.
- On a full disk the windows of cookies and extensions say `The disk is full, free some space` in place of `[Errno 28]`.
- Two apps with one data folder, the window and a container for example, no longer undo the settings of each other: each
  one writes only what you have changed in it.
- AI automation: the last letters of a task that you typed right before the app or its tab was closed are saved.
- AI automation: the steps of a run no longer show the advice that the app gives to the model, such as "give it with
  upload on the same thing".
- The window names the download of ABS in **Settings** and no longer the command `antidetect abs install`. The API and
  Python still name both.
- The theme and **Check all** on the page Proxies are the same in every open tab: **Stop** in one tab stops the check that
  another one has started.
- AI automation: the notes about a site that you are typing in **Experience** stay when a run learns something about
  another site. The page was drawn again, and what you had typed without a pause was gone. A note that you correct in
  one tab shows up in the others at once.
- A check of a profile that fails in a way that the app does not know says so and names the page Logs. Its window went on
  with "Checking…".
- AI automation: a CSV that names none of your profiles leaves the chosen ones as they are.

## [5.1.0] - 2026-12-24

### Added

- **AI automation looks closer at photos.** When a task finds a thing by its look, "my stolen bike: blue frame, flat
  handlebar", the AI checks the photo of each ad in full size before it writes to a seller. The small screenshot of the
  page hid such details, and it wrote to wrong sellers. It reads small text in pictures the same way. The step of a run
  shows the photo and what the AI saw on it.

### Changed

- The window, the messages and the guides call the browser ABS. Commands, the API and Python keep `abs`.
- **A new profile has the languages that Chrome itself starts with in the country of its IP**: `ja, en-US, en` in Japan,
  `es-419, es` in Mexico, `en-GB, en-US, en` in Australia. The list of the app, such as `ja-JP, ja, en-US, en`, was not
  that of a fresh Chrome. In some 80 more countries, such as Ecuador, Morocco and Senegal, a new profile speaks the
  language of the country, not English. A language that you set and the profiles that you have stay as they are. On ABS
  **New fingerprint…** and another device bring the new list.
- **The canvas of a new Windows or Linux profile of ABS has the colors of a PC to the last step.** On a Mac and in Docker
  some of them differed by one. The profiles that you have keep their canvas, by which sites know them: **New
  fingerprint…** brings the new one. A script with a `seed` and no saved profile has it at once.
- **WebRTC of ABS behind a proxy without UDP is the one of a home whose network blocks UDP.** ABS gave pages the exit IP
  as the answer of a STUN server, and a site with a STUN or TURN server of its own knew that it had got no request. Leak
  tests find no IP now. Through a SOCKS5 proxy that carries UDP they find the exit IP as before.
- **Check** asks a SOCKS5 proxy if it carries UDP and says which IP sites get through WebRTC.
- The editor warns that in Google Chrome and Chromium any extension can see your real IP through WebRTC in its own pages.

### Fixed

- AI automation: after a step back the links and buttons of a page work by their numbers again. Chrome shows such a page
  from its cache, and each click failed with "Invalid frame in aria-ref selector", so the AI could only click at a place.
- After `go_back()` and `go_forward()` a script and the AI see the frames of a page again, also those of other sites, and
  so do Playwright and Puppeteer on the CDP port.
- Scripts: a page no longer sees that `page.route` is on. Every request carried `Pragma: no-cache`, and the icon of the
  site was never asked for. For a Playwright of your own on the CDP port only the icon was missing.
- `antidetect start --cdp` gives its address to a script at once. Through a pipe it came when the browser was closed.
- A request to the API with a text that was cut within an emoji, a label of a proxy for example, kept the window of the
  app from opening, also after a restart. The API now refuses such a text and names the field, and the window opens with
  a file that has one already.
- An answer of an AI that was cut within an emoji no longer loses the result of the run.
- AI automation: a password at the right edge of a page with a scroll bar is covered on the screenshots from its first
  letter.
- A script that is connected to a profile can give a page a file of 13 MB or more from its memory. The connection broke
  before.
- A script that sends a wrong command to the CDP port gets the error of Chrome. It got no answer before and waited.
- `POST /api/runs/{run_id}/continue` with a wrong body answers 422 with the name of the field in place of 500, and
  `PATCH /api/profiles/{reference}/sticky` no longer takes a field that it does not know.
- With a token, a page from another port of the same computer could take over a profile through the CDP port or delete
  its browser data through the API after you had opened the window of the app in that browser. The cookie now opens only
  the window and `GET` of the API: a script sends the token in the `X-Token` header or as `token` in the address.
- A script that goes on with a paused run after the AI has got its money or key waits for the answer of the AI. It heard
  `paused` with the old reason at once, and the run went on without it.
- An extension of a browser with access to all sites could read profiles and cookies from the API with a plain request.
  An extension that opens the app in its own browser still can: only a token helps against it.
- When the driver of a browser died, for example without free memory, its profile stayed `Running` with no browser, and
  `antidetect start` never ended.
- A second start of a profile that another program has open erased the saved session of its running browser before it
  failed. It fails at once now, with the reason in one sentence.
- Stop during the start of a profile and Start right after it left a process of the driver behind until the app was
  closed.
- A script that was cancelled twice while its browser closed left the temporary folder with its cookies on the disk.
- The temporary folder with the cookies of a script that was killed, by `systemctl stop` for example, goes away with the
  next start of a script or of the app. It stayed on the disk for good.
- With `humanize` a click reaches a cell of a wide table that is out of the window sideways and an element that a frame
  far down the page has to scroll to. It timed out before.
- With `humanize` `scroll_into_view_if_needed()` brings an element into the window also when the mouse stands over a list
  that keeps the wheel to itself. It ended without an error, and the element stayed below the window.
- With `humanize` a click or a text that a script or **Stop** cancelled left its button or key pressed: with Ctrl held
  the next text did not get into the field, with the button held the mouse dragged things.
- With `humanize` a click goes on when the page moves to another address while the mouse is on its way.
- A proxy on a port that Chrome 160 refuses, such as 10080, keeps working. Chrome 160 opens no proxy on the ports that it
  refuses to sites and shows `ERR_PROXY_CONNECTION_FAILED`: the app goes to such a proxy by itself.
- AI automation and `humanize=True` typed on a US keyboard in every profile, and letters such as "é", "ü" or "я" came
  without a key: a site could tell that from a person. Now each letter comes with its key on the layout that the
  profile names to sites, shortcuts too. A letter that this layout lacks comes from a second one, and on Windows the page
  sees the Alt+Shift of a person who has two. Emoji and Chinese are inserted, as from the panel of the system.
- AI automation and `humanize=True` pressed Shift too in shortcuts with a capital letter: `Control+A` selected nothing.
- AI automation and `humanize=True` turned the wheel by steps of 8 to 60 pixels, one with each frame, as no mouse does. A
  site now gets the notches of the OS that it sees, 100 pixels on Windows and 120 on Linux, in the rhythm of a hand.
  `mouse.wheel(0, 250)` scrolls whole notches.
- With `humanize` `mouse.wheel(300, 0)` scrolls a Windows or Linux profile on a Mac sideways. The page went down.
- AI automation and `humanize=True` moved the mouse over whole CSS pixels only. On a screen at 125 % the mouse of a person
  stands on other places, by 0.8 of a CSS pixel, and on a Mac on parts of a pixel: now the mouse stands there too.
- When a run of AI automation could not be saved, on a full disk for example, its browser without a window stayed open.
- On a Linux server without the libraries of Chrome the error names the command that installs them.
- On a system that is too old for the Playwright driver the error names the systems that it needs.
- `docker compose up` on Linux says what to do when Docker has made `./docker-data` for root. It ended with lines of
  Python before.
- An exported file of settings, proxies or tasks that PowerShell 5.1 or an old Notepad has saved opens again.
- A task or a run that does not load is named in the window. It was missing without a word before.
- One broken byte in the `profiles.pkl` of 1.x no longer keeps the app from starting.
- A copy of the folder of a profile, made by hand beside it, no longer hides the profile.
- A site could tell a proxy by a request to your own computer, `http://127.0.0.1:54321`: it went through the proxy and
  took as long. It fails at once now, as without a proxy, and the proxy does not get it.
- A proxy line with a password of digits before the host, `bob:1234:proxy.example:8080`, was read as the host `bob`. So
  was an address with `#`, `/` or `?` in such a password: `http://bob:12#s@proxy.example:8080`.
- Two WebRTC connections of one page did not meet behind a proxy without UDP, in every Chrome they do.
- A page with access to the microphone saw an mDNS name in place of a home network behind a proxy without UDP.
- Behind a SOCKS5 proxy with UDP a page with several STUN or TURN servers could get the answer of one as the answer of
  another, or wait 40 seconds for the refusal of a TURN server. The errors of WebRTC hide the address as in Chrome:
  `0.0.0.x`.
- Through a proxy that signs its UDP answers with the name of the server no answer of a STUN or TURN server came.
- AI automation: when a person has answered a question in the last run, the next one asks again. It repeated the click
  that came after the answer, `Place order` for example, without asking.
- AI automation: new rules for all tasks and notes that you correct reach a task that repeats the way of its last run too.
- AI automation: a double click on an answer no longer answers the next question too. The second click on `Yes` agreed to
  what the AI asked next, and the second one on `No` started the stopped run again.
- AI automation: a window with a tab of yours stays open when you set its task to work without a window and go on with the
  run. The run closed it at the end.
- AI automation: a phone number that 5sim did not take back at the end of a run goes back later: the app tries every
  minute until the number expires. It waited for the next start of the app.
- AI automation: a code of a message replaces a wrong one in a row of fields, one per digit. A code that its field has
  not taken is typed again, and the AI does not wait for another message.
- AI automation: a code that the AI makes up is not sent to a site while the message with the right one is on its way.
- AI automation: a slider moves to the number that a task names, to its nearest step.
- AI automation finds words in a list beside a map, in a chat with a list of people at its side and below a frame of
  another page. The wheel turned over the map, and the AI heard that the page has no such words.
- AI automation: a page with thousands of rows stopped the window, the API and the proxies of all profiles for up to 24
  seconds.
- AI automation: a run no longer stands for ever on a page whose script hangs, and an `alert()` of a site while the AI
  waits for your answer no longer ends that wait.
- AI automation: while the AI waits for your answer you can choose a file also in a tab that has opened since. The button of
  the site did nothing there.
- AI automation: a "no" that you type about a number that 5sim does not have ends the question. It was asked again.
- AI automation: a run went wrong when its number expired in the moment that 5sim cancelled it.
- AI automation: an answer that a model gives in parts, as some models of Mistral do, is read.
- AI automation: a wrong address or file name that the AI makes up goes back to it, and the run goes on. It ended there.
- AI automation: a secret value of an address that did not open no longer gets into the steps of the run.
- AI automation: with a random delay longer than the time between two starts of a schedule some starts were left out.
- The window of the app draws its tables again only when something has changed. With 2000 results in AI automation the
  page froze and opened from the start.
- AI automation: **Results** shows 100 runs on a page, like the other tables.
- AI automation: a task that is open in two tabs of the app keeps the changes of both. The second tab saved its old text
  over the new one, and a letter in the form brought a deleted task back.
- AI automation: 20,000 lines pasted into a list no longer stop the app for 9 seconds.
- When the disk is full or closed for writing, the window says so. Buttons failed without a word.
- On a busy computer the window no longer loads itself again and closes the editor: the page and the app wait 30 seconds
  for each other, not 3.
- AI automation: the bar above a run stands in one line in a window of 1180 pixels and more, and what the run costs is
  no longer cut. **Start from a script…** and the deletes are in its menu.
- The **Device** field of a profile shows the processor to its end. `Ryzen 5 5600` was cut to `Ryzen 5`.
- AI automation: the steps of a run no longer scroll away from an earlier one that you read.
- AI automation: the words under a screenshot of a run say what the AI did there too, not only what it saw.
- AI automation: an emptied **Ask me after** keeps the sum that you had. It became $0.5 without a word.
- AI automation: rules for all tasks that you change in one tab of the app show in the other one. A letter typed there
  wrote the old rules back.
- Proxies that you add or choose while a check runs are checked too. They stayed `Not checked` without a word.
- A second press of **Check all** for the profiles of a proxy no longer breaks the first check.
- The window of a check shows the profile that you check, also right after you have closed another check.
- A button of a profile or a proxy that another tab has deleted says so. It did nothing before.
- When ABS does not download because the disk is full, the window says so in plain words.
- The editor takes a window size of up to 10000 pixels, as the API does. A longer number broke `GET /api/profiles`.
- **Tab** stays inside the editor of a profile and the window of a proxy. It went on to the page behind them.
- A narrow window shows the history of a profile, the profiles of a proxy, and the form and the results of AI automation
  whole. Buttons and columns were cut at 700 pixels.
- A long word without spaces goes on in the next line in the results, the export and the window of a proxy.
- AI automation: **Open the folder** is gone in a window that is open from another computer or from Docker, where it
  opened nothing.
- AI automation: an error of the AI that you chose before no longer stands under the new one.
- AI automation: the price of a rented number has its dollar sign, and the green words of a chosen task are easier to
  read.
- A closed window with a script no longer works on in the background.

## [5.0.0] - 2026-12-24

### Added

- **abs on Linux.** `antidetect abs install` works on Linux with an x64 processor, and the Docker image has abs inside.
  New profiles there show a PC of their own, Windows or Linux, in place of the server. Without a graphics card they take
  PCs with graphics inside the processor first: a site can measure that a GeForce is too slow.
- When Ubuntu does not let abs start, the error leads to the one file that an administrator has to add.
- A profile with a window opens on a Linux server without a display: it gets a virtual one by itself.
- **You see the mouse of AI automation.** Each screenshot of a run shows the way of the mouse, its clicks and where it
  stands, and in the window of a profile an orange dot moves with it. Sites do not see the dot.

### Changed

- In the Docker image each profile has a virtual display of its own, as large as the screen that its sites see. Profiles
  no longer take the focus and the clipboard from each other. For a running one the API says `"headless": "virtual"`
  in place of `false`.
- Profiles that the app opens without a window have real focus: one tab is active, the others are hidden, as for a
  person. Profiles with a CDP port stay as they were.
- The Docker image has the fonts of a desktop Ubuntu in place of those that Playwright adds.
- On Linux the app does not offer macOS as the system of a profile: sites see through it there. A script that asks for it
  gets a warning.
- **A profile that shows another Mac keeps one screen with a window and without.** The first start chooses it, profiles
  that you have used keep the one of their last start.
- The app no longer asks before a start in a window after one without it, or the other way round.
- Library: tabs have real focus with `headless='virtual'` too, and with a window on a Linux server without a display.
  `real_focus=False` keeps every tab active as before.
- The window of a profile that shows Linux leaves room for the panel of the desktop, some profiles open with another size
  of the window.

### Fixed

- A site could tell that a script drives the page: it could hear the events that Playwright sends there around each click,
  typed text and read element. That was so in AI automation, in the library and through the CDP port.
- A Windows profile on Linux and in Docker told sites that it runs on Linux: the Widevine module writes that into its first
  message. Protected video does not play in such a profile now, in a Linux profile it does.
- A Linux or macOS profile on Windows offered sites PlayReady, the protected video of Windows.
- A profile with a proxy showed sites the time zone of the computer when the service that finds the place of its IP gave no
  time zone. The app asks the next service now. When none knows it, the start ends with an error, unless the profile has a
  time zone of its own.
- Scripts that start at the same moment with `headless='virtual'` no longer share one virtual display. The browsers of the
  others closed together with the first one.
- The virtual display of a script that was killed closes together with its browser.
- A Windows profile with a window on Linux shows sites the same place of the window as Chrome on Windows.
- After a move of the data folder profiles of 1.x opened an empty browser at the old place. They find their cookies and
  logins at the new one.
- The app did not start with a file of an AI task that a power cut had left unfinished. Saved files are on the disk
  before they replace the old ones, so that a power cut does not empty them.
- Files that PowerShell 5.1 or an old Notepad saved again lost their profile, proxies or settings.
- The windows that delete a profile, its cookies or its browser data name the wallets of extensions: they go too.
- A line that is no proxy, such as `:8080` or `shop.example/list:80`, could get into the list of proxies. After the next
  start the page Proxies and `/api/proxies` stopped working, and no profile with a proxy could be added. Such a line is
  refused now, one that is in the list already stays there until you correct or delete it.
- Sites with an international domain name, such as `straße.de`, did not open through a proxy with a password.
- A proxy with a password that took connections and never answered filled the app with open connections until the profile
  was closed.
- One password of about fifty got an apostrophe in front in a .csv file with results: `'-4i2mA.#2IM6o#`. Values that a run
  has used stay as they are now, and a password that the app makes starts with a letter.
- A file with cookies pushed out a part of the cookies that you had imported before it, when the two had over 3300 together.
- Two lists of a shared task got mixed when the name of one was the name of the other with a number: `emails`, `emails 2`.
- No site opened through a proxy with a password when its host name has several addresses and the first one is dead,
  although the check of the proxy was green.
- Any site could learn the name of your computer, the same in all profiles, with one request that asks Chrome for a
  login by NTLM. The profiles do not answer such a request now, a login by NTLM or Kerberos does not work in them.
- After a guest window of Chrome in the window of a profile, the profile did not start again: an error after three
  minutes. After a second profile of Chrome it opened that one, without your logins, and in Google Chrome a site could
  get the real IP there through WebRTC. A profile always opens its own data now, and the menu of Chrome offers neither
  of the two.
- The app names the files of the data folder that are damaged and did not load. A script gets a warning when it makes a new
  profile in place of one with a damaged file.
- A damaged `legacy.json` stopped the app from starting, and a new note about a site erased the notes in a damaged
  `ai/sites.json`.
- After a power cut or a killed container the start of a profile could take 20 seconds and then kill the open browser of
  another profile. A reset or a deletion of such a profile said that it runs in another program.

## [4.2.0] - 2026-12-23

### Added

- **A schedule of every N minutes or hours** for AI tasks, on the days and within the hours that you choose, such as
  every 45 minutes from 09:00 to 21:00 on working days. After the app was closed such a task starts once, as soon as the
  app is open again.

### Changed

- **The page of a profile in the first tab starts with the answer**: ready to use, or what is wrong and what to do.
  Below it is what sites see, the place, the IP, the local time and the device, and beside it the proxy, the saved
  cookies, the last start and your notes about the profile.

### Fixed

- The page of a profile said that sites see the same as last time when the IP was another one in the same country.
- The list of proxies in the form of an AI task joined the name of a proxy and its address into one word.
- In a narrow window the fields of the schedule covered each other.

## [4.1.0] - 2026-12-23

### Added

- **Share an AI automation.** **Share…** gives a task to another person as a text for a messenger or as a file, and
  **Import automation…** adds it there. It takes the experience of the task along: your rules, what the AI remembers
  about the task and its sites, and the steps of the last good run. Your keys, proxies, profiles and runs stay with you,
  lists and typed values go only when you turn that on, and the window shows every text before it goes out.
- **Export of the results of AI tasks.** Pick the runs, the fields and their order, and get a file for tables (CSV or
  Excel), for scripts (JSON) or a line for each run, such as `email:password`. Copying works without a file. The task
  remembers your choice.
- **Move to another computer.** **Settings → Another computer** exports the settings, the AIs, the proxies, the AI tasks,
  the lists and the extensions into one file and imports it in the app there. Profiles and runs stay. The file has your
  passwords and keys in plain text.
- A task that has not started yet can be deleted from its form.

### Changed

- **Export…** has replaced **Save as CSV** in the results of AI tasks.

## [4.0.0] - 2026-12-23

### Added

- **abs on Windows 11.** The app downloads it with the first profile, for PCs with an x64 processor. It needs abs
  159.0.8154.113-3. Without a choice of your own in **Settings** new profiles start on it. Profiles on Google Chrome or
  Chromium stay there.
- **Another PC for each profile on Windows.** A new profile shows a PC close to yours: a graphics card of the same vendor and
  not a newer one, other cores and memory. On one IP it takes another number of cores first. **Change device** picks
  another PC or your own.
- Voices, microphone and speakers of a Windows profile follow its language on Windows too.
- **New IP** beside the IP in the table of profiles, for each profile whose proxy can change it. An open profile takes the
  new IP after a restart, its row has the button for it.
- **Values of a task in the names of its new profiles.** `Shop {email}` gives *Shop ann@mail.example*, any text and any value
  of the task but passwords and codes. The form offers them under the name.
- A warning when a site can tell the chosen device from your PC, in the profile and at each start.
- A warning when Smart App Control of Windows is on, in `install.ps1`, in **Settings** and in `antidetect abs install`. It can
  block the app and abs, they have no signature.

### Changed

- Extensions that programs of the computer add to Google Chrome do not get into new abs profiles. Profiles that you have
  used before keep theirs.
- On Windows the app offers no macOS and Linux devices: sites see through them there. A script that takes one gets a
  warning.
- `antidetect create --proxy` and the library save the proxy before a new profile, so its device is one that is free on
  this proxy.

### Fixed

- The start of a profile could end with an error of a library when a SOCKS5 proxy refused one connection.

### Limits

- On Windows abs was checked on one desktop PC with an NVIDIA card, not on AMD and Intel cards, not on laptops and not with
  Smart App Control on.
- A PC has few numbers of cores to show, five with an RTX 4060. On one IP Fingerprint Pro usually takes profiles with
  the same number for one visitor: give more profiles a proxy each.

## [3.3.0] - 2026-12-23

### Added

- **AI tasks from scripts.** `AiTasks` of the Python library and `POST /api/runs` of the local API start a task in your
  profiles, wait for its end, answer its questions and give back what it has found, its files and its steps. The runs show
  up in the window as all others do.
- **Start from a script** above the runs of a task shows the code that starts it, for Python and curl.

### Changed

- Pages and runs of the AI go on when the exit IP changes. A switch in **Settings** stops them until you agree.

### Fixed

- The buttons that answer a question of a run went away when a site sent a file meanwhile.
- The AI did not see the title of a tab, and *tell the title of the page* could end as unclear. So could a run that has
  downloaded a file.
- Some servers of OpenRouter put the answer of a model into another field. The run waited and could end as unclear.

## [3.2.0] - 2026-12-23

### Added

- **A board of the runs.** A start in several profiles shows a card for each run with its last page and the last words of
  the AI. The runs that wait for you come first, and you answer right in the card. Above the cards are the outcomes, the
  money, the time that is left and **Stop all**.
- **Try one first** starts one run alone. When it has ended, its page has the button for the others with their price and
  time.
- **A table of values**: a line for each run. Copy cells in Excel or Google Sheets and paste them, or open a CSV file.
- **A schedule**: a task starts by itself every day or on the days that you choose, with a random delay if you want one.
  A start that was missed, as the computer slept, waits for your click.
- **Messages** when a run needs you, its AI needs money or another key, a start has ended or did not happen at its time.
  The title of the tab counts the questions: *(2) ABS*.
- **Runs wait for their AI.** When a provider has no money, refuses the key, sets a limit or does not answer, its runs
  stop where they are. Add money and press **Go on**, or choose another AI for them.
- Runs that were broken off when the app closed go on after a click.
- The first task goes in three steps, its examples fill in the text and the values. Tasks can have names, and a long list
  of them has a search. **Start** downloads a missing browser.
- A repeat can run in the profiles that the runs have made before.
- Files that a site gives in a run stay in the folder of the run, and its steps name them.
- The app looks for a new version every four hours, **Check now** in the settings does it at once.

### Changed

- **One table for one task.** The columns come from the text of the task, so all runs write under the same names:
  *price*, *delivery cost*, *first delivery day*. What a task has to find is written down as soon as a page shows it, not
  at the end.
- **The check of a result** compares each thing that the task asks for with what was typed, chosen and pressed, and names
  what is wrong or missing. The same order sent twice is not called a success.
- An email, a phone number or the password of an existing account is never made up: the AI asks you.
- The AI works in tabs of its own. It neither reads nor closes yours, and a window that you had open stays open.
- A run asks before it starts from another country than the last time or without its proxy, and before it goes on with
  a new IP.
- **At once** counts the runs of all tasks together. A run whose profile is busy waits for it.
- A run keeps the values and the phone number choice that it was started with, also when you change the task meanwhile.
- Enter sends an answer, Shift+Enter starts a new line, and an answer that you have not sent yet stays with its run.
- The page of profiles shows where the AI works or waits, and **Stop** there asks first.
- Passwords are dots in the results, a button shows or copies one. The form shows the next password of a list only by its
  ends.
- **Results** add up the money and say of each run why it did not succeed or what it asks.

### Fixed

- AI: a slow site got the same order twice. It is sent once now, and its answer is waited for.
- AI: lists that a page draws itself, questions for a file, fields inside frames and a field that a site refuses without a
  word.
- AI: words far down a long page are found without many scrolls. Tiny and covered buttons are clicked at once, not after
  ten seconds.
- AI: a code by SMS goes into several fields in parts, and two messages at once are both read. Two runs that buy a
  number at the same moment never share one.
- AI: **Stop** ends a run also in the middle of an action that hangs. A number that is being bought then is given back.
- AI: **No** to more money ends the run, and the question comes after each limit.
- AI: India is not British Indian Ocean Territory: an option of a list is found by its whole words.
- AI: runs of one start no longer get the same made-up value, and a password field is known in any language.
- AI: notes that you correct while a run works stay as you wrote them. The remembered way of a task stays when a run
  fails because of its account.
- AI: a browser that was closed in the middle of a run is named, and **Go on** opens it again.
- AI: **Repeat 3 unsuccessful…** no longer takes the other profiles out of the task.
- AI: a deleted profile no longer keeps a task from opening, and *Shop 10* stands after *Shop 2*.
- `humanize=True` scrolls to an element in a frame below the window and clicks it.

## [3.1.2] - 2026-12-23

### Fixed

- Fixes of stability. Update and restart the app.

## [3.1.1] - 2026-12-23

### Added

- **Phone numbers of 5sim, picked by hand.** Choose **5sim number** for a value such as `{mobile}` and **5sim code** for
  `{code}`. A panel shows services, countries and operators with their prices, the share of delivered messages, the
  stock, your balance and how many numbers it is enough for. A task that only says in words to rent a number asks you
  for one now.
- A password of a task has a shortest and a longest length, and you choose its symbols.

### Changed

- `humanize=True` and the AI type without typos. `{'settings': {'typing': {'mistake_multiplier': 1}}}` brings them back.
- A start of a task in several profiles can rent numbers too, it asks you before each one.

### Fixed

- AI: a phone number could lose a digit when the model copied it by hand. A copy with a slip is not typed any more, and
  after typing the app looks at the field: a phone number or a word with a missing digit or letter is typed again.
- AI: a check box that a page draws itself is clicked under its own layer or on its label, and the number of an icon on
  the screenshot stands beside it. It covered the tick, and the AI took it off again.
- AI: the menu that opens after **From a list** no longer closes by itself.
- On a Mac, sites behind a proxy stopped opening for seconds with several profiles at once. macOS gives a program 256
  open files, the app asks for more now.
- **Update and restart** installs a version that came out minutes ago on a Mac whose app runs on a Python for Intel. uv
  took the list of versions from its cache and installed the old one again. 3.0.2 and 3.1.0 can still do this once:
  wait ten minutes and press it again.
- The app offers a new version only when it can be installed already, and never a withdrawn one. An update that did not
  install says what to do, its output stays in `logs/update.log`.
- An app with a fixed version, such as `antidetect==3.1.0`, shows the command that updates it instead of a button that
  changed nothing.

## [3.1.0] - 2026-12-22

### Added

- **AI automation.** Write a task in plain words, and an AI does it in the browser with human input, in your profiles or
  in new ones that it makes for the task. A repeat follows the last good run and asks the AI only where a page is new.
  The guide is in [docs/app.md](docs/app.md#ai-automation).
- **The AI of your choice**: OpenRouter, Venice, a model on this computer with Ollama or LM Studio, or any provider with
  the chat API of OpenAI. Connect several and pick one for each task. A run stops and asks when it costs more than you
  allow.
- **Values of a task**: a word in {braces} is typed for each profile, taken from a list, made up by the AI or a new
  password. The AI gets the names of passwords, never their texts, and a site that the task does not name gets them
  only after you say yes. Payment cards are unsafe for now: a number can be typed wrong or reach the AI.
- **Results** of all runs in one table with their outcome, what they found, the values they used and the cost, also as
  CSV. Each run keeps its steps, screenshots and the talk with the AI.
- **Codes by SMS** with a key of 5sim: a task in one profile rents a number, waits for the message and cancels a number
  without one. In several profiles at once it asks you for each number.

### Changed

- The app is called ABS in its window and has a logo.
- `myuri`, the human input of `humanize=True`, comes with the package. `antidetect[humanize]` still installs.

### Fixed

- `humanize=True` types a text without letters, such as a phone number or a code, without typos. A field that takes only
  digits dropped the wrong letter, and the correction then deleted a right digit.

## [3.0.2] - 2026-12-22

### Added

- **History of a profile.** **History…** in its menu shows what sites saw at each start: the exit IP with its country,
  the device, the browser, and what changed since the start before. Starts from scripts are in it too. In the API
  `GET /api/profiles/{name}/history`, in Python `Profiles().history()`.
- **Cookies in and out of a profile.** **Cookies…** in its menu takes JSON of Cookie-Editor or EditThisCookie, a
  storage state of Playwright or cookies.txt, and saves any of the three. A closed profile stays closed: its browser
  reads and writes them without a window and without a request. In the API `GET` and
  `PUT /api/profiles/{name}/cookies`, in Python `Profiles().read_cookies()` and `save_cookies()`, in a terminal
  `antidetect cookies`.
- **Extensions of each profile.** **More settings → Extensions** lists them by name, and **Add extension…** takes a
  .crx, a .zip or a folder and says what it can do. One that you add for a profile does not load in the others, and a
  newer file keeps the id and the data. In the API `extension_names` and `GET /api/extensions`, in Python
  `Profiles().add_extension()`. The `extensions` folder works as before.
- **Google Chrome and Chromium without a window no longer call themselves `HeadlessChrome`**, in no page, worker or
  request. They have the client hints of the browser and a usual monitor in place of 800×600, and on Linux they need
  no display. What a site can still notice is in
  [docs/library.md](docs/library.md#google-chrome-and-chromium-without-a-window), the app warns about it on a Mac and
  on Windows.
- **Sessions by themselves.** Paste the address as your provider shows it: the app knows 36 providers by the host, 16
  more than before, and gives each profile an id of its own.
- An address with a session id in it works with any provider: the first profile keeps its IP, the next ones and a
  **Clone** get their own id in the same place, and **New IP** puts a new one there.
- A check asks for the exit IP twice and says when the proxy changes it with each request.
- When you give a proxy to profiles, the app tries the login with the id at once. A provider that refuses it gets the
  login you pasted, and the app says so.
- **Check…** names an extension that can let WebRTC past the proxy in Google Chrome or Chromium, and says when the
  exit IP belongs to a data center: sites block such an IP or ask for a captcha more often.
- **Create profiles…** asks which system the new profiles show, counts them while it makes them, and warns when the
  proxies have one exit IP.
- An open profile on an older abs than the installed one offers **Restart to update**, and one whose proxy did not
  answer says that pages will not load until it does.
- The app says when a newer version has opened its data folder.
- macOS profiles know the updates of November and December 2026.
- `docker compose up --build` on arm64 makes an image with Google Chrome too: on a Mac with Apple silicon both
  browsers run without emulation. The published image is for amd64.
- With abs 159.0.8154.113-2 Google voices speak in Windows, Linux and macOS profiles, `LanguageDetector` works, and
  `hyphens: auto` breaks words with the dictionaries of Chrome. Each profile downloads 0.4 MB and 1.1 MB for the last
  two, once.
- **A window without saved tabs opens with the page of its profile**: the way through the proxy to the exit IP, the
  local time, the device that sites see, the number of cookies and what changed since the last start. Sites cannot
  read it. **Settings → Behaviour → New window** opens the new tab page or your own pages instead.

### Changed

- **A new profile shows a device that no other profile has**, and among the profiles on one exit IP another number of
  CPU cores first: Fingerprint Pro usually takes Macs with one number of cores on one IP for one visitor.
- **New fingerprint…** remembers its switches **Also delete cookies and logins** and **Also take a new IP**. Its text
  no longer changes when you turn them, and it says how many of the chosen profiles lose cookies.
- **New fingerprint** never brings the same device back while another one is free. A profile on Google Chrome or
  Chromium counts as this computer, in new devices and in **Alike**.
- **A window of a Windows or Linux profile of abs is never larger than the screen of the profile.** On a bigger
  monitor the green button and stretching by hand stop there, full screen still fills the monitor. Popups and
  Picture-in-Picture stay inside that screen too. They showed the size of your monitor before. Needs abs
  159.0.8154.113-2.
- The canvas picture of Windows and Linux profiles changes once with abs 159.0.8154.113-2: the noise leaves more
  pixels alone, and Linux profiles draw text with the outlines and the shades of Chrome on Linux.
- Without a window `window.print()` of abs waits 1.5 to 4 seconds and ends with `afterprint`, as when a person cancels
  the preview, and `document.hasFocus()` is true from the first script of a page.
- **Connect a script…** shows the CDP address of the profile first, with a button that copies it, and a part of the
  code can be selected in the window of the app. The Python examples and guides use the async API of Playwright. The
  separate examples for Patchright are gone: it takes the same code.
- **Keep one IP** shows only where there is something to choose. The line under the proxy says whose IP the profile
  has, and the check shows the IP.
- The local API answers `active` and the name of the provider for the new providers, and `own` for a login with a
  session id of an unknown one. It was `unknown` before.
- Without a proxy a site that may see your location gets the error `POSITION_UNAVAILABLE` from abs, and no silence.
- The app copies profiles, proxies and settings before the first start of each new version. 3.0.1 made no copy for a
  small one such as this.
- Copies of the browser driver that nothing has used for 30 days are deleted.
- The log of the app is `logs/app.log`. Versions before 3.0 could write proxy passwords into `gui.log`: the app offers
  to delete the old logs. Change these passwords if you sent such a log to anyone.

### Removed

- **Proxy traffic**, the two modes that cut ads, pictures, web fonts and video: sites could see them, and pages broke.
  Profiles that had one of them on load everything again. Take `save_traffic` out of your scripts: the library and the
  local API answer it with an error. The local API still takes settings that 3.0.1 saved with `"save_traffic": "off"`.
  The app no longer uses the folder `~/.antidetect-browser-solution/components`, you can delete it.

### Fixed

- **Update and restart** did nothing when the page of the app was closed before its browsers. So did **Quit**.
- Extensions from the Chrome Web Store stay on beside your unpacked ones. A broken unpacked extension no longer stops
  the start, a warning names it.
- A window of Google Chrome or Chromium fits into the display. On a small screen, and under the taskbar of Windows, a
  page saw a window larger than its screen.
- **Keep one IP** with a provider that takes the IPv6 of a session from other homes, such as ProxyEmpire: the profile
  goes out by IPv4 only. Before, one site saw one address and the next site another. A site that has only IPv6 does
  not open in such a profile.
- **Check…** no longer calls the IPv6 of the proxy a WebRTC leak.
- Windows: Google Chrome without a window starts when the app runs as administrator. Chrome started itself again
  without these rights, and the profile failed with "Failed to launch the browser process".
- Windows: the first page of a Chromium profile could stay empty or fail with `ERR_ABORTED`.
- Windows: a start with a debugging port could fail with `Permission denied: DevToolsActivePort`.
- Windows: the own window of the app has the icon of the app, not the one of Python, and on a laptop it no longer ends
  below the screen: it opens maximized when it does not fit.
- Linux: dates and numbers of Google Chrome and Chromium pages follow the language of the profile, not of the
  computer.
- Google Chrome has its 19 Google voices, and the voices of Windows profiles stand in the order of Windows.
- A system that forbids the sandbox of Chromium, such as Ubuntu 24.04, gets an error that says what to do.
- On Linux Chromium without a window has no WebGL, as Google Chrome. Its software renderer told sites that they see a
  bot.
- On a Mac with Apple silicon and macOS 15 the app from Applications ran through Rosetta. With a Python from
  python.org it closed at once, with any other one Google Chrome profiles started slower and gave sites another audio
  value than from a terminal: theirs changes once.
- The app opens from Applications on a Mac with macOS 15 or 26 and without Rosetta. macOS did not open the app of
  3.0.1 there and does not open a new one in its place, so the app has the name "Antidetect Browser Solution" on such
  a Mac.
- On a Mac with Apple silicon an app on a Python for Intel starts Google Chrome without Rosetta. Heavy pages timed out
  there. Sites see another audio value of these profiles once. **Update and restart** also moves such an app to a
  Python for Apple silicon.
- Keys and clicks right after a navigation no longer get lost in a window: the library and the CDP relay wait until
  the page shows its first text or picture.
- `antidetect start` closes the browser on `docker stop`, so the last cookies stay. SIGTERM also ends the window of
  the app.
- Quitting the app during **Check…** leaves no browser and no copy behind.
- A browser behind a proxy with a password closes at once, also while the proxy still connects to a site. It took two
  seconds more, and a script printed errors about pending tasks.
- A profile that another program deleted no longer comes back empty.
- A data folder that is read-only or full no longer stops the app.
- A profile that another computer has open on a shared folder does not open a second time, and the error names that
  computer. On a Mac the same profile could open twice after the Mac had got another name.
- `context.service_workers` of the library no longer lists the workers of Chrome itself.
- A link on a site can no longer open an address of the local API, and a token takes any characters.
- `GET /api/info` has the version of Google Chrome on Linux and Windows too.
- No needless question about the screen after **New fingerprint**, and **Bring it back** is right after a start in
  2.10.
- New profiles go to abs again after Google Chrome is installed, when the app had picked Chromium by itself.
- "IP changes with each request" stays after a start of the profile.
- After Escape in the question before a start the focus goes back to **Start**.

With abs 159.0.8154.113-2:

- Windows and Linux profiles no longer show the math library of macOS: `10 ** 23`, `Math.atan()`, `oklch()` colors,
  `calc()`, `DOMMatrix`, arcs of SVG, pen angles and Web Audio give the last digits of Chrome on that system.
- On a Mac the clock of a Windows profile moves as on Windows. `Date.now()` drifted against `performance.now()` as
  only on a Mac, by the same amount in every open profile.
- `setTimeout()` of 32 ms and more is 10 to 15 ms late in a Windows profile, as in Chrome on Windows. It was 1 ms late
  as on a Mac, and one line of JavaScript could see that.
- The noise of the canvas no longer gives a color channel that both colors share another value: a red text on blue had
  pixels with green, and one Windows or Linux profile in three had such a red triangle in WebGL. The edge of a flat
  shape there almost always keeps its exact shades.
- A canvas copied to a WebGL texture has the noise too. A page read the same picture in every profile of your
  computer.
- The location of the proxy comes back after a script has set another one and left.
- A function can call itself as many times as in Chrome on your Mac. The number fell with the length of the
  fingerprint.
- Without a window the frames of Windows profiles and of other Macs come at the rate of a display of their own. A
  timer gave every profile the same rate, exact to the microsecond.
- A profile on a network drive that is away no longer stops the others: they opened, but no page loaded until the
  drive answered.
- `LanguageModel` and `Summarizer` answer for the computer that sites see, not for a Mac with 8 GB of memory.
- Speech recognition ends as in Chrome when nobody speaks, not with a network error.
- A Linux profile has a default voice, and a Microsoft voice of a Windows profile speaks its own language.
- A push subscription has the address of the stable Chrome.
- Windows 10 profiles show an empty box for emoji and scripts that came with Windows 11.
- Windows and Linux profiles scroll, paste, drag and edit as on these systems: the middle mouse button, PageDown and
  Ctrl+End, the space after a double click, the HTML of a paste, Ctrl+Y and Shift+F10. Cmd shortcuts did not change.
- A Linux profile names the version of Chrome that Google released for Linux, 159.0.8154.112 now, and no version that
  Linux never had.
- The logo of Apple in `Georgia` and other fonts, `XRSession.end()`, `-webkit-font-smoothing`, scroll bars,
  `MS Sans Serif` and other small traits no longer tell that a Windows or Linux profile runs on a Mac.
- `local()` and the width of a text find the same fonts in a Windows profile as on Windows: the icon fonts have no
  letters there, and Javanese Text and four more have.
- Thai, Chinese and Japanese text of a Windows profile has the widths of Windows. A popup, a window on half of the
  screen and Picture-in-Picture have the frame and the place of Windows.
- `page.pdf()` failed after a page had called `window.print()` without a window, and `window.print()` of a PDF in a
  frame crashed the tab.

## [3.0.1] - 2026-12-22

### Added

- ProxyEmpire: the app adds the session id to its logins by itself, without a session template.

### Fixed

- **Keep one IP** turns on by itself in the app when a profile gets a proxy that takes a session id, and
  when you save a session template for a proxy. It stayed off before: a rotating proxy gave another IP
  with each request, and the form of the first profile did not show the switch at all.
- A login of SOAX with `stateful-` or `-s-` and one of Oxylabs with `-sessid_similar_ip-` stay as they are:
  the app added a second session id to them.
- A check of a proxy that refuses the login asks it once. It sent the wrong login three times, and a
  provider can lock an account for that.

## [3.0.0] - 2026-12-22

### Added

- **A new interface.** The first start asks only for the browser and a proxy. The editor of a profile
  is a panel next to the table and saves what you change by itself, as do the settings. abs is the
  first choice where it runs. Filters show running profiles and problems, the search finds names,
  tags, notes, IPs and proxy logins, and a profile shows "Stopping" until its browser is gone.
- **Proxies with their profiles under them.** One row for each address, with the exit IP of every
  profile, "New IP" for one or all of them, and one dialog that gives a proxy to many profiles and
  says before the click which proxies it replaces.
- **One address opens a profile for a script.**
  `ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true` starts the profile, connects
  Playwright, Patchright or Puppeteer to it and closes it when the script ends or crashes. When it cannot
  start, the error of the client says why. `/cdp?os=windows` without a name gives a new computer that is
  gone afterwards. `examples/` has a ready script for each client and task in Python, Node and bash.
- **A guide for scripts and agents**, `docs/agents.md`: one page with all that a working script needs.
  The app serves it at `/llms.txt`, give that address to the agent that writes your scripts.
- **The local API does what the window does.** `PUT /api/profiles/<name>` makes or changes a profile with
  any field of it. Others copy it, draw another device, show what sites see, check the profile, wait
  for a state and manage proxies. Every error has a stable `code` and says what to do. `docs/api.md`
  starts with a script that works and has a recipe for each task.
- A profile, the log and the library warn when a site can notice the browser, such as Google Chrome
  without a window.
- Library: `Profiles` finds, changes, copies, resets and deletes the saved profiles.
- **Check…** in the menu of a profile reads what a page sees in a copy of it and links each problem to
  the setting that fixes it: proxy, exit country, time zone, WebRTC, identity keys, extensions, equal
  devices.
- **Alike**, a filter next to Problems: profiles that show sites the same device, with **New devices…**
  for the ones you pick. It does not pick profiles with browser data, **Undo** puts the old devices back.
- **New fingerprint…** warns before it changes a profile with browser data, **Bring it back** in the same
  dialog returns the fingerprint that sites saw before.
- **Connect a script…** in the menu of a profile: ready code for Playwright, Patchright, Puppeteer and
  curl.
- **Start without a window** for one or all selected profiles on abs, the row says "Running, no window".
- The app asks before a start that sites would see as another place or screen than the last one: your own
  IP instead of a proxy, another country, no window after a window or the other way round. The API, the
  command line and the library never ask.
- **The app looks after its own updates.** Before the first start of a new release it copies all
  profiles, proxies and settings into `backups/before-3.0.0` of the data folder, with a note how to
  take them back. Cookies stay in their folders and are not in the copy. The app says once which
  version runs now, with a link to its changes, and why an update did not install. From 3.0.0 on
  **Update and restart** opens the profiles that had a window again.
- **Logins bound to the browser** (experimental): `"bound_keys": true` in the fingerprint keys of a
  profile lets a site bind a login to it, as Chrome does on a Mac and on Windows 11 (Device Bound
  Session Credentials). Off by default: the cookies of such a login do not work outside the profile.
  Needs abs 159.0.8154.113-1.
- "What sites see" names the noise of canvas and WebGL, and the choices of the device, screen, time
  zone and language can be typed.
- A profile whose own identity keys abs cannot take says so. With an unknown OS in `platform`, also one
  written into `profile.json` by hand, no abs starts: older ones showed the real computer.
  abs 159.0.8154.113-1 does not start with a broken identity file either. The editor and the library
  refuse such keys at once.
- New abs profiles with a Windows or a Linux device get a PC put together part by part: the seed
  draws the graphics card, then a processor, memory, a screen with its scale and a version of
  Windows that PCs with this card have. Windows has over 19 000 different PCs in place of 101.
  Profiles from before keep their device; **New fingerprint** gives them a new one.
- Windows and Linux devices name their camera, microphone and speakers as such a PC does, and
  Windows ones have the voices of the profile language and, on a share of the PCs, the fonts of
  Microsoft Office. Before, a page allowed to use the camera read the names of the real devices.
  With abs 159.0.8154.113-1 the microphone and speakers of a Windows device have their names in the
  profile language: `Mikrofon (Realtek(R) Audio)`.
- New macOS profiles of abs on a Mac show another Mac than yours, so sites no longer link them by
  the same chip, cores, memory and Dock: the seed draws a chip of the same GPU generation in the
  same model with its cores and memory, a macOS version, a Dock, a full battery and the names of the
  camera, microphone and speakers. Headless mode gets the display of that Mac too, a window stays on
  your own. `device='host'` shows your real Mac, a Mac model of the list now works on a Mac. Needs
  abs 159.0.8154.113-1. Profiles from before keep your real Mac.
- **Plain Playwright and Puppeteer no longer show up through the relay `/cdp/<profile>`.** It
  filters their CDP commands: traps in console messages do not fire, the page has no variables of
  the client and sees the theme of the system.
- Library argument `restore_tabs`.
- **One proxy for many profiles, each with its own exit IP.** A proxy with a range of ports,
  `203.0.113.7:10000-10099:user:pass`, gives every profile a port of its own, a provider with sessions
  a session id of its own. Nobody edits the proxy per profile. A profile keeps its port or session
  after a restart, a copy of a profile gets another one.
- **A new profile takes a device that your other profiles do not show yet**, also with **New
  fingerprint**. Fingerprint Pro takes two profiles with the same Mac on one IP for one visitor.
- **Keep one IP** (experimental): sticky sessions for a rotating proxy, also `antidetect sticky <name> on`,
  `sticky_session=True` in the library and `/api/profiles/{reference}/sticky`. The app knows the login
  formats of 19 providers, taken from their documentation, and takes a template for others. **New
  IP**, `new_ip=True` and `/sticky/renew` take another session, port or rotation link, and keep the
  old exit until the new one works.
- A rotation link in a pasted line, `1.2.3.4:80:user:pass https://provider.example/change?key=…`, goes to
  the proxy.
- `antidetect reset <name> …` and `POST /api/profiles/{reference}/reset` delete the browser data of
  profiles. `--keep-ip` and `keep_exit=true` keep the exit IP.
- A failed proxy check says what is wrong: the server, the login, the used up traffic, too many
  connections or this one exit.
- **Proxy traffic** in the profile, `save_traffic='careful'` or `'maximum'` in the library, off by
  default. Careful blocks ads with the ad filter of Chrome: eight big sites took about a fifth less.
  It also keeps up to 1 GB of cache and no longer downloads AI models, and a new profile takes the
  parts of the browser that other profiles have downloaded: 20-60 MB less at its first start.
  Maximum also cuts pictures, web fonts, video and audio, except those of captchas: about half
  less. Sites can look worse or stop working, and some bot checks can trust the browser less.
- A warning in the GUI, the logs and the library when an extension of a profile with a proxy may
  change the proxy, and in the library when `device` has no effect on this computer.

### Changed

- **Library:** a saved profile no longer opens the tabs of its last run by itself, and its script no
  longer changes the tabs that the GUI saved. `restore_tabs=True` brings that back. `start_urls`
  opens on every start.
- **`antidetect gui --host 0.0.0.0` needs a token** (`--token` or `ANTIDETECT_TOKEN`): without one
  the app does not start. In a container it only warns.
- **A profile whose saved proxy was deleted does not start** until it gets another proxy or none.
  Before, it started without a proxy and showed the real IP.
- **A new profile of the local API, the relay, the command line and the library is on abs** when abs is
  installed and Settings names no other browser. Before, it was on Google Chrome. Saved profiles keep
  their browser. For Google Chrome say so: `Antidetect(browser='chrome')`, `{"browser": "chrome"}` in the
  local API, `antidetect create shop --browser chrome`.
- **Going back from 3.0 to 2.10 needs no preparation**, and 3.0 takes up its port ranges, sessions and
  traffic settings again after it. In 2.10 all profiles of a port range go out through its first port,
  a profile of a deleted proxy has the proxy `deleted.invalid` and does not start, logins without an
  expiry date end at the first start, and abs profiles made by 3.0 show another computer.
- **Behind a proxy Google no longer hears the country of your computer.** At every start Chrome asks
  www.google.com whether AI Mode is available and names a country: it was the region of your system
  settings, the same in every profile. Now it is the country of the exit IP. Sites never saw it.
- **Web pages of other sites get no answer that they can use from the app.** Without a token it now also
  refuses requests without an `Origin` header, such as pictures and frames, and their `fetch` fails as
  on a port where nothing listens. A link to the app still opens it. A site can still find out that some
  program listens on the port.
- **Local API:** an unknown field or parameter is an error that names the known ones, it was ignored
  before. The relay says why it refuses, 404 for an unknown profile and 409 for a closed one, and not a
  bare 403. `start` of a profile that is open in another program answers 409 instead of 500.
- A browser that a script opens through `/cdp` starts with the `start_urls` of the profile and leaves its
  saved tabs alone. `POST /api/profiles/{reference}/start` still opens them.
- Chrome and abs profiles, old ones too, follow the field trials that Google runs in every Chrome 157
  to 160: a page finds `navigator.globalPrivacyControl` with `false` and no fenced frames, as in a
  Chrome that people use.
- abs 159.0.8154.113-1 answers `browserBoundKeyHardware` of secure payment confirmation as the computer
  of the profile does: true on a Mac and on Windows 11. It said false everywhere.
- Without a window a permission request that nobody answers stays open in abs 159.0.8154.113-1, and a
  file dialog closes after 1.5 to 4 seconds, as with a person. Both ended within milliseconds, and the
  refusal stayed in the profile. Give a script the permission with `grant_permissions`, or refuse all
  with the switch `--deny-permission-prompts`.
- abs adds no noise to audio by default: a page could find it with a constant signal. A profile
  turns it on with `{"noise": true}` in its identity keys, with an older abs with
  `{"disable_spoofing": null}`.
- abs 159.0.8154.113-1 adds no noise to the canvas and WebGL of a profile that shows a Mac model on a
  Mac. Profiles with the real hardware of the computer and those with a Windows or Linux device keep
  it. The canvas of every profile changes once with this abs.
- abs 159.0.8154.113-1 closes more traces of the computer by itself, and the app no longer starts it
  with switches for them. An own build of abs from the settings has the abilities of its version, as
  its `abs.app` states it.
- **Reset browser data** and the delete of a profile take the cache of compiled shaders with them,
  which abs 159.0.8154.113-1 keeps for each profile in the cache folder of macOS.
- **Reset browser data takes a new exit IP too**, where the proxy has one to give: another session or
  another port. It does not wait for the proxy. A proxy with one IP, a mobile proxy and a session id
  of your own in the login stay as they are.
- A new IP of a mobile proxy changes it for all its profiles, so the local API and the command line
  refuse it while others are open and name them.
- A rotation waits until the proxy has a new exit IP and says when it has not changed.
- **Logins without an expiry date stay after a restart.** Many sites keep the login in a cookie that
  Chrome deletes at its next start, so a profile was logged out there each time. A profile now goes
  on with its last session, as with "Continue where you left off" in Chrome. On Windows and Linux
  the first start of a profile turns that setting on.
- **Scripts on the relay `/cdp/<profile>` run in a world of their own.** `evaluate`,
  `add_init_script` and exposed functions see the document, but not the JavaScript variables of the
  page, with patchright too. Console events have only text, `pageerror` events do not come,
  `set_viewport_size` and `emulate_media` have no effect, `Debugger.enable` answers with an error.
  `/cdp/<profile>?raw=true` is the relay of before. `cdp_url` has no filter.
- **Dialogs wait like in a real browser.** `alert`, `confirm`, `prompt` and "Leave site?" stay open
  in the window of a profile started from the app until you answer them. In the library and without
  a window a dialog that no `dialog` listener takes closes after 1–3 seconds, 4–6 with a CDP port.
  Before, each closed in a few milliseconds, which a page can measure.
- Pages see the theme, contrast and reduced motion of the system. Before, they saw the light theme
  on a dark system. `page.emulate_media` still changes them.
- Library: `context.service_workers` lists only the workers of extensions, and screenshots keep the
  text cursor unless `caret='hide'`: a page could notice both.

### Fixed

- The first script of a page knows the window: `outerWidth` was often 0, a sign of a browser without a
  window. It is 0 only where Chrome has it too, such as after a reload. Needs abs 159.0.8154.113-1.
- Popups open in the size that the page asked for. The size of the profile window went to every window:
  a sign-in popup of 500×400 opened at 1536×930. Without a window a Mac profile has its whole screen,
  popups were cut to a quarter of it.
- On a Mac the first window of a new Windows or Linux profile opens at a place of its own, it was one
  place for all of them. Without a window it opens where Chrome opens it on such a PC.
- Without a window the first paint of a page comes together with its text, as in a window.
- Sines and cosines of a Windows or Linux device have the last digits of such a PC and not of a Mac, in
  `DOMMatrix`, on the canvas and in CSS. Its text is no longer hyphenated with the dictionaries of macOS.
  Links have `hrefTranslate`, as in Google Chrome. The CSS color `SelectedItem` no longer shows the
  highlight color of your Mac. All with abs 159.0.8154.113-1.
- `grant_permissions` refused every permission outside its list, which a page can read. It now leaves
  the others alone, in the library and through the relay.
- When no other Mac is left for a new macOS profile, it repeats a model with another version of macOS or
  another Dock.
- An upgrade of 1.x profiles that was stopped in the middle goes on without double profiles, and two
  programs that start at once convert them once.
- A failed download of abs leaves no files on the disk. The app checks the free space before it
  downloads abs, an update keeps the build that a profile runs from, and two programs no longer install
  abs at once.
- Docker: a profile that was open when its container was replaced did not start in the next one, and two
  containers on one volume could open one profile at once. Now the next container opens it, a second one
  gets an error with the name of the first, and `docker stop` closes the browsers: the last logins stay.
- Windows: `install.ps1` asks to quit the app while it is open. Windows does not replace the files of a
  running program.
- On a Mac with Apple silicon `install.sh` could take a Python for Intel, such as one that Homebrew left
  from an older Mac. Google Chrome then ran through Rosetta: it started 4 seconds later, and pages got
  another audio value than from Google Chrome on the same Mac. Run `install.sh` again to move to the right
  Python, the update button keeps the old one. The audio value of Google Chrome profiles changes then,
  abs and Chromium profiles stay as they are.
- Without a proxy a profile leaves an IPv6 address that does not answer as soon as Google Chrome does, and
  not after 300 ms.
- Windows devices of abs on a Mac lacked over 20 fonts of a new PC: Calibri Light, Yu Gothic Light, Sitka
  Banner and other faces that Windows 10 and 11 install by themselves. iphey.com called such a
  profile unreliable. Sans Serif Collection shows up from Windows 11, SimSun-ExtG only on 24H2.
- Chrome and Chromium behind a proxy sent DNS lookups of some hosts past it, such as those of
  WebRTC servers. abs connected to the DNS services of Google and Cloudflare past it when the
  system uses their servers.
- Cookies of the last 30 seconds were lost when Chromium quit by itself, as with Cmd+Q, and now and
  then on Ctrl+C in a terminal. The app now waits until the browser has saved everything.
- On a Mac a switch of a profile between Chromium and Chrome or abs deleted all its cookies. They
  and saved passwords now move to the other browser.
- Tabs opened in the last second before a stop are saved, and a window with many tabs no longer saves
  only part of them while it closes.
- A `data_path` or `--data` with `..` in it made abs show the real computer instead of the identity
  of the profile.
- Logs could hold the password of a proxy in the text of an error, and the token of the app from a
  mistyped address. Files that 2.10 wrote into `logs/` of the data folder can still have such passwords:
  delete them before you show them to somebody.
- Two programs that changed the proxies or one profile at once, the GUI and a script, lost each
  other's changes, and a proxy that a script gave to a profile was not used by the open GUI: the
  browser started on the real IP. A broken `proxies.json` or `settings.json` is set aside with the
  ending `.broken-…`.
- Windows: the list of time zones in the editor was empty.
- Delete refuses while the profile is open in another program, as Reset does. Before, it deleted the
  data under the open browser.
- `humanize` in a window lost the first letters after `goto`: Chrome drops keys and clicks that come
  before the first paint of a page. It now waits for that paint.
- `humanize` on a Mac: `fill()` of a Windows or Linux profile wrote after the old text of a field in
  place of it.
- The first `run.sh` after an update from 1.x stopped with `venv/bin/python3: No such file or directory`,
  or took the old Python of macOS where a newer one is installed. `run.bat` picks a new enough one too.
- Two starts of a profile at once and a stop: the second start opened the browser after the stop.
- An error of a rotation link showed the link with its key.
- Library: `new_ip=True` on a proxy that has no other IP did nothing without a word, now it warns.
- Stop and Delete work while a profile starts, a start right after a stop waits for the old browser,
  and a cancelled start leaves no process behind.
- Tabs that failed to load are saved with their address, not as an error page.
- Windows devices show the WebGL limits and extensions of Direct3D 11, the font Marlett and
  `navigator.cpuPerformance` of their processor, and no `BarcodeDetector`. Linux ones have no
  Web Bluetooth, `navigator.share` and AAC encoder.
- `go_back` and `go_forward` ended with a timeout when Chrome took the page from its back/forward
  cache.
- The service worker of a site stops when it is idle, as without automation.
- `monospace` is Menlo and not Courier in Chrome without a window on a Mac.
- A CDP client can answer dialogs of a profile without a window: the app closed them first.
- The first tab has focus without a window.
- `humanize`: `fill` works for date, color and range fields, raises an error for a read-only one, and
  types a line break as Shift+Enter, so a chat does not send half of the message.

## [2.10.0] - 2026-12-18

### Added

- The editor of a profile shows what sites see: the device with its graphics card, CPU cores,
  memory, screen and window, the noise of canvas, audio and WebGL, and the IP, timezone, languages,
  geolocation and WebRTC from the last check of the proxy. On the OS of the computer it shows the
  real hardware, with the memory rounded as Chrome rounds `navigator.deviceMemory`.
- **New fingerprint** and **Reset browser data** in the menu of a profile and for selected
  profiles. A new fingerprint draws a new seed and the Auto device of the newest list and drops the
  keys of the old graphics card; a reset closes the browser and deletes cookies, logins, history,
  cache and saved tabs. A 1.x folder stays on disk, the profile gets a new empty one. Both at once
  is a fresh start. Google Chrome and Chromium show the real device and get no new fingerprint.
- Copy and edit a proxy from the Proxies page, the menu of a profile, the proxy picker and the
  editor. Copy puts the address with the password on the clipboard, also when the app is open by
  a plain `http://` address of a server, and the notice shows it masked.

### Changed

- The editor keeps only the main choices in sight: name, proxy, browser and OS. The device, the
  location and WebRTC, and the advanced options fold away.
- The Proxies and Profiles tables fit a window 1280 px wide: long addresses and IPv6 exit IPs are
  cut with the full value in a tooltip, and the actions stay pinned on the right. The scroll bars
  are dark in the dark theme.
- A new address of a proxy drops its old check, so a start does not take the location of the old
  address. A check that runs while the address changes is dropped too. Another saved proxy with
  the same address is refused.
- **Hand out** of the Proxies page is now **Assign to profiles**.

### Fixed

- The editor kept a language or timezone of a profile that is not in its lists: it saved them
  empty.
- The search of the Proxies page no longer finds a proxy by its password.
- A clone keeps **Save memory**.

## [2.9.0] - 2026-12-07

### Added

- The bench visits six commercial bot protections: the Cloudflare challenge, Cloudflare Turnstile,
  DataDome, Akamai Bot Manager, HUMAN and AWS WAF. They judge the IP address as well, so the table
  compares browsers on the same connection.

### Changed

- abs 159.0.8154.59-7 measures text on a Windows device as Windows does: Calibri, Cambria, Consolas
  and Segoe UI have the widths and line heights of the Windows fonts, so font preferences, canvas
  text and lists of fonts by width no longer show a Mac. Pixelscan reports a Windows and a Linux
  device as consistent: it stopped at «Collecting Data…» on Windows and found masking on Linux.
- A Linux device shows the WebGL limits, extensions and shader precision of the driver of its
  graphics card, NVIDIA or Mesa for AMD and Intel, instead of those of the Mac.
- A window of a Windows device that is not maximized counts the frame of Windows in
  `window.outerWidth`, `outerHeight` and `screenX`, and `moveTo()` and `resizeTo()` take it into
  account.
- The app downloads abs 159.0.8154.59-7 by itself.

## [2.8.0] - 2026-12-06

### Added

- 35 more devices, 160 in all: 101 Windows PCs, 20 Macs and 39 Linux PCs. Windows laptops with
  AMD Ryzen AI 300 (Radeon 890M, 880M, 860M, 840M), a mini PC with Ryzen AI Max+ 395 and a Ryzen 5
  9600X desktop; Linux laptops and desktops with Intel Iris Xe, UHD, Arc and the graphics of Core
  Ultra on Mesa, and Linux desktops with the RTX 3060 to the RTX 5070 Ti. Chrome on Linux gives
  these cards WebGPU, and abs 159.0.8154.59-6 shows it as Chrome does, so the Linux list is no
  longer AMD only.

### Changed

- Auto of a new profile draws from the new list (`device_table` 3). A profile of 2.7 keeps its
  device, and a profile of the library without a name may get another one for the same seed.
- The new devices need abs 159.0.8154.59-6: its WebGPU shows the features, limits and subgroup
  sizes of the graphics card under D3D12 or Vulkan. The app downloads it by itself.

## [2.7.0] - 2026-12-06

### Added

- abs has 125 devices instead of 28: 93 Windows PCs, 20 Macs and 12 Linux PCs, none released
  before December 2019. Each one is the graphics card string of Chrome on that PC with the CPU
  threads, memory and screen of a computer that has the card: Intel, AMD and NVIDIA laptops at the
  default scale of Windows (1536 × 864 at 125 %, 1280 × 720 at 150 %), mini PCs on Intel N100,
  desktops from the RTX 3050 to the RTX 5080, Linux PCs with AMD graphics, which get no WebGPU from
  Chrome on Linux. The list is `antidetect/devices.json`.
- Auto draws common devices more often, by the share of their graphics card in the Chrome traffic
  of fingerprint-suite: a laptop with Iris Xe comes far more often than a desktop with an RTX 4090.

### Changed

- Profiles keep their device: a profile of an earlier version draws Auto from the old list of 28
  (`device_table` 1), a new profile and **New device** from the new one.
- The old devices released before December 2019, the UHD 620 laptops and the GTX 1650 PC of
  Windows and both Linux PCs, are no longer drawn by Auto nor offered in the list. A profile that
  has one keeps it, and `device` still takes their names.
- A profile of the library without a name, as `Antidetect(seed=..., os='windows')`, draws from
  the new list, so the same seed may give another device than before. Pass `device` to keep one.

## [2.6.0] - 2026-12-06

### Added

- `add_content_script(context, script, on_message)`: JavaScript that runs in every document of
  every page from its start, in a world of its own, and passes values to Python with `send()`. The
  page sees neither the script nor `send()`, unlike `add_init_script` and `expose_function`.
- `wait_for_function(page, js)`: waits for a condition in the isolated world, without the helper
  script of Playwright in the page world. It judges the condition as JavaScript does and returns
  its value.
- With an identity of abs the first call of `wait_for_function`, `eval_on_selector`,
  `add_script_tag`, `expose_function` and the other calls that run in the page world warns with
  `PageWorldWarning` and names the replacement.

### Changed

- Without a window tabs of the library have real focus by default: `real_focus` is on with
  `headless=True` and off with a window or `cdp=True`, as before. Profiles started from the app and
  the local API keep focus emulation, since clients of their CDP port drive the tabs.
- With real focus the tabs of one browser take turns, so tabs driven at once all get done: before,
  an action in a tab that another one had hidden hung. The actions of one tab still run together,
  so a handler of `add_locator_handler` works, and `wait_for_function` polls by time instead of by
  animation frame, so it waits in a background tab without holding a turn.

### Fixed

- abs from 159.0.8154.59-5: a document of your own `route.fulfill` keeps its `nextHopProtocol` and
  may reach local addresses. It gets the protocol of the response it replaces, or http/1.1 (h2 for
  https) and the address of the URL.

## [2.5.0] - 2026-12-06

### Added

- Library argument `real_focus`: no focus emulation, so a background tab is hidden and only one tab
  says `document.hasFocus()`, with `blur` and `visibilitychange` as for a person. An action on a
  background tab brings it to the front first, since Playwright waits for animation frames that a
  hidden tab does not paint. The tabs of a window then act one at a time, and the window must stay
  uncovered: off by default.

### Fixed

- `evaluate` and the other scripts of Playwright no longer give the page user activation
  (`navigator.userActivation`) without real input. abs from 159.0.8154.59-4 also refuses it to any
  CDP client that evaluates with `userGesture`. A popup or fullscreen from `evaluate` now needs a
  real click before it, as in the browser of a person.
- `wait_for_selector`, `locator.wait_for`, `locator.evaluate`, `element_handle`, `bounding_box`, the
  actions on their elements and actions inside iframes no longer start the InjectedScript of
  Playwright in the page world, where its listeners showed in the stacks of page hooks.
- `add_init_script`, `expose_function`, `expose_binding`, the clock and tracing no longer route
  documents through the driver. The page saw an empty `nextHopProtocol`, and Chrome took such a
  document for a public one and blocked its requests to local addresses. Chrome still runs the
  init scripts in every frame.
- Playwright finds the page world without reading `globalThis`, which a page could trap.

## [2.4.1] - 2026-12-06

### Fixed

- With a SOCKS5 proxy Google Chrome, Chromium and abs no longer show the bar "You are using an
  unsupported command-line flag: --host-resolver-rules" over the page, which took height from the
  page. Playwright added the switch; the proxy resolves the names of the pages without it.

## [2.4.0] - 2026-12-06

### Added

- Library argument `humanize`: myuri plans every move, click, wheel turn and key of Playwright
  with the mouse paths of cursory, for the OS of the device and from the seed of the profile.
  A click scrolls with the wheel, moves along a path, checks that nothing covers the point and
  presses with a hold; `fill` clicks into the field and types. Optional dependency
  `antidetect[humanize]`.
- Library method `http_identity()`: the User-Agent, Client Hints, Accept-Language, cookies and
  proxy of the running browser, and a curl_cffi session with them and the TLS of Chrome. Optional
  dependency `antidetect[http]`.
- abs from 159.0.8154.59-3 logs in to a SOCKS5 proxy with a password by itself, without the local
  relay; the password reaches abs through its environment, not its command line. When the proxy
  opens a UDP relay (UDP ASSOCIATE, checked before each start), WebRTC goes through it: a STUN
  server sees the exit IP, the page sees one network adapter with the exit IP, and no UDP leaves
  the computer around the proxy. A proxy without UDP keeps the policy of before. Google Chrome,
  Chromium and HTTP proxies keep the relay.
- abs from 159.0.8154.59-3 shapes the input of Playwright like a device: mouse moves merge into
  one event per frame, a click has the pressure 0.5 of a mouse, and a wheel turn counts the
  notches of the OS of the device.
- «Save memory» of a profile, `lean=True` in the library: tabs of one site share one process
  (`--process-per-site`), and a new profile starts without the In-App Payments app of Google
  (`--disable-default-apps` on the first start only). About 18 % less memory with two tabs per
  site; pages see neither.

## [2.3.0] - 2026-12-06

### Added

- Library argument `os`: the OS of the abs device, or a list to draw one from on every start.
  `seed` pins the identity, and `device` takes a list too and sets `os` by itself. Any of them
  picks abs when `browser` is not given, and arguments that contradict each other raise
  `IdentityArgumentError`. `.identity` returns the identity that abs got.

### Changed

- The README starts with abs: what it is, why, and a start in a few lines. It describes headless
  mode of abs, which from abs 159.0.8154.59-2 shows the screen of the device instead of the
  800×600 screen of headless Chrome.

## [2.2.1] - 2026-12-05

### Fixed

- The editor of an abs profile with a device of another OS opened with empty Device, Graphics card
  and Screen, and Save without changes reset the device to Auto.

## [2.2.0] - 2026-12-05

### Added

- abs, the own Chromium of the project, as a third browser, for macOS on Apple silicon so far. abs
  has the version of its Chromium: abs 158.0.8127.108 is Chromium 158.0.8127.108, the version of
  Google Chrome 158.0.8127.108. Settings → abs downloads it from GitHub Releases, and once a day the
  app downloads a new build by itself; `antidetect abs install` does the same from the command line
  or from a downloaded archive. Widevine and the on-device AI library come from your Google Chrome.
- A missing browser downloads where it is picked: under the browser of a profile and of new
  profiles there is **Download abs** or **Download Chromium**, and a profile whose browser is
  missing offers the download when it starts, then starts.
- The editor of an abs profile picks its device: the operating system, then a model from the list
  or Auto from the seed, with its graphics card, CPU cores, memory and screen.
- Library arguments `fingerprint_platform`, `device` and `fingerprint_config` for abs profiles.
- **Update and restart** in the window about a new version: the app quits, runs `uv tool upgrade`,
  `pipx upgrade` or `pip install -U` and opens again, then says whether the update installed. The
  output of the update is in `logs/update.log` of the data folder.

### Changed

- The paths of Google Chrome and abs in Settings show what the app found. Change a path to use
  another binary; a path left as found keeps being found on each start.

## [2.1.0] - 2026-12-04

### Added

- One command installs the app: `install.ps1` on Windows, `install.sh` on macOS and Linux. It sets
  up uv with Python 3.13, installs the app, downloads Chromium without Google Chrome and adds the
  app to the Start menu and the desktop, Applications or the app menu. Run it again to update.
- The package is on PyPI as `antidetect`: `uv tool install antidetect`, `pipx install antidetect`,
  `pip install antidetect`, or `uvx antidetect` without installing.
- `antidetect shortcut` adds the shortcuts, `--remove` deletes them. They start `antidetect-gui`:
  the GUI without a console, in its own window when pywebview is installed (`antidetect[native]`).
- Once a day the GUI asks PyPI for the latest version and shows a button with the update command
  in its header. Settings → Updates shows the command and turns the check off.
- Docker image `ghcr.io/maestroofautomation/antidetect-browser-solution`.

### Changed

- The package is `antidetect`, not `AntidetectBrowserSolution`. If you installed it from git, remove
  the old one first: `pip uninstall AntidetectBrowserSolution`.
- `run.sh` and `run.bat` stay for a git checkout and keep its `user_data/`.

## [2.0.0] - 2026-12-04

### Added

- Python library: `Antidetect` and `AsyncAntidetect` give a Playwright context of a profile.
- Local HTTP API and CDP relay with an OpenAPI contract: [docs/api.md](docs/api.md).
- Proxy pool. Each proxy is checked through itself: exit IP, country, city, timezone, latency.
  Mobile proxies take a rotation link. Timezone, language and geolocation of a profile follow
  its proxy.
- Bulk actions: start, stop, tag, give a proxy or delete many profiles at once; a profile per
  proxy in one click.
- Keys: `/` searches, `N` adds a profile or proxies, `Ctrl+S` or `⌘S` saves the editor.
- Download of the Chromium of patchright: the button in Settings or `antidetect browsers --install`.
- Docker image with a virtual display.
- `antidetect --version`.
- MIT license.

### Changed

- Profiles run in the installed Google Chrome through patchright, without a JavaScript
  fingerprint. Chromium is an option.
- New GUI with light and dark themes. `--native` opens it in its own window.
- A profile shows as stopped when you close its window, also on macOS, where Chrome keeps running
  without windows.
- The browser window has no warning bar about command-line flags.
- Proxy errors say what failed: the proxy does not answer, cannot be reached or refuses the
  password.
- `https://` proxies are used as HTTP proxies. `socks4` is refused with a message.
- Python 3.11 or newer. `run.sh` and `run.bat` make the venv again when it is from 1.x or has an
  older Python.
- Profiles, proxies, tabs and cookies of 1.x convert on the first start, and the 1.x files stay
  untouched. A proxy that 2.0 cannot use goes into the notes of its profile, and an unreadable
  `profiles.pkl` is skipped with an error in the log.

### Removed

- The BrowserForge fingerprint that 1.x injected with JavaScript.
