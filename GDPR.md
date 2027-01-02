# GDPR: lead data in tinyCRM

**Status: draft, not approved.** This file is the operator's working record, not
legal advice. The operator of this instance must read it, correct it and approve
it **before the first letter goes out**. Date and approval: *operator to fill in*.

The repository is public. It names "the operator of this instance" and holds no
personal names, addresses or real lead data.

## 1. What is covered

Lead candidates (`lead_candidates`) and the block list (`lead_blocks`): companies
found by research, before they are a relationship (FEATURES.md, "Lead candidates").
A candidate is a company. It holds no field for a person. The research text
(`entry_angle`) is kept free of personal names, see section 5.

The rest of the CRM (contacts, deals, interactions, documents) is processed for
the performance of contracts and pre-contractual steps and is not assessed here.
FEATURES.md, "Personal data (GDPR)", describes its export and erasure. The part
of it that came from outreach and never became a relationship has a retention
period (section 3).
A document the operator sends to Paperless-ngx (FEATURES.md, "Documents") is
held there as well, may be processed by its AI service, and has to be erased
there by hand.

Letters written on a deal (`letters`, FEATURES.md, "Letters on a deal") hold the
recipient's company, contact line and address, and the text that was sent. A
sent letter is the record of what went out: it stays with its deal, is part of
the data export, and is erased with the deal (or on its own with `DELETE
/letters/{id}`). Letters of outreach that led nowhere are erased with it
(section 3).

## 2. Legitimate-interest assessment: postal advertising to researched companies

Basis: Art. 6(1)(f) GDPR. Postal advertising is direct marketing, which recital 47
names as a possible legitimate interest. There is no e-mail or phone outreach in
this process, so the consent rules for those channels (§ 174 TKG 2021) are not
reached.

**Purpose.** The operator offers IT consulting. They want to write a letter to
companies that may need it.

**Necessity.** A letter needs a company name and a postal address. A score, a
verdict, the source and the date serve the selection and the proof of origin. No
other data about a company's people is needed, and none is stored (section 5).
Business data of companies is public in the Firmenbuch and in the WKO directory.

**Balancing.**

- Reasonable expectation: a company that is listed in a public business register
  or directory can expect business offers. A sole trader or an e.U. is a natural
  person: the company name often is the person's name. This is the weak point of
  the assessment, and the reason for the safeguards below.
- Impact: one letter at most per round, no profiling beyond a fit score for the
  operator's own services, no data passed on.
- Data is not sensitive (Art. 9) and not about children.

**Safeguards.**

- *Provenance.* `source`, `source_url` and `collected_on` are mandatory, so the
  answer to "where did you get my data" is always at hand (Art. 14(2)(f)).
- *Objection.* An objection to direct marketing is absolute (Art. 21(2) and (3)).
  `POST /leads/blocks` or the page **Account → Blocked companies** records it and
  erases the lead data in one step (section 4).
- *Block list.* A blocked company is not collected again, by the import or by an
  agent, while the block lasts.
- *Retention.* Fixed periods, deleted by a nightly job (section 3).
- *Channel.* Postal letters only.
- *Information duty.* The Art. 14 notice belongs on the letter and is part of the
  letter template. Since #536 the template is in this repository
  (`backend/app/templates/letter/letter.typ`); the copy in the operator's
  niecke-it-consulting repository no longer feeds the app. The notice is at the
  bottom of page 1 of every letter PDF, in German or English (`privacy_notice`
  in `backend/app/letter_pdf.py` holds the default text; the company settings,
  Account → Company, can replace the link and each text, and the operator
  answers for what a replacement says). Imported letters are the
  exception: they were sent without it, so their PDF does not show it.
  **The first letter must not go out before the privacy page the notice links to
  is online and the operator has approved the wording.**

**Result.** The interest of the operator prevails for companies and for sole
traders who can be reached by business post, as long as the safeguards hold.
*Operator to confirm.*

## 3. Retention

| Data | Deleted | By |
|---|---|---|
| Lead candidate | 2 years after the last contact. Never contacted: 2 years after `collected_on`. A promoted candidate counts its organization's last contact as below. While its organization is marked, it waits and goes with it. While its organization or a contact of it is marked **Keep**, it stays. | nightly job `purge_lead_data`, 03:37 |
| Outreach data that never became a relationship (below) | 2 years after the last contact, **once the operator approves** | marked by the same job, erased by the worker job `erase_approved` |
| Lead proposal (`agent_proposals`, decided) | 2 years after it was submitted | the same job |
| Block (`lead_blocks`) | 3 years after `blocked_at`, whatever the reason | the same job |
| Lead data of a company that objected, candidates and lead proposals of any status | at once | `POST /leads/blocks` |

The two periods are `CANDIDATE_RETENTION_YEARS` and `BLOCK_RETENTION_YEARS` in
`backend/app/leads.py`. Change them there and here together.

- The nightly job itself deletes lead candidates, decided lead proposals and
  blocks only. It deletes and masks nothing else, and it logs counts, no company
  names.
- Two years for a company that was never contacted is the operator's own choice,
  not a rule from a source. For customers and one-off inquiries the WKO gives two
  years after the last contact as a guide value (wko.at/dsgvo4kmu/datenschutz-direktwerbung).
  The same page supports three years of keeping an objection.
- When a candidate expires no block is written. That would keep the name longer.
  Only approving the deletion of a do-not-contact organization adds one (below).
- **Backups** keep deleted data until they expire (14 days off-site, Hetzner
  snapshots as set in Hetzner). A restore brings it back; delete it again after a
  restore.
- With `worker.enabled: false` nothing is deleted (deploy/README.md).

### Outreach data: mark, review, approve

Nothing from outreach is deleted automatically. **The job alone does not keep
the promise in the Art. 14 notice: the operator must review the page Data
retention regularly** and approve what is listed. Its menu entry carries the
number of waiting entries, and the morning briefing reminds of them.

**What is one entry.** An organization with all its contacts; or a contact
without an organization; or a deal with neither. Archived records count.

**Outreach** (only then is it ever listed): a deal of it came from outbound or
has a letter, a contact has the source outbound, a lead candidate points at the
organization, the organization is marked **do not contact** (an objection erases
the lead candidate), or an outbound letter is logged.

**Kept, never listed**, if any of these holds:

- marked **Keep** on the organization or one of its contacts;
- a deal was ever won;
- a project is linked to it;
- a contact is or was a customer, or the basis "existing relationship" is recorded;
- a contact is a former colleague or in the network;
- they got in touch: an inbound interaction that happened, or a contact or deal
  with the source inbound.

An inbound "no, thank you" counts too: such data stays until deleted by hand.

**Keep** is a checkbox on the organization and contact form, and a button on the
list. Set it only for a reason you can give the person asking; write it into the
notes. A deal without an organization or contact cannot be kept.

**Last contact** is the newest of: an interaction (planned and archived ones
too), the date a letter was sent, a stage change of a deal, the day a contact was
added. Without any of these, the day the organization was added. The "contacted"
date of a linked lead candidate counts too. A stage change restarts the clock
although nobody was contacted.

**What approving does.** The rule is checked again; a contact logged meanwhile
stops the deletion. Then organization, contacts, interactions, letters, documents
(every stored version), tasks, notes and linked lead candidates are deleted,
with their change history, agent proposals (also those that only name one of
them, such as a person that research proposed for the organization), research
runs and sequences. A
contact synced with Google is deleted there at the next sync. **Deals are
anonymized, not deleted:** title "Anonymized deal", no notes, reasons, contact or
organization; value, source and stage history stay for the statistics, and an
open deal becomes lost. A record that also belongs to somebody else stays and
only loses the link, and so does a document or task of a project; free text in
such a record can still name the erased company. **Copies in Paperless-ngx stay**
and have to be deleted there by hand; the worker log lists their ids. If a stored
file cannot be erased, the entry stays with the failure and the next night tries
again. Approval cannot be undone except from a backup.

**A do-not-contact organization stays on the block list.** If its name, or the
name of a lead candidate linked to it, has no block, approving adds one (reason
*Other*, dated the day of the deletion), so the company is not collected again.
The name is then kept for the usual 3 years. A block that is there already is not
changed, so it can expire soon after the deletion. Blocks match by name only, not
by domain or Firmenbuch number.

**Looking ahead.** `python -m app.cli retention-report [--as-of YYYY-MM-DD]`
lists, per user and as ids and counts only, what the next run would mark or
unmark, what approving would remove, and what the job would delete itself. It
writes nothing.

## 4. An objection arrives: what to do

1. Open **Account → Blocked companies**. Enter the company name as written in the
   letter, reason **Objection**, the date the objection arrived, a note (for
   example "letter of 1 Dec"). Confirm.
2. This deletes the lead candidates of the company, in any spelling and legal form
   (`app.leads.company_key`), and keeps only the block: name, reason, date, note.
3. If the candidate had become an organization, the organization stays and gets
   **do not contact**. The change is in its history. If the candidate had a
   "contacted" date, the organization also gets a note with that date ("Last
   contact before the objection"). It is listed on **Data
   retention** for deletion 2 years after the last contact, unless a reason to
   keep it holds (section 3).
4. **By hand:** close open deals, and delete contacts, documents and notes you do
   not need for a contract or a legal duty (archive, then delete: FEATURES.md,
   "Personal data (GDPR)"). The objection does not do this for you.
5. Answer the sender, without undue delay and within one month (Art. 12(3)).
6. Do not remove the block before it expires. **Remove** is for a block entered
   by mistake: the erased lead data does not come back.

A company that was not a candidate can be blocked the same way. An objection is
never replaced by a weaker reason; a second post with reason "Objection" updates
the date and note.

The same page serves other "do not contact" cases (reason *Deletion requested*
or *Other*). They expire after three years like the rest.

## 5. Names of people in lead reports

Lead reports (`entry_angle`, often the full research report) can name the people
behind a company: managing director, owner, a contact found on a website. A
candidate has no letter yet, so those people have not been informed, and Art.
14(3)(a) gives one month from obtaining the data. Reports are therefore kept to
company facts.

- **At import** `app/lead_privacy.py` removes names that stand next to a cue: a
  title (Herr, Frau, Dr., Mag., DI, Ing.), a role (Geschäftsführer, Inhaber, CEO,
  Prokurist, Ansprechpartner and similar), personal profile links (LinkedIn, Xing,
  social networks) and personal e-mail addresses. Company mailboxes such as
  `info@` stay.
- **For reports already stored:** `python -m app.cli redact-lead-reports EMAIL`
  is a dry run that lists what would change; with `--apply` it writes. Run the
  dry run, read it, then apply.
- **Not caught:** a name with no cue next to it ("Max Muster founded it in 2012"),
  and names in a language the cue list does not cover. The filter is
  and a bare degree with one surname ("Dr. Meier"; after Herr/Frau a single
  surname is caught). The filter is
  deterministic, not a name recogniser. Look through a report before a letter
  uses it, and delete a name you find.
- Agent proposals for lead candidates must pass their text through the same
  function before storing it: the report, the entry angle and the proposal's reason.

## 6. Record of processing (Art. 30(1))

Only what the repository records is filled in. *Operator to fill in* marks what
it does not.

| Art. 30(1) | Entry |
|---|---|
| (a) Controller | The operator of this instance. Name and contact: *operator to fill in*. |
| (b) Purposes | Postal direct marketing for the operator's IT consulting; keeping a block list that stops it for companies that objected. |
| (c) Data subjects, data | Companies and, for sole traders, the person behind the company name. Company name, address, postal code, city, industry, Firmenbuch number, domain, source, date of collection, score, verdict, category, report text, status, contact date; for blocks: name, reason, date, note. |
| (d) Recipients | None for lead data. The database and the document store are processed by the hosting provider (Hetzner, see (g)). Lead data is not sent to the mail provider or to Slack. |
| (e) Third countries | None known from the repository. Backups go to Google Cloud Storage (FEATURES.md, "Backups"); the region and the transfer basis are *operator to fill in*. |
| (f) Erasure periods | Section 3. |
| (g) Security measures | Per-user isolation of every query; sign-in with optional two-factor; access and API tokens that can be revoked; images signed and verified before they run (deploy/README.md); encrypted transport at the ingress; daily off-site backup with 14 days retention and Hetzner snapshots. Disk encryption and access to the server: *operator to fill in*. |

Art. 30(5) exempts organisations under 250 people, but not processing that is not
occasional. This record is kept on the assumption that the exemption does not apply.
*Operator to confirm.*

## 7. Open points for the operator

- Approve sections 2 to 6 and date them.
- Before the first letter, publish the privacy page the Art. 14 notice links to
  (by default `/datenschutz` on the company's `web` address). It should name the
  recipients of the data, such as the hosting provider (Art. 14(1)(e)): the short
  notice does not.
- Before the first letter, approve the wording of the notice (`privacy_notice` in
  `backend/app/letter_pdf.py`). It assumes the contact details come from public
  sources.
- The notice says the data is deleted 2 years after the last contact. Outreach
  data is only deleted once you approve it: review **Data retention** regularly
  (section 3), at least monthly.
- Companies that came in from the lead database with "do not contact" have no
  reason: they are blocked as `other`. If one of them was an objection, record it
  on the Blocked companies page: that erases its lead data.
- Matching is by name. Two companies with the same key are blocked together and a
  renamed company is not recognised.

## 8. AI research on contacts and organizations

A user can start research on a contact or an organization (FEATURES.md, "AI
research"). It is off until the operator sets the encryption key and the user
enters a provider.

**What leaves the CRM, and to whom**

- To the LLM endpoint the user entered: the record's name and its business
  contact fields (job title, e-mail, phone, website, address; for an
  organization domain and industry), for a contact the organization's name and
  domain, and the text of up to 5 web pages, which can hold personal data of the
  people named there; where a website or profile link can be proposed, also up
  to 30 links of each page. No notes, deals, interactions or documents.
- To Tavily, if chosen: search queries made of the name, for a contact the
  organization's name and domain.
- To the websites read: the server requests pages from the organization's and the
  contact's website and from search results. They see the server's address and
  the page asked for, nothing about the user.

The user chooses the LLM and search providers. For personal data, the operator
needs a processing agreement with each (Art. 28) and a transfer basis where the
provider is outside the EEA: *operator to fill in*. With a model on the
operator's own server and search off, no record data goes to a provider, but the
website is still requested.

**What comes back.** Proposals that wait for approval, each value with the URL of
the page it is from. Page text is not stored. Nothing is stored on a record
without approval.

**People found (Art. 14).** The key-executives focus proposes contacts for
people who have not given the CRM their data. Approving one starts processing
personal data collected from a third source: the person has to be informed
within a month, at the latest with the first contact (Art. 14(3)), including
where the data came from (the proposal keeps the
page's URL for each value). A rejected
proposal is kept with the name in it. *Operator to review* this section, and to
record the purpose and legal basis, before using the focus.

## 9. Mail with contacts, read from Gmail

A user can let the CRM read their Gmail (FEATURES.md, "Gmail reading"). It is
off until the operator sets up the Google client and the user turns it on and
grants `gmail.readonly` on Google's screen. Sending is a separate permission,
section 12.

**Source.** The user's own mailbox at Google, over Google's API. No other
processor sees the mail on its way into the CRM. What happens to a filed mail
when AI evaluation is on is in section 10.

**What is read.** For new mail, the headers of every message, to decide whether
it concerns a contact. For earlier mail, only the messages Google's search
returns for a contact's address, back 730 days (the retention of section 3).
The body is requested only for a message that will be filed.

**What is stored.** Mail sent to a contact, or received from one, as an
interaction: subject, text, date, direction and the contacts; no attachments,
HTML or other headers. It is exported, archived and erased like any other
interaction. To file a mail only once, a hash of its Message-ID is kept, also
after the interaction was deleted. Mail with anyone else, and automatic mail, is
not stored, and the log holds no address, subject or text of any mail.

**Accuracy.** The CRM does not verify who wrote a received mail. A mail with a
forged `From` that Gmail accepts is stored under that contact. The user can
delete the entry like any other.

**Retention.** An inbound mail counts as "they got in touch" (section 3), also
one filed from the past, so such a contact is not proposed for deletion.

**Earlier mail filed through Brevo** (before #622) stays as it was filed.

**To fill in.** The terms under which Google processes the mail (Art. 28) and
the transfer basis: *operator to fill in*.

## 10. AI evaluation of filed mails

With `MAIL_AI_ENABLED` on, an AI model reads newly filed mails and suggests
changes to the CRM (FEATURES.md, "Mail evaluation"). It is off by default and
covers the whole installation: a user who does not want it can only turn mail
reading off.

**Purpose.** To keep the CRM up to date: tasks a mail asks for, changes to a
deal it states, an objection to being contacted.

**What leaves the CRM, and to whom.** To the AI provider set on the server (by
default Hetzner's Inference API): the subject and new text of a mail that is at
most 7 days old, which can hold any personal data its writer put there, with the
names of the contacts and organizations it concerns, their open deals and open
tasks. "New text" means without quoted history and signature; when nothing is
left after cutting them, the whole text is sent, both included (at most 20,000
characters either way). No addresses, phone numbers, notes or attachments are
sent apart from what the text itself holds.

**Processor.** Hetzner states that inference runs in Germany and Finland and
that prompts and answers are neither stored nor used for training
(docs.hetzner.com/ai/inference-api/data-protection, read 29.12.2026). The
processing agreement (Art. 28) has to be signed for the account and has to cover
e-mail content and the data of the senders: *operator to confirm*. Another
provider needs its own agreement and, outside the EEA, a transfer basis.

**What is kept in the CRM.** The proposals, each with a sentence of reason and a
quote of the mail; they are exported with the account's data and deleted with
the mail's interaction. Per mail, which model was asked and the outcome, and per
request the tokens and cost (section 11): no content.

**Automated decisions.** None: nothing changes without the user's approval.

**Privacy notice**, a text for the operator to confirm and add (*operator to
confirm*):

> Emails we exchange with you are filed in our CRM system. An AI service
> operating on our behalf as a processor reads new messages and suggests
> follow-ups to us; a person decides on every suggestion. The service does not
> keep your messages and does not use them for training. The legal basis is our
> legitimate interest in handling correspondence reliably (Art. 6(1)(f) GDPR).
> You may object at any time.

## 11. AI usage record

For each request to an AI model (business cards, AI research, mail evaluation)
the CRM stores which user caused it, when, the feature, the provider (for AI
research the host of the user's own endpoint), the model, the tokens, the cost,
the duration, the result and the id of the record it was for (FEATURES.md, "AI
usage"). No prompt, answer or other content.

**Purpose.** To know what AI costs and to hold the monthly cap of mail
evaluation. **Who sees it:** each user their own, superusers every user's.

**Retention.** No automatic deletion. Deleting a user removes the link to them;
the rows stay. It is not part of the account's data export: *operator to
confirm* that it is handed over on an access request (Art. 15) by other means.

## 12. Sending mail through Gmail

A user can write to a contact from the CRM (FEATURES.md, "Sending mail"). It is
off until the user turns it on and grants `gmail.send` on Google's screen, which
allows sending and no reading.

**Who can be written to.** Only a live contact with a recorded basis for email,
where neither the contact nor their organization is marked do not contact, nor,
for a mail sent about a deal, the deal's organization. The
server checks this before anything leaves it.

**What goes to Google.** The mail the user wrote: sender name and address, the
recipient's address, subject and text. Google delivers it and keeps it in the
user's Sent folder. Nothing goes to Google if the send is refused.

**What is stored.** The sent mail as an interaction, as one read from Gmail
(section 9), and a hash of its Gmail message id so that it is filed once. The
log holds no address, subject or text.

**To fill in.** The terms under which Google processes the mail (Art. 28) and
the transfer basis: as for section 9.
