# tinyCRM — Features

A single-operator CRM for self-employment: contacts, organizations, deals,
tasks, interactions, projects, documents and a watch list of sources to sweep.

FastAPI + PostgreSQL + S3 on the back, React on the front. Every row is
scoped to a `user_id` and every endpoint checks it — there are no teams, roles
or per-record permissions. Interactive API docs live at `/docs`.

Planned work is in [GitHub Issues](https://github.com/Niecke/tiny-crm/issues);
scope and conventions are in [CONTRIBUTING.md](CONTRIBUTING.md); how to run and
deploy it is in
[README.md](README.md) and [deploy/README.md](deploy/README.md).

---

## Entities at a glance

| Entity | What it is | Links to |
|---|---|---|
| **Contact** | A person. Address book + the fields that decide whether an approach is worth making. | organization (FK), interactions, projects, documents, tasks, deals, profiles |
| **Organization** | A company. Where a switchboard number and `office@` address belong. | contacts (FK), deals, interactions, documents, watches, profiles |
| **Deal** | An opportunity, from first sniff to finished engagement — direct, or a public tender. | contact + organization (FK), interactions, documents, tasks, projects |
| **Letter** | A letter written on a deal as Markdown, editable until it is marked as sent. | deal (FK), the interaction that logs its sending |
| **Task** | A to-do, optionally repeating. | contact, deal, interaction, profile (FKs), projects |
| **Sequence** | A reusable outreach plan (template), and a deal's running copy of it (enrollment). | deal (FK), one task per step |
| **Interaction** | One touchpoint: call, meeting, email, note. Past = log, future = plan. | contacts, organizations, deals, projects |
| **Project** | A named piece of work with a start and end. | deal (FK), contacts, tasks, documents, interactions |
| **Document** | A file in S3 with metadata and a preview. | contacts, organizations, deals, projects |
| **Note** | Free text written in seconds, linked now, later or never. | contact, organization, deal (FKs) |
| **Watch** | A source you check on a cadence: job board, careers page, tender portal. | organization (FK), watch checks |
| **WatchCheck** | One append-only sweep of one watch. | watch, created deal / task |
| **Profile** | A platform profile or agency listing, reviewed on a cadence. | organization + contact (FK), review tasks |

---

## Contacts

`GET|POST /contacts/` · `GET|PATCH|DELETE /contacts/{id}`

**Fields.** name, job_title, organization_id · email, email_secondary, phone,
phone_secondary, website · street, postal_code, city, country · birthday,
preferred_language · lifecycle_status, relation_type, source ·
known_day_rate + rate_currency, works_with_freelancers · first_contact_basis,
consent_since, consent_source, do_not_contact · retention_keep ·
keep_in_touch_days · tags, notes.

**Data retention.** `retention_keep` (**Keep**) takes a contact and its
organization off the list of data due for deletion; a merge keeps it if either
had it. `GET /contacts/{id}/retention` says where the record stands: `scheduled`,
`due`, `approved`, `kept` (with the reasons) or `not_outreach`, with the last
contact and the date. A contact of an organization gets its organization's answer.
The contact page shows it (Personal data, below).

**Two axes, not one.** `relation_type` (`customer` / `partner` /
`subcontracting_target` / `contracting_authority` / `former_colleague` /
`network`) is *what this party is to
me*; `lifecycle_status` (`lead` / `prospect` / `customer` / `former`) is *how
far along we are*. They filter together, so "partners we have not approached
yet" is one request — the row a single collapsed column would lose.

**`works_with_freelancers` is tri-state.** `true` / `false` / `null` = never
asked. `?works_with_freelancers=unknown` is the list that produces the next
approach; the UI shows "never asked" as grey, not red.

**Rate is a pair.** `known_day_rate` and `rate_currency` are refused half-way
in either direction, checked against the *merged* row on PATCH. Money is
`Numeric(14,2)` and a decimal string over the wire, never a float.

**May I write to them at all? (#125)** `first_contact_basis` records on what
grounds an unsolicited electronic first approach is lawful (§174 TKG 2021,
which covers legal entities too): `postal_or_in_person_only` (the default, and
what every existing record reads as — nothing recorded is no basis) /
`public_tender` (they invited offers) / `consent_given` / `existing_relationship`
(§174(4)). `consent_since` and `consent_source` keep where consent came from,
because "we have consent" without provenance is not a defence.
`do_not_contact` overrides every basis. An unknown basis is a 422; so is
`null` for the basis or the flag on PATCH. The rule, applied in the client
(`channelState` in `frontend-next/src/contacts.ts`): a `mailto:` link is only
offered when `do_not_contact` is false and the basis is not
`postal_or_in_person_only`; otherwise the address is shown as text with the
reason next to it. The server applies it as well before it sends a mail, there
also for the contact's organization marked do not contact (see
[Sending mail](#sending-mail)). Pressing such an address opens the explanation and, when
the basis is what is missing, a "Set the contact basis" link to the record's
edit form with the basis focused (no link for "do not contact" or an archived
record, nor for a contact whose organization is marked "do not contact",
where the explanation names the organization).
The contact form asks for the basis directly below the email field,
once an address is there, with the consent fields when consent is the basis or
already recorded; "Do not contact" is always shown. The rarely used fields
(second email and phone, website, address, source, freelancers, day rate,
language, birthday, Keep) sit under "More fields", collapsed on a new contact
and open on an edit. The contact list shows the state as a chip on every row,
the record page as a badge. This records a judgement the operator made — no
ECG-list lookup, no legal advice; `tel:` links are not gated.

**Codes are normalised.** `country` is ISO 3166-1 alpha-2 upper-cased,
`preferred_language` ISO 639-1 lower-cased, so a filter cannot split "AT",
"at" and "Austria" into three countries.

**Keep in touch (#551).** `keep_in_touch_days` (1–730, `null` = off, 422
outside) is how many days of silence make the contact due on `/keep-in-touch`.
`keep_in_touch_snoozed_until` and `keep_in_touch_stopped_on` are read-only on
`/contacts`: only the list's snooze and stop write them. A contact that
*becomes* a customer or a partner (`relation_type` or `lifecycle_status`
changes to it, and it was neither before) gets 90 days if the request does not send the interval itself
and none is set; an explicit `null` stays off. This applies to create, update,
an approved agent proposal and the business-card import. Stopping a contact does not outlast a later change to customer or partner: the empty interval is filled with 90 days again. A merge fills a blank
interval from the duplicate, but not on a survivor that was stopped, and never
copies the two dates. The contact form has a "Keep in touch" select (Off / 30 /
90 / 180 / 365 days, an interval that is not a preset is shown as its own
option) and fills in 90 days when type or status becomes customer or partner,
the contact was neither before and the field was left alone, because the form
always sends the field.
`/contacts` with a tag filter (live list) has **Keep in touch…**, which sets
the interval on every live contact carrying all the tags (`POST
/keep-in-touch/bulk`); the other filters do not narrow it.

**Filters.** `?search` (name, job title, organization name — #269) · `?organization_id` · `?lifecycle_status` ·
`?relation_type` · `?source` · `?country` · `?works_with_freelancers=yes|no|unknown` · `?tag` (see Tags).
An unknown filter value is a 422, never silently ignored.
`?attention=awaiting_reply|untouched` (#271) lists who has not answered a letter
or mail, or which prospects and customers have had no contact in 90 days, as the
dashboard counts them (DASHBOARD.md, group D). A planned entry whose date
passed unconfirmed is not contact, and `do_not_contact` contacts are not
listed. The **Activity** selector on
`/contacts` sets it.
`?sort=name` (default) or `?sort=last_contact` (#15): most recent *past*,
non-archived interaction linked to the contact first; never-contacted contacts
last, then by name. The **Sort** selector on `/contacts` sets it.

**Duplicates and merge (#141).** Warn, never block: there is no unique
constraint, and nothing refuses a second copy of a person.
`GET /contacts/duplicates?name=…&email=…[&exclude_id=…]` returns up to ten of
the caller's live contacts that may be the same person — the same email (either
address, ignoring case and surrounding spaces) or a similar name (pg_trgm
`similarity() ≥ 0.5`, `NAME_SIMILARITY` in `routers/contacts.py`) — email
matches first. Neither parameter is a 422. The new
contact form asks it as you type (the second email when the first is empty) and shows "Possibly already a contact", with a
link to each match. `POST /contacts/{id}/merge`
with `{"duplicate_id": …}` folds the duplicate into `{id}`, the contact kept,
in one transaction: its deals, tasks and notes and its interaction, document
and project links move over (a record linked to both ends up linked once), the
kept contact's empty fields are filled from the duplicate (the rate only as a
pair; the two email and the two phone slots as a set, so an address is neither
doubled nor lost while a slot is free), tags are unioned (except Google sync's
`google-deleted` marker), and the duplicate is archived. Each moved record gets
a new version, so a form opened on it before the merge is refused (409), and an
`update` entry in its own history. History records an `update` on the kept
contact and an `archive` on the duplicate; neither's past history moves. Same id twice is a 422, an archived contact on either side a
409. Restoring the duplicate later brings the contact back, not its records.
Its Google link stays with it: an archived contact is not synced, and erasing it
queues the Google delete as usual. The contact page's **Merge duplicate…**
picks the duplicate and says what will happen before it does.

---

## Organizations

`GET|POST /organizations/` · `GET|PATCH|DELETE /organizations/{id}`

name, domain, email, phone, address, industry, notes, and the same
first_contact_basis, consent_since, consent_source, do_not_contact as a contact,
with the same default and rule: the organization's own email is gated by the
organization's fields, each listed contact's email by that contact's — there is
no inheritance between the two. Also `retention_keep` and
`GET /organizations/{id}/retention`, as on a contact. `?search` matches name
**or** domain — an email signature often gives the domain and nothing else.
Reads carry `contact_count`, computed as one correlated subquery on the list
query rather than a request per row.

`email` and `phone` here are the *company's* (`info@`, the switchboard), not a
person's. Deleting an organization is `SET NULL` on its contacts: losing the
company must never delete the people who worked there.

**On the organization page** (#691) each tab's number is the total of the list
behind it. **Deals** counts the organization's deals and the deals without an
organization whose contact works there, open first, then won, then lost.
**Tasks** counts the open tasks about its contacts, about those deals, or about
an interaction logged on the organization; one matching several ways counts
once. **Interactions** counts what is logged on the organization or on one of
its contacts, named on the row, each entry once. Archived deals, tasks and
interactions are left out; an archived contact's tasks and interactions are not.
Deals, Tasks and Interactions show 25 rows a page.

---

## Business card scanning

`POST /business-cards/scan` · `GET /business-cards/scans` ·
`GET`/`DELETE /business-cards/scans/{id}` · `POST /business-cards/import` ·
screen: Contacts → **Scan card** (#262, #287)

**Read, check, then file — never in one step.** `scan` takes a photo of the
card's front and, optionally, its back (multipart `front` / `back`; JPEG, PNG,
GIF or WebP by their bytes, 5 MB a side) and answers **202** with a scan id at
once; the worker reads the card. A scan is `pending`, `reading`, `ready` or
`failed`. A ready one holds a *draft*: the person, the company, the company
already on file it most likely is — matched when the scan is fetched, so it
reflects the companies on file at review time — and where the card sits in each
photo (`front_box` / `back_box`: `[left, top, right, bottom]` in pixels of the
photo as the model saw it, or `null`). Those are the upload's own pixels unless
the model downscaled a large photo first; the screen sends at most 1600 pixels a
side, which the default model does not downscale. Nothing is filed until `import`
files the corrected draft: either a new `organization` or
`contact.organization_id` for one on file (both is a 422), created in one
transaction so a refused contact never leaves a company behind. With `scan_id`
the same transaction deletes the scan.

**Scans wait to be reviewed.** `GET /scans` lists the caller's open ones, newest
first, so drafts survive a closed tab. `DELETE` discards one in any state. The
worker sweeps every 10 minutes: a scan still unread after an hour fails, and any
scan is deleted 7 days after it was created.

**Limits per user (#630).** A scan is a paid read, up to 10 MB of photos and a
job on the `cards` queue, so each user has a budget of 30 scans and, counted
separately, 30 imports per 10 minutes (Request limits, under Auth and
hardening). On top, at most 20 scans of one user may wait to be read: only
`pending` and `reading` count, so a scan that is read, fails or is discarded
makes room. One more is a **429** that says so, and nothing is stored or queued;
uploads arriving together cannot pass the cap. Superusers change all three
numbers on the System page (below).

**The scan stores the photos only until read.** They wait in the scan's row in
Postgres, never in the job's arguments, and are cleared in the same statement
that records the result or the final failure. The nightly dump holds no rows of
this table; a Hetzner server snapshot taken while a photo waits does.

**The card is kept.** `import` is multipart: `card`, the corrected card as JSON
(at most 1 MiB, else 400), and the files `front` and `back`, both optional JPEGs
of at most 5 MB. They become one PDF, a page per side, front first, filed on the
new contact as the document `Business card – <name>`. A photo that is too large
(413), not a JPEG (415), over 3000 pixels a side (413), with more than 100 scans
(422) or undecodable (422) is refused before anything is written; if the object
store refuses the file, the answer is **502** and no contact, company or document
is filed. Without photos no document is made.

The server has deleted its copy by the time of the review, so the screen sends
the photos it still holds in the tab. After a reload, on another device or after
signing out it has none: the review says so, and the contact is saved without a
document.

**Cropping.** The model returns the card's edges along with the fields. The
screen cuts each photo to them, with a 2% margin, and shows what will be stored;
each cropped side can be switched back to the whole photo. A missing or
nonsensical box, or one under a tenth of the photo's width or height, never
blocks anything — the whole photo is used. The crop is an
upright rectangle: a tilted card keeps some background. A side the browser
cannot turn into a JPEG is not stored, and the review says so.

**The reading is Claude's.** `app/business_cards.py` sends the photos to the
Anthropic API (`ANTHROPIC_API_KEY`, model `BUSINESS_CARD_MODEL`) and gets back a
fixed schema rather than a column of OCR text — the hard part of a card is which
line is the person and which number the switchboard. Without a key `scan` is a
**503** naming the variable, and so is a scan that cannot be queued
(`QUEUE_UNAVAILABLE`). A timeout, a connection error, a rate limit or a 5xx is
retried up to three times. A refusal, an unusable answer, any other error, or a
card with neither a name nor a company fails the scan at once, with a message the
screen shows as is; neither the photos nor the reading reach a log. A ready
scan also carries `usage` — the model that answered (after a refusal fallback,
the one that took over) and the input and output tokens it billed — shown on the
review screen and logged, so the cost of a read can be checked against the price
list.

**Matching an existing company.** Same domain first — taken from the printed
domain, the website, or the email unless that is a mailbox provider's
(gmail.com, gmx.at, …) — however the stored domain was typed (`www.`, a whole
URL); then the same name, ignoring case. Live companies of this user only. A
match is preselected on the review screen, so one company does not become two.

**On the phone.** "Take photo" opens the rear camera; "Upload" picks a file.
The screen shrinks each photo to 1600 px on its longest edge as a JPEG before
sending it, which also turns an iPhone's HEIC into something the API accepts.
After the upload the form is empty again, so a stack of cards can be
photographed one after the other. The scans are listed below it and update while
they are read; **Review** opens a draft. The photos are shown beside it, and
**Try again** offered on a failed scan, only in the tab that took them.

---

## Google Contacts sync

`GET /google/status` · `GET /google/connect` · `GET /google/callback` ·
`DELETE /google/connection` · `POST /google/sync[?dry_run=true]` ·
`POST /google/sync/confirm` · screen: Account → **Google** (#232)

**Both ways, but not everything.** Every live CRM contact is pushed to the
connected Google account and gets the sync label there (`GOOGLE_SYNC_LABEL`,
default `tinyCRM`). Only Google contacts *carrying that label* come back, so
the rest of the phone's address book never lands in the CRM. Labelling a phone
contact `tinyCRM` is how it gets filed. Archived contacts are left alone until
restored.

**Connecting.** "Connect Google" asks `GET /google/connect` for the consent URL
(contacts read/write, offline, with the consent screen every time) and sends
the browser there; Google comes back to `/google/callback`, which knows whose
account it is from a signed, ten-minute `state` — valid only in the browser
that asked, which holds its nonce in a cookie — and lands on
`/account?google=connected` (or `=mail_denied`, see Gmail reading,
`=send_denied`, see Sending mail, `=other_account`, or `=error`, the last two
storing nothing). The refresh token is
Fernet-sealed with `GOOGLE_TOKEN_ENCRYPTION_KEY` — its own key, so rotating
`JWT_SECRET` does not disconnect anyone. Disconnecting revokes it and forgets
the account but **keeps the links**: reconnecting the same Google account
duplicates nothing. Connecting a *different* account drops them.

**The first sync is a dry run.** It matches unlinked contacts by email (either
CRM address against any Google one, case-insensitive), then by phone number
normalised to digits (`0043 1 234` = `+43 1 234`), and reports the matches,
the ambiguous cases (several candidates, or two contacts claiming one) and what
would be created on each side. Nothing is written in either place. Only after
"Confirm and sync" (`POST /google/sync/confirm`) may a real sync run; before,
`POST /google/sync` is a **409**. Matching keeps running for every contact
that is still unlinked, so a contact added later is linked to its phone entry
rather than duplicated. Ambiguous contacts stay unlinked and unpushed until the
duplicates are cleaned up.

**What maps.** name ↔ `names[0]` (split on the last space when written),
job_title / organization ↔ `organizations[0]`, email / email_secondary ↔
`emailAddresses[0]` / `[1]`, phone / phone_secondary ↔ `phoneNumbers[0]` /
`[1]`, website ↔ `urls[0]`, the address ↔ `addresses[0]` (country ↔
`countryCode`), birthday ↔ `birthdays[0]` (one without a year stays in Google
and is not imported), preferred_language ↔ `locales[0]` (language subtag),
notes ↔ `biographies[0]`. Status, relation type, source, rate, freelancer
answer and tags never leave the CRM. Updates name only these person fields,
and replace only those entries: a third email, a photo or a relation on the
phone is never touched.

**Organizations are linked, not created.** A company name from Google links
the contact to a live organization of the same name (ignoring case). A name
with no match is logged (contact id only) and the contact keeps its own.

**Merging.** Each link stores both sides as they stood after the last sync.
A field changed on one side goes to the other; changed on both, the newer
change wins (CRM `updated_at` against the Google contact's `updateTime`) and
counts as a **conflict** — logged with the contact id and field name, never
the values, and summed on the account card. A change from Google lands in the
contact's history like any edit.

**Deletes never cascade into the CRM.** A Google contact that is deleted or
loses the label unlinks its CRM contact and tags it **`google-deleted`**
(shown as a warning badge). While tagged it is not pushed again; removing the
tag puts it back in line, matched or recreated on the next sync. An archived
contact is tagged the same way, so restoring it does not push it back. A
Google contact that gets the label again is matched (email, then phone) to
its tagged CRM contact and relinked, and the tag comes off. A Google change
to an archived contact waits and is applied once the contact is restored.
Erasing a linked contact in the CRM queues its Google delete
(`google_pending_deletes`), done on the next sync; the contact is not imported
back from Google meanwhile.

**One at a time, loudly.** The CronJob (every 15 minutes,
`python -m app.cli google-sync` → `scripts/google_sync.py`) and the "Sync now"
button run the same `app/google_sync.py`, under a per-user advisory lock: a
second run while one is going is a **409**. Pulls are incremental with the
People API's sync token, falling back to a full read when it expired. Writes
use the etag; a contact edited on the phone in between is read again and
retried once. 429s and 5xx are retried with backoff. A failed run stores its
reason in `last_error` (shown in red on the account card; an `invalid_grant`
says to reconnect), answers **502**, and makes the CronJob's run fail. Without
the `GOOGLE_*` settings every route but `/status` is a **503** naming them.

---

## Gmail reading

`GET /google/connect?mail=true` · `DELETE /google/mail` · screen: Account →
**Google** → Mail (#622, replaces filing by BCC and forwarding, #463 and #602)

**Opt-in.** "Connect Google" asks for contacts only. "Turn on mail reading"
asks for `gmail.readonly` as well. An existing contacts connection keeps working
without a reconnect. If the Gmail box is left unticked on Google's screen,
contacts stay connected, reading stays off and the account page says why.
"Turn off mail reading" leaves the contacts sync and the filed mails alone;
disconnecting Google, or connecting another account, stops reading too. Turning
reading on cannot switch accounts: Google is told which one is connected, and if
another is chosen anyway, nothing is stored and the account page says why.

**The run.** The `google-sync` CronJob (every 15 minutes) reads mail after the
contacts, per user and under its own lock. The first run takes Gmail's history
cursor; later ones file what was added since. If the cursor has expired, the run
takes a new one and searches from a day before the last good run. There is no
"check now" button.

**What is filed**, once each, as a done `email` interaction:

- A mail with the `SENT` label: **outbound**, linked to every live contact whose
  `email` or `email_secondary` is in To, Cc or Bcc. With no such contact it is
  not filed. The label decides, not `From`, which can be forged.
- A mail whose `From` is a live contact: **inbound**, linked to every live
  contact holding that address, not to others in To or Cc. It ends a running
  sequence as replied.
- Nothing else: not mail from anyone else, drafts, spam, trash or chats, and not
  automatic mail in either direction (`Auto-Submitted` other than `no`,
  `X-Autoreply`, `X-Autorespond`, `Precedence` `auto_reply`, `bulk` or `list`,
  or `List-Id`). Only the headers are read to decide; the body of a mail that
  matches no contact is never requested.

The subject is `(no subject)` when empty. The notes are the plain text, else the
HTML turned into text, cut at 50,000 characters with `[truncated]`. Attachments
are ignored. `occurred_at` is when Gmail got the mail, at most now.

**Evaluation.** When the operator has it on, newly filed mails are read by an AI
("Mail evaluation" below).

**Once.** A mail is recognised by its Message-ID (kept as a hash), which also
covers what Brevo filed before. A mail whose interaction was deleted does not
come back.

**Earlier mail.** A contact who is created, imported, restored or given a new
address gets the mails of the last 730 days with that address on the next run.
If such a mail is already filed for someone else, the new contact is linked to
that entry. Older entries do not end a sequence started since. After 10 minutes
a run starts no further address; the account page shows how many are left.

**Failures** stop only that user's run: the reason is on the account page and
the System page, the CronJob's run fails, and the mail is read again next time.
Calls stay under 5,000 quota units a minute. Logs hold no address, subject, body
or token.

---

## Sending mail

`POST /contacts/{id}/mail` · `GET /google/connect?send=true` ·
`DELETE /google/sending` · screens: Account → **Google** → Mail, and **Write
email** on a contact or deal page (#625)

**Opt-in**, apart from mail reading. "Turn on sending" asks for `gmail.send` on
top of the contacts scopes; connecting Google and turning reading on do not. An
existing connection keeps working without a reconnect, and turning sending on or
off leaves the contacts sync and mail reading alone. With the Gmail box left
unticked, sending stays off and the account page says why; choosing another
Google account stores nothing. "Turn off sending" and disconnecting Google make
the endpoint refuse.

**One mail**: plain text, to one of the contact's own two addresses, from the
connected Google address under the user's name. No Cc, Bcc, attachments, HTML,
templates or replies within a thread. Subject up to 255 characters on one line (a
tab becomes a space), text up to 50,000. Gmail puts it in its Sent folder. The button is on the
contact page and on the deal page, where the mail goes to the deal's contact.
A draft stays while the page is open, until it is sent. Sequences still send
nothing on their own, and system mail (invites, resets, briefing, digest) still
goes through Brevo.

**Filed at once** as a done outbound `email` interaction on the contact and, if
given, the deal, exactly like a logged email: a draft deal moves to `lead`, and
`follow_up_days` files a follow-up task. With mail reading on it is not filed a
second time: it is claimed by its Gmail message id.

**Refused, with nothing sent** (409, 422 or 404): sending off; contact archived;
contact, their organization or the deal's organization do not contact; no basis
for email; `=?` in the subject (it would not be sent as written); an address that is
not the contact's or not a valid one (a non-ASCII address included); deal
archived or anonymized; another user's contact or deal. 503 without the Google
settings.

**When Google fails** (502), nothing is filed and the text stays in the dialog.
A failure that arrives after the dialog was closed or its page left is also shown
above every page until dismissed.
A mail Google refused was not sent. When the outcome is unknown (no answer, or a
5xx), the mail is **not** repeated and the message says to check Gmail's Sent
folder first. Logs hold no address, subject, text or token.

---

## Mail evaluation

With `MAIL_AI_ENABLED` on, an AI model reads each newly filed mail that has a
contact and puts suggested changes into **Approvals** (#549). Nothing in the CRM
changes until the user approves. It is off by default and set by the operator
for the whole installation; while it is on, Account → Google → Mail says that an
AI service reads newly filed mails. System → Integrations shows **Mail
evaluation**.

**Which mails.** At most 7 days old, linked to a live contact, with text, of an
active user with mail reading on. The 730 days of earlier mail are therefore not
evaluated. A mail is evaluated once, whatever is retried or run twice.

**What is sent** (`app/mail_ai.py`): the subject and the new text of the mail
(quoted history and signature cut, at most 20,000 characters; when nothing is
left after cutting, for example on an attachment-only reply, the whole text with
quoted history and signature, up to the same limit), its direction and
date, and of the records around it the names of the contacts and their
organizations, up to 10 open deals of theirs (title, stage, value, currency,
expected close) and up to 20 open tasks (title, due date). Records are named by
aliases such as `C1`; no ids, addresses, phone numbers or notes are sent.

**Suggestions**, at most 5 per mail:

| Suggestion | Proposal |
|---|---|
| Task | a new task on the contact or deal, linked to the mail, due 23:59 in `BRIEFING_TIMEZONE` |
| Needs a human | the same, tagged `needs-human` |
| Deal update | stage (`qualified` to `lost`), expected close date, or the value of a fixed-price deal in the same currency |
| Do not contact | on a received mail only, and only to set it |

Each has a reason and a quote of the mail, and links to it (**Open the mail**).
A suggestion is dropped when its quote is not in the text sent, when it names a
record that was not given, or when it repeats the current value, an open task or
a pending proposal. The mail is passed as untrusted data and the model has no
tools; a plausible but wrong suggestion about the mail's own records is still
possible, and the approval is what stops it. Deleting the mail's interaction
deletes the proposals made from it.

**Timing and failures.** The worker looks for new mail every 5 minutes, so a
suggestion appears up to about 20 minutes after a mail arrives. A provider fault
(timeout, rate limit, server error, refused key) is tried again after 5, 15, 45
minutes and so on, at most every 6 hours, until the mail is 7 days old; each
failed attempt is a failed job on the System page. After the second answer that
does not match the schema the mail is given up. No request starts once the
calendar month's recorded cost has reached `MAIL_AI_MONTHLY_CAP_EUR`; the cost
is that of [AI usage](#ai-usage), and so is the month. A request whose cost
cannot be recorded stages nothing. The job log has model, tokens and cost per
mail, never an address, subject, text, quote or key. "Stop sequence" is not suggested: a filed reply already ends it.

`scripts/eval_mail_ai.py` measures precision, recall, cost and latency of one or
more models on a file of mails with the expected suggestions.

---

## Deals

`GET|POST /deals/` · `GET|PATCH|DELETE /deals/{id}` · `POST /deals/{id}/stage` ·
`GET|PUT /deals/stage-probabilities`

**Stages.** `draft → lead → qualified → proposal → negotiation → won →
running → completed`, plus `lost`. Won ≠ finished: a long engagement stays on
the board the day the work starts.

**Prefilled from a record.** From a deal page, **Log call**, **Log
interaction** and **Add note** start linked to the deal, its contact and its
organization; **Add task** starts with the deal and its contact (a task has no
organization). **Follow up** on an interaction there takes the deal, and the
interaction's first contact or else the deal's. **New deal** on a contact's
page starts with that contact and its organization, and picking a contact in
the deal form fills the organization if it is still empty. Because
of these links, an inbound entry logged on a deal counts as a reply from its
contact or organization, so it can end sequences on their other deals too (see
"Stops by itself").

**Anonymized deals.** Once data retention has removed the personal data
(`anonymized_at`), the deal is titled "Anonymized deal", keeps value, source and
stage history, and is read-only: `PATCH` and the stage endpoint are a 409, the
page shows when it happened and offers no edit, stage, letter or sequence
control. Archive still works.

**A draft is open, but not in play** (#255). `draft` is the research and the
letter before anything is sent; moving it to `lead` says it went out, and
starts the clock a lead is chased by. A draft is on the board and in
`?status=open`, and is left out of everything that counts or chases the
pipeline: `?stalled`, `?overdue`, the briefing's stalled and overdue deals, and
the dashboard's pipeline, velocity and attention figures. A new deal still
starts at `lead` unless `draft` is asked for.

**Sending the outreach moves the draft** (#254). An interaction of kind
`letter` or `email` with `done=true` moves every linked deal in `draft` to
`lead`, through the same path as the stage endpoint (stage event,
`stage_changed_at`). That happens when it is logged as done, and when a planned
one is marked done or becomes a letter or email while done. Deals in any other
stage are left alone; a planned letter moves nothing. The same outbound,
done letter or email also moves the `checked` lead candidates linked to the
deal's organization to `contacted` (Lead candidates, below).

**`?status=` is the coarse question** the UI actually asks — `open` (not
decided yet: drafts and what is still being competed for), `active` (on my
plate, the default, includes won and running), `won`, `finished`. `?stage=`
filters one exact column.

**Value is not one number.** `value_type` picks the shape:

| value_type | fields used |
|---|---|
| `fixed` | `fixed_value` |
| `rate_based` / `retainer` | `rate` + `rate_unit`, optional `estimated_volume` + `volume_unit` |

A row priced two ways at once is refused; a quantity with no unit is refused.
Switching `value_type` on a PATCH drops the other shape's fields — that is a
re-pricing, not a contradiction.

**`expected_value` is a stored generated column**, so it cannot drift from what
it derives from. It is **NULL, never 0**, when no total exists: open-ended
deals must not be summed in as zeros. **Units are never converted** — a day
rate against a volume in months derives nothing rather than inventing a factor.

**A stage is not a label.** `apply_stage()` is the one code path (both the
stage endpoint and PATCH route through it): arriving in a decided stage stamps
`closed_at`, pins `probability` to 100 or 0, and decides whether `lost_reason`
may exist. Sending a `lost_reason` with any stage but `lost` is a 422; one
already stored on a deal being won or reopened is cleared. Deals created from a
watch sweep go through it too. Reopening a decided deal clears
the pinned 100/0, so it falls back to its stage default; a probability sent
with the reopen is kept as typed.

**Closing its tasks with it** (#696). Winning or losing a deal with open tasks
offers to complete them: "Mark as won" lists them all checked (only when there
are any, and not when `running` or `completed` is corrected back to `won`), and
"Mark as lost" lists them unchecked. The stage endpoint takes them as
`complete_task_ids` (only with `won` or `lost`; a task of another deal is a
422) and completes them in the same transaction as the move, each like a ticked
one: `completed_at`, history, the next instance of a repeating task. Tasks done
or archived meanwhile are skipped. A running sequence's step completed this way
is recorded as done; no next step opens and the end action does not run. There
is no offer when the stage is set in the edit form, by an approved agent
proposal, or straight to `running` or `completed`. A win also goes ahead without
it when the tasks cannot be read within 5 seconds or the page is left first.

**Probability: typed, or the stage default** (#120). `probability` is what
the operator typed and is mostly empty, so each stage in play has a default
win probability: lead 10, qualified 25, proposal 50, negotiation 75 to start
with (`DEFAULT_STAGE_PROBABILITIES` in `app/models/deal.py`), changed per user
under Account → Stage probabilities (`GET|PUT /deals/stage-probabilities`,
stored in `stage_probabilities`; a stage without a row uses the repo's value,
and saving a stage at its repo value removes its row, so it follows the repo again).
The default is **applied when read, never written into the deal**, so a typed
estimate stays distinguishable from a default and changing a default moves
every deal relying on it. `DealRead` carries `effective_probability` and
`probability_source` (`typed`, `stage_default`, or null for a draft and an old
decided deal with none); the deal page shows "25% (stage default)". Arithmetic
on numbers the operator chose, not a scoring model.

**Why it was lost, and when to look again** (#118). Next to the free-text
`lost_reason`, a lost deal can carry a `lost_category` — `price` · `timing` ·
`scope` · `competitor` · `no_response` · `other`, any other value a 422 — and a
`revisit_at` date. Both follow `lost_reason`'s rules exactly: sent with any
stage but `lost` (POST, PATCH or the stage endpoint) is a 422, both are cleared
when the deal leaves `lost`, and both are kept when a lost deal is edited
without a stage change. From `revisit_at` on, the deal is in the morning
briefing. "Why do we lose?" is `GROUP BY lost_category`; deals lost before this
have NULL there rather than a category guessed from their free text.

**Where it came from.** `source` is the same closed set as `Contact.source`
(`referral` · `inbound` · `outbound` · `event` · `job_board` · `tender_portal`
· `other`). `POST /deals` with a `contact_id` and no
`source` takes the contact's (a `source` in the body, `null` included, wins).
Watch sweeps and the CSV import leave it empty. "Where did the wins come from?"
is `GROUP BY source`. The deal form, the Lost dialog and the deal page carry
all three fields.

**Stage history.** `stage_changed_at` is when the deal entered its current
stage, stamped **only when the stage actually changes** — a PATCH of the title
does not reset the clock. Every move, including creation (`from_stage` NULL),
appends a row to `deal_stage_events` (`from_stage`, `to_stage`, `changed_at`,
`lost_reason`); moving back adds a row rather than editing one, and deleting a
deal cascades to its events. Deals that predate this carry `created_at` as
their `stage_changed_at` — a floor, not the real move — and have no events.

**Ordering.** Expected close date ascending, **NULLs last** — an undated deal
is not urgent. `?sort=stage_changed_at` puts the longest-waiting deal first.
`?sort=open_first` (#691) puts open deals first (soonest expected close, undated
last), then won (`won`, `running`, `completed`), then lost, the decided ones
newest `closed_at` first.

**Filters.** `?search` (title, organization name, contact name — #269) · `?stage` · `?status` · `?contact_id` ·
`?organization_id` (with `include_contacts=true`, also the deals without an
organization whose contact belongs to it; without `organization_id` that is a
422) · `?kind` (`direct` / `tender`) · `?stalled=true` (in play, no next step) · `?overdue=true`
(in play, `expected_close_date` before today — today in `BRIEFING_TIMEZONE`, as
the briefing has it) · `?revisit=true` (lost, `revisit_at` today or earlier,
oldest date first unless `sort` is given). On `/deals` the scope menu offers it
as **Due for a revisit**.

**A public tender is a deal flavour, not an entity** (#129). `deal_kind` is
`direct` (the default, and what every older deal reads as) or `tender`. A
tender keeps the same pipeline, contacts and documents, and its
`organization_id` **is the contracting authority** — the buyer is never typed in
twice. The tender facts, all nullable:

| field | values |
|---|---|
| `cpv_type` | `service` / `supply` / `labour_leasing` |
| `procedure` | `open` / `restricted` / `negotiated` / `direct_award` / `competitive_dialogue` / `framework_call_off` / `other` |
| `submission_deadline` | a moment with its time of day — portals close at 10:00, not midnight |
| `sme_suitable`, `consortium_allowed` (ARGE), `multi_role` | true / false / null for "not known yet" |
| `fit` + `fit_reason` | `solo` / `consortium_only` / `no`, and why (one sentence, at most 500 characters) |

Any tender fact on a `direct` deal is a 422. `fit` without a non-blank
`fit_reason`, or a reason without a `fit`, is a 422 — checked against the row as
it will be after a PATCH, like the pricing fields. Switching a tender to
`direct` clears its tender facts in the same request. The form has a "Public
tender" box that shows the tender section and relabels the organization
"Contracting authority"; the deal page shows the facts with the days left; a
board card shows "Tender · due …", in the warning tone for the last three days;
the list has a kind filter. Every open tender's deadline is in the morning
briefing.

### Letters on a deal (#535)

A deal has letters of its own: written in the browser as Markdown with a
preview, frozen when they are marked as sent. `GET|POST /letters/` · `GET|PATCH|DELETE /letters/{id}` · `POST /letters/{id}/send` ·
`POST /letters/{id}/duplicate` · `GET /letters/{id}/markdown` · `GET /letters/{id}/pdf`. A letter is `Versioned` (a stale
save is a 409 and shows the usual notice) but not a `Record`: no archive, search
or change history, and it is erased with its deal, or by data retention when the
deal is anonymized.

**Fields.** The keys of `briefe/vorlage.md` in niecke-it-consulting, as columns:
`recipient_company` (`empfaenger_firma`), `recipient_contact`
(`empfaenger_ansprechpartner`), `recipient_address` (`empfaenger_adresse`),
`recipient_city` (`empfaenger_plz_ort`, postcode and city in one line),
`subject` (`betreff`), `letter_date` (`datum`, empty = the day it is printed),
`language` (`sprache`, `de` or `en`, empty = German), `qr_code`, `qr_url`,
`created_by` (`erstellt_von`) and the Markdown `body`. A value is one line of at
most 300 characters (a line break would break the file), `qr_url` starts with
`http://` or `https://`, the body has up to 20,000 characters.

**A new draft is prefilled** from the deal and stored as plain text, never as a
placeholder: the company (the deal's organization, else the contact's), the
contact line (`z. H. {name}`, `Attn. {name}` in English), the contact's street
and postcode/city or else the organization's one-line address split at its last
line break or comma, the language of the contact if it is English, and the
generator's own salutation and closing. Gender is never guessed; the salutation
is the neutral one and is edited by hand. A letter can be started on a live deal
in an open stage (`draft` to `negotiation`) whose organization and contact are
not do-not-contact.

**Mark as sent** (`POST /letters/{id}/send`) needs a company, a subject and a
text (422), and a sent date that is not in the future (default: today in
`BRIEFING_TIMEZONE`). In one transaction it links a done, outbound `letter`
interaction of that day on the deal that no letter uses yet, or creates one
(with an optional follow-up task, as when logging a letter by hand); sending
moves a `draft` deal to `lead`, with a new or a reused interaction. It sets `sent_on` and, if empty, `letter_date`.
A second call is a 409. A sent letter is read-only (PATCH is a 409, the page
shows text); deleting the interaction leaves it sent.

**Also.** `POST /letters/{id}/duplicate` makes a new editable draft on the same
deal without the sent date, letter date, interaction and source file.
`GET /letters/{id}/markdown` downloads the letter in the `vorlage.md` format,
which the generator reads; a parsed file written out again is byte-identical
(comments are not kept). `DELETE` removes a draft or a sent letter; the
interaction stays. The deal page has a Letters tab (newest first, with the
count); the editor is `deals/{id}/letters/{letterId}`. Letters are in the data
export (`letters.json`).

**PDF (#536).** `GET /letters/{id}/pdf` (button "Download PDF" on the letter
page) returns the finished DIN 5008 letter as an attachment, for a draft, a
sent letter and a letter on an archived deal alike. The look is that of
`niecke-it-consulting/typst/letter.typ`, copied to `app/templates/letter/`
(letterhead, return line, address block, date, subject, text, closing,
signature, footer, optional QR code; German and English dates as in the
generator). It is made on each request and not stored.

**Sender (#591).** A letter prints the company data plus the personal data of
the letter's owner, both from the database. The company (one per installation:
name, owner, tagline, address, short place, website, GISA and register number,
court, and the privacy notice overrides) is edited by superusers under Account →
Company (`GET|PUT /admin/company`). Each user edits their own name, role, e-mail
and booking link under Account → Letter sender (`GET|PUT
/users/me/letter-sender`). A save replaces everything; there is no history.
Required fields must be filled, one line, at most 300 characters; links must be
http(s), the notice link without spaces, `<` or `>`; each notice text holds at
most 2 000 characters and must have text to print. The owner is optional: the
footer's "Inhaber: …" is the company's, never the signer's name, and is left out
when empty. Without the company
data or the user's own, the PDF is 503 and says which page to fill in. A sent
letter keeps its text, but the PDF always prints the current sender data. The
deprecated `LETTER_SENDER` setting (chart value `backend.letters.sender`) only
fills the empty tables when the API starts; no sender data is in this public
repository.

At the bottom of page 1, above the footer, every letter written in tinyCRM
carries a short Art. 14 GDPR privacy notice in the language of the letter:
controller, source of the data, purpose and legal basis, the right to object (a
bold sentence of its own), the other rights, and a link to
`https://{web}/datenschutz` with the company's `web`. It needs no configuration.
The company settings can replace the link, the German text and the English text,
each on its own; a text is Markdown printed as written, and empty means the
built-in default. An imported letter (`source_file` set) was sent without
the notice and renders without it; its duplicate has it.

Letter text is data only. It is read as Markdown in Python (`app/letter_pdf.py`)
into a fixed set of nodes: paragraphs, headings (printed bold), bullet and
numbered lists, quotes, code, bold, italic, code spans, line breaks and links.
Raw HTML, images and reference links are off and print as the text typed; a link
is kept only for `http:`, `https:`, `mailto:` and `tel:`. Typst code in any field
is printed, never run; the template never calls `eval`, and no file or URL is
read. The render runs in a child process with an empty environment, 10 s CPU,
1 GiB address space and a 15 s wall-clock limit, one at a time per API process;
a request that waits 15 s for its turn gets a 503. A last paragraph that starts
or ends with a usual closing phrase is used as the closing, else the default is
added.
A letter over 20 000 characters, 300 paragraphs and items, 6 nested lists and
quotes, or 10 nested bold, italic and links is a 422 (a link target over 2 000
characters loses the link, the text stays); a timeout is a 504, any other render failure a 500. A letter
is meant to fit one page; a longer one prints on more.

**Import of letters already sent.**
`python -m app.cli import-letters EMAIL PATH... [--apply]` loads letter files
as sent letters. `PATH` is a list of Markdown files, or a single `-` for a tar
archive on stdin (`deploy/README.md`; regular `*.md` members only, read in
memory). Without `--apply` it is a dry run: the same code, rolled back. Every
file counts as sent, so pass only letters that went out. The company is matched
to exactly one live organization by `company_key`, the deal is its newest open
outbound deal, else its newest deal; a deal without an organization of its
own counts for its contact's organization. A letter whose organization is missing or
ambiguous, or without a deal, is listed as unmatched; an unreadable or unknown
key file is listed and left out. A letter is found again by file name and letter
date and then skipped, never overwritten. A matching interaction of that day on
the deal, organization or contact is linked; without one the letter is imported
anyway and listed under "No letter interaction that day". No organization, deal
or interaction is ever created or changed.

---

## Tasks

`GET|POST /tasks/` · `GET|PATCH|DELETE /tasks/{id}`

title, description (markdown), due_date, priority 0–2, done, tags. Reads carry
`completed_at`: stamped by the server when `done` turns true, cleared when it
turns back, and left alone by any other edit.

**Three independent links** — `contact_id`, `deal_id`, `interaction_id`, all
nullable and orthogonal. Reads carry `contact_name` / `deal_title` /
`interaction_subject` so a list says what each task is about without a request
per row. `?contact_id=` / `?deal_id=` / `?interaction_id=` answer "what do I
owe this record?". All three are `SET NULL`: deleting the person does not
silently drop the work.

**Projects.** `project_ids` is many-to-many, on reads, create and PATCH (`[]` or
`null` takes the task off every project; left out, it stays as it is). A missing
or foreign project is a 404. A change counts as a change of the task: history
entry and new `version`. The task form does not show it; the project's page does.

**Recurrence.** `recurrence_rule` (`daily` / `weekly` / `monthly` / `yearly`),
`recurrence_interval`, `recurrence_until` (inclusive), `recurrence_parent_id`.
Deliberately not RRULE — a closed set the UI renders as a dropdown.

Completing a recurring task **creates the next instance and leaves the current
one done**, so "did I actually check in March?" stays answerable. The next due
date is computed from the *completion*, not the missed slot: finishing on time
keeps the cadence, finishing late re-anchors, so an overdue task yields exactly
one instance instead of a backlog. Month steps clamp to short months
(31 Jan + 1 month = 28/29 Feb) and the time of day is preserved. The successor
inherits description, priority, tags, project links and all three record links.

Un-ticking removes that next instance again if nobody has touched it (never
edited, not done, not archived, filed under the same projects), so undoing a mis-tap leaves one open task and
ticking again creates one successor. A touched one stays, and the series is not
forked.

The PATCH response is `TaskCompletionRead` — it carries `next_occurrence` only
when the server actually created one, so the UI never guesses.

**Filters.** `?search` (title, contact name — #269) · `?include_done` · the three link filters ·
`?organization_id` (tasks about the organization's contacts, about its live
deals, including contacts' deals without an organization, or about a live
interaction linked to it) ·
`?due_before` (exclusive) · `?due_after` (inclusive; after `due_before` is a 422) — both with a UTC offset, a naive time is a 422 · `?tag` (see Tags).
Ordering is due date ascending NULLs last, so overdue floats to the top.
`?sort=priority` (#15) orders by priority descending, then due date ascending
NULLs last; the **Sort** selector on `/tasks` sets it.

---

## Sequences — outreach with automatic next steps

`GET|POST /sequences/templates` · `GET|PATCH|DELETE /sequences/templates/{id}` ·
`GET|POST /sequences/enrollments` · `POST /sequences/enrollments/{id}/skip` ·
`POST /sequences/enrollments/{id}/stop` (#548)

A **sequence** is an ordered list of steps; a deal is **enrolled** in one and gets
one task at a time. Completing a step's task opens the next, due `offset_days`
later, until the list runs out.

**Template.** `name`, `steps` (1 to 20), `end_action` (`none` or `lost`) and
`end_revisit_days` (1 to 3650, default 180). A step has `offset_days` (0 to 365, from
the previous step's completion, or from the start for the first), `channel` (`letter`,
`linkedin_request`, `linkedin_message`, `email`, `call`, `other`), a `title`, an
optional `note` and `only_if_previous_done`. The title may use `{contact}`,
`{organization}` and `{deal}`; any other placeholder is a 422. The first step cannot be
conditional. Every account starts with **Letter + LinkedIn** (six steps: letter, LinkedIn
request, LinkedIn message, a second letter, another message and a final touch; end
action `lost`, revisit after 180 days);
existing accounts got it from the migration. `PATCH` takes the `version` like every
update (409 on a stale one). Edit or delete a template as you like: a running
enrollment holds its **own copy** of name, steps and end action.

**Enrollment.** `POST /sequences/enrollments` with `sequence_template_id` and
`deal_id`. One active enrollment per deal (a partial unique index, so two simultaneous
starts cannot both win): a second is 409. A deal that is archived or past `lead` (only
`draft` and `lead` qualify), a contact or organization on do-not-contact, and a
template with an email step for a contact there is no basis to email, are 409 too. Only the **current** step has a task; its
title is rendered once, from the deal's first contact, organization and the deal.
Due dates are 23:59 in `BRIEFING_TIMEZONE` like a follow-up (`follow_up_due`).
A step is `pending`, `open`, `done`, `skipped` or `cancelled`.

* **Completing** the task (ticking it, or `PATCH /tasks/{id}` with `done`) completes
  the step and opens the next. The response carries `sequence` (template name,
  status, `next_task`, `deal_lost`), and the UI says what happened. Un-ticking a task
  does not undo a step. The response's `is_sequence_step` marks a step's task even
  when nothing moved, so that ticking one again offers no Undo either.
* **Skip** archives the open task and moves on. `only_if_previous_done` steps are
  skipped when the step before was skipped. **Email** steps are skipped, or refused
  when started by hand, unless there is a basis to email the contact. The offsets of
  skipped steps still count, so the calendar of the remaining steps does not move.
* **Stop** archives the open task and ends the enrollment (`stopped`).
* **End.** After the last step the enrollment is `completed`; with end action `lost`
  the deal is set to lost, reason `no_response`, and a revisit date
  `end_revisit_days` out (the reactivation list, #551). A task archived by hand leaves
  the enrollment waiting: the deal page says so and offers skip or stop.
* **Stops by itself.** An **inbound** interaction (any kind)
  logged against the deal, its contact or, for a deal without a contact, its
  organization, that happened after the start and is not planned for the future, ends it
  as `replied`, and its open task is archived; the same when an existing interaction is
  edited to become one. Moving the deal to another stage ends it as `advanced`,
  losing it as `stopped` (reason `lost`), archiving it as `stopped` (`deal_archived`).
  A step's task completed along with the move (`complete_task_ids`) is not archived:
  the step counts as done. A
  contact put on do-not-contact stops the sequence when the current step is completed, instead of opening the next.
* `GET /sequences/enrollments` takes `status` (default `active`), `deal_id`, `skip`
  and `limit`; ordered by the current step, then due date; archived deals are left
  out unless `deal_id` is given. Each item has `current_position`, `step_count`,
  `next_due`, the deal's title and the contact and organization names, and `steps`.

**Starting from other places.** `POST /interactions/` takes `sequence_template_id`
instead of `follow_up_days` (not both; only an outbound letter or email, with a deal):
the log entry counts as the first step when it happened (`done`), so the sequence
carries on from step 2. The promote dialog and `POST /leads/{id}/promote` take it too.
In the app: the Account page links to **Sequences** (the templates), `/sequences`
lists what is running by step with late ones in red, the deal page has a **Sequence**
panel, the interaction form offers *Follow-up task / Start sequence / Nothing* for a new
letter or email (Nothing is preselected when the deal already runs one).

**Agents.** `GET /v1/agent/sequence-templates`; the MCP server has
`tinycrm_list_sequence_templates` and `tinycrm_propose_sequence_enrollment`, and
`tinycrm_propose_interaction_log` takes `sequence_template_id`. An enrollment proposal
is create-only (the type `sequence_enrollment`, payload `sequence_template_id` and
`deal_id`); approving it starts the sequence, and a template of someone else's is
refused when proposing. Export (the `sequence_templates` and `sequence_enrollments` files)
and the briefing, weekly digest and outreach figures know sequences too: see below.

**Not covered.** `call` steps only create a task; whether a cold call is allowed
(§ 174 TKG in Austria) is for you to judge. Letters sent from the deal's letter editor
do not start a sequence. A reply to the final touch arrives on a deal that is already
lost; reopening it is by hand.

---

## Interactions

`GET|POST /interactions/` · `GET|PATCH|DELETE /interactions/{id}`

kind (`call` / `meeting` / `event` / `email` / `letter` / `note` / `other`), direction,
subject, notes, `occurred_at`, `duration_minutes`, `done`, tags.

**Direction** (#135) says who started it: `outbound` (I reached out), `inbound`
(they did) or `internal` (no outside party). Defaults to `outbound`, and every
entry logged before the field existed reads as `outbound`. Set in the form, shown
as an arrow (→ / ← / ↔) beside the kind badge on `/interactions` and in the
contact timeline (where it travels in the item's `metadata.direction`).

**`occurred_at` does double duty**: past = activity log, future = planned mail
or meeting, `done` closes the loop. One table serves both history and calendar.
A value without a UTC offset is read as UTC and a date alone as 00:00 UTC (#711);
the same holds for the datetimes in task, deal and watch bodies.
`?upcoming=true` returns planned entries oldest-first (next appointment on
top); `?upcoming=false` the past log newest-first.

Attaches many-to-many to **contacts, organizations, deals and projects**.

**Log this email** (#131). No mailbox is synced: the contact page has a **Log
this email** button that opens the interaction form as a Mail linked to that
contact, outbound and dated now, with a deal optionally picked there. It posts
the ordinary `POST /interactions/`; It is offered whatever the contact's
first-contact basis, since it records a mail rather than sending one; where
that basis or "do not contact" forbids email, *After sending* starts on
*Nothing*.

**Log call.** A deal's Interactions tab has **Log call** next to **Log
interaction**: the same form, starting as a Call.

**Follow-up for outreach** (#254). `POST` takes an optional `follow_up_days`
(1–365) for a `letter` or `email` (422 for any other kind; not stored, not on
PATCH). It files one open task in the same transaction: due on the local day of
`occurred_at` in `BRIEFING_TIMEZONE` plus that many days, at 23:59 local; linked
to the interaction, its first contact and its first deal; titled `Follow up on
outreach letter to Maria Muster (ACME)` — the organization is the first linked
one, else the contact's, and whatever is unknown is left out. It then shows on
`/tasks`, the record pages, the dashboard and the briefing of its day. A
planned letter gets its task too, dated from the planned day; rescheduling the
letter later does not move the task. Agent
proposals approved with it do the same. For a new Letter or Mail the form
preselects *After sending: Follow-up task* with **Follow up in (days)** (10). Sending one
also moves linked draft deals to lead (see Deals).

**Filters.** `?search` (subject) · `?kind` · `?direction` · `?upcoming` · `?contact_id` ·
`?organization_id` (with `include_contacts=true`, also what is linked only to
one of its contacts, each entry once; without `organization_id` that is a 422)
· `?deal_id` · `?project_id` · `?occurred_after` ·
`?occurred_before` · `?tag` (see Tags). `?occurred_after` and `?occurred_before` bound `occurred_at` inclusively (ISO datetimes),
for fetching one window such as a calendar month. `?unlinked=true` (#417) lists
only interactions linked to no contact, organization, deal or project — they
show up on no record page; the **Unlinked** checkbox on `/interactions` sets it
(kept in the URL, combines with search, kind and Archived). The **All
directions** select next to the kind filter sets `?direction` the same way.

**Calendar view** (#132). `/interactions` switches between **List** and
**Calendar** (`?view=calendar`). Calendar mode shows **Month** — the dashboard's
month grid — or **Week** (`?span=week`): seven Monday-first day columns (stacked
on a phone), each listing that day's interactions as time · kind · subject with
a link to the interaction, planned ones marked with the grid's ring. Both have
previous / next / Today, read one window through `?occurred_after` /
`?occurred_before`, and file entries by day in the briefing's timezone. The
list's search and filters belong to the list and are hidden in calendar mode.

**Calendar feed** (#132). `GET /calendar/{token}.ics` serves the owner's live
(not archived) interactions from 90 days ago to 365 days ahead as an iCalendar
feed (`text/calendar`, `Cache-Control: private, max-age=300`) for Google
Calendar, Apple Calendar or Thunderbird to subscribe to. One VEVENT per
interaction: `UID` `<id>@tinycrm`, `DTSTAMP` = `updated_at`, `DTSTART`/`DTEND`
in UTC (end = start + `duration_minutes`, 30 minutes when unset), `SUMMARY`
`<Kind>: <subject>`, `DESCRIPTION` with the linked contacts, organizations and
the notes. RFC 5545 text escaping, lines folded at 75 octets, CRLF. Written by
hand in `app/calendar_feed.py`, no library. Turned on, reset and off on the
account page; see "Auth and hardening" for the token.

---

**Gmail reading** (#622). Mail to and from contacts is filed without BCC or
forwarding, once the user turns it on: see [Gmail reading](#gmail-reading).

---

## Projects

`GET|POST /projects/` · `GET|PATCH|DELETE /projects/{id}`

name, description, start_date, end_date. M2M with contacts, tasks, documents;
interactions attach to it. A PATCH with `name` or `start_date` set to `null` is a
422. Agents can propose a project (see [Agent API](#agent-api)). `?search` on name. `?quiet=true` (#271) lists the
running projects with no interaction, and no task created or completed, in 30
days (a planned entry never confirmed is not activity); one started within
those 30 days is not quiet. The **Activity** selector
on `/projects` sets it.

**The deal that paid for it** (#119). `deal_id` is an optional FK to the deal,
set on create or PATCH (`null` unlinks); a deal that is missing or someone
else's is a 404 `Deal not found`. Deleting the deal keeps the project with
`deal_id` NULL. `?deal_id=` lists one deal's projects and combines with
`?search` and `?archived`. `DealRead.project_ids` carries the ids of the live
(not archived) projects the deal paid for, `[]` when none. A won or running
deal's page offers **Start project**, which opens the new-project form with the
deal preselected and its title as the name; nothing is created automatically.
The deal page lists its projects, and a project's page links to its deal.

---

## Documents

`GET|POST /documents/` · `GET|PATCH|DELETE /documents/{id}` ·
`GET /documents/{id}/content` · `PUT /documents/{id}/content` ·
`GET /documents/{id}/preview` · `POST /documents/{id}/paperless` ·
`GET /paperless/status`

title, description, format (`pdf` / `markdown` / `txt`), size, storage_key,
preview_key, tags. **25 MB cap**, enforced from the recorded content length
*before* anything is read; the body then streams to S3 (multipart past 8 MB),
never one blob in memory. PDFs get a JPEG first-page preview — the one place
the whole file is materialised, because pymupdf needs it, and bounded by the
cap.

The preview is at 1.5× the page size, its longest side at most 1500 px. It is
rendered in a child process (`app/pdf_preview.py`) with an empty environment,
5 s CPU, 256 MiB address space and a 10 s wall-clock limit, one at a time per
API process. A PDF over these limits (a very large scan, for example 600 dpi in
colour), one that cannot be read, one with a JPEG 2000 image that cannot be
decoded, or one that waits 15 s for its turn is stored without a preview;
uploading it again tries again. No database connection is held during a render.

**Links are resolved before the body reaches S3.** The other order would leave
an object in the bucket with no row that could ever delete it. Multipart has no
list type, so `tags` and the link lists arrive as JSON arrays in form fields; a
malformed one is a 422, before anything is stored.

Attaches many-to-many to **contacts, organizations, deals and projects** — one
framework agreement covers two deals, and the same NDA is filed against both
the person and their company without being uploaded twice.

A business card scan creates one too: the card's photos, filed on the new
contact (Business card scanning).

**Filters.** `?search` (title) · `?contact_id` · `?organization_id` ·
`?deal_id` · `?project_id` · `?tag` (see Tags). Two at once narrow rather than widen.

### Sending to Paperless-ngx (#481)

**Send to Paperless** on a document's page hands a copy of the file to
Paperless-ngx, which does the OCR and the long-term archive. tinyCRM keeps its
own copy: it is a further place the document is held, not a move. Off until
`PAPERLESS_API_URL`, `PAPERLESS_API_TOKEN` and `PAPERLESS_PUBLIC_URL` are set
(deploy/README.md, "Turning on Paperless"): `GET /paperless/status` says
`configured: false`, the button is not shown and the POST answers 503.

`POST /documents/{id}/paperless` answers **202** and only queues; the worker
uploads the title, the date the document was filed, the tag `tinycrm`
(`PAPERLESS_TAG`) and, when exactly one organization is linked, that
organization as correspondent, creating tag and correspondent as needed. A
second job then waits, about ten minutes, until Paperless has consumed the
file. The page shows "Sending to Paperless…", then "In Paperless" with a link
(VPN only), or the error with "Try again". A refused token and a missing
permission of the Paperless user are named as such.

**One copy.** Paperless accepts the same file twice, so tinyCRM guards it: a
running or finished hand-over is not sent again, the worker looks the file's
SHA-256 checksum up first (and links the document if Paperless already holds the same
bytes), and an upload whose outcome is unknown is never repeated by itself.
The limit: a file Paperless is still consuming is not found by checksum, so
"Try again" right after an interrupted upload can make a second copy. A copy the
Paperless user may not see is not found either.

The state lives in `paperless_handovers`, not on the document, so a hand-over
changes neither `version` nor `updated_at`. Replacing the file afterwards is
not sent on; the page says Paperless has the older one. An archived document
cannot be sent (409). Paperless may have an AI service (paperless-ai) process
what it receives.

---

## Notes

`GET|POST /notes/` · `GET|PATCH|DELETE /notes/{id}`
· `POST /notes/{id}/archive` · `POST /notes/{id}/restore`

Somewhere to write something down in two seconds, before there is time to decide
what it is about. Only `body` is required: 1 to 20,000 characters, trimmed at
both ends, line breaks kept. `contact_id`, `organization_id` and `deal_id` are
optional and independent, set at once or later; a missing or foreign id is a
404. Deleting a linked record leaves the note, without that link. The first line
is the note's title.

**Not an interaction.** An interaction has a time and a direction and feeds
last-contact, keep-in-touch and data-retention rules; a jotted note moves none
of them. Nor is a note a queue item: there is no status and no waiting count,
and an unlinked note is a normal state. `?unlinked=true` answers "what have I
not filed yet?".

The list is newest first and paged, with `search`, `contact_id`,
`organization_id`, `deal_id`, `unlinked` and `archived`. `PATCH` sets or clears
each link on its own, honours `version` (409 when stale), refuses an archived
note (409) and `body: null` (422).

**In the app.** The **Quick note** button (sidebar; floating on a phone) takes
several lines: Enter makes a new one, Ctrl/⌘+Enter or **Save** saves. The
dialog stays open and offers **Undo** (archive, then delete) and **Open** for
the last one. `/notes` lists them, a note's page is its form, with the web
addresses in the text as links. A contact's timeline includes its notes
(filter **Notes**), organization and deal pages have a **Notes** tab, and each
of the three has **Add note**. A note added on a deal is also linked to the
deal's contact and organization.

**It replaced the Inbox** (#623). Each inbox entry became a note with the same
id: the captured line, plus the guessed name, link and note where the line did
not already contain them; dismissed entries are archived notes. The table is
still called `captures`.

---

## Watches — job boards, careers pages, tender portals

`GET|POST /watches/` · `GET|PATCH|DELETE /watches/{id}` ·
`POST /watches/{id}/check` · `GET /watches/{id}/checks`

The recurring sweep that finds work *before* there is a conversation to record.
name, url (required — a source you cannot open is not a source), kind
(`job_board` / `careers_page` / `tender_portal` / `other`), `query_note` (the
saved search in words: keywords, CPV codes, region), notes, active, optional
`organization_id`.

**Cadence reuses the task recurrence engine** (`app/recurrence.py`), not the
task table — one task per watch would put twenty identical "check X" rows in
the dashboard and bury the one real follow-up. `last_checked_at` and
`next_due_at` are stamped together by the check endpoint and nowhere else.

**The anchor differs by caller.** Logging a sweep anchors on the *scheduled*
date, keeping the rhythm; changing the cadence anchors on the *last sweep*,
because `next_due_at` by then holds a date the old rule produced. Editing the
cadence of a never-swept source leaves it due.

**`POST /{id}/check` is one transaction**: it logs the sweep, advances the
cadence, and optionally creates a deal or a task from the find. Outcome is
`nothing` or `found`; `create_deal` / `create_task` with `outcome: "nothing"`
is a 422. A refused find leaves no check, no deal and an unmoved cadence.
A find on a `tender_portal` watch becomes a **tender** (#129) and may carry its
`submission_deadline`, so the deadline is in the briefing from the first sweep;
a deadline on any other kind of watch is a 422.

**"Nothing found" is a valuable answer** — it is what makes a year of diligence
on a quiet portal provable. `found_count` / `check_count` on every read answer
what a single timestamp cannot: has this source ever produced anything?
Checks CASCADE from the watch; what a find produced is `SET NULL`, so deleting
the deal does not erase the record of having found it.

**Filters.** `?due` · `?active` · `?kind` · `?search` · `?organization_id`.
Ordering is most-overdue-first, paused sources last.

**Paused is not archived.** `active=false` stops a source being due and keeps it
on the list, waiting to be switched back on. Archiving takes it off the list as
well, and an archived source cannot be swept.

---

## Lead candidates — companies found, not yet known

`GET /leads/` · `GET /leads/{id}` · `GET /leads/{id}/organization-matches` ·
`POST /leads/{id}/promote` · `POST /leads/{id}/link` · `GET|POST /leads/blocks` · `DELETE /leads/blocks/{id}`

Where companies found by research or a lead-gen agent are kept before they are a
relationship (#531). They are deliberately **not** organizations: a candidate is
somebody you have read about, not somebody you deal with. There are two ways in:
the import below and an **agent proposal** that you approve (#533); the only
other candidate writes are **promote** (#534) and **link** (#568). The legal side
(legitimate-interest assessment, record of processing, what to do when an
objection arrives) is in [GDPR.md](GDPR.md).

A candidate has the company name, address, postal code, city, industry, a
mandatory `source` and `collected_on` (where and when the data came from, GDPR
Art. 14), optional `source_url`, `score` (0–10, checked by the database and the
schema), `verdict` (`hot` / `warm` / `watch` / `not_a_fit`), `category`
(`client` / `partner`), the `entry_angle` report, the `firmenbuch_number` (unique per user while set),
`domain`, `contacted_at`, `status` (`checked` /
`contacted` / `dnc`) with the objection date and note, and
`promoted_organization_id` once it became an organization (cleared, not
deleted, if that organization is deleted).

**Agent proposals** (#533). `POST /v1/agent/proposals` with `entity_type`
`lead_candidate` and action `create` stages a candidate in Approvals; only
approval writes the row, always with status `checked` and the reserved
`entity_id` as its id. `company_name`, `source` and `collected_on` are required
(422 when missing, null or blank; a `collected_on` later than tomorrow UTC is
422); `status`, `contacted_at`, `dnc_at`, `dnc_note` and
`promoted_organization_id` are refused as unknown fields, and an update or
archive is 422. A `source_url` must be http(s), a `firmenbuch_number` must parse
(stored as `299732h`), and `entry_angle` goes through the same name redaction as
the import (`app/lead_privacy.py`) before it is stored. The company is refused
with **409** and a readable reason, at submission (nothing is stored) and again
on approval (the proposal stays pending, nothing is written), when it is on the
block list, matches a do-not-contact candidate (same Firmenbuch number, name or
domain: a different postcode does not get around it), is already a candidate
(same Firmenbuch number, or same name with agreeing postcodes and no differing
numbers: the importer's rule), or is a live organization (a do-not-contact one
says so). At submission only, a pending proposal of the same company is also a
409. A rejected proposal does not count. Archived organizations are not
checked. Every check is the caller's own data only.

`GET /leads/` lists the caller's candidates, best score first (unscored last),
then by name, filtered by `status`, `verdict`, `category`, `min_score`, `city`,
`industry` and `search` (company name). Another user's candidate is a 404.
`GET /leads/` and `GET /leads/{id}` also return `open_deal` (`id`, `title`,
`stage`) and `last_activity_on` (#568): the **newest live outbound deal still
being worked on** (`draft` to `negotiation`) of the candidate's organization,
with no fallback to another deal, and the day of the **last activity** there. The
organization of a deal is its own, else its contact's. The last activity is the
latest of a done interaction that already happened (filed under the
organization, one of its deals or one of its contacts; archived ones do not
count) and the sent date of a letter, as a day in the briefing time zone. Both
are empty for a candidate that is not linked. The list reads them for the whole
page at once.

**Promote.** `POST /leads/{id}/promote` (body: optional `deal_title`, optional
`organization_id`, optional `sequence_template_id`) makes the candidate a relationship in one transaction: an
organization, a deal in stage `draft` (source `outbound`, first stage event
recorded) and `promoted_organization_id`. Answers 201 with `lead` and `deal`. With `sequence_template_id` (#548) the new deal is
enrolled in that sequence in the same transaction, so its first task exists when the
answer arrives; an unknown or foreign template is a 404 and nothing is written.
With `organization_id` the deal goes to that existing organization, which is not
edited. Nothing is written, and the answer is 409, when the candidate is already
promoted, has status `dnc` or is on the block list, or when the chosen
organization is archived or `do_not_contact`; another user's candidate or
organization is a 404. The candidate row is locked, so two simultaneous promotes
create one organization and one deal. The status stays as it was: promoting is
not contacting.

**Link.** `POST /leads/{id}/link` (body: `organization_id`) points the candidate
at an organization that already exists (#568) and creates nothing: no
organization, no deal. Answers 200 with the lead. It takes the same lock and
refuses the same way as promote: 409 when the candidate is already linked, has
status `dnc` or is on the block list, or when the organization is archived or
`do_not_contact`; another user's candidate or organization is a 404. A `checked`
candidate whose organization has been written to already (a done outbound
letter or mail on one of its deals, or a letter with a sent date) becomes
`contacted`, dated by the first of them. There is no unlink.

**Contacted by sending** (#568). A candidate that is `checked` and linked becomes
`contacted`, with the date of the interaction, when a done, outbound `letter` or
`email` is logged on a deal of its organization, when a planned one is marked
done, and when a letter is marked as sent. A candidate that is already `contacted` keeps its date, and a `dnc`
candidate does not change.

**Backfill.** `python -m app.cli link-leads EMAIL` links the candidates that
already are organizations (#568); `--apply` writes, the same run without it only
reports, so both give the same counts. A candidate is linked only when exactly
one live organization matches it by Firmenbuch number, name or domain, and
nothing speaks against it. The report lists the others with the reason:
*ambiguous* (several organizations match, both sides have a Firmenbuch number and
they differ, or several candidates or an already linked one claim the same
organization) and *refused* (the candidate is `dnc` or blocked, or the
organization is `do_not_contact`). It also names the `contacted` candidates that
match nothing. Read the "by domain" lines before applying: a shared domain can
match a wrong organization. A second `--apply` links nothing.

| Target | Value |
|---|---|
| organization `name`, `domain`, `industry` | the same fields of the candidate |
| organization `address` | `address`, then `postal_code city`, joined with `, ` |
| organization `notes` | `Firmenbuch: …`, `Source: <source>, collected <date>`, the source URL |
| deal `title` | `deal_title`, else the company name |
| deal `notes` | the `entry_angle` report, unchanged |

`GET /leads/{id}/organization-matches` lists the caller's live organizations with
the same Firmenbuch number, the same `company_key` name or the same domain
(scheme, `www.` and path ignored), and `matched_by` says which of the three.
Organizations have no Firmenbuch column: the number is read from the `Firmenbuch: …`
part of their notes, which promote and the lead-generation import write. A
different number does not rule an organization out, so the list also guards
do-not-contact organizations. It informs and never blocks; the promote and link
dialogs offer them, and an agent proposal for such a company is refused as
"already an organization".

**Block list.** `lead_blocks` holds companies that must not become a
candidate again **until the block expires** (3 years after its date), with a
reason (`objection` / `deleted` / `other`), the date and a note;
`GET /leads/blocks` lists them with `expires_on`. Names are compared by
`app.leads.company_key`: case, whitespace, punctuation and a trailing legal form
(GmbH, e.U., OG, KG, AG, SE, FlexCo, "GmbH & Co KG", the spellings of
"Gesellschaft m.b.H.") do not count. The database does not
enforce the list — every write path must call `is_blocked` before inserting.

**Objections.** `POST /leads/blocks` (`company_name`, `reason` default
`objection`, `blocked_on` default today and not in the future, `note`) writes
the block and **deletes the caller's candidates of that company** (same
`company_key`, any spelling) in one transaction, under the import's advisory
lock. A promoted candidate leaves its organization in place, archived or not,
with `do_not_contact = true` and a change-history entry. If the candidate had a
`contacted_at`, the organization also gets an internal note with that date, so
that retention still counts from it. Posting a company that
is already blocked updates its block; an `objection` is never replaced by
`deleted` or `other` (409). `DELETE /leads/blocks/{id}` removes a block entered
by mistake (another user's is a 404); the erased lead data does not come back.
Deals, contacts and documents of an organization are not touched. The marked
organization counts as outreach for retention (Personal data, below).
**Account → Blocked companies** lists the blocks with their expiry date, records
a new one after a confirmation and removes one.

**Retention.** The worker job `purge_lead_data` (daily 03:37, default queue)
deletes candidates two calendar years after the last contact — `contacted_at`,
else `collected_on`; for a promoted candidate also the newest interaction
(archived ones too) of its organization, its deals or its contacts, a letter or
stage change on such a deal, or a contact added since — and blocks three years
after `blocked_at`. A candidate whose organization is marked for deletion waits
for the approval, and one whose organization
or contact is marked **Keep** stays. The job also marks outreach data that is due (Personal data,
below) but never deletes organizations, deals, contacts or interactions itself,
adds no block and logs counts only. The periods are `CANDIDATE_RETENTION_YEARS` and `BLOCK_RETENTION_YEARS`.

**No names of people in reports.** The import strips names of natural persons
(next to a title or role), personal profile links and personal e-mail addresses
from `entry_angle` (`app/lead_privacy.py`). `python -m app.cli redact-lead-reports
EMAIL [--apply]` does the same for stored reports; without `--apply` it is a dry
run. It is a filter on cues, not a name recogniser: GDPR.md says what it misses.

**Import of the lead-gen database** (#532).
`python -m app.cli import-leads EMAIL PATH [--apply]` loads the companies of the
separate lead-gen SQLite database as the user's candidates (`PATH` may be `-` for
stdin; see `deploy/README.md`). Without `--apply` it is a dry run: the same code,
rolled back, so the report's counts are the real ones. It lists the contacted and
do-not-contact companies, rows without a check and values it had to drop.
A company is found again by Firmenbuch number, else by `company_key` of its name
when the postcodes agree or one is missing; two different numbers never match.
A match only has its status raised (`checked` < `contacted` < `dnc`) and empty
dates filled — edits made here survive, and a second run changes nothing. A
do-not-contact company becomes `dnc` and gets a block (`reason: other`); a
blocked company that is not a candidate yet is skipped and counted. The source
stores no date for do-not-contact, so `dnc_at` is the last update of its row.

Candidates are not archived, versioned, searched or in the change history yet.

---

## Profiles & listings — where you are listed, and at what rate

`GET|POST /profiles/` · `GET|PATCH|DELETE /profiles/{id}` ·
`POST /profiles/{id}/archive` · `POST /profiles/{id}/restore`

Every platform profile and agency listing in one list (#110): GULP,
freelancermap, Randstad, SOLCOM, LinkedIn, a partner directory. name, type
(`agency` / `job_board` / `directory` / `social` / `partner_program`), status
(`registered` / `cv_submitted` / `framework_contract` / `active_in_project` /
`paused` / `outdated` / `deleted`), `profile_url`, `login` (the email or
username used — never a password), `day_rate` + `currency`, `availability`
(free text: "from 01/2027, part-time, remote/Vienna"), `last_reviewed_on`,
`last_contact_on` (entered by hand), the review cadence (`recurrence_rule` +
`recurrence_interval`, every 3 months by default), notes, and optional
`organization_id` / `contact_id` for the agency and the recruiter there.
Status `deleted` says the profile was removed *on the platform*; erasing the
CRM record is the usual archive-then-delete.

**The review is a task, unlike a watch's sweep.** Creating a profile creates
one recurring task, "Review profile: {name}", tagged `profile-review`, linked
through `tasks.profile_id`, due on `review_due_on` at 09:00 UTC. Watches avoid
tasks because one per source would bury the real follow-ups under identical
"check X" rows; a profile's review is one series with one open task at a
time, which is what you want on the task list and in the briefing. Ticking
the task done sets the profile's `last_reviewed_on` to today in the same
transaction, and the next occurrence keeps the link. Renaming the profile or
changing its cadence updates the open task's title and recurrence. The link
is set by the server only: `TaskRead` carries `profile_id` / `profile_name`,
the task API cannot change it.

**Overdue.** `review_due_on` is `last_reviewed_on` (or the day the profile was
filed) plus one cadence step; `overdue` is true once that day has passed. The
list highlights overdue rows. `last_reviewed_on` must lie between 1900-01-01 and
2999-12-31 (422 otherwise).

**Filters.** `?type` · `?status` · `?organization_id` · `?contact_id` ·
`?search` · `?archived`. `?sort=last_reviewed` (default, never reviewed
first) or `-last_reviewed`. Organization and contact pages list their linked
profiles.

**Archiving leaves the open review task alone** — nothing cascades. Completing
it then leaves the archived profile untouched. Erasing a profile keeps its
review tasks, unlinked.

**Agents** can propose entries, changes and archiving (see "Proposals and
approvals"); approving a new profile starts its review series.

---

## Search — one box over everything

`GET /search/?q=` looks through contacts, organizations, deals, tasks,
interactions, projects, documents, watches, profiles and notes at once (#126), and
answers with one group per type: the best few hits and how many there are.
`?type=` with `skip`/`limit` pages through one type. A query needs at least
two characters: one matches most of every table and no index helps it look.

- **Every column, not just the name.** Each table has a search document, its
  text columns joined (`app/models/search.py`): a contact by email, phone,
  job title, address, notes or tag; a note by any part of its text. Phone numbers are also held digits-only, so "664123"
  finds "+43 664 123 45 67".
- **Substring, every term.** Each word typed must appear somewhere in the
  row (`ILIKE '%term%'`, wildcards escaped), so "anna acme" narrows rather
  than widens. Titles starting with the query rank first, then by
  `pg_trgm` word similarity.
- **Trigram GIN indexes**, one per table over the same expression the query
  uses, so the match stays an index scan as the tables grow.
- **Why it matched.** A hit whose title does not show the query says where it
  did — `Phone: +43 664 …`, `Notes: …met at the Vienna…`.
- **Nothing archived.** An archived record is not found, and there is no switch
  to find it: each list has its own archive, and that is where to look.

In the app, the box sits above every page. Typing lists the top hits per type;
picking one opens it, and Enter (or "See all results") opens `/search?q=`.

**Command palette (#627).** Ctrl+K (Cmd+K on macOS) opens a palette on any
signed-in page. It lists the sidebar's pages, filtered as you type, and from two
characters on up to five contacts, organizations and deals each; Enter opens the
highlighted row, and "See all results" leads to the full search. On a phone the
same field sits at the top of the menu.

---

## Archive instead of delete

Every record type — contact, organization, deal, task, interaction, project,
document, watch, profile, note — is put away rather than removed (#140).
`POST /{type}/{id}/archive` stamps `archived_at`; `POST /{type}/{id}/restore`
clears it. Both can be repeated without harm, and archiving twice keeps the
first date.

**What archived means**, the same for all of them (`app/archive.py`):

- **Out of everything that lists or counts.** Every list, the search, the
  morning briefing and every dashboard number leave it out. `?archived=true` on
  a list returns the archive *instead* — never the two mixed, so no row has to
  say which it is.
- **Still there by its id.** `GET /{type}/{id}` answers as before, with
  `archived_at` set. That is the point: an interaction with an archived contact
  still names them, where a delete left it naming nobody.
- **Read-only.** Any change — `PATCH`, a deal's stage, a watch's sweep, replacing a document's file — is a **409** until it is restored. A
  document's file stays readable and downloadable.
- **Nothing cascades.** Archiving a company leaves its people on the contact
  list, still filed under it; archiving a contact leaves their tasks open.
  Those are separate decisions.

Two consequences worth knowing: an organization's `contact_count` counts only
contacts that are not archived, so the number matches the list it links to; and
an archived task or planned interaction is no longer a deal's next step, so the
deal can show up as stalled.

**Archiving is not erasing.** `DELETE` still removes the row for good, exactly
as before — links become `SET NULL` or lose their join row — and it is the
erase path (Personal data, below). It answers **409 unless the record was
archived first**: two steps, because it is the one that cannot be undone. The
exception is an approved
data-retention deletion (Personal data, below). There is no
automatic purge of the archive; how long data is kept is written down under
Personal data (GDPR).

In the app, a record page offers **Archive** where Delete used to be. An
archived record shows a notice with **Restore** and **Delete permanently** in
place of its edit controls, and each list has an **Archived** switch.

---

## Change history

Every record used to keep only `updated_at`: nothing said who changed what, and
two tabs editing the same contact silently kept whichever saved last (#142).

**Every save is recorded.** `audit_events` is append-only: one row per write
that changed something, holding only the fields that differ, as
`{field: {old, new}}`. The diff is taken from the row, not the request — the
edit forms send every field on every save, and a change the server makes
alongside (a won deal pinning its probability, a cleared rate taking its
currency) belongs in the record too. A save that changes nothing leaves no
entry. Archive and restore are entries of their own. Link lists
(`contact_ids`, …) are diffed like fields. Amounts stay strings and dates
ISO 8601, as everywhere else in the API.

**Read it back** with `GET /history/{entity_type}/{entity_id}` — newest first,
paged, 404 for a record that is not the caller's. It feeds the field-change
entries of the unified timeline (T15). Each entry names its `actor_id`; with
one user per tenant that is the owner, and a second user (T25) needs no
migration.

**Stale saves are refused.** Every record carries a `version` that goes up by
one on every write. A PATCH that sends the `version` it was edited from gets
**409** if someone else saved in between, instead of overwriting them. The
check is also in the UPDATE itself (`WHERE version = …`), so two saves racing
each other cannot both win. `version` is optional: a one-field toggle like
"done" sends none, and the newest value wins as before. The edit forms send the
version they were opened from — not the one a background refetch brought in —
and answer a 409 with **Load latest version**, which discards the edits.

**Erasing erases the history.** `DELETE` removes the record's entries with it:
a log that kept every old address of a contact who asked to be forgotten would
be the copy that was not erased (#143). Nothing was backfilled — the past was
never recorded.

---

## AI research

A contact or organization page has **Research with AI**: the worker looks the
record up and stages what it finds as ordinary proposals under Approvals
(#321). Nothing reaches a record until it is approved there.

**Settings** (Account → AI research), per user: the base URL of an
OpenAI-compatible endpoint (`POST {base_url}/chat/completions` with a strict
`json_schema` response format — OpenAI, Gemini, Anthropic, Ollama, vLLM), the
model, an API key if the endpoint wants one, and web search: none or **Tavily**
with its own key. Keys are Fernet-sealed with `RESEARCH_ENCRYPTION_KEY` and
never returned; the saved LLM key can be removed on its own. A base URL on another scheme, host or port needs the API key
entered again. **Test connection** tries the saved settings, LLM and search
separately, at most once a minute.

The base URL must be https and resolve to public addresses only, unless
`RESEARCH_ALLOW_PRIVATE_HOSTS` is set, and the server connects to the address
it checked; redirects are not followed. An answer over 4 MB is given up on.
`RESEARCH_ALLOW_PRIVATE_HOSTS` is about that URL only, never about web pages.

**A run** has a focus: the full profile, phone and address (plus e-mail), or —
organizations only — key executives. Sent out: the record's name, the fields
below and, for a contact, the organization's name and domain. No notes, deals
or interactions. With Tavily, at most 3 searches (basic depth, 5 results each).
A search only says where to look: its snippets are neither given to the model
nor taken as evidence.

**Pages** (#707). Before it asks the model, the server reads at most 5 web pages
itself, in this order:

1. the organization's `domain` (with or without `www.`); for a contact the
   employer's domain, then the contact's own `website`;
2. if none of those gave a front page (a profile page is none) and search is on, the first result with a host
   label (or its part between `-`) that is a word of the organization's name, or
   the whole name written as one; umlauts also count as `ae`, `oe`, `ue`. Stop,
   place, country and trade words do not count on their own;
3. from that front page, one link each to the imprint and the contact page (the
   team page for key executives) on the same host, chosen by whole words of its
   path or text; `/impressum` or `/kontakt` stands in for whichever has no link;
4. the other search results.

A page is fetched over https on port 443, from a public address only and from
the address that was checked, on every one of at most 3 redirects, without a key
or cookie. It must be HTML or plain text of at most 2 MB, within 10 seconds; all
pages within 45 seconds. A page that fails is skipped. Of a long page the first
5000 and the last 3000 characters are used. The text goes to the model marked as
untrusted; it is part of the run's one request and its tokens. Where a website
or profile link can be proposed, up to 30 of each page's links go with it, those
to other sites first. `robots.txt` is
not read: a few pages, only when a user asks. Not read: sites without https,
behind bot protection, or that build their text with JavaScript. A page without
text counts as not read, though its links are still followed. Of a page's links the
first and the last 250 are kept, each once and none to the page itself, none
longer than 2048 characters. The charset comes
from the header, else from the page itself (BOM or `<meta>`), else UTF-8.

With no page at all the model is not asked and nothing is recorded as AI usage:
with search on the run ends as "nothing new", with search off it fails and says
to add the organization's domain or turn on web search, or, if the record
already has a domain or website, that it could not be read.

**What is proposed** is only what the server finds on the page the model cites,
which must be one it read in this run (a trailing slash, the host's case and a
fragment aside). Anything else is left out:

- `phone`: a whole number on the page has the same digits (`(0)` aside; the
  national form `01 …` counts for `+43 1 …`, with the calling code of the
  page's country domain, or any real one for `.com` and the like). Never a part
  of a longer number, also not one before ` / 0`, `DW 100`, `, Klappe 100` or `ext. 100`.
  A group right after a long number is left off only if it is a year (19xx, 20xx)
  or a town follows it (a postcode); so is a group
  before `h`, `Uhr`, `Stunden` or `Jahre` (`24h`) or one that is a day or floor
  (`24. Dezember`). At least 6 digits, and not those after
  a copyright sign or a UID, FN or IBAN label.
- `email`: the whole address is there, also written with `(at)` or `[dot]`.
- `street`, `postal_code`, `city`, `job_title`: its words, together and in order.
  `address`: every part of it (at most 6), close together. A `postal_code` does not count as
  part of a phone number or as a copyright year.
- `domain`: the page's own host or one it names, never a mailbox provider such
  as `gmail.com`. `website`: the page itself, a
  link on it, or the front page of a host it names (again no mailbox provider).
- `industry`, `country`: rarely written literally, so they need a cited page but
  are not compared.

At most 3 values of one field are checked; the first that passes is the one.

This shows that a value is on the page, not that it belongs to the right
company: on a group's site the switchboard may be the group's.

- Fields that can be proposed — organization: `domain`, `email`, `phone`,
  `address`, `industry`; contact: `job_title`, `email`, `phone`, `website`,
  `street`, `postal_code`, `city`, `country`. Never a name, notes, tags or
  anything about consent or do-not-contact.
- At most one `update` proposal, with only values that differ from the record
  and from pending proposals, that pass the record's own validation and the
  check above. Phones are compared by their digits, and a contact's secondary
  e-mail and phone count as known. A domain is proposed as a bare host
  (`acme.at`, not `https://www.acme.at/`).
- Key executives become up to 5 `create` contact proposals linked to the
  organization; names already on it, or pending, are skipped. The name must be on
  the cited page; a job title or profile link that is not on it is dropped.
- Each proposal keeps the page of each value (`field_sources`). Approvals shows
  it under the value as **Source** (**Derived from** for `industry` and
  `country`), except for a value the reviewer changed.
- Approvals shows these as **via AI research**.

One run per record at a time; a run still active after 15 minutes is given up
on when the next one starts. No automatic retry. The record page shows queued
or running, then how many of the run's proposals are still to review,
"nothing new", or the error.

API, session login only: `GET`/`PUT`/`DELETE /research/settings`,
`POST /research/settings/test`, `POST /research/runs` (202; 409 while one is
active), `GET /research/runs/latest?target_type=&target_id=`.

---

## AI usage

Every request tinyCRM sends to a language model leaves one row (`ai_usage`,
#701): who caused it, when, the feature, provider and model, the tokens (input,
output, and the cached and reasoning parts where the provider says), the cost in
EUR, the duration, the result (`ok`, `error`, `timeout`) and the record it was
for. Never a prompt, an answer, a key or an error's text.

| Feature | One row per | Provider |
|---|---|---|
| Business cards | try to read a card | `anthropic` |
| AI research | run that asks the model | the host of the user's base URL |
| AI research test | **Test connection** | the same |
| Mail evaluation | request for a mail | the host of `MAIL_AI_BASE_URL` |

- Nothing is written when nothing is sent: a missing key, a refused base URL, a
  run that could read no page. Tavily searches and the card test on the System
  page use no tokens and are not recorded.
- An answer that was paid for and cannot be used is `error`, with its tokens and
  cost. A timeout has no tokens, although the provider may still bill it. What a
  provider does not report stays empty, not 0; for mail evaluation an estimate on
  the high side is taken instead, for its cap.
- **The cost** is computed when the request is made, from `AI_PRICES_EUR`
  (`MAIL_AI_*_PRICE_EUR` for mail evaluation). A later price changes nothing
  recorded. A request without a cost (no price for its model, or no token counts)
  is left out of the total, and the pages say how many there are. A card read
  answered by the dated form of the configured model takes that model's price.
  Research tokens are what the user's own endpoint reports, and the System page
  says so. It is an estimate: cache writes count as input, and the
  provider's own bill decides.
- A card read that fell back to another model is one row, naming the model that
  answered, with every attempt's tokens at its own model's price.
- A row that cannot be written is logged and the answer is kept (except for mail
  evaluation, whose cap needs it).
- Deleting a user keeps their rows, without the user.

**Account → AI usage** shows one's own requests per calendar month in
`BRIEFING_TIMEZONE`: requests, failed, tokens and cost, split by feature and
model; a row also says how many of its requests failed and how many have no
cost. The System page shows a superuser **AI usage (all users)**, the same for
the installation and split by user. The tenant is the installation.

API, session login only: `GET /ai-usage?months=12` (1–24, newest first, months
without requests left out) and `GET /admin/ai-usage?months=12`, superusers only.

---

## Personal data (GDPR)

The CRM holds data on named people, so the operator has to be able to hand all
of it over and to erase it (#143). Both are built from what is already there:
the export reads every table, and the erase is archive-then-`DELETE`.

**Export.** `GET /users/me/export`, or **Export all data** on the Account page,
downloads `tinycrm-export-<date>.zip`. It holds one JSON file per record type —
`contacts`, `organizations`, `deals`, `deal_stage_events`, `letters`, `tasks`,
`interactions`, `projects`, `profiles`, `letter_sender` (the account's own, not
the company settings), `documents`, `watches`, `watch_checks`, `notes`,
`lead_candidates`, `lead_blocks`, `proposals`, `history` (the change log),
`business_card_scans` (open drafts, without photos) — each a list of rows in the shape the
API returns them in, links as id lists. **Archived records are included.**
`profile.json` has the account's id, email and name; `manifest.json` the export
time, the app version and a count per file. Every document's current file is
under `documents/<id>/<title>.<ext>`. A document whose file cannot be read from
the bucket is still in `documents.json` and is named in the manifest's
`documents_missing_file`, so a gap is visible rather than silent.

Left out on purpose: the password hash, the MFA secret and recovery codes, API
token hashes, refresh sessions, and the Google connection (OAuth tokens and the
bookkeeping of the contacts sync and of Gmail reading), and the AI research
settings with their keys. They are credentials, not data about anyone, and a
copy in a downloaded file is a copy that can leak. Earlier versions of a
replaced document file are not exported either: the export is the current state
plus the change history. Nor are the record of filed mails (hashes only), the
state of their AI evaluation (`mail_evaluations`, no content), the AI usage
record (`ai_usage`, no content) and the unused mail inbox table.

**Mail read from Gmail** (#622) goes from Google to the CRM and to nobody else,
unless the operator turns on [mail evaluation](#mail-evaluation): then the text
of newly filed mails also goes to the AI provider set on the server.
The filed text is an ordinary interaction: exported, archived and erased like
any other. Mail filed earlier through Brevo stays as it is.

**Erase.** Archive the record, then **Delete permanently** (`DELETE`). That
removes the row and its change history (Change history, above). For a document
it also removes **every stored version of its file and of its preview image** —
the versions `PUT /documents/{id}/content` keeps on purpose included — by
listing them and deleting each by version id, delete markers too. If the
object store refuses, the `DELETE` answers **502** and the row stays, so the
erase can be run again; it is never half-reported as done. A copy handed over
to Paperless-ngx (Documents, above) is **not** erased: the confirmation warns
that one may exist and must be deleted there.

Erasing is per record. Deleting a contact does not delete the documents filed
under them (the links are `SET NULL`); a person's documents — the photos of
their business card among them — have to be deleted one by one, and so do the interactions and tasks that name them in free text.

**Retention.** Lead candidates and blocks are deleted by a nightly job after
fixed periods (Lead candidates, above), and business card scans are gone after 7
days at the latest (Business card scanning, above).

**Outreach data** that never became a relationship is *marked* two years after
the last contact, and deleted only once approved (#596; the rule is in GDPR.md,
section 3, and `app/retention.py`). An organization marked do not contact counts
as outreach, since an objection erases the lead that showed it; approving its
deletion keeps the company on the block list, adding a block (`reason: other`) for
its name and those of its lead candidates where there is none. The page **Data retention** (`/retention`,
after Approvals, with a count) lists each entry — an organization with its
contacts, a lone contact, or a lone deal — with its last contact and what would
go. **Delete** (one) and **Delete all** ask first; **Keep** sets the keep flag.
The worker (`erase_approved`) deletes organizations, contacts, interactions,
letters, documents with all file versions, tasks and notes (those linked only to the organization too), and anonymizes
deals. The morning briefing reminds of waiting entries. API:
`GET /retention/`, `GET /retention/count`, `POST /retention/{id}/approve`,
`POST /retention/approve-all` (`{expected}`, a 409 if the number differs),
`POST /retention/{id}/keep`; session only, never an API token.
`python -m app.cli retention-report [--as-of]` is the dry run.

Apart from that, nothing is purged: a record stays until it is deleted by hand,
archived or not, and archiving does not start a clock. Once erased or purged, it is gone from the database and the bucket at
once, but copies remain in backups until those expire:

- **Off-site backup** (`backup` in `charts/tinycrm/values.yaml`): a daily
  database dump plus the documents, in a GCS bucket whose lifecycle rule keeps
  **14 days**. That rule is set on the bucket by hand, outside this repository.
  The dump leaves out the rows of `business_card_scans`, so unreviewed drafts
  are gone after a restore.
- **Hetzner server snapshots** hold the database as well. Their retention is
  set in Hetzner, not here, and is not recorded in this repository.

Backups keep purged lead data too, and a restore brings it back.

So erased data is fully gone at most 14 days later from the off-site backup,
and when the last server snapshot taken before the erase is rotated out.

---

## Cross-cutting rules

**Tenant scoping.** Every list, read, write and link is filtered by
`user_id`. Every `*_id` a client sends is validated against the caller's own
rows before it is stored — a foreign key alone would accept another tenant's
id, and since reads send the linked record's *name* back out, that would be a
data leak rather than untidy data. A miss is a **404, not a silent drop**.
`tests/test_cross_user_isolation.py` is table-driven; adding a router means
adding one row.

**Pagination.** Every list returns `Page[T]` — `items`, `total`, `skip`,
`limit` — with `limit` validated `1..200`. Every list has a **stable sort with
an `id` tiebreaker**: paging over a non-unique order lets rows repeat or vanish
between pages. The UI shows "1–25 of 213" and hides the bar when everything
fits. Pickers search on the server as you type (`components/RecordPickers`)
rather than filtering one loaded page, because a truncated picker is the same
silent bug in a smaller box. A picker finds a record by anything its row shows
(#269): a contact by organization or job title, a deal by organization or
contact, a task by contact.

**Tags.** `GET /tags` returns the caller's distinct tags, sorted, across their
non-archived contacts, tasks, interactions and documents; `?archived=true`
returns those of the archived ones instead (#15). The Contact, Task,
Interaction and Document forms edit tags with `components/TagPicker`: existing
tags drop down on focus and while typing, a typed one is added with Enter,
comma, the "Add" row or on leaving the field, and Backspace in an empty field
removes the last chip. Tags stay a plain list on each record; the picker only
suggests.

**Filter by tag** (#15). The contacts, tasks, interactions and documents lists
take a repeatable `?tag=a&tag=b`: only records carrying **every** given tag,
matched exactly (case included) as `GET /tags` returns them; an unknown tag is an
empty page, not an error. Each of those list pages has a tag filter
(`components/TagFilter`) that offers only existing tags — in the archive view,
those of archived records, and switching to or from the archive clears the
picked ones; nothing typed becomes a filter — shows the picked ones
as removable chips, keeps them in the URL (a single `?tag=vip` in a hand-written
link works too) and starts again at page one.

**Deletes preserve history — detached.** Every link between records is
`SET NULL` or drops only the join row. Deleting a company keeps its people;
deleting a contact keeps the tasks, documents and sweep logs, with nobody on
them. Keeping the name on them as well is what archiving is for, and a delete
is only allowed after it (Archive instead of delete).

**Money never becomes a float.** `Numeric` in Postgres, a JSON string over the
wire, a string end to end in the client (`formatMoney` in
`frontend-next/src/deals.ts`).

**Errors are one actionable sentence.** `unwrap()` in
`frontend-next/src/api/client.ts` rejects on anything that is not a 2xx with an
`ApiError` carrying the status and the server's own `detail`, because
`openapi-fetch` resolves on every status and TanStack Query only sees a
rejection. Every delete asks first, through the same `ConfirmDialog`.

---

## Screens

| Route | What it does |
|---|---|
| `/` | Dashboard: four headline numbers from `GET /metrics/dashboard` (open pipeline and committed work per currency with their open-ended counts, deals won this quarter, stalled and overdue deals), each linking to the page that explains it, above today's tasks and plans from `GET /briefing` (each task with a tick box, Undo and the same Snooze menu as `/tasks`) and the waiting queues, with a month calendar under the queues (Monday first, previous / next / Today; a solid dot on days with logged interactions, a ring on days with planned ones, the neighbouring months' days in the grid shown muted with their dots, and a day opens a popover listing its interactions with time (in the briefing's timezone, like today's list), kind, subject and links to the contacts and organizations); new deals per week for the last ten weeks run across the full width between the two. Task titles and interaction subjects link to their pages. The numbers fail on their own: today's list never waits for them. On a phone (below 768 px) today's list comes first, then the waiting queues, the four numbers, the weekly chart and the calendar. |
| `/retention` | Data retention: outreach data marked for deletion, oldest last contact first, with Delete, Keep and Delete all (Personal data, above). Nav entry under Admin with a count. |
| `/numbers` | The dashboard's aggregates from `GET /metrics/dashboard`, with a Week / Month / Quarter / Year switch (`?period=`). One panel per question in DASHBOARD.md, each marked "Now" or the period. **When does it close** is one table per currency of the deals in play by expected close month, with overdue, later and undated rows, showing deals, value and weighted value. Attention counts link to the list behind them (`/deals` scoped "No next step", "Past expected close" or "Due for a revisit", `/contacts` awaiting a reply or untouched, today's briefing). "Did it come off" lists why deals were lost and the results by source; "Am I doing the work" shows interactions by direction; **Delivery** shows running and completed projects with their value and links the quiet ones to `/projects?quiet=true`. The **Outreach** panel (`#outreach`, so `/numbers#outreach` scrolls to it) follows "Am I doing the work": last week and last 90 days side by side, open offers per currency, overdue tasks, new conversations by source and the four rates as "25% · 3 of 12" (a dash when there is nothing to divide by). It also shows sequences stopped by a reply and the sequence steps due by Sunday. It ignores the period switch and says so; keep-in-touch contacts due (linking to `/keep-in-touch`) and active partnerships ("1 of 3 · goal 1–2") are figures, and the LinkedIn figures are a `Pending` placeholder naming #550. Anything not measurable yet is a dashed skeleton naming the issue it waits on, never a zero. |
| `/search` | Every type's hits for `?q=`, ten each, with "Show all" paging through one type. |
| `/notes`, `/notes/{id}` | Notes newest first, with search, "Not linked", the archive and **New note**; a note's page edits the text and its contact, organization and deal. `/inbox` and `/inbox/{id}` redirect here. |
| `/capture` | Where Android's share sheet lands. Saves what was shared as a note, then offers "Add another" or **Open the note**. |
| `/watches` | Sources: "Due now" / "All active" / "Everything", filter by kind. **Open & sweep** opens the source in a new tab, then offers the check dialog. Nav badge counts what is due. |
| `/leads` | Lead candidates, best score first, with the total. Search by company; filter by minimum score, verdict, city, industry and status (all in the URL). A candidate's page shows its facts and the report as Markdown, and **Promote** opens a dialog with the deal title and any organizations that look like the same company: for a match by name or Firmenbuch number "Link to … (no new deal)" is preselected, "Use … with a new draft deal" and "Create new organization" stay possible; afterwards you land on the new draft deal (or stay on the lead after a link) and the lead shows a "Promoted" badge with links. **Link to organization** suggests the matches with the reason and has a search for any other organization. Linked leads show the open deal and the last activity, in the table and on the page. |
| `/profiles` | Profiles & listings: type, status, agency, day rate, availability and last reviewed side by side, so differences between agencies show at a glance. Filter by type and status, sort by last reviewed; overdue rows are highlighted. Organization and contact pages list their linked profiles. |
| `/deals` | List beside detail, scoped "On my plate" / "Still competing" / "No next step" / "Past expected close" / "Won" / "Finished" / one stage. Each board column header shows its deal count and the sum of its deals' values, one amount per currency, with the number of open-ended deals. Detail moves the deal with stage chips. Winning or losing a deal offers to complete its open tasks. On a phone each list row has two parts: title and organization, then stage, value and expected close date (the revisit date under "Due for a revisit"). |
| `/organizations` | List beside detail with the tabs Contacts (add-someone-here), Deals, Tasks (tick them off), Interactions (the contacts' too), Documents and Notes. |
| `/projects` | Project list and detail with its contacts, tasks, documents and interactions. |
| `/documents` | Upload, pdf.js viewer, markdown render, replace content, attach anywhere. |
| `/keep-in-touch` | Who to write to (#551), nav entry under Today. `GET /keep-in-touch/` (paged) lists the due contacts, longest without contact first: name, organization, days since the last contact, the last interaction's topic, open deals, the reason in words, and for a reactivation a "Reactivate" badge with the lost deal or finished project linked. **Logged contact** opens `/interactions/new?contactId=…` (plus `dealId` for a lost deal) and returns here after saving, which takes the contact off the list; **Snooze 30 days** acts at once; **Stop** asks first. "Nobody is due." when empty. The dashboard's Waiting panel counts the same list. |
| `/interactions` | "Planned" vs. "Activity log". "Follow up" on a tile creates a task carrying the interaction and the person. A List / Calendar switch (`?view=calendar`) shows them by month (the dashboard's grid) or by week (`?span=week`, seven Monday-first columns). |
| `/contacts` | Table of contacts with search over name, job title and organization, filters for status, relation, activity and tags, a sort and an Archived switch; Export vCards, import, Scan card and New contact. With a tag filter, "Keep in touch…" applies in bulk. |
| `/tasks` | Open tasks, soonest due first, with search, Show done, tags, a sort by due date or priority and Archived; tick them off in the list, with Undo (not for a sequence step). Each open task has a Snooze menu: Tomorrow, Next Monday, +1 week or a picked date, filed as 23:59 local. Nav badge counts tasks due today or overdue. |
| `/sequences` | Deals in a running outreach sequence, grouped by the step they are on, with the due date or "Late since"; links to `/account/sequences` to edit the sequences. |
| `/approvals` | What agents propose, in tabs Pending / Approved / Rejected / Invalid; nothing is saved until approved (Agent API, below). Nav badge counts what is pending. |
| `/system` | The running frontend and backend builds and the health of API and database (from `GET /health` and `GET /version`), with a Recheck button; superusers also see Worker and jobs (Worker and job status, below) and AI usage (all users) ([AI usage](#ai-usage)). |
| `/account`, `/account/password`, `/account/stage-probabilities`, `/account/letter-sender`, `/account/company`, `/account/mfa`, `/account/api-tokens`, `/account/ai-research`, `/account/blocked-companies`, `/account/sequences`, `/forgot-password`, `/reset-password`, `/login` | The letter sender of the signed-in user and, for superusers, the company data (see Letters). Profile with the Appearance switch (Classic / New, see below), a *Notifications* panel (`#notifications`: the morning briefing on/off with an Email / Slack / Both switch, the Monday digest on/off, each saved at once, and a "Send now" button for each that queues the send and shows "Queued" or the error), password change, the default win probability per stage in play, two-factor sign-in, API tokens for agents, your own AI provider for research, the blocked companies, the outreach sequences, sign-in, and asking for and using a password-reset link. The account page also has the *AI usage* panel ([AI usage](#ai-usage)). The account page's *Calendar feed* panel turns the private `.ics` link on, shows it once with a copy button, resets it or turns it off (both with a confirm), and shows when it was made and last fetched. |

The sidebar groups the pages: **Today** (Dashboard, Tasks, Keep in touch,
Approvals, Notes), **Sales** (Leads, Deals, Sequences, Numbers),
**Relationships** (Organizations, Contacts, Interactions, Documents),
**Business** (Projects, Profiles & listings, Watches) and, at the bottom,
**Admin** (Data retention, Account, System). Every group can be collapsed; the
browser remembers which ones are, and a collapsed group shows the sum of its
entries' counts on its heading. The group of the current page opens by itself
after a load and after every page change. The phone's slide-in menu has the same
groups and the same collapsed state.

**Two looks** (#462). *Classic*, the warm beige design, is every account's
default; *New* has cool neutral surfaces, an indigo accent and the Inter
typeface, and follows the system's light or dark mode (classic stays light).
The switch on `/account` applies at once, without a reload, and is saved to
the account (`ui_theme` on `user`, `PUT /users/me/preferences`), so every
device that signs in gets it — a device already open picks it up on its next
load. A failed save puts the old look back. The browser remembers the last
look it showed, so a reload does not flash the other one and the signed-out
pages (`/login`, password reset) use it too. Both looks share every component:
only the design tokens differ (FRONTEND.md, "Styling").

Contact detail is a pushed page: fields, chips for status / type / freelancer,
the address as an envelope, that contact's interactions, documents and open
tasks. A background version check prompts a reload when the deployed build hash
changes.

The **Quick note** button is in the sidebar on a wide screen and floats on a
phone, because putting something in is worth nothing if it is ever more than one
tap away. A failed save leaves the text where it is.

Shared components worth knowing (`frontend-next/src/components/`):
`ContactPicker` / `OrganizationPicker` / `DealPicker` in `RecordPickers` and
`LinksPicker` (the pickers used by every form), `TaskList`, `ui/Pagination`,
`DocumentRows`, `InteractionList`, `NoteRows`, `QuickNoteButton`.

---

## The morning briefing and the weekly digest

Sequence tasks show "step n of m" in the briefing (`sequence_step`, `sequence_step_count`); a section **Replied, sequence stopped** lists the deals whose sequence a reply ended since the previous weekday (`sequences_replied`), and `sequence_steps_due` counts the steps due today. The weekly digest has two more figures, "Sequences stopped by a reply" and "Sequence steps due by Sunday".

Weekday mornings, 07:00 in `BRIEFING_TIMEZONE`, one briefing per user: overdue
tasks, what is due today, today's planned interactions, planned interactions
never confirmed, the sources due to be swept, the deals with no next step, the deals past their expected close
date, the tender deadlines coming up, the lost deals due to be revisited, the
contacts to keep in touch with and, when data is waiting to be deleted, how many
entries with a link to **Data retention**.

**Where it goes is each user's choice** (#550), under **Notifications** on
`/account`: `email` (the default), `slack` or `both`, and an on/off switch for
the briefing. The mail has HTML and plain text, the same sections, order and
wording as Slack, and **every** line; Slack keeps its 15-line cap per section.
`GET /users/me` returns `briefing_channel`, `briefing_enabled` and
`weekly_digest_enabled`; `PUT /users/me/preferences` changes any subset of them
(and `ui_theme`), rejecting an unknown value or an explicit `null` with 422.
Existing accounts start on `email`, so the Slack briefing stops until its user
picks Slack or Both. There is one webhook (`SLACK_WEBHOOK_URL`), so **every**
Slack briefing goes to that one channel: an account that picks Slack or Both
puts its deals, contact names and task titles there. Only give the webhook to a
channel everyone with an account may read. "Send now" for Slack queues the job even
when the API has no webhook (only the worker has it); a missing one is a failed
job on the System page. A 503 `QUEUE_UNAVAILABLE` does not start the one-minute cooldown.

**The Monday digest** is a mail at 07:00 on Mondays to every active user who has
it enabled, whatever channel their briefing uses. It is rendered from
`outreach_metrics` (`app/metrics.py`), the function behind the Outreach panel on
`/numbers` (`outreach` in `GET /metrics/dashboard`), so the mail and the page
agree. Both mails end with a link to `/account#notifications` to change or stop
them; the digest also links to `/numbers#outreach`. It also lists the first ten
contacts due on `/keep-in-touch` (with "…and n more" and a link) and the active
partnerships against the goal of one or two.

**Sent by the worker** (`app/jobs/briefing.py`, #286), on the mail queue, as
jobs: two dispatchers (`dispatch_briefings`, `dispatch_weekly_digests`) run at
the slot, and defer one delivery job per user and channel
(`send_briefing_mail`, `send_briefing_slack`, `send_weekly_digest`). So one
user's or one channel's failure neither stops nor resends another's, and every
failure is a failed job on the System page. Transient errors (network, timeout,
429, 5xx) are retried as password-reset mail is; permanent ones (a refused
sender, a revoked webhook, a missing `BREVO_API_KEY` or `SLACK_WEBHOOK_URL`)
fail the job at once. A job more than an hour past its slot is dropped with a
log line. Delivery is at-least-once: a worker killed mid-send can send twice.
Job arguments are only the user id and the slot time. The slots use procrastinate's
`tzinfo`, so they stay at 07:00 local across a DST switch.

**Switched off by default.** `SCHEDULED_BRIEFINGS_ENABLED` is false unless set,
so a worker on a laptop never mails anyone; the chart sets it from
`briefing.enabled`, which staging turns off. The dispatchers are always
registered and return at once when it is off.

**"Send now"** (`POST /users/me/briefing/send`, `POST /users/me/digest/send`):
queues the same task for the signed-in user at once (the briefing to their
chosen channel, the digest by mail). It works with scheduled sending and the
user's own switch off, answers 202 with the names of the jobs queued, and is
limited to once a minute per user and kind (429 with `Retry-After`). It answers
409 when mail is needed and not configured.

`app/briefing.py` gathers and renders: every line is built once as a list of
spans and written as Slack mrkdwn or as HTML and text, so the two cannot drift.
In HTML only `http` and `https` addresses become links; a watch's
URL is user input. `scripts/send_briefing.py` renders the Slack message by hand
(`--dry-run` for everyone) or posts it for the users who chose Slack; mail goes
out only through the worker.

**The day boundary is the operator's, not UTC.** Task due dates are filed as
23:59 local, which is 21:59Z in summer, so a UTC "today" puts a task due
tonight in tomorrow's message. `DayWindow` is local midnight to local midnight
— 23 or 25 hours long across a DST switch — and `days_late` counts calendar
days. A delivery builds its window from its slot, not from when it runs.
`BRIEFING_TIMEZONE` is set from `briefing.timeZone` on the backend Deployment
and the worker alike.

Watches appear as "due today", not "due now": a source due at 15:00 belongs in
the 07:00 message. Paused sources never appear.

**Deals past their expected close date** (#117) are the rows of
`GET /deals/?overdue=true`, furthest past first: in play, with an
`expected_close_date` before today. One predicate (`overdue_on`) and one query
(`briefing_queries().overdue_deals`) serve the message, `GET /briefing`, and the
dashboard's count. A deal can be listed here and under "no next step" at once —
one asks whether anybody is working it, the other whether its forecast still
holds.

**Tender deadlines** (#129) come **first** in the message: a missed one cannot
be made up with a phone call. Listed are live tenders in an open stage (drafts
included — a bid being written is exactly the one with a deadline), not judged
`fit = no`, with a `submission_deadline` from the start of today up to
`TENDER_HORIZON_DAYS` (14) ahead, soonest first. Each line has the title, the
contracting authority, the deadline with its time in `BRIEFING_TIMEZONE`, how
many days are left and the verdict. A deadline that has passed is not listed:
after it, the tender is a won-or-lost question for its stage. `GET /briefing`
returns them as `tender_deadlines`.

**Lost deals to revisit** (#118): lost, not archived, with a `revisit_at` on or
before today (the operator's day, like everything else here), oldest date
first. Each line has who it was with, the lost category when there is one, and
since when it has been due. `revisit_due_on` is the one predicate, so the
dashboard can count the same rows; reopening a deal clears its revisit date.

**Keep in touch** (#551, "Keep in touch" after "Lost deals to revisit"): the
contacts on `/keep-in-touch` (see Screens), longest quiet first, one line each
with the organization, the days quiet, the reason and the last topic. A contact
whose only reason is a lost deal is left out, because "Lost deals to revisit"
has that deal. `GET /briefing` returns the first 50 as `keep_in_touch` and the full count as `keep_in_touch_total`; the summary line uses the count. Slack and the mail head the section with the full count too and say how many more there are; the mail links the rest to `/keep-in-touch`.

**Who is due** (`app/keep_in_touch.py`, one definition for the list, the
briefing, the dashboard count and the digest; days are calendar days in
`BRIEFING_TIMEZONE`). *Last contact* is the latest live, non-`internal`
interaction with the contact that happened: before the start of today, or
earlier today and `done` (an older row counts without `done`, as for
`?sort=last_contact`; a call planned for this afternoon does not count yet).
Archived and `do_not_contact` contacts and those snoozed past today are never
listed. Three reasons, a contact with several is one row:
`interval` (an interval is set and the last contact, or `created_at` when
there was none, is at least that many days ago), `revisit_deal` (a live lost
deal of the contact has a `revisit_at` that has come and nothing was logged
with the contact on or after it) and `completed_project` (no interval; the
contact is on finished projects only and 180 days have passed since the later
of the last contact and the newest end date). The last two are the
reactivation reasons and need no interval. **Snooze** hides the contact for 30
days (`days` 1–365); **stop** switches the interval off, clears the snooze and
stores the day, after which a reactivation reason counts only if its
`revisit_at` or project `end_date` is later. Both write the contact's change
history. The list does not look at outreach sequences (#548): a contact in a
running one is still listed when due.

```bash
cd backend
uv run python scripts/send_briefing.py --dry-run   # print the Slack message, send nothing
uv run python scripts/send_briefing.py             # post to Slack; needs SLACK_WEBHOOK_URL
```

The chart renders no briefing CronJob; `briefing.enabled` needs
`worker.enabled`, and rendering fails without it.

**The same briefing, as data: `GET /briefing`.** The React dashboard's "Today"
section renders it rather than assembling the day from the list endpoints —
those have no due-date or confirmation filters, and would need their own idea
of where today starts. Every list is complete (the Slack message caps its
sections), and each item carries the day count the briefing computed in
`BRIEFING_TIMEZONE`, so the page and the 07:00 message cannot disagree about
what is late. `app/routers/briefing.py`; the clock is a dependency
(`current_time`) so tests pin it.

---

## Dashboard numbers

`GET /metrics/dashboard?period=quarter` — `week` · `month` · `quarter` ·
`year`, the calendar one containing today in `BRIEFING_TIMEZONE`, echoed back
resolved. One response, one model per group from [DASHBOARD.md](DASHBOARD.md)
(#138); `app/metrics.py` holds the queries, each one grouped aggregate.

| Group | Now / period | What |
|---|---|---|
| `pipeline` (A) | now | deals in play (`lead` to `negotiation`, never `draft`) per stage and currency: count, value, open-ended count; won + running per currency; the weighted pipeline per currency — each deal in play times its typed probability, else its stage default — with how many were `typed` and how many `defaulted`; a forecast per currency by expected close (overdue, the current month and the five after it, later, no date), each bucket with count, value, open-ended count and weighted value |
| `velocity` (B) | both | per stage in play the median calendar days in stage and the oldest deal; deals entering each stage in the period (`draft` included); all-time conversion to a later stage; median days from opening to first win for deals won in the period |
| `outcomes` (C) | period | deals decided in the period — moved into won or into lost — as they stand now, per currency: count, value, open-ended count; win rate by count across currencies and by value per currency, null when nothing was decided; lost reasons ranked (uncategorised last); per deal source the won and lost counts, win rate by count and won value per currency |
| `attention` (D) | now | stalled deals, overdue deals, overdue tasks, unconfirmed interactions, lost deals due for a revisit, contacts awaiting a reply, prospects and customers untouched for 90 days, each with the list request behind it |
| `activity` (E) | period | interactions that happened, by kind and by direction; deals opened; tasks created and tasks completed |
| `delivery` (F) | both | running projects now and projects completed in the period, each with the value of their deals per currency (a shared deal once) and how many have no deal; running projects with no activity in 30 days, with the list request |
| `trends` | last 10 weeks | deals opened per ISO week in local time, oldest first, zeros included; the running week is marked `complete: false` |
| `outreach` (G) | fixed windows | **Is the outreach working** (#550); `?period=` does not change it. For the last complete ISO week and the last 90 days (ending at the start of today): letters sent (kind `letter`, outbound, done), inbound (any kind), conversations (meetings and calls, not internal), distinct deals moved to a later pipeline stage (creation and `lost` do not count), and the contacts whose first ever conversation falls in the window by `Contact.source` (`null` = not recorded). Now: open offers (`proposal` + `negotiation`) per currency, never added across, overdue tasks (the briefing's query), `keep_in_touch_due` (the size of `/keep-in-touch`, #551) and `partnerships` `{active, total}` (the distinct organizations of live contacts with `relation_type = partner`, a partner with none counting as one; active = a non-internal conversation in the last 90 days). Four rates over the last 180 days, each `{rate, advanced, out_of}` with `rate` null when `out_of` is 0: letter → reply, reply → meeting, meeting → offer, offer → won. Rows that are planned, archived or another user's are not counted. The weekly digest mail renders this same result |

**Money is a pair and never crosses currencies:** every amount is a `Decimal`
string beside the count of deals with no derivable amount, grouped by
currency. **A group that cannot be computed yet is absent, not zero.** Within `outreach`, anything LinkedIn (there is no such interaction kind) is absent until it exists. `outreach` also has `sequences_replied` per window (enrollments ended by a reply, counted by their end, live deals only) and `sequence_steps_due` (open step tasks due before next Monday, overdue ones included).
The attention counts run the briefing's own queries
(`briefing_queries`), so the two cannot disagree about what is late. **Nothing
archived is counted**, in any group: every number links to a list, and no list
shows an archived row.

---

## Agent API

Context for external agents (Claude Code, Cursor, Pi, scripts), #320, and
proposals they stage for approval, #321.

- **Tokens.** Account → *API tokens* (`/account/api-tokens`): list (name,
  created, last used, status, scopes), *Generate token* (name, expiry
  never/30/90/365 days, *Allow proposing changes*; the secret is shown once with a copy button), *Revoke* with confirm.
  Revoked and expired tokens stay listed. API: `GET`/`POST /users/me/api-tokens/`
  and `POST /users/me/api-tokens/{id}/revoke`, session login only (a token cannot
  manage tokens). Table `api_tokens` (`token_hash` HMAC-SHA256, `scopes` default
  `{read}`, `{read,propose}` when allowed at creation (read is always
  included; scopes of an existing token do not change), `expires_at`, `revoked_at`, `last_used_at`). `last_used_at` is
  written at most once a minute per token.
- **Authentication.** `Authorization: Bearer tc_live_…` or
  `X-API-Key: tc_live_…`. Missing, unknown, revoked, expired tokens and those of
  an inactive user get 401. Every route returns the token owner's rows only.
- **Endpoints**, public as `/api/v1/agent/…` (the ingress strips `/api`, the
  backend prefix is `/v1/agent`). Compact JSON: nothing null or empty is sent,
  notes are cut to an excerpt, archived rows are left out of lists.
  - `GET /search?q=&limit=` — contacts, organizations, *open* deals, profiles
    and projects; `limit` is per type (default 5, max 20).
  - `GET /contacts/{id}` — profile and the five latest interactions (archived
    contacts are returned with `archived: true`), and `open_tasks` (#521): open
    tasks about the contact or one of their deals, any due date, soonest first
    and undated last, max 20 (`open_tasks_truncated`).
  - `GET /organizations/{id}` — profile (with `address`), people (max 25), open
    deals (each with `currency`, `expected_value`, and `contact_id` /
    `contact_name` when linked), latest interactions, and `open_tasks` about its
    people, deals or deals of its people (#521, as on contacts). Not in the issue's list;
    the MCP tool `tinycrm_get_organization` needs it.
  - `GET /deals/open` — open deals in stage order with `days_in_stage`, and
    `totals` of expected value per currency; capped at 200 (`truncated`). Each
    deal carries `contact_id` / `organization_id` next to the names when linked
    (#410).
  - `GET /deals/{id}` — one deal in any stage, won and lost included (#410):
    value fields, stage, `days_in_stage`, probability, dates, `lost_reason`,
    notes excerpt, `contact` and `organization` as `{id, name}`, and the ten
    latest `stage_events` (newest first), and `open_tasks` about the deal (#521).
    Archived deals are returned with
    `archived: true`; another user's or an unknown id is 404.
  - `GET /tasks/today` — open `overdue` and `today` tasks in `BRIEFING_TIMEZONE`;
    each task carries `contact_id` / `deal_id` next to the names when linked.
  - `POST /proposals` — stage a create, update or archive (below); needs the
    `propose` scope (403 without), the only non-GET route here.
- **MCP server** (`mcp/`, own uv project, stdio): tools `tinycrm_search`,
  `tinycrm_get_contact`, `tinycrm_get_organization`, `tinycrm_get_pipeline`,
  `tinycrm_get_deal`, `tinycrm_get_today_tasks`, and the proposal tools
  `tinycrm_propose_contact_creation`, `tinycrm_propose_contact_update`,
  `tinycrm_propose_project_creation`, `tinycrm_propose_project_update`,
  `tinycrm_propose_deal_update`, `tinycrm_propose_task_creation`,
  `tinycrm_propose_interaction_log`, `tinycrm_propose_lead_candidate_creation`
  (`source` and `collected_on` required; a 409 means skip the company);
  `TINYCRM_URL` and `TINYCRM_API_TOKEN`. See
  `mcp/README.md`. Checked by the `MCP server checks` CI job.
- **Proposals and approvals** (#321). An agent never writes to the CRM: it
  stages a change in `agent_proposals` (entity `contact`, `organization`,
  `deal`, `task`, `interaction`, `lead_candidate`, `sequence_enrollment`,
  `profile` or `project`; action `create`, `update` or `archive`;
  payload; a required `reason`; the submitting token). The payload is checked at
  once against the entity's own Create (or, for an update, Update) schema, and
  every id in it (and the target) must be the caller's: 422 for an invalid
  payload, a `version` in the payload, an empty update or a non-empty archive;
  404 for a missing or foreign id; 409 for an archived target. Unlike the
  session routes, a proposal refuses **unknown payload fields** (#417) instead
  of dropping them: 422 with one `extra_forbidden` error per field, `loc`
  `["payload", "<field>"]` — so `contact_id` sent for an interaction's
  `contact_ids` no longer lands an interaction linked to nothing. A **create**
  of an `interaction` needs at least one of `contact_ids`, `organization_ids`,
  `deal_ids`, `project_ids`, and of a `task` at least one of `contact_id`,
  `deal_id`, `interaction_id`, `project_ids` (422 otherwise, as a `missing_link` entry with
  `loc` `["payload"]` in the same list as any other payload error; updates keep
  their links). Both rules also apply to a reviewer's edited payload on approve.
  A user may have at most 200 pending lead proposals; further submissions get 429 until some are decided.
  Blocking a company marks its user's pending lead proposals `invalid`. A reviewer
  who edits one pending lead into another pending lead's company is not caught
  until the second approval, which is 409.
  A `lead_candidate` can only be proposed as a **create** (422 for an update or
  archive); its duplicate, do-not-contact and block-list refusals are 409 (see
  Lead candidates). Every payload error in a proposal 422 has a `loc` starting with `"payload"`
  (a schema error on `occurred_at` is `["payload", "occurred_at"]`).
  - *Approvals* (`/approvals`, nav badge with the pending count): one card per
    proposal with the agent's reason and token name. A create previews every
    proposed field, an update shows Current | Proposed with the changed rows
    marked and the unchanged ones muted (on a phone each row stacks: field, then
    Current, then Proposed), an archive names the record. **Approve** and **Reject** (with an
    optional note) act in one click and the card leaves the list at once; if the
    request fails it comes back with the error (a 422's list as
    `field: message` for each problem). **Edit** opens the entity's
    normal form prefilled, and saving it approves with the edited payload (kept
    in `applied_payload`; the agent's original stays in `proposed_payload`).
    Tabs Pending / Approved / Rejected / Invalid; a decided card links to the record.
    A lead candidate card shows verdict and category by name, the source as a link
    and the report as Markdown; its Edit form is a lead form.
  - API, session login only (a token gets 401): `GET /proposals/` (`status`,
    default `pending`; `entity_type`; oldest first; paged, with `current` values
    for updates, `token_name`, `source` (`agent`, `research` or `mail-ai`),
    `interaction_id` for [mail evaluation](#mail-evaluation), `field_sources`
    for [AI research](#ai-research): per proposed field `{url, verified}`, `{}`
    for every other proposal and not settable by an agent; and a `labels` map of
    ids to names),
    `GET /proposals/count`, `POST /proposals/{id}/approve` (optional
    `{payload, version}`: 409 if the target changed since the reviewer loaded
    it) and `POST /proposals/{id}/reject` (optional `rejection_reason`, ≤ 2000).
    Another user's proposal is 404; one already decided is 409.
  - Approving runs the same code as the session routes (validation, change
    history, deal stage events, task recurrence) in one transaction with
    marking the proposal approved: an error leaves the CRM unchanged and the
    proposal pending. After a create, `target_id` holds the new record.
  - **Chained proposals** (#539). A create returns `{id, status, entity_id}`:
    `entity_id` is the id the record will get once approved. A later proposal
    may use it in any payload id field (`organization_id`, `contact_id`,
    `contact_ids`, `deal_id`, `deal_ids`, `organization_ids`, `interaction_id`,
    `project_ids`), so an agent can propose organization → contact → deal →
    interaction, or a project and its tasks, in one run. A project's `task_ids`
    names existing tasks only: a pending task points at its project instead. The id must be a pending create of the caller's, of the matching entity
    type; anything else (wrong type, unknown, another user's, rejected) is the
    usual 404 `Unknown id in <field>`. Reserved ids are never update or archive
    targets. The proposal stores the proposals it builds on in `depends_on`, and
    the submission dry run applies them first, in a rolled-back savepoint, so
    the router rules still hold.
  - Approving a proposal first approves its pending ancestors, parents before
    children, in the same transaction: each record is created with its reserved
    id, and if any step fails nothing changes and every proposal stays pending.
    Approving a parent alone leaves its children pending. **Rejecting** a
    proposal sets everything pending that depends on it, transitively, to the
    new status `invalid` ("Depends on a rejected proposal"); no CRM data
    changes and an invalid proposal can no longer be decided (409). Creates
    submitted before this release have no `entity_id` and approve as before.
    On the card, a dependent shows "Depends on: <name> (pending)" and, by
    Approve, "Also approves at least N pending proposal(s)"; payload previews name
    pending records "<name> (pending)". A fourth tab, **Invalid**, lists the
    invalidated ones. The MCP propose tools return `entity_id` too.

---

## Worker and job status

The System page (`/system`, #207) shows a superuser a **Worker and jobs**
section, refreshed every 10 seconds: each worker with its last heartbeat (stale
after 30 s without one, "No worker running" when none is live), per queue the
jobs waiting, running and failed, those that succeeded in the last 24 hours and
how long the oldest due job has waited, and the 50 most recently failed jobs.
It answers "is the worker alive?" and "did the reset mail go out?" without a
shell on the cluster.

On a fresh install the worker **waits for the database schema** (checked every
5 s, logged) instead of crash-looping, so the chart's post-install migrate hook
can run; it stays alive for the liveness probe meanwhile and stops cleanly on
SIGTERM.

The briefing, the Monday digest and their "Send now" are jobs on the `mail`
queue (`send_briefing_mail`, `send_briefing_slack`, `send_weekly_digest`, queued
by `dispatch_briefings` and `dispatch_weekly_digests`), so a delivery that failed
shows here.

`purge_lead_data` (nightly) marks and purges retention data; `erase_approved`
erases what was approved on **Data retention**, and ends as failed if any entry
could not be erased.

Business cards are read by `read_business_card` on the `cards` queue, which has
a pool of its own so a slow model call never holds up housekeeping. A failed read
shows here too. `sweep_card_scans` runs every 10 minutes on `default`.

AI research runs (`run_research`) are on the `research` queue, in a pool of
their own with one slot, so a slow LLM holds neither mail nor the queue's
housekeeping.

It is **read-only** (no retry, no cancel) and never shows job arguments or
locks. Why a job failed is only in the worker's log: the queue does not store
it. Finished jobs are kept 7 days (succeeded) and 30 days (the rest), so the
list reaches no further back.

The API behind it, superusers only (403 for anyone else):
`GET /admin/jobs/summary`, and `GET /admin/jobs?status=failed&limit=50`
(any job status; `limit` up to 200). The queries read procrastinate's tables
directly (`app/job_status.py`) — check them when upgrading it.

## Business card limits

The System page also shows a superuser **Business card limits** (#630): card
scans and card imports per user in one rate limit window (30 each, 1–1000) and
the scans of one user that may wait to be read (20, 1–100). They hold for the
whole installation and apply from the next request. Until the first save the
defaults apply. `GET`/`PUT /admin/card-limits`, superusers only; a `PUT` replaces
all three numbers. The window is `RATE_LIMIT_WINDOW_SECONDS` and is not set
here.

---

## Integrations

The System page shows a superuser an **Integrations** panel (#605) above Worker
and jobs: mail sending, Gmail reading, mail evaluation, Paperless, AI research, business card
scanning, letter PDFs, Google Contacts sync, the morning briefing and weekly digest, the Slack webhook, the object
store and the background worker. It is refreshed every 30 seconds
(`GET /admin/integrations`, which makes no call to the outside).

**States.** *Not set up* names what is missing and, where only one side lacks
it, whether that is the API or the worker. *Set up*. *Last call failed* shows
when and a short error; the next successful call, or a successful test, clears
it. For the object store, a refused read, write or erase is cleared only by a
later one that works: the test proves none of these rights. Wrong credentials, a
server error or throttling are about the store itself, so the test or any
successful call clears them. Paperless is cleared only by an accepted upload or a
test: asking about an earlier upload proves no right to add. A queue served by no
pool, and a Google sync that failed before this panel existed, show no time.
What the worker lacks is read, for each integration, from the newest report of a
pool serving that integration's queue (of any pool, if none serves it).
A Google dry run clears a failure only while matching is unconfirmed, and
deactivated accounts are not counted. *Unknown* means no worker has ever reported: it has settings the API does
not, so every worker writes the **names** of what it lacks to the database at
start and then every minute. The worker entry lists each pool with its queues
and slots, and is failing when a pool has been silent for more than 3 minutes
or a queue is served by no pool. A pool renamed or removed in `WORKER_POOLS`
counts as silent until its report is deleted a day later.

**What is recorded** is the outcome of the real calls: sending a mail, posting
to Slack, a scheduled briefing or digest (not "Send now"), a Paperless
hand-over, reading a business card, rendering a letter and every object-store
call. A fault that is about one item — a photo that
cannot be read, a file Paperless does not take or finds too large, a refused or
oversized research answer, a missing object — is not one. There are two
exceptions. Every failed letter render counts, except that of a busy renderer.
And every mail Brevo refuses counts, including one refused for its recipient,
until another mail or a test succeeds. A research run that could read no page
never asks the model, so it does not clear a failure. A research run or
settings test that ends after other settings were saved records nothing. The
briefing and the Slack webhook show a failure only while an active account uses
that delivery, and the briefing needs the mail settings only if someone gets it
by mail or Slack is not set up.
Google Contacts, Gmail reading and AI research are set up per user, so their outcome is kept **per account**,
and the panel shows counts only, never whose. Recording never makes the call it
is about fail.

Mail evaluation records each request to its provider, and a reached spend cap.
It has no test: only the worker has the key.

**Test** tries an integration at once, at most once a minute each, and sends or
stores nothing: mail asks Brevo for its senders (the key, and that the
from-address is not inactive), Paperless checks every permission with requests
that create nothing, business cards looks the model up, the object store checks
the bucket, and AI research tries the admin's own provider.

A test can pass while real calls still fail, and it clears the failure all the
same. Mail: nothing is sent, so a used-up quota is not noticed. Business cards:
no card is read, so missing Anthropic credit, or a model that does not take the
request, is not noticed. Object store: no object is read, written or erased.

No value or part of a value of any setting is ever shown, and nobody else sees
the panel.

---

## Auth and hardening

- **JWT bearer** via fastapi-users. No register router; accounts come from
  `python -m app.cli create-user` (`app/cli.py`), which mails an invite.
  `/auth/jwt/login`, `/auth/jwt/mfa`, `/auth/jwt/refresh`, `/auth/jwt/logout`,
  `/users/me`, `/users/me/password`, `/users/me/mfa/*`, `/users/me/export`,
  `/users/me/letter-sender` (#591), and
  `/users/me/preferences` (the look, #462, and the briefing and digest
  choices, #550; no credentials, so no password and no session ends),
  `/users/me/briefing/send` and `/users/me/digest/send` ("Send now", once a
  minute). There is still no `PATCH /users/me` (#150).
- **Sessions** (#133, `app/auth/sessions.py`): a login opens a row in
  `auth_sessions`, returns a 15-minute access token and sets a refresh token in
  the cookie `__Host-tinycrm_refresh` (`HttpOnly`, `Secure`, `SameSite=Strict`;
  #635) — no response body carries it.
  The access token names its session (`sid`), and every request checks that
  the session still exists, so ending one takes effect at once. Refresh tokens
  rotate on every use and are verified by HMAC, not stored; one replaced less
  than 60 s ago is answered with the same new pair (two tabs, a retried
  request), anything older is treated as stolen and ends the session. The
  refresh lifetime is idle time — each refresh extends it.
  **Ended by:** sign-out (`/auth/jwt/logout`, takes the refresh token, always
  204, deletes the cookie); a password change (every *other* session; the one
  that changed it stays); a password reset (all of them). The client renews the
  access token shortly before it expires and retries once on a 401, so a stale
  tab recovers by itself. A refresh token in the JSON body is still accepted by
  refresh and logout, for sessions from before the cookie.
  **Same origin only:** all four `/auth/jwt/*` routes answer 403 when
  `Sec-Fetch-Site` is present and neither `same-origin` nor `none`. Without
  that header (older browsers), the host in `Origin`, else `Referer`, must be
  the request's own. CORS does not allow credentials.
- **Two-factor sign-in** (#18, `app/auth/mfa.py`): TOTP from an authenticator
  app, turned on from the account page (`/users/me/mfa/setup` → scan →
  `/users/me/mfa/confirm` with the password and the first code). With it on, a correct password
  gets a challenge (`mfa_required`, a 5-minute `mfa_token`) instead of tokens,
  and `/auth/jwt/mfa` trades that plus a code for the session. Codes are
  single-use (the matched time step is stored); wrong codes count against the
  same per-address limit and per-account backoff as wrong passwords, and the
  backoff only clears once the code is right — at sign-in and on the account
  endpoints that check a password or code. A challenge dies when the password
  is changed or reset, or MFA is turned off and on again. Ten single-use **recovery codes**
  (stored as SHA-256) are issued on setup and replaced via
  `/users/me/mfa/recovery-codes` (password). Turning it off needs password
  and code (`/users/me/mfa/disable`); turning it on or off ends every other
  session. A password reset leaves MFA on. The secret is encrypted with a key
  derived from `JWT_SECRET` — **rotating it voids every stored secret**, and
  those accounts sign in with a recovery code. Last resort:
  `python -m app.cli disable-mfa <email>`.
- **Password reset** (#128): `/auth/forgot-password` mails a link through
  Brevo (`app/mail.py`); `/auth/reset-password` redeems it. The request only
  queues the mail and answers 202 at once, in the same time for a known and an
  unknown address; the background worker sends it (#206, `app/jobs/mail.py`).
  The job carries the account's id, never the token — that is minted when the
  mail leaves. A network error, a 5xx or a 429 from Brevo is retried four times
  over six minutes; a refused key or sender fails the job at once; a mail still
  queued after 30 minutes (`MAIL_MAX_AGE_SECONDS`) is dropped. The pages are
  `/forgot-password` (linked from sign-in) and
  `/reset-password#token=…` — the token in the fragment, so it never
  reaches a server log. Invites use the same
  token. Links are single-use and expire after 12 hours
  (`PASSWORD_TOKEN_LIFETIME_SECONDS`). Redeeming one marks the address verified;
  `/auth/request-verify-token` + `/auth/verify` are mounted too, but no mail
  carries a verify token.
- **API tokens** (#320, `app/auth/api_tokens.py`): `tc_live_…` credentials for
  agents, made on the account page. Stored as HMAC-SHA256 (keyed with JWT_SECRET) only; the raw token is
  shown once. Read-only by default (`propose` stages changes for approval, it
  never writes to the CRM), accepted on `/v1/agent/*` and nowhere else
  (a session JWT is refused there, a token everywhere else). Revoked by a
  password *reset*; a password *change* leaves them.
- **Calendar feed token** (#132, `app/auth/calendar_feed.py`, table
  `calendar_feeds`): one per user, `secrets.token_urlsafe(32)` in the feed URL's
  path, stored as its SHA-256 only and shown once. Accepted by
  `GET /calendar/{token}.ics` alone, never as a bearer (401 everywhere else);
  read-only, as that route serves the feed and nothing else. An unknown,
  replaced or deleted token, or an inactive user, gets 404. Managed with
  `GET|POST|DELETE /users/me/calendar-feed`, session login only: `POST` makes the
  token or replaces it (the old URL is dead at once), `DELETE` turns the feed off.
  A password *reset* deletes it; a password *change* leaves it. `last_used_at`
  is written at most once a minute. The access log writes the path as
  `/calendar/***`, and the chart turns Traefik's access log off for
  `/api/calendar`; any other proxy logs its own copy unless told not to
  ([deploy/README.md](deploy/README.md#the-calendar-feed-and-traefiks-access-log)).
- **Gmail reading** (#622): a restricted, read-only scope, asked for only when
  the user turns reading on; the refresh token is sealed like the contacts
  sync's. Whether a mail is outbound comes from Gmail's `SENT` label. `From`
  can be forged: a mail Gmail accepts with a contact's address in it is filed as
  inbound and ends a running sequence. Only Gmail's sender checks stand against
  that; the CRM checks no SPF, DKIM or DMARC result. Addresses, tokens, subjects
  and bodies are never logged.
- **Login throttle** (`app/ratelimit.py`): sliding window of *failed* logins per
  client address, `LOGIN_MAX_FAILURES` (10) per `LOGIN_FAILURE_WINDOW_SECONDS`
  (300). Over budget → 429 with `Retry-After`. An attempt takes its place in
  the window before the password or code is checked, so requests arriving
  together get no more than the budget; middleware gives the place back unless
  the answer is a failure. Every failure logs at WARNING with the source address. Wrong
  passwords on the password change, and wrong passwords or codes on the MFA
  account endpoints, count too. The budget is shared by all backend pods and
  survives a redeploy (Redis, see "Rate-limit counters" below).
  **Requires `FORWARDED_ALLOW_IPS`** wherever Caddy fronts the API, or every
  user shares one bucket — which in turn requires the backend port not to be
  publicly reachable.
- **Request body limit** (#603, `app/body_limit.py`): every route that reads a
  body refuses one over 2 MiB with 413, before it is parsed or the caller authenticated,
  whether the length is declared or the body chunked. Routes that take files
  accept more: document upload and replace 27 MiB (for a 25 MB file), the vCard
  and deal CSV imports 12 MiB (10 MB file), a card scan and a card import 12 MiB
  (two 5 MB photos). The larger limits need a valid access token (#628): without
  one such a route answers 401 above 2 MiB, so an anonymous caller cannot make
  the API read more.
- **Per-account login backoff** (`app/auth/throttle.py`):
  after `LOGIN_BACKOFF_FREE_FAILURES` (3) failed logins for one address, each
  further failure locks it for 2, 4, 8, … seconds up to
  `LOGIN_BACKOFF_MAX_SECONDS` (900). Locked → 429 with `Retry-After`, before
  the password is checked. Keyed by an HMAC of the typed address, so unknown
  addresses are throttled exactly like real ones and no address is stored.
  `LOGIN_BACKOFF_DECAY_SECONDS` (86400) of quiet, a successful login or a
  completed password reset clear it; so does `python -m app.cli unlock <email>`.
  Wrong passwords on the password change and wrong passwords or codes on the
  MFA account endpoints count too, and a right answer there clears the backoff.
  `/auth/jwt/refresh` is never throttled, so signed-in devices keep working.
- **Reset-mail cooldown:** at most one password-reset mail per account per
  `PASSWORD_RESET_COOLDOWN_SECONDS` (300), failed deliveries included. Inside
  the cooldown the request still answers 202 and sends nothing.
- **Request limits** (`app/ratelimit.py`), answered with 429 and `Retry-After`:
  30 document uploads or content replacements (`RATE_LIMIT_UPLOADS`), 60 new
  notes (`RATE_LIMIT_NOTES`) and 30 mails sent through Gmail
  (`RATE_LIMIT_MAIL_SENDS`) per user per 10 minutes, 30 business-card
  scans and 30 business-card imports, each counted on its own and set on the
  System page (Business card limits), and a ceiling over
  every request of 300 a minute per signed-in user
  (`RATE_LIMIT_USER_PER_MINUTE`) or 120 per address without a valid token
  (`RATE_LIMIT_IP_PER_MINUTE`). `/health`, `/version` and `/auth/jwt/refresh`
  are never limited. The agent API falls under the same ceiling, charged once
  its token is verified; a request there that never reaches the token check
  (unknown path, wrong method, unreadable body) counts against the address.
  The cap on business-card scans waiting to be read is a 429 **without**
  `Retry-After`: when there is room again depends on the worker.
- **Unfinished requests** (#628): without a valid access token one address (an
  IPv6 /64) may have 20 requests in progress (`RATE_LIMIT_IP_IN_FLIGHT`), a
  signed-in user 40 (`RATE_LIMIT_USER_IN_FLIGHT`), no path exempt, counted per
  pod; above that 429. Such a 429, and any answer given before the request's body
  has arrived, closes the connection.
- **Rate-limit counters** (`app/ratelimit_store.py`): in Redis (`REDIS_URL`),
  one ephemeral pod shared by the backend's pods. Without it, or while it is
  unreachable, each pod counts in its own memory: every limit still applies, per
  pod and from zero, and a lock held only in Redis does not apply. `/health`
  does not depend on Redis, and `unlock` fails if it cannot reach it.
- **Insecure-default guard.** `check_secure_defaults()` runs in the lifespan
  hook. Development warns per problem; **production logs each at ERROR and
  aborts startup with exit code 3**. Covers the placeholder JWT secret,
  `CORS_ORIGINS=["*"]` and the `minioadmin` demo S3 credentials.
  The guard is inert unless `ENVIRONMENT=production` is set.
- **SQL echo is off by default** — `echo=True` logs every statement with its
  bound parameters, i.e. contact names, emails and notes.
- **The access log names query parameters, never their values** (#631,
  `app/access_log.py`): they hold search terms with names and addresses, and the
  OAuth `code` and `state` of `/google/callback`. A reverse proxy in front logs
  its own copy unless told not to.
- **CrowdSec AppSec allowlist** (#485, `backend/scripts/export_appsec_rules.py`):
  a rule file generated from the app's routes, the React routes and
  `frontend-next/public/` that flags any request to another path, or with
  another method, for the production host. Committed as
  `charts/tinycrm/files/crowdsec-appsec-rules.yaml`; a backend test fails when
  it drifts. Nothing loads it yet and nothing is blocked; see `deploy/README.md`.

---

## Configuration

All via env or `backend/.env` (see `.env.example`).

| Variable | Default | Notes |
|---|---|---|
| `ENVIRONMENT` | `development` | `production` turns the default-guard warnings into a refusal to start |
| `DATABASE_URL` | local compose | asyncpg URL |
| `DB_ECHO` | `false` | leave off — echo logs personal data |
| `CORS_ORIGINS` | `["*"]` | must be the real origin in production |
| `JWT_SECRET` | placeholder | `openssl rand -hex 32` |
| `ACCESS_TOKEN_LIFETIME_SECONDS` | 15 min | what a leaked token is good for |
| `REFRESH_TOKEN_LIFETIME_SECONDS` | 90 days | idle time: every refresh extends it |
| `LOGIN_MAX_FAILURES` / `LOGIN_FAILURE_WINDOW_SECONDS` | 10 / 300 | failed logins only |
| `REDIS_URL` | unset | rate-limit counters shared between pods; unset = in memory, per process. The chart and the full compose stack set it |
| `RATE_LIMIT_USER_PER_MINUTE` / `RATE_LIMIT_IP_PER_MINUTE` | 300 / 120 | ceiling over all requests |
| `RATE_LIMIT_IP_IN_FLIGHT` | 20 | unfinished requests per address without a valid token, per process |
| `RATE_LIMIT_USER_IN_FLIGHT` | 40 | unfinished requests per signed-in user, per process |
| `RATE_LIMIT_UPLOADS` / `RATE_LIMIT_NOTES` / `RATE_LIMIT_MAIL_SENDS` / `RATE_LIMIT_WINDOW_SECONDS` | 30 / 60 / 30 / 600 | per user |
| `S3_ENDPOINT_URL` / `S3_ACCESS_KEY` / `S3_SECRET_KEY` / `S3_BUCKET` / `S3_REGION` | Versity Gateway locally, Hetzner Object Storage in production | bucket versioning is checked at boot |
| `SLACK_WEBHOOK_URL` | unset | for the users who chose Slack; without it a Slack delivery is a failed job, and a real `send_briefing.py` run exits 2 |
| `SCHEDULED_BRIEFINGS_ENABLED` | `false` | whether the worker sends the briefing and the digest on schedule; the chart sets it from `briefing.enabled`. "Send now" ignores it |
| `BRIEFING_SCHEDULE` / `WEEKLY_DIGEST_SCHEDULE` | `0 7 * * 1-5` / `0 7 * * 1` | cron, read in `BRIEFING_TIMEZONE`; an invalid one stops the worker at import |
| `BRIEFING_MAX_AGE_SECONDS` | 3600 | a delivery older than this is dropped |
| `SEND_NOW_COOLDOWN_SECONDS` | 60 | between two "Send now" per user and kind |
| `BRIEFING_TIMEZONE` | `Europe/Berlin` | the zone of the schedules and of "today" |
| `APP_URL` | unset | the links in the briefing and the mails |
| `ANTHROPIC_API_KEY` | unset | reads scanned business cards; the API and the worker both need it, and without it scanning answers 503 |
| `BUSINESS_CARD_MODEL` | `claude-opus-5-5` | the Claude model that reads the cards |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | unset | the Google OAuth client; without them (and the two below, and `APP_URL`) Google sync and Gmail reading answer 503 |
| `GOOGLE_REDIRECT_URI` | unset | `https://<host>/api/google/callback`, as registered on the OAuth client |
| `GOOGLE_TOKEN_ENCRYPTION_KEY` | unset | Fernet key sealing the refresh tokens; a malformed one is reported at startup |
| `GOOGLE_SYNC_LABEL` | `tinyCRM` | the Google contact group that marks what is synced |
| `RESEARCH_ENCRYPTION_KEY` | unset | Fernet key sealing the users' LLM and search keys; without it AI research answers 503 |
| `RESEARCH_ALLOW_PRIVATE_HOSTS` | `false` | lets a user's LLM URL be http or point at a private address; does not apply to the web pages research reads |
| `PAPERLESS_API_URL` / `PAPERLESS_API_TOKEN` / `PAPERLESS_PUBLIC_URL` | unset | the Paperless-ngx hand-over, API and worker; without all three the button is hidden and the POST answers 503 |
| `MAIL_AI_ENABLED` | `false` | AI evaluation of filed mails; the worker needs it, the API only to say so on the account page |
| `MAIL_AI_API_KEY` | unset | worker only; without it nothing is sent |
| `MAIL_AI_BASE_URL` / `MAIL_AI_MODEL` | `https://inference.hetzner.com/v1` / `Aleph-Alpha/Bienenelfe-1` | any OpenAI-compatible endpoint; the URL must be https |
| `MAIL_AI_REASONING_EFFORT` | `low` | left out of the request when empty |
| `MAIL_AI_INPUT_PRICE_EUR` / `MAIL_AI_OUTPUT_PRICE_EUR` | `0.07` / `0.28` | per million tokens of the model; change them with it |
| `MAIL_AI_MONTHLY_CAP_EUR` | `5` | no request starts once the month's recorded cost has reached it |
| `AI_PRICES_EUR` | `{}` | JSON, model name to `{"input", "output", "cached_input"}` in EUR per million tokens, for [AI usage](#ai-usage); API and worker |
| `PAPERLESS_TAG` | `tinycrm` | the tag every handed-over document gets |
| `GIT_COMMIT` | `unknown` | injected at image build, served by `/version` |

`GET /health` returns 200 `{status: ok, db: ok}` or **503** when the database
is unreachable. `GET /version` returns the running commit and build timestamp;
the frontend polls it to prompt a reload after a deploy.

---

## Tests

- **Backend** (`cd backend && uv run pytest`). A scratch Postgres
  database per session with its schema built once from the models; every table emptied
  before each test, and the session fails if the tests changed the schema; two
  accounts (Alice and Bob) with sessions opened directly, skipping the password hash.
  S3 is faked in memory for document tests. `uv run mypy app tests` is clean and
  gated in CI; `ruff check` and `ruff format --check` too.
- **Frontend** (`cd frontend-next && npm test`, Vitest) covering the pure logic
  (dates, money, labels, search and filter helpers), the API client's token
  renewal, the hooks that change the cache, and components and whole pages (forms,
  dialogs, pickers, password reset, two-factor sign-in, card scan, data
  retention), with the API faked from its schema by MSW.
- **`ci/smoke.sh`** drives the real built images against Postgres and the S3 fixture:
  health, matching versions, the React bundle and its SPA fallback, admin
  creation, login, a 401 for anonymous requests, contact / document / deal /
  watch round-trips, and the briefing script's `--dry-run` inside the image.

---

## Build and ship

- **CI** (`.github/workflows/ci.yml`, on PR into `main`): backend tests and
  frontend checks → build and push `ci-<short-head-sha>` → image scan (reports
  only) and integration test with `compose.ci.yml` and `ci/smoke.sh`, the
  application containers running with the chart's hardening. MCP server, Flux
  entry point and Helm chart checks run too, without gating the builds. A PR comment carries pass/fail counts, failing test
  names and coverage. Details in [README.md](README.md#cicd).
- **Promote** (`.github/workflows/promote.yml`, on merge to `main`): re-tags
  the *same digest* that passed the integration test to `sha-<short-main-sha>`.
  Nothing is rebuilt, so nothing can drift between test and release. There is
  no `latest` tag, and the chart has no default image tag.
- **Deploy**: Flux, pull-based. `deploy/flux/` + `charts/tinycrm/`. Merging to
  `main` deploys to staging (`crm-staging.niecke-it.de`, namespace
  `tinycrm-staging`); production is fed by release tags (#114). No cluster
  credentials live in GitHub. No application pod gets a Kubernetes API token or
  runs as the `default` ServiceAccount; CI checks it. Rollback is
  `helm -n tinycrm rollback tinycrm`, and a failed upgrade rolls itself back
  after three retries.
  The Talos cluster has its own entry points, `deploy/flux/staging-talos/` and
  `deploy/flux/prod-talos/`, bootstrapped by hand at the cutover; the k3s VM
  never applies them. Production on Talos runs two backend and two frontend
  pods, spread across nodes and protected by PodDisruptionBudgets. The chart
  ships NetworkPolicies for the backend, worker, Postgres and Redis, which take
  effect only on a cluster that enforces them (`deploy/README.md`, "Network
  policies").
- **Migrations** run as a Helm pre-upgrade hook (and a one-shot `migrate`
  service in compose), never from the backend image's `CMD` — under a rolling
  update every starting replica would race the same migration.
- **Backups**: Hetzner server snapshots (seven rolling) plus a daily CronJob
  writing one `tiny-crm-<TS>.tar` — a brotli'd `pg_dump` plus the raw document
  objects — to Google Cloud Storage through its S3 endpoint. Restore rehearsed
  2026-09-05 into a throwaway kind cluster; procedure in the infrastructure
  repo's `scripts/niecke-it/RESTORE.md`. **A failed backup run is still
  silent** — the known gap, with a monthly freshness check as the interim.
- **CrowdSec AppSec rule file** (#485): every release's Helm chart carries
  `files/crowdsec-appsec-rules.yaml`, the allowlist for that version.
  `release.yml` fails if it is missing, and the release notes say how to pull it
  (`helm pull … --untar`). It is not a template, so the cluster is unchanged.
