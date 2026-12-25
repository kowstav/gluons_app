# Owner structured data export

`GET /v1/data-export` lists the fixed datasets and exported columns.
`POST /v1/data-export/{dataset}` accepts `{ "limit": 200, "cursor": null }` and
returns a downloadable JSON page. Repeat with `next_cursor` until it is null.
Pages require a currently authenticated Gluons Web owner, the `data:export`
permission, selected organization and normal CSRF validation. Assistants, field
representatives, administrators, support and other non-owner roles cannot export.

Every query uses the restricted application role and tenant RLS. Callers cannot
supply table names, columns, filters, tenant IDs or SQL. Cursors are signed,
owner/business/dataset-bound and expire in one hour. They retain a fixed creation
timestamp cutoff with deterministic timestamp/ID pagination. This is not a
cross-request transactional snapshot; a record can be updated while pages are
downloaded. A maximum of 1000 records and 4 MiB of record content fit in one page.
An individually oversized record fails explicitly instead of being silently
omitted. Product rows have no creation timestamp and use a fixed epoch/ID order;
this catalog page sequence cannot establish an historical creation-time snapshot.

Exports include structured business/operational records: organizations and member
roles, connection/assistant status, automations/runs, approval metadata, action
authorizations and receipts, trials and measurements, usage, artifact metadata,
knowledge metadata, products/customers/orders/conversations/messages/calls,
invitations, signed permissions, plans, incidents, phone routes, launch plans and
supplier quotes. Verification, environment, test and measurement/cost-basis labels
are preserved; exporting never certifies a provider transaction.

The implementation selects only explicitly named database columns. It omits all
vault credentials/ciphertexts, provider token references, OAuth authorization
state, browser sessions/cookies, password/MFA secrets, signing signatures,
provider request/response JSON, connection metadata, automation configuration,
runtime inputs/outputs and internal artifact storage locators. Raw document,
email and transcript bodies and order-line JSON are excluded from this safe
structured export. The inventory reorder playbook adds typed item rules, supplied
stock snapshots and generated reorder reviews to its respective automation and run
records. Retrieval of raw contents must use separate authenticated,
retention-aware business workflows; this endpoint is not a byte-for-byte account
backup. Owner-supplied business names/addresses remain owner data and are private.

## Nothing is left out by accident

Every table that carries a business id is in exactly one of two lists: `DATASETS` (offered) or `EXCLUDED` (named, with
a reason). The manifest returns the reasons as `not_included`, and Your data shows them. Erasing works the same way: a
table is purged, cleared, purged by the system role, or kept for a stated reason in `gluons.deletion`.
`tests/test_data_rights.py` compares both sets of lists with the models and with the database catalog, so a new table
fails the build until someone decides.

The web page downloads one file, `gluons-business.json`, with every dataset, or one dataset at a time. No file is
stored on the server. Each page is produced for the signed-in owner on request, and its cursor stops working after an
hour, so there is no download link to expire or leak.

## The person's own account

Under Team & security, or under Your account for someone who belongs to no business:

- `POST /v1/auth/account/export` returns the profile, ways to sign in, sessions, one-time links by kind and date, and
  every business the person joined, with the assistants they connected. It holds no password, secret, code or token.
- `POST /v1/auth/account/close` needs a sign-in from the last ten minutes and the email address typed out. It is refused
  while the person is the only owner of an open business, and it names that business. Otherwise one transaction ends
  every membership, cancels invitations they sent, disconnects their assistants, deletes the passkey, erases the linked
  Google subject, name and email address, signs out every session and clears its network address and browser. A notice
  goes to the old address. Each business keeps its signed records under the account id, which no longer leads to a name.

An invited address is stored on the invitation, which is erased, and no longer in the permanent audit record. Audit
entries written before December 25, 2026 still hold the address of each person invited.

Every successful page appends an audit event containing only the dataset name,
count and pagination flag. The page includes the existing immutable audit-chain
anchor at its creation cutoff. This anchor is a reference, not a recomputed
integrity claim. Full audit verification/export remains on the existing audit
endpoints.

No records, connected provider accounts or organizations are deleted or revoked.
Account erasure and offboarding require separately established retention rules,
provider revocation behavior and legal authorization; export does not silently
guess those policies.

Sign-in records follow their own retention. The hourly housekeeping job deletes
browser sessions that expired or were revoked more than 30 days earlier, with
their network address and browser string, and verification or password-reset
links that expired or were used more than 30 days earlier
(`identity.purge_ended`, December 10, 2026).

Verification: **19 tests passed** using the isolated `export-tests` embedded
PostgreSQL cluster and real tenant RLS. Tests cover every dataset, all non-owner
roles, assistant/sessionless denial, same-owner multiple-business isolation,
secret sentinels in vault/connection metadata/configuration, stable timestamp/ID
pagination, cursor tampering/expiry/dataset/owner/tenant binding, bounds and HTTP
CSRF/download/cache headers. Ruff passed for the service, routes and tests.
