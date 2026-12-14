import Foundation
import GRDB

extension AppDatabase {
    /// Schema history. Migrations are append-only and never edited once they
    /// have shipped to a device — add a new one instead.
    ///
    /// The schema mirrors the types in `LiftingCoachModel` (and therefore
    /// `notes/Workout App/Concepts.md`). Two shape notes:
    ///
    /// - The `[[Exercise]]` superset nesting in `Workout`/`PlannedWorkout` is
    ///   flattened here into `group_index` (which superset group) plus
    ///   `position` (order within the group). Rebuilding the nested arrays is
    ///   the store's job, not the schema's.
    /// - Weights are stored as a value plus a unit symbol rather than
    ///   normalizing to kilograms, so a set logged in pounds reads back in
    ///   pounds without a lossy round trip.
    static var migrator: DatabaseMigrator {
        var migrator = DatabaseMigrator()

        #if DEBUG
        // Recreate the database from scratch if the actual on-disk schema ever
        // stops matching what a fresh run of these migrations would produce.
        //
        // The device this ever runs on is a dev phone whose data is expendable
        // by the owner's own call, so an erase here costs scratch data rather
        // than someone's training history. That's what makes editing a
        // migration in place merely rude instead of destructive.
        //
        // Still prefer appending a migration to editing one: an erase throws
        // away whatever you were mid-way through testing, and this flag stops
        // being a safety net the day phase 2 puts this app on a phone that
        // matters. Treat "additive by default" as the habit, not the rule.
        migrator.eraseDatabaseOnSchemaChange = true
        #endif

        migrator.registerMigration("v1_core") { db in
            try db.create(table: "exercise") { t in
                t.primaryKey("id", .integer)
                t.column("name", .text).notNull()
                t.column("muscleGroup", .text).notNull()
            }

            try db.create(table: "user") { t in
                t.primaryKey("id", .text)
                t.column("name", .text).notNull()
                t.column("email", .text).notNull()
            }

            try db.create(table: "bodyWeight") { t in
                t.autoIncrementedPrimaryKey("rowid")
                t.column("userId", .text).notNull()
                    .references("user", onDelete: .cascade)
                // Start of day.
                t.column("day", .datetime).notNull()
                t.column("value", .double).notNull()
                t.column("unit", .text).notNull()
                t.uniqueKey(["userId", "day"])
            }

            // Achieved maxes are events — append-only history, never upserted;
            // the newest by date is what an `.achieved` reference resolves to.
            try db.create(table: "achievedMax") { t in
                t.autoIncrementedPrimaryKey("rowid")
                t.column("userId", .text).notNull()
                    .references("user", onDelete: .cascade)
                t.column("exerciseId", .integer).notNull()
                    .references("exercise", onDelete: .cascade)
                t.column("value", .double).notNull()
                t.column("unit", .text).notNull()
                t.column("date", .datetime).notNull()
                t.column("notes", .text)
            }
            try db.create(index: "achievedMax_on_user_exercise", on: "achievedMax", columns: ["userId", "exerciseId"])

            // Goal maxes are settings — one per lift, replaced when a new goal
            // is set deliberately.
            try db.create(table: "goalMax") { t in
                t.autoIncrementedPrimaryKey("rowid")
                t.column("userId", .text).notNull()
                    .references("user", onDelete: .cascade)
                t.column("exerciseId", .integer).notNull()
                    .references("exercise", onDelete: .cascade)
                t.column("value", .double).notNull()
                t.column("unit", .text).notNull()
                t.column("dateSet", .datetime)
                t.uniqueKey(["userId", "exerciseId"])
            }

            try db.create(table: "block") { t in
                t.primaryKey("id", .text)
                t.column("userId", .text).notNull()
                    .references("user", onDelete: .cascade)
                t.column("startDate", .datetime)
                // Planned end only — never treat this as "the block is over".
                t.column("endDate", .datetime)
                t.column("notes", .text)
                t.column("journal", .text)
            }
            try db.create(index: "block_on_userId_startDate", on: "block", columns: ["userId", "startDate"])

            try db.create(table: "blockDefaultRest") { t in
                t.autoIncrementedPrimaryKey("rowid")
                t.column("blockId", .text).notNull()
                    .references("block", onDelete: .cascade)
                t.column("setType", .text).notNull()
                t.column("seconds", .integer).notNull()
                t.uniqueKey(["blockId", "setType"])
            }

            try db.create(table: "plannedWorkout") { t in
                t.primaryKey("id", .text)
                t.column("blockId", .text).notNull()
                    .references("block", onDelete: .cascade)
                // Start of day.
                t.column("date", .datetime)
                t.column("notes", .text)
            }
            try db.create(index: "plannedWorkout_on_blockId_date", on: "plannedWorkout", columns: ["blockId", "date"])

            try db.create(table: "plannedExercise") { t in
                t.primaryKey("id", .text)
                t.column("plannedWorkoutId", .text).notNull()
                    .references("plannedWorkout", onDelete: .cascade)
                t.column("exerciseId", .integer).notNull()
                    .references("exercise")
                t.column("groupIndex", .integer).notNull()
                t.column("position", .integer).notNull()
                // the exercise-level effort target ("5x2 @ RPE 7" is one
                // instruction); sets override via their own effortRPE
                t.column("effortRPE", .double)
                t.column("notes", .text)
            }

            try db.create(table: "plannedSet") { t in
                t.primaryKey("id", .text)
                t.column("plannedExerciseId", .text).notNull()
                    .references("plannedExercise", onDelete: .cascade)
                t.column("position", .integer).notNull()
                t.column("reps", .integer)
                t.column("setType", .text)
                // LoadPrescription, flattened: kind is absolute | percentOf.
                // maxRef (achieved | goal | theoretical) applies to percentOf.
                t.column("loadKind", .text)
                t.column("loadValue", .double)
                t.column("loadUnit", .text)
                t.column("loadMaxRef", .text)
                // per-set effort override; nil defers to the exercise's target
                t.column("effortRPE", .double)
                t.column("restTime", .integer)
                t.column("notes", .text)
            }

            try db.create(table: "workout") { t in
                t.primaryKey("id", .text)
                t.column("blockId", .text)
                    .references("block", onDelete: .setNull)
                // Start of day, for calendar lookups.
                t.column("day", .datetime)
                t.column("startTime", .datetime)
                t.column("endTime", .datetime)
                t.column("notes", .text)
                t.column("usernotes", .text)
            }
            try db.create(index: "workout_on_day", on: "workout", columns: ["day"])

            try db.create(table: "workoutExercise") { t in
                t.primaryKey("id", .text)
                t.column("workoutId", .text).notNull()
                    .references("workout", onDelete: .cascade)
                t.column("exerciseId", .integer).notNull()
                    .references("exercise")
                t.column("groupIndex", .integer).notNull()
                t.column("position", .integer).notNull()
                t.column("notes", .text)
                t.column("usernotes", .text)
            }

            try db.create(table: "workoutSet") { t in
                t.primaryKey("id", .text)
                t.column("workoutExerciseId", .text).notNull()
                    .references("workoutExercise", onDelete: .cascade)
                t.column("position", .integer).notNull()
                t.column("reps", .integer)
                t.column("weightValue", .double)
                t.column("weightUnit", .text)
                t.column("complete", .boolean)
                t.column("setType", .text)
                t.column("timeComplete", .datetime)
                t.column("restTime", .integer)
                t.column("rpe", .double)
                t.column("notes", .text)
                t.column("usernotes", .text)
                // The prescription this set was performed against, stored as a
                // JSON snapshot rather than a foreign key into `plannedSet`.
                //
                // `Concepts.md` embeds `plannedFrom` by value, and that turns out
                // to be the right call for storage too: logged history stays
                // self-contained, so editing or deleting a plan cannot reach into
                // what was actually lifted. That's Design.md's safety requirement
                // enforced by shape instead of by a delete rule — and it's also
                // what lets a workout be logged from a plan that was never saved.
                //
                // Tradeoff: prescribed values aren't directly queryable. Fine for
                // phase 1, where adherence is computed per workout in memory;
                // revisit if plan-wide analytics need to filter on them in SQL.
                t.column("plannedFrom", .jsonText)
            }
        }

        // Additive: the first migration since a real device started carrying
        // real data. Alters existing tables rather than editing v1_core, so a
        // phone that already has rows keeps them — see the note on
        // eraseDatabaseOnSchemaChange above for what editing v1 in place would
        // have done instead.
        //
        // Backs `Exercise`'s new catalog-metadata fields (see Exercise.swift
        // and Concepts.md's #Exercise section). Array-typed fields
        // (primaryMuscles, secondaryMuscles, instructions) are JSON-encoded
        // text, the same pattern `workoutSet.plannedFrom` already established,
        // rather than new child tables — this is read-mostly reference data,
        // not something queried by muscle group from SQL today.
        migrator.registerMigration("v2_exerciseCatalog") { db in
            try db.alter(table: "exercise") { t in
                t.add(column: "equipment", .text)
                t.add(column: "primaryMuscles", .jsonText)
                t.add(column: "secondaryMuscles", .jsonText)
                t.add(column: "instructions", .jsonText)
                t.add(column: "level", .text)
                t.add(column: "category", .text)
                t.add(column: "mechanic", .text)
                t.add(column: "force", .text)
                t.add(column: "sourceSlug", .text)
                // Held what a name matcher guessed an exercise probably was.
                // Dropped again in v8 — programs name their exercises by slug
                // outright, so there is nothing to guess.
                t.add(column: "matchedSlug", .text)
            }
            // Unique only where present — lets a re-import upsert a
            // catalog-sourced row by identity instead of duplicating it, while
            // manually-created exercises (sourceSlug nil) are unconstrained by
            // it. SQLite treats every NULL as distinct for uniqueness, so any
            // number of nil rows coexist fine.
            try db.create(
                index: "exercise_on_sourceSlug",
                on: "exercise",
                columns: ["sourceSlug"],
                unique: true
            )
        }

        // Additive, same reasoning as v2 above.
        //
        // Marks an exercise as naming a goal/muscle group rather than one
        // specific movement ("45 min LSS cardio," "pick a triceps exercise")
        // — see Exercise.isOpenChoice. Exists so AchievedMaxUpdate can refuse
        // to compare weights across what might be entirely different lifts.
        migrator.registerMigration("v3_openChoiceExercises") { db in
            try db.alter(table: "exercise") { t in
                t.add(column: "isOpenChoice", .boolean).notNull().defaults(to: false)
            }
        }

        // Additive, same reasoning as v2/v3 above — a real device now holds
        // real data.
        //
        // Backs PlannedWorkout.skippedAt (Concepts.md): a skip must survive as
        // a persisted, visible status, not a client-side dismiss.
        migrator.registerMigration("v4_skippedWorkouts") { db in
            try db.alter(table: "plannedWorkout") { t in
                t.add(column: "skippedAt", .datetime)
            }
        }

        // Additive, same reasoning as v2-v4 above.
        //
        // Backs PlannedExercise.variant / WorkoutExercise.variant: how a lift
        // is being done today, in the program's own words ("heavy, paused",
        // "Spoto press"). Needed once the program resolves onto canonical
        // catalog entries — Monday's heavy paused bench and its back-off sets
        // are the same catalog lift and correctly share a max, but they're two
        // different instructions, and without this a day prescribing both
        // renders as one exercise listed twice.
        //
        // A plain column on each side rather than on `exercise`: this is
        // prescription, not catalog identity. Two different variants of the
        // same lift must keep resolving to the same exercise row.
        migrator.registerMigration("v5_exerciseVariant") { db in
            try db.alter(table: "plannedExercise") { t in
                t.add(column: "variant", .text)
            }
            try db.alter(table: "workoutExercise") { t in
                t.add(column: "variant", .text)
            }
        }

        // Additive, same reasoning as v2-v5 above.
        //
        // Backs WorkoutSet.restOverride: rest the lifter tuned for one set,
        // which outranks the prescription in WorkoutSession.restTarget.
        //
        // A new column rather than reusing `restTime`, which sits right beside
        // it and holds the *measured* rest that used to be derived from
        // completion timestamps. Real rows on the phone still carry those
        // values; writing chosen durations into the same column would make the
        // two indistinguishable after the fact.
        migrator.registerMigration("v6_setRestOverride") { db in
            try db.alter(table: "workoutSet") { t in
                t.add(column: "restOverride", .integer)
            }
        }

        // Additive, same reasoning as v2-v6 above.
        //
        // Backs Exercise.suggestions: the movements a program floated for an
        // open slot ("overhead extension," "pushdown"), which used to be prose
        // buried in the exercise's own name.
        migrator.registerMigration("v7_exerciseSuggestions") { db in
            try db.alter(table: "exercise") { t in
                t.add(column: "suggestions", .jsonText)
            }
        }

        // The one non-additive migration, and deliberately so.
        //
        // `matchedSlug` held what the deleted name matcher guessed an exercise
        // probably was. Nothing reads or writes it. Leaving a dead column in
        // place would leave the idea in place too — the next person to see it
        // has to work out that it means nothing, and might reasonably start
        // filling it in again.
        migrator.registerMigration("v8_dropMatchedSlug") { db in
            try db.alter(table: "exercise") { t in
                t.drop(column: "matchedSlug")
            }
        }

        // Additive, same reasoning as v2-v7 above.
        //
        // Backs User.preferredUnit: the unit weights are read and entered in.
        // A display preference, so nothing already stored changes — every
        // logged set keeps the unit it was entered in, and the app converts on
        // the way to the screen.
        //
        // Defaults to lb rather than to the device locale. This is the owner's
        // own training log and it's written in pounds; a locale lookup would be
        // guessing at something already known.
        migrator.registerMigration("v9_userPreferredUnit") { db in
            try db.alter(table: "user") { t in
                t.add(column: "preferredUnit", .text).notNull().defaults(to: "lb")
            }
        }

        // Additive, same reasoning as v2-v7 above.
        //
        // Backs User.exerciseUnits: a sticky per-lift reading preference, so a
        // rack of kg dumbbells stays kg for that exercise instead of being
        // re-set every session.
        //
        // Its own table rather than a column on `exercise`, because it is a
        // property of the *lifter*, not of the catalog entry. The catalog is
        // shared, vendored reference data whose rows are identity claims
        // (`sourceSlug`); writing a personal preference into one would make a
        // re-import either clobber it or have to preserve it. Shaped exactly
        // like `goalMax` — the other per-user, per-exercise setting.
        migrator.registerMigration("v10_exerciseUnitPreference") { db in
            try db.create(table: "exerciseUnitPreference") { t in
                t.autoIncrementedPrimaryKey("rowid")
                t.column("userId", .text).notNull()
                    .references("user", onDelete: .cascade)
                t.column("exerciseId", .integer).notNull()
                    .references("exercise", onDelete: .cascade)
                t.column("unit", .text).notNull()
                t.uniqueKey(["userId", "exerciseId"])
            }
        }

        // Additive, same reasoning as v2-v7 above.
        //
        // Backs WorkoutSet.unit — the most specific level of the unit chain,
        // for the one set done on the kg rack.
        //
        // A column of its own rather than reading the unit off the stored
        // weight: an empty set has no weight and still needs to know what unit
        // it is being entered in. And this is a display preference, so it must
        // not be confused with `weightUnit` beside it, which records what the
        // weight actually was.
        migrator.registerMigration("v11_setUnitOverride") { db in
            try db.alter(table: "workoutSet") { t in
                t.add(column: "unit", .text)
            }
        }

        // Additive.
        //
        // A **derived** summary of the log: how many completed workouts contain
        // each lift, when it was last done, and the heaviest working set on
        // record. Read by the exercise picker, which sorts ~870 catalog entries
        // by how much the lifter actually uses them.
        //
        // Derived, and that word is doing work. This is not a counter that
        // write paths increment — that shape has to be decremented correctly by
        // finishing a workout (which deletes incomplete sets), discarding one,
        // deleting a set, editing history and importing, and missing exactly
        // one of those makes it lie forever with nothing able to notice.
        // `ExerciseStatsStore.rebuild` recomputes every row from the log in a
        // single statement, so the table can be stale but can never disagree:
        // dropping it and rebuilding is always a valid repair.
        //
        // Why a table at all, when the equivalent live query measures 2.9 ms
        // over five years of real history (840 workouts, 16k sets)? Not
        // latency. It's that the log is about to get a CSV import of someone's
        // whole training career in one transaction, and that the roadmap's
        // fatigue and theoretical-max models are more aggregates wanting a
        // home. One rebuilt table is where those go; a dozen ad-hoc read-time
        // queries is the thing that gets rewritten later.
        migrator.registerMigration("v12_exerciseStats") { db in
            try db.create(table: "exerciseStats") { t in
                t.autoIncrementedPrimaryKey("rowid")
                t.column("userId", .text).notNull()
                    .references("user", onDelete: .cascade)
                t.column("exerciseId", .integer).notNull()
                    .references("exercise", onDelete: .cascade)
                // Completed workouts containing this lift — not sets, and not
                // sessions abandoned mid-way.
                t.column("sessionCount", .integer).notNull()
                t.column("setCount", .integer).notNull()
                t.column("lastPerformed", .datetime)
                // Heaviest logged *working* set. Split value/unit, the same way
                // every other weight is stored: normalizing to kilograms would
                // round a number the lifter typed.
                t.column("heaviestValue", .double)
                t.column("heaviestUnit", .text)
                t.uniqueKey(["userId", "exerciseId"])
            }
        }

        // Additive, and it settles an open question rather than working around
        // one.
        //
        // `Concepts.md` has carried "does `WorkoutSet` need non-strength
        // fields?" as undecided since the model was written, on the reasoning
        // that phase 1 is scoped to the owner's own barbell training. Importing
        // five years of that training is what forces the answer: 75 of the
        // logged sets are a walk, a bike, a swim, a plank — real sessions with
        // no reps and no weight, and the only alternatives were to drop them or
        // to bury "12 min · 2.4 mi" in a notes string nothing can read back.
        //
        // Duration needs no unit column: seconds is the only sane storage and
        // there is nothing to disambiguate. Distance carries its symbol beside
        // it, exactly as weight does — a distance logged in miles reads back in
        // miles rather than as a converted decimal nobody entered.
        //
        // `workout.source` is provenance. `nil` is "logged in this app";
        // anything else names the translation that produced the row. It's what
        // makes an import re-runnable — a reload replaces `WHERE source = ?`
        // instead of doubling the log — and what lets history admit a session
        // came from somewhere else instead of quietly claiming it.
        migrator.registerMigration("v13_setDurationDistance") { db in
            try db.alter(table: "workoutSet") { t in
                t.add(column: "durationSeconds", .double)
                t.add(column: "distanceValue", .double)
                t.add(column: "distanceUnit", .text)
            }
            try db.alter(table: "workout") { t in
                t.add(column: "source", .text)
            }
            // Achieved maxes get the same tag, and need it more. They are
            // append-only events, so a second run of an import would announce
            // the same five years of records a second time with nothing able to
            // tell the copies apart. Tagged, a reload deletes exactly what it
            // wrote. Nothing in the app reads this column — it exists so an
            // import can undo itself.
            try db.alter(table: "achievedMax") { t in
                t.add(column: "source", .text)
            }
        }

        // **There are two `v14` migrations, and that is deliberate.** They were
        // authored concurrently on separate branches — this one on the phase 1
        // planner work, `v14_cognitoSub` below on phase 2 — and by the time
        // they met, each had already been applied to a real database. Renaming
        // either to `v15_` was considered and rejected twice over:
        //
        // - The renamed one reads as unapplied on any device that already ran
        //   it, so GRDB re-runs the body and the `ALTER TABLE` fails on a
        //   duplicate column. A wipe avoids that, and both phones are
        //   expendable — but nothing *enforces* the wipe, and installing a
        //   TestFlight build onto a phone that wasn't wiped is the ordinary
        //   path rather than an unlucky one.
        // - Guarding the `ALTER` fixes that and makes it worse. The device ends
        //   up carrying *both* identifiers in `grdb_migrations`, the retired one
        //   is absent from the server's `KNOWN_MIGRATIONS`, and every snapshot
        //   it uploads comes back `newer_than_server`. Phase 2.3's query tools
        //   consult exactly that flag and decline to answer — so the coach would
        //   quietly and permanently refuse to discuss that lifter's training,
        //   correctly, for a reason nobody would trace to a migration name.
        //
        // GRDB keys on the whole identifier string, so the two never collide.
        // What is load-bearing is the **order** below: `schema.py`'s
        // `KNOWN_MIGRATIONS` mirrors this file's registration order to work out
        // what "the last applied migration" means, and `tests/test_schema.py`
        // parses this file and fails when the two disagree. Keep
        // `v14_plannedSetCount` first — it shipped first, in TestFlight build
        // 72 — and add new migrations as `v15_` onward.

        // A planned set row prescribes N identical sets — the "4" in "4x5 @
        // 225", which is how a program is actually written. Before this the
        // planner made you author each of the four separately.
        //
        // Additive, with a default, so every existing row keeps meaning exactly
        // what it meant: one set. **Nothing collapses existing rows**, and that
        // is deliberate — four consecutive identical rows *look* like a 4x5,
        // but merging them would be the app deciding what the author meant, and
        // it would take four set ids down to one (Core Tenets §1). Programs
        // already on the phone stay written a row at a time; `setGroups` has
        // always rendered them as "4x5" anyway.
        //
        // Named `setCount` rather than `count`: `count` is a SQL function, and
        // a column sharing its name is a bare-word ambiguity waiting for the
        // first hand-written query.
        migrator.registerMigration("v14_plannedSetCount") { db in
            try db.alter(table: "plannedSet") { t in
                t.add(column: "setCount", .integer).notNull().defaults(to: 1)
            }
        }

        // Additive, same reasoning as v2-v7 above.
        //
        // Phase 2's Cognito replaces the *identity*, not the storage: this
        // database stays the system of record and gains a note saying which
        // account it belongs to. That note is what lets the app answer "whose
        // log is this?" offline — before any network call, and after the token
        // has expired.
        //
        // Nullable, and null is the honest answer for every row that exists
        // today: `localUser()` has been making a placeholder lifter since phase
        // 1, and one that has never signed in is bound to nobody. Unique
        // because it is an identity claim, exactly like `exercise.sourceSlug`
        // — two lifters on one device cannot both be the same account. SQLite
        // lets a unique index hold any number of NULLs, which is the behaviour
        // wanted: unbound is not a claim.
        //
        // Deliberately *not* a column on the `User` domain struct, and
        // deliberately absent from `UserStore`'s `UserRow`. The binding is a
        // property of this database's relationship to an account, not of the
        // lifter — and keeping it out of the row that `save(_:)` writes means
        // saving a user can never clear it. `UserStoreTests` pins that.
        migrator.registerMigration("v14_cognitoSub") { db in
            try db.alter(table: "user") { t in
                t.add(column: "cognitoSub", .text)
            }
            try db.create(
                index: "user_on_cognitoSub",
                on: "user",
                columns: ["cognitoSub"],
                unique: true
            )
        }

        // Additive. Backs `User.exerciseTracking`: whether the lifter logs an
        // exercise as weight × reps or as time and distance, where that
        // differs from the catalog's own default (`Exercise.defaultTracking`).
        //
        // Shaped exactly like `exerciseUnitPreference`, and its own table for
        // the same reason: it is a property of the lifter, not of the shared
        // catalog row, so a catalog re-import can neither clobber it nor have
        // to remember to preserve it.
        migrator.registerMigration("v15_exerciseTrackingPreference") { db in
            try db.create(table: "exerciseTrackingPreference") { t in
                t.autoIncrementedPrimaryKey("rowid")
                t.column("userId", .text).notNull()
                    .references("user", onDelete: .cascade)
                t.column("exerciseId", .integer).notNull()
                    .references("exercise", onDelete: .cascade)
                t.column("tracking", .text).notNull()
                t.uniqueKey(["userId", "exerciseId"])
            }
        }

        // Additive. The coach conversation (INFRA-SPEC §13), kept **on the
        // phone** — which makes it part of the snapshot, so it is backed up
        // and restored with the training log rather than living on a server.
        //
        // `status` is what makes a message impossible to lose: a lifter's
        // message is written `pending` before it is sent and only becomes
        // `sent` once its reply is stored beside it, so anything the app was
        // killed in the middle of is still `pending` on the next launch and is
        // sent again — with the same id, which the server answers at most once.
        migrator.registerMigration("v16_coachMessage") { db in
            try db.create(table: "coachMessage") { t in
                t.primaryKey("id", .text)
                t.column("role", .text).notNull()
                t.column("text", .text).notNull()
                t.column("createdAt", .datetime).notNull()
                t.column("status", .text).notNull()
                t.column("failure", .text)
                // A reply names the message it answers.
                t.column("inReplyTo", .text)
            }
            try db.create(index: "coachMessage_on_createdAt", on: "coachMessage", columns: ["createdAt"])
        }

        // Additive. Conversations and the lifter profile (INFRA-SPEC §13.6–7).
        //
        // Messages from before conversations existed are gathered into one so
        // nothing disappears from the Coach tab. `subject` is the optional
        // block or workout a conversation is about — empty until 2.3 gives it
        // a use, so that "ask about this workout" needs no schema change then.
        //
        // `coachMemory` is what the coach knows about the lifter. It is the
        // coach's only write path anywhere, and nothing that resolves a
        // prescription or reads the log reads this table.
        migrator.registerMigration("v17_coachConversationsAndMemory") { db in
            try db.create(table: "coachConversation") { t in
                t.primaryKey("id", .text)
                t.column("title", .text).notNull()
                t.column("createdAt", .datetime).notNull()
                t.column("updatedAt", .datetime).notNull()
                t.column("subject", .text)
            }
            try db.alter(table: "coachMessage") { t in
                t.add(column: "conversationId", .text)
                    .references("coachConversation", onDelete: .cascade)
                // On a reply: the profile changes it made, as JSON, so the
                // transcript can say what the coach noted.
                t.add(column: "memoryChanges", .text)
            }
            if let first = try Row.fetchOne(db, sql: "SELECT MIN(createdAt) AS a, MAX(createdAt) AS b FROM coachMessage"),
               let start = first["a"] as Date?, let end = first["b"] as Date? {
                let id = UUID().uuidString
                try db.execute(
                    sql: "INSERT INTO coachConversation (id, title, createdAt, updatedAt) VALUES (?, ?, ?, ?)",
                    arguments: [id, "Earlier conversation", start, end]
                )
                try db.execute(sql: "UPDATE coachMessage SET conversationId = ?", arguments: [id])
            }
            try db.create(index: "coachMessage_on_conversation", on: "coachMessage", columns: ["conversationId"])

            try db.create(table: "coachMemory") { t in
                t.primaryKey("id", .text)
                t.column("category", .text).notNull()
                t.column("text", .text).notNull()
                t.column("source", .text).notNull()
                t.column("updatedAt", .datetime).notNull()
            }
        }

        // A block the coach proposed, carried on the reply that proposed it
        // (Roadmap 2.3). The program is JSON in `ProgramLoader`'s language;
        // the lifter's decision is two columns beside it, so accepting or
        // dismissing never rewrites the program. Additive.
        migrator.registerMigration("v18_coachProposal") { db in
            try db.alter(table: "coachMessage") { t in
                t.add(column: "proposal", .text)
                t.add(column: "proposalState", .text)
                t.add(column: "proposalBlockId", .text)
            }
        }

        return migrator
    }
}
