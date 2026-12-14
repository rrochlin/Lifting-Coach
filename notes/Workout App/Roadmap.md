# Roadmap

## Phase 1 — Local-first Tracker
Goal: verify the core premise — a device-local workout tracking app — before investing in server/AI functionality.

- Scaffold the mobile UI, starting with [[Workout Tracker]] since it's fundamentally a device-local feature and can be built independent of the backend
- Local application layer backed by SQLite (see [[Backend/Overview]]'s Local App Backend section) — the core tracking loop should not depend on the server
- Workouts are programmed statically (manually authored/entered plans) — no AI-generated plans, no live adjustment yet
- Build clear stubs in the app for where backend communication will eventually land (auth, sync, AI chat) — inject and accept input at those seams now, even though nothing is wired up behind them yet
- AWS work in phase 1 is bare-bones scaffolding only where actually needed to support the above — not the full buildout in [[Backend/Overview]]

**Explicitly deferred, not phase 1:**
- [[Coach Conversation]] and any AI-assisted plan generation/adjustment
- The web-UI question for [[Workout Planner]] (and the S3/CloudFront decision it drives — see [[Backend/Overview]] Open Questions)
- Full Cognito/DynamoDB/Bedrock/websocket buildout
- **Spreadsheet/xlsx import as an app feature.** The owner's program got in by being hand-translated once into the app's own language (`Resources/Block1.json`); `ProgramLoader` just loads that file and does no interpreting. There is deliberately no parser and no name matching — see Concepts.md's "Programs name exercises, they don't describe them." If real program import ever becomes a feature, it's that same documented JSON schema, or the phase 2 AI coach interviewing the lifter.

## Phase 2 — Server + AI
Once phase 1 validates the tracker itself. Designed in [[Backend/Overview]]; the resource-level spec is `server/INFRA-SPEC.md`. Three sub-phases, in order:

**2.1 — Cloud data storage. Built and on TestFlight.** Sign-in, a per-user SQLite snapshot uploaded to S3, an index the server derives by opening the file, and in-app account deletion. The phone stays the system of record and remains the only writer; it uploads directly with Cognito identity-pool credentials scoped to its own prefix, so there is no API in front of the bucket. Backup and restore fall out of a versioned bucket rather than being built, and "one phone at a time" is S3 conditional writes rather than a device lease. What this buys is the thing 2.3 needs: a Lambda that can run SQL over five years of training history.

- **Sign-in is required, and it is Sign in with Apple — natively, and nothing else** (owner's call, 2026-10-02; INFRA-SPEC §3.5). Apple's own button and the system sheet with Face ID, never a browser. No email or password sign-in: on an iPhone-only app everyone has an Apple ID, and offering both made two accounts out of one person. It replaced a Cognito Hosted UI that read as leaving the app, and it's also what lets account deletion revoke the app's Apple grant, which Apple requires.
- **Signing in is the front door, but never a gate on logging.** Required once on a fresh install; after that, a lapsed session (30 days) asks again and never blocks — a basement gym with no signal still logs the set.
- **Deleting an account deletes it** — every snapshot version, the index, the Cognito user, and the Apple grant — after a fresh Apple confirmation. The phone's own log stays.
- Still to do for 2.1: retire the Hosted UI resources (§3.5 step B); App Privacy questionnaire and privacy policy URL in App Store Connect before external testers.

**2.2 — AI coach chat. Designed (INFRA-SPEC §13), not built.** Send and receive, not live chat (owner's call, 2026-10-13): the phone invokes a coach Lambda directly, the Lambda calls **Claude Sonnet 4.6 on Amazon Bedrock** — the best model this account can call today (newer Claude models are not enabled; Opus 4.5 needs a Marketplace subscription; measured), and the reply arrives whole behind a visible waiting state. **No message is ever dropped**: the phone writes each message before sending it, the server is idempotent on the message id, and anything still pending is re-sent. The conversation lives on the phone, so it's in the snapshot and backed up with everything else. Its own **Coach tab**, behind a one-time consent screen — Apple's guideline 5.1.2(i) requires explicit permission before personal data goes to a third-party AI. No API Gateway or WebSocket; the coach has no access to the log until 2.3.

**2.3 — Agentic coach. Built (0.8.0, 2026-12-14).** Named query tools over the snapshot — the log, and the plan (blocks, which weeks were trained, every prescription at the weight it resolves to) — and plan authoring that emits a **draft** program in `Block1.json`'s language. The lifter reviews it under the reply and accepts; `ProgramLoader` then creates a new block on the device. Completed blocks are never touched, and the coach never writes the lifter's database — see [[Core Tenets]] §1 and §8, which this mechanism is what makes structural.

How a draft is written, as built: the coach doesn't type a program (a 12-week block is ~100 KB; a reply is 8,000 tokens). It names a source block, a range of its weeks, and an ordered list of edits — scale a lift's loads, set a prescription, swap, add or remove an exercise or a day, insert or remove a week — and the server applies them to the snapshot's copy and writes the program. The summary the lifter reads is computed from that program, not written by the model. The draft travels with the reply and is stored on the phone, beside the message (owner's call, 2026-12-14) — no draft table. The user story it was built for: *"I dropped off my block in week 6; take it from where I left off, adjusted to where I am now, as a new block."*

Also in phase 2, and not optional: the privacy manifest changes the moment a training log leaves the phone (done in 2.1 — the encryption declaration, it turned out, does not: TLS is exempt), and an account needs an in-app deletion path (done, with Apple token revocation).

**Still open:** the web-UI question for [[Workout Planner]] and the S3/CloudFront decision it drives. The Lambda language (Python) and the DynamoDB key-type question are settled — see [[Backend/Overview]].
