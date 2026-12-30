# Strength training through Training Hub

Ask the coach to call `garmin_get_workout_step_schema` with
`{"sport":"strength_training"}`. Its two examples are usable `workout_spec`
objects. The [full-body fixture](../tests/fixtures/strength_full_body.json)
includes a mobility warm-up, two circuits, different bench loads, single-arm
notes, a timed plank, recovery and cooldown. Garmin calls the glute bridge in
that example **Hip Raise**.

## Find the exercise

Example arguments for `garmin_search_strength_exercises` follow. All filters
are optional. The name filter accepts part of a name or ID. Other filters
match keys, ignoring case, spaces, hyphens and underscores. Muscle matches
primary or secondary muscles. Pass `next_start` as `start` until it is null.
The default page size is 10 and the maximum is 50.

```json
{"name":"bench press","category":"BENCH_PRESS","equipment":"dumbbell","muscle_group":"triceps","start":0,"limit":5}
```

Copy both `category` and `exercise` from the same result. For example, the
ID `PLANK` occurs in three categories. Exact friendly names remain supported.
Category labels such as `Bench Press` have no exercise ID. Choose a specific
variant such as `DUMBBELL_BENCH_PRESS` in `BENCH_PRESS`.
An empty equipment list does not establish that an exercise uses bodyweight.

The pinned [garminconnect catalog](https://github.com/cyberjunky/python-garminconnect/blob/master/garminconnect/exercises.py)
in 0.3.22 was generated on 2026-11-25. Its [generator](https://github.com/cyberjunky/python-garminconnect/blob/master/scripts/generate_exercises.py)
uses Garmin's public translations, Connect's `Exercises.json` and
`exerciseToEquipments.json`, and upstream upload/readback checks. Search
includes 1,830 named pairs and excludes 38 generic rows. A particular Connect
selector or device can show a smaller subset. Search runs locally. To refresh,
review the upstream catalog, update the dependency pin and lockfile, review
the expected count in the catalog test and rerun the suite. Do not run upstream
bulk upload verification against a personal account.

## Create, schedule and edit

Pass these arguments to `garmin_create_workout_template`. Use a new UUID per
operation and retain it for retries. To create and schedule in one operation,
use `garmin_create_and_schedule_workout` with an additional `date_ymd` in
YYYY-MM-DD format. To schedule an existing template, use `garmin_schedule_workout`.

```json
{
  "request_id": "ccaeec14-8a87-4157-ba93-e42e0a5d93ba",
  "workout_spec": {
    "sport": "strength_training",
    "name": "Bench and plank",
    "duration_seconds": 720,
    "steps": [
      {"kind":"warmup","seconds":180,"description":"Gentle mobility"},
      {"repetitions":2,"steps":[
        {"kind":"exercise","category":"BENCH_PRESS","exercise":"DUMBBELL_BENCH_PRESS",
         "reps":10,"weight":{"mode":"manual","value":20,"unit":"lb"},
         "description":"20 lb per hand. Controlled descent."},
        {"kind":"rest","seconds":60},
        {"category":"PLANK","exercise":"PLANK","seconds":30,"weight":{"mode":"bodyweight"}},
        {"kind":"rest","seconds":60}
      ]},
      {"kind":"cooldown","seconds":120}
    ]
  }
}
```

Read `garmin_get_workout_template` with `{"workout_id":42}` using the returned
ID. Inspect `workoutSegments[].workoutSteps` and repeat children. Garmin's
`exerciseName` maps to `exercise` and `stepOrder` to `step_order`. To update
**every use** of the example template, `garmin_edit_workout_template` takes
the following arguments, assuming the bench step has order 3.

```json
{
  "workout_id":42,
  "request_id":"9060ce03-fc72-408e-9657-ba6f6738b4f4",
  "workout_spec":{"duration_seconds":720,"step_edits":[
    {"step_order":3,"reps":8,"weight":{"mode":"manual","value":10,"unit":"kg"},
     "description":"10 kg per hand."}
  ]}
}
```

For **one tracked date**, use `garmin_edit_scheduled_workout` with the
following preview. Only after confirmation repeat with `apply_to` set to
`confirmed_date_copy`, keeping all other arguments identical.

```json
{
  "schedule_id":73,
  "date_ymd":"2027-01-13",
  "apply_to":"preview",
  "request_id":"7ad30b30-268c-480c-87db-70654e49a822",
  "workout_spec":{"duration_seconds":720,"step_edits":[{"step_order":3,"reps":8}]}
}
```

An edit inside a repeat changes every round. For unequal sets use separate
steps. Replace the sequence with `steps` or patch by `step_edits`. A repeat
contains one or more executable steps. `skip_last_rest` requires a final
rest or recovery. Use `segment_order` to select a strength leg in multisport.

- Choose one ending per step. Use positive `reps`, `seconds`, `calories`,
  `heart_rate_bpm` or `lap_button:true`. Heart rate uses
  [condition 6, heart.rate](https://github.com/Taxuspt/garmin_mcp#raw-upload_workout-end-conditions).
  Direction and zone thresholds are unspecified. Device support needs testing.
  Rest and recovery take no exercise, load or reps. Use `other` for untargeted
  work. The `exercise` kind maps to Garmin's interval step.
- Supply `duration_seconds` as an estimate for mixed endings, including when
  editing their duration or reps. Fully timed workouts derive the total.
- Manual loads use native kilogram `weightValue` and `weightUnit`. Twenty lb
  becomes 9.0718474 kg. `weight_kg` remains available. No automatic doubling,
  halving or bar adjustment occurs. Garmin supplies one number without a
  reliable per-hand, per-side or total flag. Specify those conventions and
  unilateral rep counting in `description`. State whether a barbell includes the bar.
- For percentage loads select a set, linked max from `garmin_list_strength_benchmarks`.
  For example, use `{"category":"SQUAT","exercise":"BARBELL_BACK_SQUAT","reps":5,"benchmark_load":{"benchmark_key":"BARBELL_BACK_SQUAT","percentage":75}}`.
  Percentages must be above zero and at most 200. Account-wide changes require
  the separate benchmark write grant.
- `{"mode":"verbal","text":"Light band"}` and `{"mode":"bodyweight"}` under
  `weight` add a marked line to the native step description. No numeric load
  is invented. A dedicated Connect verbal-weight selector field is unverified.
  Set `weight` to null in a patch to remove the load. Omitting it preserves it.

## Compare three records

1. `garmin_get_strength_prescription` with `{"workout_id":42}` returns the
   first recorded version under `result`. Pass `version` for later revisions
   through `latest_version`. Follow `source_workout_id` and `source_version`
   for a date copy. Check `operation` and `verified`. A first observed edit
   of an older template cannot recover its original prescription.
2. `garmin_get_workout_template` returns Garmin's current library record.
   It can change after a workout. A difference alone cannot identify the editor
   or establish the exact plan on the watch at execution time.
3. `garmin_get_activity_details` with `{"activity_id":1}` returns fresh
   [completed sets and workout links](../tests/fixtures/strength_activity_output.json).
   That file is the complete synthetic MCP structured output. Check
   `associated_workout_id` and `linked_workouts`. Never align by position
   alone. `workout_step_index` is a raw provider value and may be absent.
   Keep substitutions, extra sets and omissions uncertain when links are missing.

`set_index` follows provider order including rest rows. Check `start_time`
and `message_index` where present. Each exercise candidate retains its native
pair, catalog label if known and reported probability. Confidence alone cannot
establish a user correction. Connect edits are visible when its endpoint returns
them. No FIT reconstruction, coaching decisions or planned-value substitution
occurs. `exercise_sets_available` distinguishes an absent set response from an
empty list. [Recorded sets](https://github.com/ndeloof/go-garmin/blob/main/pkg/garmin/activity_details.go)
use grams, with `weight_kg` derived directly. Negative unset weights become null.
Zero stays zero. `bodyweight` and `user_corrected` require explicit provider
flags. Rest duration is on the recovery row.

## Storage and verification

The existing single-athlete calendar SQLite journal gains an additive table
when calendar writes are enabled. It holds versioned, unencrypted strength
prescriptions including notes, native loads and repeat structure. Copies link
to their source. Records persist after template deletion and in volume backups.
The journal stores neither completed sets nor full Garmin account documents.
Protect the journal like the other personal data on that volume.

Training Hub checks the strength fields on readback before scheduling a new
template. If that read times out, retry the same request with identical arguments
and the original UUID. Training Hub rechecks the saved workout without uploading
it again. If scheduling itself times out, check the calendar before taking further
action. Training Hub cannot safely repeat a scheduling call with an unknown outcome.
An unverified record describes intent only. After a mismatch, inspect
the returned workout ID before doing anything else. A template can exist even
if scheduling stopped. Avoid duplicate uploads with fresh request IDs.

The following **opt-in live write** uses an isolated, preauthenticated local
token directory. It creates one uniquely named unscheduled template, reads it,
compares the exercise fields, and deletes only the matching returned ID and
unique name. If the upload response is lost or identity cannot be checked,
inspect the library manually. No automatic deletion by name occurs.

```sh
GARMIN_TOKENSTORE="/absolute/path/to/isolated/garmin-session" \
TRAINING_HUB_LIVE_STRENGTH=create-read-delete-temporary \
.venv/bin/python -m pytest -q tests/integration/test_strength_live.py
```

Release through the existing image and Swarm workflow with the persistent
journal mounted. Refresh Training Hub Production's tools in ChatGPT and check
for the three new read tools and nested fields on the four write tools.
Reconnect if discovery stays stale. Calendar write permission is still required.
No additional OAuth scope is needed. A real watch recording and a subsequent
Connect correction remain separate acceptance checks.
