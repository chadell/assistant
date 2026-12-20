# Potential features

Not planned or promised, just worth considering.

## Glean integration (work)

Use Glean as one source for TODOs from Slack, Gmail, calendar and meetings, instead of building an integration for each.

**How it could work:** Sync asks Glean what I committed to, or was asked to do, since the last sync. Each answer becomes a suggested TODO with a link to its source.

**Try first:** ask this in Glean, and only build the integration if the list is good.

> List everything I committed to or was asked to do in the last 7 days, across Slack, email, and meetings. For each one, give the task, who asked, any deadline, and a link to the source.

**To find out**

- Access: can the Glean admin issue a user-scoped Client API token with the CHAT and SEARCH scopes, or allow OAuth sign-in? See [Glean's authentication docs](https://developers.glean.com/api-info/client/authentication/overview).
- Company policy: may work messages be copied to this machine and sent to Claude?
- Overlap: would it replace the Zoom integration at work?

**Design notes**

- Glean gives an AI answer, not a complete export, so its finds should go to a Suggestions list to accept or dismiss, not straight into the TODOs.
- The same TODO can come back worded differently, or from two sources. Match on the source link first, then on similar wording.
