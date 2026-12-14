# Glasses controls: cheat sheet

Works the same by voice or by glasses buttons. You always hear a tone and a short
line back, so you know what it heard.

## Start
| You do | It does |
|---|---|
| "Hey Meta, start Glasses Bridge", or double-press the capture button | Tone. "Ready. Say list it or make a part." |
| Say "list it" (or "sell this", "make a listing"), or press capture once | Starts List it |
| iPhone: Action Button or Back Tap Shortcut opening `glassesbridge://module/list-it` | Same, straight into List it |

## Photos (List it wants 3 to 8)
| You do | It does |
|---|---|
| Say "photo", or press capture once | Shutter tone, says the count |
| Say "undo", or swipe on the touchpad | Drops the last photo |
| Say "done", hold the capture button, or tap the touchpad | Ends photos |

## Describe it
Talk normally: what it is, condition, what's included. When you stop talking for
about 4 seconds, it says "Got it. Sending." You have 3 seconds to say "wait" or "cancel".
Ending with "that's it" or "done" sends at once.

## While it works
It goes quiet (mic off, music plays). Every 30 seconds or so it says what it is doing.
Say or tap "status" any time after a double-press.

## The readback
It reads the title, suggested price and anything it needs from you, then waits.
| You say | It does |
|---|---|
| "go" | Asks "Mark this listing ready to post? Say yes to confirm." Only a spoken yes counts. With no eBay token set, ready means ready, never posted |
| "change the price to 45", "price forty five", "title …", "condition used", "free shipping" | Edits the draft and reads it back |
| "the second one" | Answers its question from the options it read |
| "retake" (or "new photos", "more photos") | Camera back on. Take new photos, say "done", and it re-runs the draft with them. No new description needed |
| "repeat", or press capture once, or swipe | Reads it again |
| "stop" | Keeps the draft, nothing posted |
| "later", or no answer for 90 seconds | Parks it and sends an iPhone notification. A later wake resumes it |
| "cancel", or the touchpad back gesture | Ends without a decision; nothing posted |

"help" works anywhere and says what you can say at that step.

## Which AI does the thinking
Speech-to-text runs on the glasses (or the iPhone), speech out is the iPhone's own
voice, so your local AIs only do the thinking. Fixed phrases need no AI at all.
Free-form lines go to the model set per module in
`C:\Users\Michael Bever\Tools\glasses-bridge\server\models.json` on EVO-X1
(default: your estate gateway, route quick_tasks). Swap to Claude or Gemini by
adding an OpenRouter entry (key name OPENROUTER_API_KEY in the vault). No restart.

## One-time setup
1. Wearables Developer Center: turn on Inputs, Speech and Voice Invocations for the app
   (they are experimental in DAT 1.1.1).
2. On EVO-X1, publish the conductor on the tailnet only (run it yourself, once):
   ```
   & "C:\Program Files\Tailscale\tailscale.exe" serve --bg --https=8797 http://127.0.0.1:8797
   ```
3. In the app, Controls section: Connect controls
   (`wss://evo-x1.taild0def2.ts.net:8797/control`).
