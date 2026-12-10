# Security Audit: Post-Deployment Findings

**Phase:** Running in production (runtime exposure, operations, monitoring, upkeep)
**Codebase:** ProductionRAG hybrid retrieval (CLI + FastAPI server + React UI)
**Audit date:** 2026-12-09 · **Method:** static code review, no exploit was run
**Related:** [audit-pre-deployment.md](audit-pre-deployment.md) · [audit-during-deployment.md](audit-during-deployment.md)

These risks appear, or keep going, once the service is live and handling real users and documents. Finding IDs match across all three files. New IDs here start with `P`.

---

## Summary

| ID | Severity | Finding | Confidence |
|----|----------|---------|------------|
| M5 | High (once shared) | One global conversation: no per-user isolation | Confirmed |
| M6 | Medium | No rate limit; each question costs more with reranking on | Confirmed |
| M1 | Medium | Prompt injection through uploaded documents (continuing) | Confirmed |
| M4 | Medium | Ongoing flow of document data to Google | Confirmed |
| P1 | Medium | No audit log: who uploaded, deleted or changed settings is not recorded | Confirmed |
| P2 | Medium | New CVEs in dependencies after release | Expected over time |
| L5 | Low | Plain-text questions, answers and removed documents kept on disk with no retention limit | Confirmed |
| L4 | Low | Same-name uploads overwrite silently; no versions | Confirmed |
| P3 | Low | Settings changes (model instructions) take effect immediately, with no review or history | Confirmed |
| P4 | Low | No health or security monitoring, alerts or incident runbook | Confirmed |
| P5 | Low | API key isn't rotated and its use isn't tracked | Configuration risk |

---

## High (once more than one person uses it)

### M5. Shared conversation, no user isolation
- **Where:** [server/kb.py:119-120](server/kb.py#L119-L120). A single `ConversationMemory` and `exchanges` list serves every client.
- **Impact:**
  - **Confidentiality:** User B sees User A's questions and answers via `GET /api/conversation`.
  - **Integrity:** User A's turns go into User B's prompts, so injected content spreads to other users.
  - Any user can wipe the history for everyone (`/api/conversation/reset`).
- **Fix:** key memory and exchanges by the logged-in user's ID (from SSO), with sessions stored server-side.
- **Until fixed:** single user only.

---

## Medium

### M6. Cost abuse and no rate limit
- **Where:**
  - `/api/ask` has no limit.
  - With reranking on, each question re-embeds up to `top_k_hybrid` passages (max 100) ([core/reranker.py:31](core/reranker.py#L31)).
  - Reindexing re-embeds the whole corpus.
- **Impact:** any user, or an attacker via H1/H2, can drain the Gemini budget or hit quota limits that take the service down for everyone.
- **Fix:**
  - Limit requests per user and per IP, at the proxy or with `slowapi`.
  - Allow one reindex per N minutes.
  - Cache passage embeddings instead of re-embedding them for each rerank.
  - Set a hard budget cap in Google Cloud.

### M1 (continuing). Prompt injection through documents
- **Pre-deployment:** removing images closes the exfiltration channel (see the pre-deployment file).
- **What remains:** in production, any uploaded document can still steer answers. It can cause false statements, hidden instructions, or "ignore previous instructions" behaviour.
- **Controls:**
  - Limit uploads to trusted roles.
  - Record who uploaded each document (P1).
  - Show the source document next to cited passages (the UI already does this).
  - Review new uploads regularly; consider a scan for injection patterns.

### M4 (continuing). Data sent to a third party
- Every question sends up to `top_k_final` passages, plus conversation history, to Gemini.
- **Controls:**
  - Keep a record of allowed data classes.
  - Check the Google Cloud data-processing terms once a year.
  - Remove documents that later turn out to hold restricted data, then purge `.cache/` and `.kb/removed/` (see L5).

### P1. No audit trail
- **Where:** nothing records uploads, deletions, reindexes or settings changes ([server/app.py](server/app.py)).
- **Impact:** after an incident you can't tell who poisoned a document or changed the model instructions.
- **Fix:**
  - Write an append-only structured log with time, user, action, target, and the hash of the old and new value.
  - Ship it to central logging.

### P2. New dependency vulnerabilities
- Even with a clean audit at release, new CVEs will appear in pypdf, Starlette/FastAPI, python-multipart, faiss, google-genai, react-markdown and others.
- **Fix:**
  - Run `pip-audit` and `npm audit` weekly on a schedule, with Dependabot or Renovate opening PRs.
  - Set a patch target, e.g. Critical/High within 7 days.
  - Rebuild and redeploy from the lock; never patch production by hand.

---

## Low

### L5. Data kept on disk without limits
- **Where:**
  - `.cache/` (diskcache SQLite): questions and full answers, kept until they expire.
  - `.kb/removed/`: every deleted document, kept forever ([server/kb.py:389](server/kb.py#L389)).
  - `.index/`: passage text in plain form.
- **Fix:**
  - Encrypt the volume.
  - Set a retention limit on `.kb/removed/` (e.g. 30 days), and offer a "delete permanently" option.
  - Include these folders in data-subject or deletion requests.

### L4. Silent overwrites
- **Where:** [server/kb.py:361-364](server/kb.py#L361-L364). An upload with an existing name replaces the file and its index entries.
- **Impact:** someone can quietly swap in a document with altered content under a trusted name.
- **Fix:** reject the duplicate or ask for confirmation, keep earlier versions, and log the replacement (P1).

### P3. Model-instruction changes have no history
- **Where:** `PUT /api/settings` overwrites `system_prompt` immediately ([server/kb.py:558](server/kb.py#L558)).
- **Fix:**
  - Limit it to an admin role.
  - Keep a history of settings versions.
  - Record the change in P1.

### P4. No monitoring
- **Missing:** health checks, error-rate and latency metrics, and alerts for:
  - Gemini 401/402/429 errors (key revoked, credits used up, abuse),
  - spikes in uploads or reindexing,
  - disk growth in `.cache/` and `.kb/`.
- **Fix:** add a `/healthz` endpoint and export metrics, with alerts for those cases. Write a short incident runbook (revoke the key, take the service offline, restore the index from a trusted rebuild).

### P5. API key lifecycle
- **Fix:**
  - Rotate the Gemini key on a schedule and whenever someone with access leaves.
  - Watch per-key usage in Google Cloud.
  - If you see unexpected usage, treat it as a leaked key: revoke it, rotate it, and review logs.

---

## Operations checklist (recurring)

**Ongoing**
- [ ] Per-user sessions and SSO identity in place before a second user is added (M5)
- [ ] Rate limits and a Google Cloud budget cap active; alerts on 429 and 402 (M6, P4)
- [ ] Upload rights limited to trusted roles; uploads and settings changes logged (M1, P1, P3)

**Weekly**
- [ ] `pip-audit` and `npm audit` run; dependency PRs triaged within the patch target (P2)

**Monthly**
- [ ] Review the upload log and newly added documents for injected content (M1)
- [ ] Purge `.kb/removed/` and old cache entries beyond retention (L5)

**Quarterly**
- [ ] Rotate the API key; review per-key usage (P5)
- [ ] Re-confirm data-processing terms and the allowed data classes (M4)
- [ ] Re-run this audit after any major feature change
