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

1. Turn on Do Not Disturb, set the clock to 9:41 if you can, full battery, light mode.
   Start screen recording from Control Center with the microphone off.
2. Open ChatGPT and start a new chat. Type `@`, pick Gluons, and send
   "build me an online tshirt store". Pause on the first Gluons card.
3. Tap through the question chips at a steady pace. Pause half a second on each choice.
4. Answer the four questions about you: first time, have designs, 5 to 10 hours, handle it.
5. Hold on "Here's how we split the work" for two seconds, then tap **Sounds good**.
6. When ChatGPT confirms, let it build the plan. Hold on "Your business is set up".
7. Tap **Open Gluons**. Show Live, scroll once, then Feed with the amber "Needs you" post,
   then You with the connections.
8. Back in ChatGPT, ask "@gluons set my monthly budget to $50" to show that settings change
   by chat. Stop the recording.
9. Optional second take: "build me an ecom brand", stopping after the split card.

Trim the start and end in Photos. Keep takes under 90 seconds.

## 6. Close the window

```bash
bash infra/staging/window.sh stop
```

This pauses the worker schedule if it is on and stops the database. Stored data and backups
keep costing a few cents a day.
