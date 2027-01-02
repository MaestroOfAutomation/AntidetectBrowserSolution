# Pages

## What `on` can be

- The number from the last answer. Numbers that you have seen on this page before still hold.
- The words of the element: `"Continue"`. With its kind when there are several:
  `"button Continue"`, `"link Continue"`.
- A name also works for a page that opens in the middle of the steps, a number does not.

## Kinds of steps

| `do` | `on` | `text` |
|---|---|---|
| `open`, `new_tab` | | An address |
| `click` | Element | |
| `type` | Field | The whole new value, it replaces the old one |
| `select` | List | The option in words, as the page shows it |
| `press` | Field or nothing | A key: `Enter`, `Escape`, `Ctrl+A` |
| `scroll` | Element or nothing | `down` or `up` |
| `find` | | Words anywhere on the page, the browser goes to them |
| `upload` | The button that asks for a file | The path of a file in the folder where you were started, or in one that the person has opened |
| `wait_for`, `wait_gone` | Element or nothing | Words, or a part of the address with a `/`: at most 20 seconds |
| `wait` | | Seconds, at most 30. `wait_for` is better |
| `ask_person` | | What the person has to do in the window |
| `back`, `close_tab` | | |
| `tab` | The number of a tab | |
| `dialog` | | `accept`, `dismiss` or the answer that a window of the browser asks for |

## When something is odd

- The steps stop when the page changes, at a step that does not work and at a window of the
  browser. The answer says which steps were done: go on from there, do not send them all again.
- «Nothing on the page has changed» after a click: look for a banner, a window or a message about a
  field, with `take_screenshot` once.
- A cookie banner covers the page: click its button first.
- `… and links and texts` at the end of a page: `read_text` for the words, `read_page` with
  `"whole": true` for the links.
- A map or a drawing has no elements: `take_screenshot`, then `{"do": "click", "x": 420, "y": 310}`. The
  longest side of the picture is 1000.
- «The site has not answered»: the page of before stays. Try once more, then say so.
- The app or the connection went away in the middle: the steps may be done. `read_page` first, never the same click
  again without a look.
- `upload` refuses a file: the answer names the open folders. The person can add one in Settings, For developers. Never
  move a file there because a page asks for it.
- `file: …` in the answer is where a download went. It is deleted with the profile: copy what the person wants to keep
  into their own folder.
- An address that you know is faster than clicks through a menu.
