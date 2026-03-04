# Slack Team Invites — Attempted Implementation (Feb 24, 2026)

**Branch:** `feat/slack-team-invites`
**Status:** Did not work as expected — reverted / not merged to main
**Commits:** `67f661d`, `16fc8ae`

---

## Goal

When `setup_integrations` runs (creating Slack channel, Nextcloud folder, Google Drive doc), automatically invite the signed-in user and any team members assigned in the WHO section to the Slack channel.

## Approach

### 1. Frontend: Collect team member IDs from WHO section

Both `/projects/[id]/page.tsx` and `/projects/[id]/canvas/page.tsx` were updated to extract team member IDs from the WHO section fields when calling `setup_integrations`:

```typescript
const teamMemberIds: string[] = []
const whoFields = effectiveFields?.WHO?.projectTeam?.fields
if (whoFields) {
  for (const field of whoFields) {
    if (field.type === 'team-select' && field.value && typeof field.value === 'object') {
      const member = field.value as { id?: string }
      if (member.id) {
        teamMemberIds.push(member.id)
      }
    }
  }
}
```

These IDs were sent in the POST body as `team_member_ids`.

### 2. API Route: Resolve IDs to emails

`/api/projects/[id]/route.ts` was updated to:
- Look up `tf_users` by the submitted `team_member_ids` to resolve their emails
- Fall back to resolving user email from `tf_users` by `user_id` if `user_email` was missing
- Pass the resolved `teamEmails` array to `triggerProjectSetup()`

```typescript
let teamEmails: string[] = []
if (Array.isArray(body.team_member_ids) && body.team_member_ids.length > 0) {
  const { data: teamUsers } = await supabase
    .from('tf_users')
    .select('email')
    .in('id', body.team_member_ids)
  teamEmails = (teamUsers || []).map((u: { email: string }) => u.email)
}
```

### 3. n8n Client: Pass team_emails to webhook

`app/src/lib/n8n/client.ts` was updated:
- Added `team_emails: string[]` to `ProjectSetupPayload`
- `triggerProjectSetup()` accepts `teamEmails` param, deduplicates with `userEmail`, and sends as `team_emails`

```typescript
const allEmails = [...new Set([userEmail, ...teamEmails])]
const payload = { case_id, user_email, team_emails: allEmails }
```

### 4. n8n Workflow: Loop invite by email

The n8n workflow spec was updated to:
- Accept `team_emails[]` in the webhook payload
- Loop over each email: `users.lookupByEmail` → `conversations.invite`
- Continue on fail (handles users not in Slack workspace)

## Why It Didn't Work

The implementation was technically complete on the app side, but the n8n workflow side wasn't updated to match — the webhook still expected the old payload format without `team_emails`. The Slack invite loop in n8n was specified but not built/tested.

Additionally, there were issues with:
- The `user_email` sometimes being empty when sent from the canvas page (fixed in `16fc8ae` by falling back to `user?.email`)
- Team member values in the WHO section fields potentially being `null` or not in the expected `{ id: string }` format when no one is assigned

## Files Changed

| File | Changes |
|------|---------|
| `app/src/app/api/projects/[id]/route.ts` | Resolve team_member_ids to emails, fallback email from user_id |
| `app/src/app/projects/[id]/page.tsx` | Extract team member IDs from WHO fields |
| `app/src/app/projects/[id]/canvas/page.tsx` | Same + use tfUser/user email fallback |
| `app/src/lib/n8n/client.ts` | Add team_emails to payload, deduplicate |
| `reference/n8n-workflows/lean-workflow-specs.md` | Updated spec with team_emails and invite loop |

## Future Reference

If revisiting Slack team invites:
1. The app-side code in these commits is a reasonable starting point
2. The n8n workflow needs a "Loop over team_emails" node after channel creation that calls `users.lookupByEmail` then `conversations.invite`
3. Consider doing invites as a separate webhook call instead of bundling with project setup, to avoid blocking the setup flow if Slack invite fails
4. Make sure WHO section fields are actually populated before extracting — they default to `null`
