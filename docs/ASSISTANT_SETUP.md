# Connect an assistant to Gluons

The local server exposes authenticated Streamable HTTP at
`http://localhost:8000/mcp`. Remote hosted assistants cannot generally reach your
computer's loopback interface. Use an explicitly authorized HTTPS deployment or
a supported secure tunnel; configuring one is a separate operation.

Set `GLUONS_PUBLIC_API_URL` to the actual API origin and
`GLUONS_PUBLIC_WEB_URL` to the owner web origin before starting the hosted API.
Both must be HTTPS in staging/production. Keep development and production OAuth
clients separate. Discovery is at `/.well-known/oauth-authorization-server` and
`/.well-known/oauth-protected-resource/mcp` on the API origin.

## Try it today, from this computer

This puts the labelled demo behind a free, temporary HTTPS address. Nothing in it is real: each visitor gets a fictional
business and offline simulators. It needs [cloudflared](https://github.com/cloudflare/cloudflared/releases), Cloudflare's
tunnel program, which needs no account for this.

```bash
python scripts/public_demo.py --cloudflared /path/to/cloudflared
```

It prints the address to add to an assistant and the one to open on a phone, once that address opens from outside. **Anyone who has the address can open the demo
while it runs.** They can't reach anything else on the computer. Press Ctrl+C to turn it off and delete its data. The address
is new each time, so remove the plugin from the assistant afterwards. For an address that stays, use `infra/demo/deploy.sh`.

On the consent page, choose **Open the Northline Tees demo**, then allow the assistant. In a new chat, type
`@gluons build me an online tshirt store`.

## Add Gluons to an assistant

Every assistant connects to the same address: the API origin followed by `/mcp`, for
example `https://<staging-api-host>/mcp`. Sign-in is OAuth with dynamic client
registration, so no keys are pasted anywhere. Keep using the address and OAuth client you
already connected; new tools appear after a refresh and nothing needs reinstalling.

**ChatGPT.** Open **Plugins**, select **+ → Add custom MCP server**, enter a name and the
HTTPS `/mcp` address, choose OAuth, accept the risk notice and create the plugin. In a
conversation, type `@` and pick Gluons. OpenAI's guide (read December 31, 2026) offers custom
servers with write tools to Business and Enterprise/Edu workspaces, on the web. On Business only
an admin or owner can add one. It doesn't mention Plus or Pro, while OpenAI's developer pages
list both, so look for the **+** in **Plugins**. A server can't be added from the phone app, and
the guide doesn't say whether one added on the web works there. After Gluons adds or renames tools, open the plugin from
**Plugins** and refresh it, or remove it and add the same address again.
[ChatGPT's custom MCP guide](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)

**Claude.** Open **Customize → Connectors**, select **+ Add → Add custom connector**, enter
the `/mcp` address, choose OAuth and select **Add**. All plans can add custom connectors
(Free plans can add one). On Team and Enterprise an owner adds it under **Organization
settings → Connectors** and members select **Connect**. A connector added on the web also
works in Claude for iPhone. [Claude's connector guide](https://support.claude.com/en/articles/11175166)

**Gemini.** On gemini.google.com, open **Settings → Connected Apps → Add a custom app**,
enter the `/mcp` address and select **Next**. Gemini uses dynamic client registration, so
the address is enough. Google currently limits custom apps to personal accounts of people
18 or older in the US, in English. Once connected, the app is also available in the Gemini
mobile app. [Gemini custom apps](https://support.google.com/gemini/answer/17209137)

### Where it has been checked

| Assistant | What was seen | When and where | Still to check |
| --- | --- | --- | --- |
| ChatGPT on the web | Connected, saved a setup draft, and continued it in a new chat | November 27, 2026, staging, by the owner | The in-chat card after its December changes |
| ChatGPT on iPhone | Nothing yet | | Sign-in, the card, opening Gluons Web and coming back |
| Claude | Nothing yet | | The same steps as ChatGPT |
| Gemini | Nothing yet | | The same steps, for an account that Google allows custom apps on |
| Official protocol client | Sign-in, reading open work, a refused write, and removal without touching the first assistant | December 25, 2026, on a local copy | The same against staging |

Add a row only for something a person saw in that app, with the date and the app's version. The last row comes from
`python scripts/second_assistant.py https://<staging-api-host>/mcp --label "staging, second client"`. It opens the owner's
own consent page, asks for read access only, changes nothing, and prints a result without names or tokens.

### In-chat cards

The plan tools (`start_business_discovery`, `answer_business_discovery`,
`get_business_discovery_state`, `get_owner_fit_questions`, `assess_owner_fit` and
`materialize_business_blueprint`) render the Gluons card through the
MCP Apps standard (`ui://gluons/card-v2.html`, `text/html;profile=mcp-app`). ChatGPT and
Claude show it inline: question chips, the "you decide / Gluons handles" split and the
finished plan with an **Open Gluons** button. Hosts without MCP Apps show the same results
as text. The card loads nothing from other sites and runs every step through the same
authorized tools. Its metadata lets it call those tools and open Gluons Web, and nothing
else. When a chat is reopened, the card reads the saved plan again, so it shows the current
step rather than the first one. After a change to the card or its metadata, refresh the
plugin in ChatGPT, which keeps the old copy until then.

The card is tested in a real browser against both host bridges with a recorded plan
(`apps/web/tests/assistant-card.spec.ts`). That is local proof. Whether each assistant's own
app behaves the same way is checked by hand on staging, with the app version and date.

### Publishing in the ChatGPT app directory

A custom plugin is private to the person or workspace that added it. A public listing in
ChatGPT's app directory goes through OpenAI's app submission and review, which expects a
production HTTPS endpoint rather than staging, published privacy terms, and tools and UI
that meet OpenAI's app guidelines. Check the current requirements before submitting.
[Apps SDK](https://developers.openai.com/apps-sdk)

Start in the assistant conversation after connecting, in your own words, such as "build me an online t-shirt store" or
"orders arrive in Gmail, put them in ERPNext". The assistant passes them to `start_here`, which names the business it
works for, finds anything you left unfinished and returns the one next step. The
assistant can ask the setup questions, save answers and continue the draft in chat.
Gluons opens targeted owner pages for authorization and device verification when
the flow requires them. The web workspace is available as an optional fallback.

For a compatible open-source MCP client, use OAuth discovery, register a public
client at `/oauth/register` with exact HTTPS or loopback redirect URIs, and send
`response_type=code`, a random client `state`, `code_challenge_method=S256`, the
SHA-256 challenge and `resource=<API_ORIGIN>/mcp` to `/oauth/authorize`. After the
owner approves in Gluons Web, validate callback state and issuer. Exchange the
code at `/oauth/token` using the original verifier, redirect URI and resource.
Send the access token only in `Authorization: Bearer ...`, on every MCP request.
Rotate refresh credentials and replace the stored refresh token atomically.
Do not paste tokens in chat or put them in URLs.

Supported scopes are `gluons.read`, `gluons.plan`, `gluons.tasks`,
`gluons.connections`, `gluons.approvals`, `gluons.activate`, `gluons.models` and `gluons.alert_settings`. Consent may narrow
them. The default scope set is read, plan and tasks. A scope can never exceed
the current member's role. Connecting Gmail or an assistant does not authorize
customer communications or spending: owner-signed automation policies are
separate.

Use **Gluons → Assistants** to revoke a binding. This invalidates that assistant's
access and refresh tokens immediately, while other bindings remain independent.
Existing authorized background automations continue until paused or cancelled;
revoking the conversational client does not silently change business policy.

The implementation has local PostgreSQL and official SDK protocol tests. On
November 27, 2026, the owner connected the hosted staging server to ChatGPT and
confirmed that it created a business setup draft, saved an answer and presented
the next question in chat. In a new ChatGPT conversation, Gluons retrieved the
saved draft and resumed at that question. See the [deployment status](DEPLOYMENT_STATUS.md)
for remaining hosted and provider checks.

An owner can start a guided workflow from chat. The first two entry points are
starting an online business and handing off an existing process. See the
[chat-first setup guide](execution/EX05_CHAT_FIRST_SETUP.md) for the question,
provider handoff, draft, and shadow trial flow.

Call `get_assistant_guide` for the Gluons instructions that match the current goal. Choose `start_business`, `delegate_workflow`, `run_and_combine`, or `monitor_and_recover`. The guide can be read with `gluons.read`. Provider operations keep their existing tools, scopes and approvals.

Owners can grant `gluons.alert_settings` to an assistant for operational alert routing. This scope is optional. Set the recipient role, timezone, quiet hours, and acknowledgement deadline after checking the exact rule in chat. Gluons emails active, verified members using the configured account mail transport.

For an existing order workflow, first look for a confirmed ERPNext account in
`list_connections`. When the owner needs a new connection, call `connect_service`
with provider `erpnext` and share the returned setup link. The owner uses that page
to verify and confirm the restricted account. Return to the chat and refresh the
connection list before using it in a draft. The setup never asks for keys in chat
and does not approve writes. [ERPNext configuration](EXTERNAL_DEPENDENCIES.md)

If the assistant has planning access only, the owner can open `/connect/erpnext`
on the Gluons web origin and start the same setup there. This uses the owner's
existing browser sign-in and does not expand the assistant's authorization.
