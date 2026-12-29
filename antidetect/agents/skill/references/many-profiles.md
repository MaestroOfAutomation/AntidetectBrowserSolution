# Many profiles

## You or the AI of the app

- Up to three profiles, or work that needs your judgement: go through them yourself. Two profiles
  can work at the same time, the steps of one profile go one after another.
- More profiles with the same work: `start_task`. The AI of the app reads the pages, so they cost
  you no tokens. It costs the money of the person at their AI provider: say so before the first time.

## A task

```json
{"prompt": "Open https://shop.example/orders and tell the state of order {order}",
 "profiles": ["shop-1", "shop-2"],
 "values": {"order": "1001"}}
```

- Write the address, the goal and what the answer has to say. One task, one goal.
- `check_task` with the id of a run after half a minute, then every minute. Without an id it shows the
  last runs.
- A run that asks waits for `answer_task`. Money, codes and passwords go to the person first.
- «Connect an AI»: the app has no key yet. The person adds it in Settings.

## Making profiles

- `save_profile` for each one: name, proxy, tags. Give one group one tag, `list_profiles` finds it.
- No two profiles with one proxy, sites would see them as one home.
- Do not set `os`, `language` or `browser` when the person has not asked: the app picks a device that
  no other profile has, the language and the time zone come from the proxy.

## Warm-up

`warm_up` with `start` lets a new, closed profile search, read and watch for some minutes, then it has
cookies and history. The app works through a long list in its own order. It does not promise fewer
captchas.
