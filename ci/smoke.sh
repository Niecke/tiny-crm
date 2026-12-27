#!/usr/bin/env bash
# Integration test for the built images: starts backend + worker + frontend +
# Postgres + Redis + the S3 fixture from compose.ci.yml and drives one real workflow through the API.
#
#   IMAGE_TAG=ci-abc1234 ci/smoke.sh
#
# Fails on the first problem. Container logs are printed by the caller (the
# workflow dumps them on failure), so this only reports what it checked.
set -euo pipefail

cd "$(dirname "$0")/.."

: "${IMAGE_TAG:?set IMAGE_TAG to the tag that was just pushed}"
export REGISTRY="${REGISTRY:-ghcr.io/niecke/tiny-crm}"
# Throwaway, but not the built-in defaults: the backend runs with
# ENVIRONMENT=production, which refuses to start on placeholder credentials.
export JWT_SECRET="${JWT_SECRET:-$(openssl rand -hex 32)}"
export S3_ACCESS_KEY="${S3_ACCESS_KEY:-ci-access-key}"
export S3_SECRET_KEY="${S3_SECRET_KEY:-ci-secret-key-$(openssl rand -hex 8)}"

# Overridable so the same script rehearses locally against podman and
# locally-built images: COMPOSE_CMD="podman-compose" PULL_POLICY=never ...
COMPOSE_CMD="${COMPOSE_CMD:-docker compose}"
PULL_POLICY="${PULL_POLICY:-always}"
export BACKEND_PORT="${BACKEND_PORT:-8000}"
export FRONTEND_PORT="${FRONTEND_PORT:-8080}"

COMPOSE="$COMPOSE_CMD -p tinycrm-ci -f compose.ci.yml"
API="http://localhost:$BACKEND_PORT"
WEB="http://localhost:$FRONTEND_PORT"
EMAIL="ci@example.com"
PASSWORD="ci-password-$(openssl rand -hex 6)"

step() { printf '\n=== %s\n' "$1"; }
fail() { printf 'FAILED: %s\n' "$1" >&2; exit 1; }

json() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

wait_for() {  # wait_for <name> <url> <seconds>
  local name=$1 url=$2 deadline=$((SECONDS + $3))
  until curl -fsS "$url" > /dev/null 2>&1; do
    [ $SECONDS -lt $deadline ] || fail "$name did not come up within $3s ($url)"
    sleep 2
  done
}

step "starting the stack ($IMAGE_TAG)"
$COMPOSE up -d --pull "$PULL_POLICY"

step "backend is healthy and reached its database"
wait_for backend "$API/health" 120
health=$(curl -fsS "$API/health")
[ "$(echo "$health" | json "['status']")" = "ok" ] || fail "backend unhealthy: $health"
[ "$(echo "$health" | json "['db']")" = "ok" ] || fail "backend cannot reach the database: $health"

step "both serving images report the commit they were built from"
wait_for frontend "$WEB/version.json" 30
backend_version=$(curl -fsS "$API/version" | json "['version']")
frontend_version=$(curl -fsS "$WEB/version.json" | json "['version']")
[ -n "$backend_version" ] && [ "$backend_version" != "unknown" ] \
  || fail "backend reports version '$backend_version'"
[ "$backend_version" = "$frontend_version" ] \
  || fail "version mismatch: backend $backend_version, frontend $frontend_version"
if [ -n "${EXPECTED_COMMIT:-}" ]; then
  [ "$backend_version" = "$EXPECTED_COMMIT" ] \
    || fail "images report $backend_version, expected $EXPECTED_COMMIT"
fi

step "frontend serves the React bundle at the root"
curl -fsS "$WEB/" | grep -q '<div id="root">' || fail "/ is not the React app"
# Unknown paths fall back to index.html so deep links work after a reload.
curl -fsS "$WEB/system" | grep -q '<div id="root">' || fail "SPA fallback is broken"
# Hashed bundles are cached for a year, so a missing one must be a plain 404 —
# the SPA fallback answering it with index.html would break the page instead.
asset=$(curl -fsS "$WEB/" | grep -o '/assets/[^"]*\.js' | head -n 1)
[ -n "$asset" ] || fail "index.html references no bundle under /assets/"
curl -fsS -o /dev/null "$WEB$asset" || fail "bundle $asset is not served"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$WEB/assets/missing.js")" = "404" ] \
  || fail "a missing asset should be 404"
# The installable app's manifest: without its share_target, "Share → tinyCRM"
# disappears from the Android share sheet and nothing else would notice.
share_action=$(curl -fsS "$WEB/manifest.json" | json "['share_target']['action']")
[ "$share_action" = "/capture" ] || fail "manifest share_target is '$share_action', expected /capture"
curl -fsS "$WEB/capture?text=smoke" | grep -q '<div id="root">' \
  || fail "the share target does not fall back to the app"
# Links from the /next preview — reset mails, bookmarks — land on the same page.
location=$(curl -s -o /dev/null -w '%{redirect_url}' "$WEB/next/reset-password?x=1")
[ "$location" = "$WEB/reset-password?x=1" ] \
  || fail "/next/reset-password redirects to '$location', expected /reset-password?x=1"

# Security headers (#155), on the app and on an error page alike. The CSP is
# checked for the directives that carry it, not verbatim, so tightening it
# further does not need a change here.
for path in / /assets/missing.js; do
  headers=$(curl -s -o /dev/null -D - "$WEB$path" | tr -d '\r')
  grep -qi '^x-content-type-options: nosniff$' <<<"$headers" || fail "$path: no X-Content-Type-Options: nosniff"
  grep -qi '^x-frame-options: deny$' <<<"$headers" || fail "$path: no X-Frame-Options: DENY"
  grep -qi '^referrer-policy: strict-origin-when-cross-origin$' <<<"$headers" || fail "$path: no Referrer-Policy"
  csp=$(grep -i '^content-security-policy:' <<<"$headers")
  for directive in "default-src 'self'" "script-src 'self';" "object-src 'none'" "frame-ancestors 'none'"; do
    grep -qF "$directive" <<<"$csp" || fail "$path: CSP lacks $directive"
  done
done

step "migrations ran and the admin CLI works"
printf '%s\n' "$PASSWORD" \
  | $COMPOSE exec -T backend python -m app.cli create-user "$EMAIL" --superuser --set-password \
  | grep -q "Created user" || fail "could not create the admin user"

step "the worker takes jobs from every queue"
# No Brevo here, so no mail to send. A job that does nothing, deferred from the
# API's container and run by the worker's, proves the same path without it: the
# queue's tables (the migration), the worker process and a pool on each queue.
pings=$($COMPOSE exec -T backend python -m app.cli ping-worker --timeout 60) \
  || fail "the worker did not answer: $pings"
for queue in mail default cards; do
  echo "$pings" | grep -q "^$queue: answered" || fail "no answer from the $queue queue: $pings"
done
# The chart's liveness probe, word for word: it needs `find` in the image and
# the file the worker keeps touching.
$COMPOSE exec -T worker sh -c 'test -n "$(find /tmp/worker-alive -mmin -1 2>/dev/null)"' \
  || fail "the worker's liveness file is missing or stale"

step "login returns a token"
token=$(curl -fsS -X POST "$API/auth/jwt/login" \
  -d "username=$EMAIL&password=$PASSWORD" | json "['access_token']")
[ -n "$token" ] || fail "login did not return a token"
auth=(-H "Authorization: Bearer $token")

# A delete is only allowed on what was archived first (#140), so every delete
# below is the pair. `erase contacts/<id>`.
erase() {
  curl -fsS -o /dev/null -X POST "$API/$1/archive" "${auth[@]}"
  curl -fsS -X DELETE "$API/$1" "${auth[@]}"
}

step "the rate limits are counted in Redis"
# The login above went through the ceiling. A broken REDIS_URL would not show
# otherwise: the backend falls back to counting in memory.
keys=$($COMPOSE exec -T redis redis-cli -a crm --no-auth-warning --scan --pattern 'rl:*') \
  || fail "could not list the keys in Redis"
[ -n "$keys" ] || fail "Redis holds no rl: key, the backend is not using it"

step "unauthenticated requests are rejected"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$API/contacts/")" = "401" ] \
  || fail "GET /contacts/ without a token should be 401"

step "a contact round-trips through Postgres, business fields and all"
contact=$(curl -fsS -X POST "$API/contacts/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"name":"CI Smoke","tags":["ci"],"job_title":"Head of Delivery",
       "street":"Hauptstraße 1","postal_code":"1010","city":"Wien","country":"at",
       "lifecycle_status":"prospect","relation_type":"partner","source":"event",
       "known_day_rate":"850.00","rate_currency":"eur"}')
contact_id=$(echo "$contact" | json "['id']")
[ -n "$contact_id" ] || fail "contact was not created"
# Upper-cased on the way in, or "at" and "AT" become two countries in a filter.
[ "$(echo "$contact" | json "['country']")" = "AT" ] || fail "country was not normalised"
# Money is a string end to end — Numeric in, decimal string out, never a float.
[ "$(echo "$contact" | json "['known_day_rate']")" = "850.00" ] \
  || fail "the day rate did not read back exactly"
total=$(curl -fsS "$API/contacts/?search=CI%20Smoke" "${auth[@]}" | json "['total']")
[ "$total" = "1" ] || fail "expected 1 contact from search, got $total"

step "contact filters answer the two orthogonal questions"
partners=$(curl -fsS "$API/contacts/?relation_type=partner&lifecycle_status=prospect" "${auth[@]}" \
  | json "['total']")
[ "$partners" = "1" ] || fail "expected 1 partner prospect, got $partners"
# Nobody has been asked yet, and "never asked" is not the same answer as "no".
unknown=$(curl -fsS "$API/contacts/?works_with_freelancers=unknown" "${auth[@]}" | json "['total']")
[ "$unknown" = "1" ] || fail "expected 1 never-asked contact, got $unknown"
no=$(curl -fsS "$API/contacts/?works_with_freelancers=no" "${auth[@]}" | json "['total']")
[ "$no" = "0" ] || fail "expected 0 contacts answering no, got $no"
# Half a rate is refused: "800" is not a rate and "EUR" is not a number.
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API/contacts/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"name":"Half a rate","known_day_rate":"800.00"}')
[ "$code" = "422" ] || fail "a rate with no currency should be 422, got $code"

step "an organization round-trips and a contact files under it"
org_id=$(curl -fsS -X POST "$API/organizations/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"name":"CI Smoke Corp","domain":"ci.example","email":"office@ci.example"}' | json "['id']")
[ -n "$org_id" ] || fail "organization was not created"
linked=$(curl -fsS -X PATCH "$API/contacts/$contact_id" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d "{\"organization_id\":\"$org_id\"}" | json "['organization_name']")
[ "$linked" = "CI Smoke Corp" ] || fail "contact did not link to the organization, got '$linked'"
at_org=$(curl -fsS "$API/contacts/?organization_id=$org_id" "${auth[@]}" | json "['total']")
[ "$at_org" = "1" ] || fail "expected 1 contact at the organization, got $at_org"

step "a deal round-trips and the stage endpoint closes it"
deal_id=$(curl -fsS -X POST "$API/deals/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d "{\"title\":\"CI Smoke deal\",\"fixed_value\":\"1234.56\",\"stage\":\"proposal\",\"contact_id\":\"$contact_id\",\"organization_id\":\"$org_id\"}" \
  | json "['id']")
[ -n "$deal_id" ] || fail "deal was not created"
# Numeric(14, 2) all the way to Postgres and back — never a float. expected_value
# is a generated column, so this also proves the database computed it.
deal=$(curl -fsS "$API/deals/$deal_id" "${auth[@]}")
[ "$(echo "$deal" | json "['fixed_value']")" = "1234.56" ] \
  || fail "deal value came back as '$(echo "$deal" | json "['fixed_value']")'"
[ "$(echo "$deal" | json "['expected_value']")" = "1234.56" ] \
  || fail "expected_value was not generated"

step "a letter on the open deal renders as a PDF in the built image"
# The compiler, its fonts and the letter template are in the image, and the
# child process starts with an empty environment (#536).
letter_id=$(curl -fsS -X POST "$API/letters/" "${auth[@]}" \
  -H 'Content-Type: application/json' -d "{\"deal_id\":\"$deal_id\"}" | json "['id']")
[ -n "$letter_id" ] || fail "letter was not created"
# The company data was seeded from LETTER_SENDER at startup. The CI user was
# created after that, so their own part is entered here (#591).
curl -fsS -o /dev/null -X PUT "$API/users/me/letter-sender" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"inhaber":"Erika Mustermann","rolle":"CI","email":"office@ci.example","termin_url":"https://ci.example/termin"}' \
  || fail "the letter sender was not saved"
curl -fsS "$API/letters/$letter_id/pdf" "${auth[@]}" -o /tmp/ci-smoke-letter.pdf \
  || fail "the letter PDF was not rendered"
[ "$(head -c 5 /tmp/ci-smoke-letter.pdf)" = "%PDF-" ] || fail "the letter download is not a PDF"
code=$(curl -s -o /dev/null -w '%{http_code}' "$API/letters/$letter_id/pdf")
[ "$code" = "401" ] || fail "the letter PDF without a token should be 401, got $code"

step "an open-ended engagement has no total rather than a zero"
# The case a single value column could not express: a real deal at a known day
# rate with no agreed end. Counting it as 0 is how a pipeline reads as empty.
open_ended=$(curl -fsS -X POST "$API/deals/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"title":"CI Smoke retainer","value_type":"rate_based","rate":"800.00","rate_unit":"day"}')
open_ended_id=$(echo "$open_ended" | json "['id']")
[ "$(echo "$open_ended" | json "['expected_value']")" = "None" ] \
  || fail "an open-ended deal must have no expected_value"
[ "$(echo "$open_ended" | json "['is_open_ended']")" = "True" ] \
  || fail "an open-ended deal should say so"

step "winning stamps the close, and the work stays on the board"
won=$(curl -fsS -X POST "$API/deals/$deal_id/stage" "${auth[@]}" \
  -H 'Content-Type: application/json' -d '{"stage":"won"}')
[ "$(echo "$won" | json "['stage']")" = "won" ] || fail "deal did not move to won"
# Winning stamps the close date and pins the probability — the whole reason the
# stage endpoint exists rather than a bare PATCH.
[ "$(echo "$won" | json "['probability']")" = "100" ] || fail "a won deal should be 100%"
[ "$(echo "$won" | json "['closed_at']")" != "None" ] || fail "a won deal should have closed_at"
closed_at=$(echo "$won" | json "['closed_at']")
# Starting the work does not move the date the deal was decided on.
running=$(curl -fsS -X POST "$API/deals/$deal_id/stage" "${auth[@]}" \
  -H 'Content-Type: application/json' -d '{"stage":"running"}')
[ "$(echo "$running" | json "['closed_at']")" = "$closed_at" ] \
  || fail "starting the work moved the close date"
[ "$(echo "$running" | json "['is_active']")" = "True" ] \
  || fail "a running engagement must stay on the board"

still_competing=$(curl -fsS "$API/deals/?status=open" "${auth[@]}" | json "['total']")
[ "$still_competing" = "1" ] || fail "expected 1 deal still competing, got $still_competing"
on_my_plate=$(curl -fsS "$API/deals/?status=active" "${auth[@]}" | json "['total']")
[ "$on_my_plate" = "2" ] || fail "expected 2 deals on the plate, got $on_my_plate"

step "a task records who and what it is about"
task_id=$(curl -fsS -X POST "$API/tasks/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d "{\"title\":\"Call CI Smoke back\",\"due_date\":\"2020-01-02T22:59:00Z\",
       \"contact_id\":\"$contact_id\",\"deal_id\":\"$deal_id\"}" \
  | json "['id']")
[ -n "$task_id" ] || fail "task was not created"
task=$(curl -fsS "$API/tasks/$task_id" "${auth[@]}")
# The linked names come back denormalised, so a list row needs no extra request.
[ "$(echo "$task" | json "['contact_name']")" = "CI Smoke" ] \
  || fail "task did not read back its contact name"
[ "$(echo "$task" | json "['deal_title']")" = "CI Smoke deal" ] \
  || fail "task did not read back its deal title"
# "What do I owe this person?" — the question tasks-on-projects could not answer.
owed=$(curl -fsS "$API/tasks/?contact_id=$contact_id" "${auth[@]}" | json "['total']")
[ "$owed" = "1" ] || fail "expected 1 task for the contact, got $owed"

step "archiving the contact keeps it on the task, and hides it from the list"
code=$(curl -s -o /dev/null -w '%{http_code}' -X DELETE "$API/contacts/$contact_id" "${auth[@]}")
[ "$code" = "409" ] || fail "deleting a contact that was never archived should be 409, got $code"
curl -fsS -o /dev/null -X POST "$API/contacts/$contact_id/archive" "${auth[@]}"
listed=$(curl -fsS "$API/contacts/?search=CI%20Smoke" "${auth[@]}" | json "['total']")
[ "$listed" = "0" ] || fail "the archived contact should have left the list, got $listed"
kept=$(curl -fsS "$API/tasks/$task_id" "${auth[@]}")
[ "$(echo "$kept" | json "['contact_id']")" = "$contact_id" ] \
  || fail "the task should still name the archived contact"
curl -fsS -o /dev/null -X POST "$API/contacts/$contact_id/restore" "${auth[@]}"
listed=$(curl -fsS "$API/contacts/?search=CI%20Smoke" "${auth[@]}" | json "['total']")
[ "$listed" = "1" ] || fail "the restored contact should be back in the list, got $listed"

step "deleting the contact keeps the task, unattached"
# SET NULL: work the operator committed to must not vanish with the record.
erase "contacts/$contact_id"
orphan=$(curl -fsS "$API/tasks/$task_id" "${auth[@]}")
[ "$(echo "$orphan" | json "['contact_id']")" = "None" ] \
  || fail "the task should have been detached from the deleted contact"
[ "$(echo "$orphan" | json "['title']")" = "Call CI Smoke back" ] \
  || fail "the task itself should have survived the contact delete"

step "a document round-trips through S3, filed against its deal"
printf 'tinyCRM integration test\n' > /tmp/ci-smoke.txt
document=$(curl -fsS -X POST "$API/documents/" "${auth[@]}" \
  -F "title=CI Smoke" -F "tags=[]" -F "deal_ids=[\"$deal_id\"]" \
  -F "organization_ids=[\"$org_id\"]" -F "file=@/tmp/ci-smoke.txt")
document_id=$(echo "$document" | json "['id']")
[ -n "$document_id" ] || fail "document was not created"
# Attached as it arrives, not in a second step.
[ "$(echo "$document" | json "['deal_ids']")" = "['$deal_id']" ] \
  || fail "document was not filed against the deal"
curl -fsS "$API/documents/$document_id/content" "${auth[@]}" -o /tmp/ci-smoke-download.txt
diff -q /tmp/ci-smoke.txt /tmp/ci-smoke-download.txt > /dev/null \
  || fail "downloaded document differs from what was uploaded"
# "Everything filed against this record" — impossible before documents could
# attach to anything but a project.
on_deal=$(curl -fsS "$API/documents/?deal_id=$deal_id" "${auth[@]}" | json "['total']")
[ "$on_deal" = "1" ] || fail "expected 1 document on the deal, got $on_deal"

step "an uploaded PDF gets a preview in the built image"
# pymupdf renders it in a child process: read-only root, empty environment.
pdf_document=$(curl -fsS -X POST "$API/documents/" "${auth[@]}" \
  -F "title=CI Smoke PDF" -F "tags=[]" \
  -F "file=@/tmp/ci-smoke-letter.pdf;type=application/pdf")
pdf_document_id=$(echo "$pdf_document" | json "['id']")
[ -n "$pdf_document_id" ] || fail "PDF document was not created"
[ "$(echo "$pdf_document" | json "['has_preview']")" = "True" ] \
  || fail "the uploaded PDF has no preview"
erase "documents/$pdf_document_id"

step "an interaction attaches to a deal, and a bad link is refused"
interaction_id=$(curl -fsS -X POST "$API/interactions/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d "{\"subject\":\"CI Smoke call\",\"occurred_at\":\"2026-01-01T10:00:00Z\",\"deal_ids\":[\"$deal_id\"]}" \
  | json "['id']")
[ -n "$interaction_id" ] || fail "interaction was not created"
about_deal=$(curl -fsS "$API/interactions/?deal_id=$deal_id" "${auth[@]}" | json "['total']")
[ "$about_deal" = "1" ] || fail "expected 1 interaction about the deal, got $about_deal"
# A link id that does not exist is a 404, not a silently dropped attachment.
missing='00000000-0000-0000-0000-000000000001'
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API/interactions/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d "{\"subject\":\"X\",\"occurred_at\":\"2026-01-01T10:00:00Z\",\"deal_ids\":[\"$missing\"]}")
[ "$code" = "404" ] || fail "an unknown deal link should be 404, got $code"

step "deleting the deal drops the links, not the document"
erase "deals/$deal_id"
after=$(curl -fsS "$API/documents/$document_id" "${auth[@]}")
[ "$(echo "$after" | json "['deal_ids']")" = "[]" ] \
  || fail "the document should have been detached from the deleted deal"
[ "$(echo "$after" | json "['title']")" = "CI Smoke" ] \
  || fail "the document itself should have survived the deal delete"

step "a watch sweeps on a cadence and a find becomes a deal"
watch_id=$(curl -fsS -X POST "$API/watches/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"name":"CI Smoke portal","url":"https://ci.example/tenders","kind":"tender_portal","recurrence_rule":"weekly"}' \
  | json "['id']")
[ -n "$watch_id" ] || fail "watch was not created"
# A source nobody has swept yet is due immediately.
due=$(curl -fsS "$API/watches/?due=true" "${auth[@]}" | json "['total']")
[ "$due" = "1" ] || fail "expected 1 source due, got $due"

swept=$(curl -fsS -X POST "$API/watches/$watch_id/check" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"outcome":"found","note":"CI Smoke tender","create_deal":{"title":"CI Smoke find"}}')
found_deal_id=$(echo "$swept" | json "['check']['created_deal_id']")
[ "$found_deal_id" != "None" ] || fail "the find should have created a deal"
# Logging the sweep advances the cadence in the same call, so it is no longer due.
[ "$(echo "$swept" | json "['watch']['last_checked_at']")" != "None" ] \
  || fail "the sweep was not stamped on the watch"
still_due=$(curl -fsS "$API/watches/?due=true" "${auth[@]}" | json "['total']")
[ "$still_due" = "0" ] || fail "expected the swept source to leave the due list, got $still_due"

step "deleting the deal keeps the record of finding it"
erase "deals/$found_deal_id"
history=$(curl -fsS "$API/watches/$watch_id/checks" "${auth[@]}")
[ "$(echo "$history" | json "['total']")" = "1" ] || fail "the sweep log should have survived"
[ "$(echo "$history" | json "['items'][0]['created_deal_id']")" = "None" ] \
  || fail "the deleted deal should have been unlinked from the sweep"
[ "$(echo "$history" | json "['items'][0]['note']")" = "CI Smoke tender" ] \
  || fail "the note of the find should have survived"

step "a captured link becomes a contact, a lead and a logged message"
capture_id=$(curl -fsS -X POST "$API/captures/" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"raw":"CI Smoke Person https://www.linkedin.com/in/ci-smoke-person"}' \
  | json "['id']")
[ -n "$capture_id" ] || fail "capture was not created"
# The name and the link are pulled out of the one line that was typed.
captured=$(curl -fsS "$API/captures/$capture_id" "${auth[@]}")
[ "$(echo "$captured" | json "['name']")" = "CI Smoke Person" ] \
  || fail "the name was not parsed out of the captured line"
[ "$(echo "$captured" | json "['url']")" = "https://www.linkedin.com/in/ci-smoke-person" ] \
  || fail "the link was not parsed out of the captured line"

worked=$(curl -fsS -X POST "$API/captures/$capture_id/convert" "${auth[@]}" \
  -H 'Content-Type: application/json' \
  -d '{"contact":{"name":"CI Smoke Person"},"deal":{"title":"CI Smoke outreach"},"interaction":{"kind":"email","subject":"Wrote to CI Smoke Person"}}')
capture_contact_id=$(echo "$worked" | json "['contact']['id']")
capture_deal_id=$(echo "$worked" | json "['deal']['id']")
[ "$(echo "$worked" | json "['contact']['lifecycle_status']")" = "lead" ] \
  || fail "the converted contact should be a lead"
[ "$(echo "$worked" | json "['deal']['stage']")" = "lead" ] \
  || fail "the deal should open at stage lead"
[ "$(echo "$worked" | json "['deal']['contact_id']")" = "$capture_contact_id" ] \
  || fail "the lead should be filed against the person it came from"
[ "$(echo "$worked" | json "['interaction']['done']")" = "True" ] \
  || fail "an outreach logged now should already be marked as happened"

# Converting twice would open a second deal on the same person — the quiet
# duplicate that only surfaces when you write to them again.
dup=$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$API/captures/$capture_id/convert" \
  "${auth[@]}" -H 'Content-Type: application/json' -d '{"contact":{"name":"Duplicate"}}')
[ "$dup" = "409" ] || fail "expected 409 when converting twice, got $dup"

waiting=$(curl -fsS "$API/captures/count" "${auth[@]}" | json "['new']")
[ "$waiting" = "0" ] || fail "expected the worked capture to leave the inbox, got $waiting"

step "the morning briefing renders from the same image the API runs"
# No endpoint to drive: the worker sends it, and this script renders the Slack
# message by hand against the database. --dry-run proves the whole path inside the built image —
# script imports app, reaches Postgres, resolves the timezone (tzdata has to
# be in the image) and renders — without needing a Slack webhook.
briefing=$($COMPOSE exec -T backend python scripts/send_briefing.py --dry-run)
echo "$briefing" | grep -q '\*Overdue\*' \
  || fail "the briefing did not report the overdue task section"
echo "$briefing" | grep -q 'Call CI Smoke back' \
  || fail "the overdue task is missing from the briefing"
echo "$briefing" | grep -q "$EMAIL" || fail "the briefing does not name its recipient"

step "cleanup"
erase "captures/$capture_id"
erase "deals/$capture_deal_id"
erase "contacts/$capture_contact_id"
erase "documents/$document_id"
erase "interactions/$interaction_id"
# Takes its sweep log with it (CASCADE).
erase "watches/$watch_id"
erase "tasks/$task_id"
# The linked deal is already gone — deleted to prove the document survives it.
erase "deals/$open_ended_id"
# The contact is already gone — it was deleted to prove the task survives it.
erase "organizations/$org_id"

printf '\nAll integration checks passed for %s (commit %s)\n' "$IMAGE_TAG" "$backend_version"
