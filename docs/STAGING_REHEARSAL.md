# Staging rehearsal and recording

How to get the latest Gluons onto the existing staging stack, use it from the Gluons plugin
already installed in ChatGPT, and record the flow on an iPhone.

## 1. Merge in order

1. PR #82, the business engine.
2. PR #83, the investor MVP, which also carries the in-chat cards and sample data.

Wait for CI on `main` to pass after each merge. The deploy workflow refuses a commit
without a successful push CI run on `main`.

## 2. Open a window and deploy

In Google Cloud Shell, in a clone of the repository:

```bash
gcloud config set project YOUR_STAGING_PROJECT
bash infra/staging/window.sh status
bash infra/staging/window.sh start
```

The database costs about $0.04 an hour, or $0.90 a day, while it runs (db-g1-small list
price in us-central1). Cloud Run scales to zero and its free tier covers rehearsal traffic.
The recurring worker schedule stays paused.

Then dispatch **Deploy** from `main` in GitHub Actions with every option left off. It builds
and scans the images, promotes them to the staging services and smoke-tests the routes. The
MCP address and OAuth clients stay the same, so the installed plugin keeps working.

## 3. Refresh the plugin

New tools (`match_business_goal`, `get_owner_fit_questions`, `assess_owner_fit`) and the
in-chat card arrive with the deploy. In ChatGPT on the web, open **Plugins**, open the
Gluons staging plugin and refresh it. If it still shows the old tools, remove it and add the
same `/mcp` address again. The iPhone app picks up the change.

## 4. Make Live and Feed worth showing

After building a plan in chat, open Gluons on staging, go to **You → Advanced settings** and
select **Add labelled sample data**. It adds simulator connections, shadow trials and a week
of fictional updates to your own workspace, each marked "Demo data". Production refuses this.

## 5. Shot list for the iPhone recording

**Before every take**, start clean, or ChatGPT will offer to continue the last take instead of showing the first question:

- Unfinished plan from an earlier take: send "@gluons drop the plan I haven't finished", and wait for "removed".
- Finished plan: nothing to do. The next one starts fresh.
- The drop request needs a deploy that includes #109. Before that, finish the open plan first.
- Then open a new chat. Turn on Do Not Disturb, full battery, light mode, microphone off.

| Shot | Do this | On screen | Hold | If it goes wrong |
| --- | --- | --- | --- | --- |
| 1 | New chat, type `@`, pick Gluons, send "build me an online tshirt store" | A Gluons card with its first question | 2 s | No card: answer in the chat. Every question also works as text. |
| 2 | Tap each answer: your country, who prints, where you sell, how people pay | The next question replaces the last | half a second each | A tap does nothing: type the answer |
| 3 | Answer the four questions about you: first time, have designs, 5 to 10 hours, handle it | "Here's how we split the work" | 2 s | |
| 4 | Tap **Sounds good** | "Your business is set up" | 2 s | ChatGPT asks first: say "yes, create it" |
| 5 | Tap **Open Gluons** | Live, one slow scroll, Feed with the amber "Needs you" post, then You | 1 s each | Asked to sign in: sign in, cut it in the edit |
| 6 | Back in ChatGPT, send "@gluons what is running?" | What waits for you, then what is on | 2 s | |

Keep each take under 90 seconds. Trim the start and end in Photos.

**Honest on screen.** Connections and updates in this workspace are samples, and each carries "Demo data". Keep one of
those labels in the shot. Say "sample data" in the caption. No store is live, no order is real and no money moves.

**Record with the video:** the date, the phone and iOS version, the ChatGPT version, the staging commit, and which shots
used the card and which used text. Then add the row to "Where it has been checked" in [assistant setup](ASSISTANT_SETUP.md).

**A second story, once order intake is on staging.** Send "@gluons orders arrive in Gmail, put them in ERPNext". Show the
setup question, then the review page with an unclear line, the correction, the approval, and the draft in the sample ERP.
Label the ERP as a simulator.

## 6. Close the window

```bash
bash infra/staging/window.sh stop
```

This pauses the worker schedule if it is on and stops the database. Stored data and backups
keep costing a few cents a day.
