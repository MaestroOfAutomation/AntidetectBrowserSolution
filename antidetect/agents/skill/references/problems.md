# Problems

| The tool says | Do |
|---|---|
| The app does not answer | Run the command that the answer names, it opens the app without a window. Then call the tool again. `antidetect doctor` says what else is wrong |
| The person has disconnected this program | Stop. Only the person connects it again |
| The person has the page now | `read_page` waits for them, call it again |
| The profile still starts | `list_profiles` after half a minute |
| No profile | `list_profiles` with a part of the name. Do not make a new one in place of a lost one |
| The proxy does not work | Try once more after a minute, then ask the person for another proxy. Do not start the profile without its proxy: the site would see the address of the person |
| The profile has no proxy now, or Settings forbid the own IP | Ask the person for a proxy. Only the person can open it without one, in the app |
| The browser is missing | The person installs it in Settings |
| A task or a warm-up works in this profile | Wait, or stop it with `answer_task` or `warm_up` when the person agrees |
| It is not running | `start_profile` |
| Nothing has this number or name | `read_page`, then the new numbers |

- A captcha or a login: the step `ask_person`, then `read_page`. A profile without a window: `stop_profile`, then
  `start_profile` without `headless`, then `ask_person`.
- `delete_profile` moves a profile to the trash of the app. The person takes it back there for 30 days.
- A site blocks a profile: `take_screenshot`, tell the person what it shows. Do not try again and
  again, each try makes it worse.
- The tools do not give out cookies and proxy passwords. The person finds them in the app.
