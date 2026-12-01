---
name: switcher-awake
description: In the agent switcher, idle agents go to sleep; how to keep yourself awake
---

# Staying awake in the switcher

- When you run inside the agent switcher, it puts you to sleep after an hour idle. Your Claude process exits, and you
  wake with your whole conversation when the user types to you or a bridge ASK arrives.
- Before a long run that you do not watch with a background shell or a Monitor, run `switcher awake 4h` (any
  duration, such as `90m`). Do the same while you hold something the switcher cannot see, such as a test-station lease.
- Run `switcher awake off` when you are done. The flag also runs out by itself.
- A background shell or a Monitor already keeps you awake, so you need nothing for those.
- Outside the switcher the command says so and does nothing.
