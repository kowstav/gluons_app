# Gluons mobile design (concept v0.1, December 2026)

Gluons is a plugin that runs a business from inside an AI chat assistant. The person types
`@gluons build me an online tshirt store` (or `@gluons build me an ecom brand`) in the assistant
they already use. Gluons asks a few expert questions, decides with them who owns which decisions,
connects their services in one step and sets the business up. Afterwards they watch it from
three simple pages. Anything advanced is changed by asking in chat.

All names, orders and numbers in the screens are fictional sample data. Provider names
(Etsy, Printify, Shippo, Loop Returns) show the kind of service only.

Gluons is a plugin for ChatGPT, Claude, Gemini and other assistants. In these screens the host
chat is drawn as a generic assistant (no host logo or exact host interface), so the Gluons cards
look native anywhere and a real screen recording from a host can replace the mock chat later.

- Tokens: [`design/tokens.json`](design/tokens.json), applied in `apps/web/src/app/gluons-app.css`
- Screens of the built app: the `mvp-screens` artifact of each CI run (iPhone 393 × 852 pt at 3x)
- Working build: `scripts/demo.py`, then `/try` for the chat and `/live`, `/`, `/profile` for the three pages

## Principles

1. **The chat is the product.** Setup and changes happen in the conversation. Gluons never asks
   the person to learn a dashboard.
2. **Three pages, nothing else.** Live, Feed and You. No settings maze; "Advanced settings" is one
   row at the bottom of You, and its hint says to just ask in chat.
3. **Decide who decides.** Every setup shows a two-column split: what the person decides and what
   Gluons handles. It is based on their answers (budget, experience) and can be changed by asking.
4. **One form, one sign-in.** Gluons pre-fills everything it already knows. The person checks it
   and connects every service with one action.
5. **Calm by default.** The Feed only shows posts worth reading. "Needs you" posts are rare,
   amber, and always carry the decision buttons inline.
6. **Honest states.** Spinners only while something runs, a tick only when it is done, and the
   connection status always visible on You.

## Look

- Light, quiet surfaces (`canvas` #F5F6F3, white cards), one dark brand colour (`brand` #0F2A1F)
  and one action green (`action` #1D7A50). Mint (#9BE7BF) is only used on the dark brand mark.
- Amber is reserved for "you decide" and "needs you". Nothing else uses it.
- Inter on the web, the system font in the native app. Tight tracking on titles and numbers.
- No gradients, glows, sparkle icons, emoji or illustrations beyond product mock-ups.
- Icons: 1.9 px stroke line icons, rounded caps.

## Brand mark

A rounded square (radius 28%) in `brand` with a lowercase **g** in `mint`. Sizes used: 22 pt in
chat headers, 30 to 38 pt in sheets, banners and the app header.

## Components

### In the chat (rendered by the host assistant as plugin output)

| Component | What it is | Rules |
|---|---|---|
| Mention picker | Popover above the composer when the person types `@` | Gluons row first: mark, "Gluons", "Build and run your business". Selecting inserts a green `@gluons` token. |
| Plugin header | Small row above every Gluons message | 22 pt mark, "Gluons" semibold, a quiet "plugin" tag. |
| Question card | White card, 18 radius, title + chips | Max 3 to 6 chips. Selected chip is filled ink; the others drop to 35% opacity. A free-text hint when typing is allowed. |
| Reading card | Short list of ticks explaining the inference | Each line is a reason, in plain words ("First-time seller, so I'll guide each step"). |
| Who decides card | Two columns: You decide (amber) and Gluons handles (green) | Full-width primary button "Sounds good"; it turns into a soft green "Agreed" state. |
| Connect card | Row of service icons + one button "Connect all" | Opens the Connect once sheet. Turns into "All 4 connected". |
| Build card | Checklist that streams in | Spinner while running, tick when done. Never show a tick for a step that has not finished. |
| Result card | Product previews + next step | Primary button "Open Gluons" opens the app sheet. |
| Change card | Confirmation of a change made by chat | One line per change, each with an Undo link. |

### Sheets and app

| Component | What it is | Rules |
|---|---|---|
| Connect once sheet | Bottom sheet, 28 radius, dims the chat | Pre-filled fields (business, owner, ships from), service rows with status (Ready, spinner, tick), one primary button "Continue with one sign-in". |
| Notification banner | System-style banner from Gluons | One sentence. Says when nothing needs the person, too. |
| App shell | Full-screen sheet opened from chat | Header: mark, business name, live status line, close button. Bottom tab bar with Live, Feed, You. |
| Sales card | This week's sales, orders, seven day bars | One big number only. Today's bar in action green. "Demo data" beside anything that isn't a real sale. A business without sales sees its automations at work instead, never a zero dressed up as a chart. |
| Needs you card | The newest decision, in amber | At most one, with a count when there are more. |
| Store card | The three products someone's store starts with | Says "Store preview, not published" until a real store is connected. Opens the store page: products, prices, and what each price is made of. |
| Running now | One row per automation, with Pause | A trial says "nothing sent" in the row itself. |
| Feed post | Social-style card | Category icon, category and time, title, one or two sentences, a product picture when the post is about a product. No likes or replies: nobody is there to like it. |
| Needs you post | Feed post in amber | The decision is inline, named by its result ("Raise to $32", "Keep $29"). After the decision, the post says the outcome. |
| Profile card | Avatar initials, name, business and city | |
| Connection row | Service icon, provider, category, "Connected" with dot | |
| Add Gluons to your chat | The address to copy, then three steps for ChatGPT, Claude or Gemini in that app's own words | Opened from You. Says plainly when this copy has no public address. |
| Allow an assistant | What it may do, in plain sentences, and who is asking | What it can't do is listed too. One button to allow, one to refuse. The technical details stay closed. |
| Advanced settings row | Single quiet row, closed | Holds approvals, problems, automations, account security and data. Hint: your assistant can change most of these. |

## Screens

| File | Screen |
|---|---|
| 01-mention-gluons.png | Typing `@g` shows the mention picker with Gluons first |
| 02-first-question.png | Gluons answers and asks what they will sell |
| 03-quick-choices.png | Budget and experience as chips |
| 04-who-decides.png | Reading card and the You decide / Gluons handles split |
| 05-connect-card.png | Connect card in chat |
| 06-connect-once-sheet.png | Pre-filled form, one sign-in, services connecting |
| 07-building-store.png | Build checklist streaming |
| 08-store-ready.png | Product previews and Open Gluons |
| 09-notification-banner.png | One week later: banner from Gluons |
| 10-live.png | Page 1, Live |
| 11-feed-needs-you.png | Page 2, Feed with a Needs you post |
| 12-feed-recap.png | Feed after approving, weekly recap |
| 13-you-profile-connections.png | Page 3, You |
| 14-settings-by-chat.png | Advanced change made by asking, with Undo |
| 15-any-business.png | Same flow for "build me an ecom brand" |

## Flow

`@gluons <goal>` → 2 to 4 questions → reading card → who decides → connect once → build →
result → (later) banner → app sheet with Live / Feed / You → changes by chat.

## The same on every screen

Gluons Web and the native iPhone, iPad and Mac app have the same three pages, the same words and the same order on each.
A phone shows them as three tabs. An iPad and a Mac list them in the sidebar, with everything else under a closed "More".
The native app opens a store link from Gluons Web, and the other way round.

## Notes for the build

- The chat cards map to MCP tool results plus a small widget set the host can render. Where a
  host cannot render widgets, every card has a plain-text fallback with numbered options.
- The Connect once sheet is a Gluons-hosted web view (OAuth per provider behind one Gluons
  sign-in). The repo's account connection docs still apply: provider sign-ins and payment
  identity checks stay with the owner.
- Mobile hosts may not support custom plugins everywhere yet; the Gluons app sheet should also
  work as a standalone mobile web app.
