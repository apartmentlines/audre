# Developer checkpoint A: live login and authorized test targets

Phases 01–13 are implemented and checkpoint 14 is complete. The login implementation passed
all 104 tests with headless browser launches, plus type, lint and formatting
checks. Both development browser profiles were cleared before the final fresh
test. The developer then completed both logins successfully using the native login
commands. Each command recorded `login_verified` after its reset, and an
independent headless reopen of each actual saved profile also authenticated
successfully. Both sessions are now saved and verified.

The verified login commands, available when a new login is needed, are:

```text
.venv/bin/audre login default facebook --config-dir .audre-dev/config
.venv/bin/audre login default reddit --config-dir .audre-dev/config
```

Complete login and any challenges privately in the opened Camoufox window,
then close that window normally. Browser exit is the completion signal; no
terminal confirmation is needed. AUDRE verifies the saved session headlessly
and prints `Login verified and saved, including headless restart.` on success.
These commands only log in and do not execute plans or collect source content.
Both developer login actions are complete; no further login is currently needed.

The private `.audre-dev/` configuration, data, state and cache directories are
ignored by Git and separate from the normal installation. Browser storage is
under `.audre-dev/state/browsers/default/<site>`. Manual login does not submit
environment/file credentials. The optional `--env-file` selects known values for
diagnostic redaction; automatic run recovery retains its separate single
credential attempt as specified. No configured plans or targets are needed for
manual login.

Manual login uses standalone Camoufox and verifies the saved profile through
normal headless Camoufox defaults. Both sites passed fresh login and independent
headless restart checks. Facebook's authentication selector recognizes the
visible account control and its nested profile label. The Canvas/WebGL warning
can occur during successful verification; browser defaults remain intact.

Tests cover positive account markers, conservative rejection, profile ownership,
native browser exit followed by headless verification, saved-session persistence
and active-worker assistance. All automated browser launches are headless and
use local fixtures; visible login remains a manual developer test.

Final fresh-login verification passed for both sites. The audit records
`verification_method=final_fresh_login_headless_restart` for the independent
checks. No passwords were submitted or target content collected during them.

The developer supplied and explicitly authorized a small diagnostic read of:

- https://www.reddit.com/r/PropertyManagement/
- https://www.facebook.com/groups/9111508275567242

One headless page read per target passed using its saved session. Both pages
retained the expected target location and positive authenticated marker, with
no visible password form or unavailable-content message. Reddit exposed three
visible `shreddit-post` elements with identity, author, creation timestamp,
permalink, title, comment-count and subreddit attributes; three time elements
were also visible. Facebook exposed one feed and three article elements. Its
initial page did not expose matching post-permalink links or time elements to
the bounded structural check; extraction implementation must resolve those
details rather than infer them from access success.

The audit contains `target_access_verified` for each site, including the target
URL and structural counts. No post text, author values, cookies, screenshots or
other private page content were retained. No posts or comments were opened,
no pagination was performed, and no collection plan ran. Both required sessions
and target-access checks passed; all developer tasks for step 14 are complete.
