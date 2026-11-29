# Browser ownership and login assistance

`BrowserWorker` starts one synchronous Playwright driver on its owning thread
when a driven browser is first needed. Native manual login does not start it.
Each `BrowserSession` uses Camoufox's persistent context with the resolved
profile/site directory and an exclusive OS lease on that directory. Disjoint
sites may coexist in one worker; browser operations reject other threads before
touching Playwright. Closing a worker releases all sessions even if one fails.

Manual login uses the installed standalone Camoufox binary. It opens the site's
login URL directly, without a driver connection or generated launch identity.
The person completes login privately and closes the browser window. AUDRE then
reopens the same storage through synchronous Camoufox headlessly and verifies a
positive authenticated marker. The profile lease spans the native browser,
verification and subsequent worker operations. Browser output and private page
artifacts are not captured in diagnostics. Failed verification retains storage.

Interactive run assistance uses that same manual flow: close the current
context without releasing its lease, wait for native login to finish, then resume
headlessly in the same Python process after verification. Temporary plan state
remains in memory. Unattended work makes at most one configured credential
attempt before deferring; it never opens a visible browser or prompts.

Human pacing uses Camoufox mouse humanization, variable action/review delays,
periodic breaks, variable wheel increments, and optional per-character typing.
Successful navigation includes a 2–5 second page-review pause. Browser actions
use 0.6–1.8 second intervals, with a 10–30 second break every 50 actions.
The selected release exposes mouse humanization but no equivalent typing/scroll
policy, so those two operations are implemented in the facade. Fast mode removes
intentional pauses and mouse humanization while retaining Playwright readiness
and explicitly required recovery waits. Every pacing wait checks cancellation
and logs its reason/duration without input values. Timing defaults require live
calibration; they do not promise that sites will avoid challenges.

Collection workers use the shared per-site policy described in
[configuration.md](configuration.md). A 429 takes the affected context offline
and blocks new requests, including background tabs and polling. Service workers
are disabled in driven contexts so they cannot bypass request interception.
Cooldown permits no diagnostic probes. After the wait, one owning worker resumes
the interrupted read; background tabs remain gated during recovery. The active
page may make its normal subrequests. Already transmitted requests cannot be
recalled.

Navigation recovery retains the same URL. A throttled expansion restarts its
read-only discussion from a verified document boundary; completed discussions
and the Reddit comment queue/cursor remain available. Captures from interrupted
loads are discarded before replay. Both required passes and their checkpoints
still publish atomically. Cooldown events expose timing, escalation, parsed retry
headers and rolling counts observed by the current worker, without source bodies
or query strings. Those counters do not include traffic from earlier processes
or other applications.

Driven verification and collection use `[browser].identity_mode = "host"` from
`audre.toml`, the default and only supported identity mode. Python's
`platform.system()` maps Linux, Darwin, and Windows to Camoufox's `linux`,
`macos`, and `windows` identities. Other host operating systems are rejected.
Camoufox automatically selects canvas/WebGL masking for the matching OS and
rendering hardware; configuration warnings remain visible if masking is needed.
Normal host networking is used with no proxy. Network launch configuration is
owned by the browser layer, outside plans and site modules.

All automated browser tests must run headlessly. An autouse guard rejects both
driven and native visible launches. Native tests run the real binary against a
local cookie fixture with headless screenshot-and-exit flags, then verify the
saved session through Playwright. These cover the default login command, both
site markers, unverified exits, storage ownership, session reuse and interactive
run handoff. Fixtures do not establish live website compatibility; see
[checkpoint A](developer-checkpoint-a.md) for the separate developer evidence.

Run `python -m pytest -q` in the editable project environment for the implemented suite. Browser tests require installed
Camoufox assets but no graphical display. The selected versions are Camoufox
Python 0.5.9, browser 158.0.1-beta.41 and Playwright 1.62.0. Install managed assets
with `python -m camoufox fetch`. On Linux this release also needs
`~/.camoufox` to exist. Browser downloads remain in Camoufox-managed locations.
