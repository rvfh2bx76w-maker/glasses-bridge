# Glasses controls: cheat sheet

Works the same by voice or by glasses buttons. You always hear a tone and a short
line back, so you know what it heard.

## Start
| You do | It does |
|---|---|
| Double-press the capture button (or "Hey Meta, start Glasses Bridge", see note) | Tone. "Ready. Say list it or make a part." |
| Say "list it" (or "sell this", "make a listing"), or press capture once | Starts List it |
| iPhone: Action Button or Back Tap Shortcut opening `glassesbridge://module/list-it` | Same, straight into List it |
| Say "concierge" (or "do this for me", "handle this for me") | Starts the Concierge: no photos, it asks what you want done |

Note on "Hey Meta, start": Meta only routes that phrase to an app built with the
project's App ID and handed out on a Beta release channel. That build must get its
sign-in callback through an HTTPS Universal Link, which needs Apple's Associated
Domains entitlement, and a free Apple ID can't sign that. So with the free account
and iloader, use the double-press. A paid Apple Developer membership would lift it.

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
| "go" | Asks "Mark this listing ready to post? Say yes to confirm." Only a spoken yes counts: a button press there just repeats the question. With no eBay token set, ready means ready, never posted |
| "change the price to 45", "price forty five", "title …", "condition used", "free shipping" | Edits the draft and reads it back |
| "the second one" | Answers its question from the options it read |
| "retake" (or "new photos", "more photos") | Camera back on. Take new photos, say "done", and it re-runs the draft with them. No new description needed |
| "repeat", or press capture once, or swipe | Reads it again |
| "stop" | Keeps the draft, nothing posted |
| "later", or no answer for 90 seconds | Parks it and sends an iPhone notification. A later wake resumes it |
| "cancel", or the touchpad back gesture | Ends without a decision; nothing posted |

"help" works anywhere and says what you can say at that step.

## When something goes wrong
| What happens | What it does |
|---|---|
| The module fails ("did not answer") | Your photos are kept. Say "retry" or press capture once to try again (same item, no second listing), or say "cancel" |
| The phone locks, the app goes to the background, or Wi-Fi or Tailscale drops | Photos and words so far are kept. When the app reconnects within 15 minutes it carries on where you were, on its own. After that, double-press to pick it up |
| A draft is ready while the app is asleep | A push comes from your ntfy (topic `glasses-bridge`, subscribe once in the ntfy app). Open the app or double-press to hear it |
| A photo can't reach EVO-X1 | "That photo didn't reach the server." Take it again once it reconnects |
| Glasses battery at 20 % and 10 % | Says so once each time |
| Double-press before any photo | "No photos yet. Press the capture button once for each photo" |

## Concierge (SPG Personal Concierge)
Say what you want done, like "email my landlord that the sink is leaking" or "cancel my
gym membership", then stop talking or say "done". It drafts on Helios (the email in your
own voice) and reads back exactly what it will do: who it goes to, the subject, every word,
any amount.
| You say | It does |
|---|---|
| "go", then "yes" | Approves exactly what it just read, nothing else. If the draft changed since, it reads the new one instead |
| anything else, like "make it shorter" | Redrafts with that change and reads it back |
| "stop" | Cancels the task. Nothing is sent |
Texts too long to hear in full (over 700 characters) are left on the Concierge page in SPG
for you to read and approve there. The bridge gets its SPG key from the vault (SPG_API_TOKEN).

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
2. Nothing to publish: the controls share port 8796 with the video link. The app
   connects to `wss://evo-x1.taild0def2.ts.net:8796/control` by itself.
