# Legacy ingestion audit

The checks use the supplied `Данные_для_расписания — копия` files and isolated PostgreSQL databases created from the current application schema. The production database was not changed. The integration script `scripts/verify_ingestion.py` verifies that destination tables are populated; its `VERIFICATION PASSED` message is not proof of complete or correct matching.

## Source relationships

- `Vid_TipZan` → `Vid_AudType` → `Spr_Aud`; `Vid_Housing` → `Spr_Housing` → `Spr_Aud`; `Vid_Oborud` and `Spr_AudOb` provide room equipment.
- `Spr_Facult` → `Spr_Kaf` and `Spr_Spec`; `Spr_Spec`, `Spr_Grup`, and `Spr_Sp_Spec` provide cohorts and their plan links. `SpCode` is shared across multiple specialties and admission years.
- `Vid_Post`, `Vid_UchStep`, `Vid_UchZvan`, and `Spr_Prep` provide teacher records; `Spr_Prep_Kaf` supplies teacher–department links.
- The hours workbooks connect plan, admission year, subject, and department to a semester and its load requirements. `распреднагрузкаВСЕ` provides teacher assignments for the selected semester and activity type.

## Verified source limitations

- `Spr_Sp_Spec` contains 545 distinct `(SpCode, SpecCode, UchGod)` combinations. Thirty-eight rows refer to 22 specialty codes missing from `Spr_Spec`. Their faculties can be derived from the `Spr_Sp` sheet, so the processor creates clearly marked incomplete specialties. A later authoritative reference file updates those records in place.
- `Spr_AudOb` has 1,112 equipment rows; 948 refer to 186 rooms absent from the supplied 30-row `Spr_Aud`. These rows remain in `excel_processor_pending_room_equipment` and are retried when the missing room reference is uploaded. No fictitious rooms are created.
- Every room in the supplied `Spr_Aud` has a building and room-type code in the corresponding reference files. For future partial uploads, a room whose building or type is missing is reported and its existing mapping is preserved until those references arrive.
- `Spr_Aud` contains 28 rooms with voltage `220В` and two rooms with both 220 V and 380 V. Single voltages are saved as numeric volts when the existing value is importer-owned or unchanged. The present single-integer availability field cannot represent both voltages, so the two mixed values are reported and their original text remains in the source archive. Existing values, including zeroes from older imports, are preserved for review.
- Two `Spr_Kaf` rows (department codes 91 and 92) have blank faculty codes; one `Spr_Spec` row has a faculty reference absent from the supplied faculty file. The importer reports these rows and waits for authoritative faculty references rather than assigning a generic faculty. The four supplied hours books contain no rows for departments 91 or 92.
- Ten teacher name combinations in `Spr_Prep` correspond to more than one `PrepCode`. The same code also has conflicting post or academic-rank values in some rows; those conflicts are reported and the full source is retained.
- An isolated source-to-database comparison found all 1,560 distinct `Spr_Prep` teacher codes; among teachers represented by a single source row, all 3,108 nonblank name fields matched exactly after the importer's name cleanup. All 542 distinct teacher/department pairs in `Spr_Prep_Kaf` were present.
- When several existing teacher records share a full name, the importer does not pick one arbitrarily. A coded legacy teacher gets a separate stable record; an uncoded ambiguous row is held for review. Repeated imports use the stored legacy code.
- `subjects.name` and existing application views are limited to 50 characters. The separate `subjects.legacy_full_name` field preserves the full source name without changing the existing views. A comparison of 5,529 source subjects found no mismatches after applying the documented fallback for blank names; 2,308 normalized names exceed 50 characters.
- A source-to-database comparison of the supplied room attributes found all 388 representable cells with matching values. The two multi-voltage cells are the exceptions described above.
- The secondary `Spr_Sp` worksheet and source columns without a normalized destination are retained in the source archive. Archiving does not mean every field has been mapped into the scheduling schema.
- `____ВСЕ ЧАСЫ.xls` contains 16,383 data rows. Without the original database there is no evidence that this export includes all its source records.
- The root and `2026_02_27` copies of `Spr_Prep_Kaf.xlsx` are byte-identical. The two `распреднагрузкаВСЕ.xlsx` files have different bytes, but their 7,382 rows have identical values in the 24 named columns; the extra formatted column in the dated copy contains no values.
- `Spr_Grup.xls` and `Spr_Grup_не нужен.xls` differ in their workbook bytes but contain the same 1,206 rows and three cell values per row, including the header.
- A workbook named `РАСПРЕДНАГРУЗКА 21_22` is not present in the supplied folder. Its actual structure and contents cannot be verified from the available files.
- In the four supplied hours books, the numbers of rows and distinct `(GodBeg, SpCode, Semestr, DisCode, KafCode, DisNum)` keys are 16,383/4,683, 24,656/6,908, 25,267/7,322, and 20,344/5,871. The three hours fields agree across repeated keys inside each book. This observation does not prove that every future export follows the same rule.
- `DisNum` is not required by the short hours format. In the supplied 2025/26 hours workbook, 1,421 combinations of admission year, plan, semester, subject and department have multiple distinct `DisNum` values. An overlapping short-format row without that identifier cannot be safely matched to an identified discipline; it is reported for review rather than added to the identified rows.

## Original-source archive and recovery

Migrations `0004_archive_excel_source.sql` and `0006_archive_excel_bytes.sql` retain positional cells for every worksheet and the exact original bytes, deduplicated by SHA-256. The original workbook remains available even if its object-storage copy is unavailable. Previously processed objects still present in storage can be archived with:

```sh
python -m src.scripts.backfill_source_archive
```

Restore an exact archived file to a new path with:

```sh
python -m src.scripts.restore_source_archive <file_id> <new_path>
```

The restore command verifies the SHA-256 checksum and refuses to overwrite a file.

Previously superseded hours, plan, and workload uploads are replayed only when their invalidation reason is `Superseded by newer upload`. Original upload order, not invalidation time, determines precedence. Missing objects fall back to the exact-byte archive; unavailable sources are reported. An isolated test recovered all four hours books, including a simulated superseded 23/24 file, with 69,974 retained source rows across admission years 2021–2026.

If a required historical hours or reference source is unavailable from both storage and the archive, the processor holds hours and teacher-assignment updates instead of applying a partial sum. A missing teacher or semester-specific distribution source holds affected assignments. An isolated test made one historical source unavailable and verified that 4,274 requirements and 1,994 assignments retained their exact fingerprints.

Reference snapshots also use upload time and file ID for precedence. An isolated packaged-worker test processed an older faculty file after a newer one: the older file was archived and marked superseded, its pre-existing metadata survived, and the newer reference remained active.

When two recognized hours formats contain the same identified plan discipline, upload time and file ID determine which source wins across formats. Repeated periods in the winning source retain their maximum duration; older sources still supply non-overlapping historical rows.

If one workbook gives conflicting lecture, practical, or laboratory values for the same plan discipline, the affected semester's existing hours and teacher assignments are preserved and the conflict is reported. Several plans can contribute to the same requirement, so importing the remaining partial sum would risk overwriting a correct total. A consistent newer upload allows the semester to be retried.

The destination stores whole, nonnegative hours. Fractional, negative, non-numeric and non-finite source hours are reported and hold the affected semester rather than being silently truncated. The supplied four hours workbooks contain no fractional or negative values in the three core hours columns. An isolated worker test confirmed that a fractional value held the semester and preserved its 4,274 requirement values.

For each semester, diagnostics retain up to 20 source file IDs, worksheet row numbers, plan codes, subject codes and discipline numbers per hours issue type. The web view shows up to three examples per type; the counts cover all detected rows. The full uploaded workbook and positional cells remain in the archive for further inspection.

This recovery was exercised through the packaged worker and isolated PostgreSQL: an intentionally conflicting duplicate of a real source row produced `conflicting_hours_rows` and `hours_conflict`, with unchanged fingerprints for 4,274 requirements and 1,994 assignments. Uploading a consistent replacement cleared the conflict and resumed synchronization; the hours fingerprint remained unchanged because the replacement restored the original value.

## Group identity and safe updates

`Spr_Grup` contains 1,205 distinct `IdGrup` values. For 198 specialty/admission-year cohorts, more than one legacy ID exists. `excel_processor_legacy_student_groups` stores every ID and its current cohort link. The provided columns do not establish which individual group number belongs to each legacy ID. When multiple groups cannot be distinguished, the importer holds the affected load and assignments for review instead of merging separate timetables.

The same safeguard applies when the existing database contains multiple groups for one specialty and admission year, even if the uploaded legacy file has only one ID. Existing links are retained for review. A PostgreSQL transaction test inserted such a duplicate, confirmed the cohort was flagged, and rolled back the test data.

Distinct specialty codes with the same short name are marked ambiguous and are not selected by processing order. Some unmatched group names differ from catalog names only by letter case, but their program identity is not established by case alone; they remain in the review queue instead of being equated automatically.

`excel_processor_imported_load_state` records the last hours value written by the importer. A different value edited outside the importer, or an existing differing value of unknown origin, is preserved and reported as a conflict. Missing rows in an uploaded snapshot do not automatically delete existing requirements or assignments. Previously imported ambiguous or incorrect records are not deleted automatically because they may have manual edits or schedule dependencies.

`excel_processor_imported_room_availability_state` provides the same protection for room attributes and equipment counts. A PostgreSQL rollback test confirmed that a manual change is retained when a later source proposes a different value. Equipment conflicts remain in the existing review queue.

Contradictory counts for the same room and equipment type are held for review without changing the saved value; fractional, negative and non-numeric counts are also rejected. The supplied equipment file has no duplicate room/type pairs. A PostgreSQL rollback test confirmed that contradictory rows preserve the saved count.

## Review queue

`excel_processor_pending_assignments` retains unresolved distribution cases per semester, including source file ID, worksheet row, original values, and reason. Cases include unknown group or specialty, ambiguous groups, missing requirements, and source activity types that the current scheduling model does not map. They are not confirmed teacher assignments.

When a matched requirement already has a teacher absent from the matched source rows, that existing assignment is preserved and recorded as `additional_existing_assignment` for review. The record may be a valid manual or supplementary assignment; absence from an upload alone is not evidence that it should be deleted.

Nonzero unsupported components are recorded even when another component in the same row is supported. A partially matched set of supported activities also generates a review item for each missing activity. An unknown department is held for review instead of being assigned to a generic department; a later reference upload retries synchronization.

Export review data into a new directory with:

```sh
python -m src.scripts.export_reconciliation <new_directory>
```

The CSV files contain pending assignments, pending room equipment, legacy group mappings, and incomplete specialties. The destination must not already exist. Source payloads are included as JSON, and spreadsheet-formula prefixes in text cells are escaped.

## External identifiers and existing records

Legacy codes are tracked in `excel_processor_legacy_entities` rather than assumed to be application primary keys. Existing numeric-ID records from earlier imports are adopted only when their identifying fields agree; otherwise a new mapped record is created. This protects unrelated application records and their foreign-key relationships when a legacy code happens to equal an existing database ID. For example, a collision fixture preserved an existing faculty and department at database ID 1 while mapping legacy faculty code 1 to a separate Mechanical Faculty record.

## Packaged worker verification

The rebuilt processor image applied the migrations to the isolated end-to-end database and recovered an uploaded plan file without a Redis notification. The file completed with `needs_review`, and the same run retained 69,974 accumulated hours rows, 5,529 subject mappings, and 30 room mappings. A missing or unknown semester is also reported as requiring review instead of silently presenting skipped load synchronization as complete. The shared deployment has not been upgraded by these isolated tests.

The dated workload workbook was also uploaded through the packaged worker to an isolated 2023/24 semester. Its source bytes were archived under their own SHA-256, and the earlier 2025/26 semester retained the same 4,274 requirements, 20,375 total hours, and per-requirement fingerprint before and after the import. This is a preservation check, not evidence that the dated workbook itself describes 2023/24.

Two migration runners were started concurrently against an isolated application-schema database with a fresh migration tracking table. One applied all 13 migrations and the other skipped them after acquiring the same session lock; both exited successfully and the tracker contained 13 distinct entries. Compose configuration validation also passed.

## Final stopping-criteria audit (2026-10-28)

1. **Available formats:** all 20 supplied structure types were exercised, including XLS and XLSX, four historical hours books, reference files and both distribution copies. The registry also includes a generic hours format for which no distinct supplied workbook exists. Source-to-destination comparisons covered all 1,205 legacy group IDs, 5,529 subject codes, 1,560 teacher codes, 542 teacher/department pairs and 388 representable room cells. This establishes handling of available exports, not completeness of the original legacy database.
2. **History and manual changes:** repeat and different-semester imports preserved existing requirement and assignment fingerprints. Imported-value tracking now covers reference fields as well as hours and room availability. Migration `0015_imported_reference_field_state.sql` records reference provenance; conflicting existing values are preserved and counted in diagnostics with example record/field identifiers. Existing default reference records are preserved. The 135-test suite includes source-owned updates and external/unknown-origin edit preservation.
3. **Interactions and updates:** all available types were imported into isolated PostgreSQL, with missing-reference retry, reordered reference uploads, duplicate notifications, conflicting hours, unavailable historical sources and recovery exercised. Current-source unittest discovery passes all 135 tests. An independent hours comparison on a clean collision fixture matched all 4,003 expected requirements exactly. The existing end-to-end database has those 4,003 matching requirements plus 271 pre-existing requirements; their provenance is not established, so they remain preserved rather than deleted. Exact equality of that mixed database to the supplied exports is not claimed.
4. **Unresolved information:** original workbook bytes and positional worksheet values are retained. Pending assignment/equipment records, incomplete-specialty flags and synchronization diagnostics identify unresolved information. The 2025/26 distribution has 5,059 review cases (cases are not necessarily distinct rows). These include unsupported components, absent requirements/references and ambiguous cohorts. The source limitations listed above require authoritative reference files or human mappings; no full normalized migration is claimed.
5. **Isolation and deployment:** Docker builds successfully. Verification uses a separate processor container, Redis, MinIO and a dedicated PostgreSQL database; the shared PostgreSQL instance is reused without changing the production database. Shared service containers remain healthy. The modified processor has **not** been deployed to the shared running service.

Further normalization requires the missing room/specialty/faculty references, an authoritative mapping from legacy group IDs to individual destination groups, and decisions for unsupported workload components and conflicting existing values. Testing the specifically named `РАСПРЕДНАГРУЗКА 21_22` requires that missing workbook. These are data/mapping limitations, not permission to infer or discard records.

Final packaged replay: upload ID 52 completed with status `processed` using the final rebuilt image; the container health check passed. Startup successfully checked migrations through 0015. Synchronization retained 69,974 accumulated historical hours rows and reported the same 5,059 current-semester review cases. All shared service health checks remained healthy after this replay.

## New imported group defaults and laboratory subgroups (2026-10-28)

Newly created imported group-semester records start with 18 students, matching the existing scheduling threshold. New laboratory requirements at that count explicitly use `SEPARATE`, the scheduling API's supported two-subgroup strategy. Lecture and practical requirements remain `TOGETHER`. Saved `hours_assigned` is the budget for each subgroup: 10 laboratory hours produce five two-hour lessons for subgroup 1 and five for subgroup 2. Doubling the stored value would double each subgroup's budget again, so source hours are preserved.

The user selected **new defaults only**. Existing student counts and existing requirement split strategies remain unchanged on reimport. An existing requirement with a different strategy is reused instead of creating a competing duplicate; manual hours retain the existing imported-value protection. No backfill was run on existing groups.

Verification: all 138 processor tests passed, including new-group defaults, existing-count preservation, split laboratory creation, reimport idempotence and preservation of manual workload settings. A PostgreSQL fixture in the isolated verification database confirmed new count 18, `SEPARATE` with 10 hours, no duplicate requirements after a repeat import, and preservation of an edited count of 7; the transaction was rolled back. The running API's subgroup policy, hours calculator and lesson-unit builder confirmed five two-hour lessons for each subgroup, and that subgroup 1 completion does not consume subgroup 2's budget. No schedule was published by these checks.

Processor image: `xjensu/excel-processor:2026-10-28-subgroup-defaults`. Only the processor deployment is changed for this behavior; manual group-creation forms and other service implementations are outside this Excel-import change.


## Imported subgroup defaults restored after stack recreation

The recreated stack also ran the old `xjensu/excel-processor:2026-10-28-1` image. Consequently the fresh import created 9,955 group-semester records with 1 student and 514 laboratory requirements with `TOGETHER`, despite the corrected processor source already existing.

Restored and deployed `xjensu/excel-processor:2026-10-28-subgroup-defaults`. Added that image with `pull_policy: never` to both `deploy/excel-upload.local.compose.yml` and the active root `.excel-upload.compose.yml`; persisted EXCEL_IMAGE locally. Future imports therefore create new group-semester records with 18 students and LAB requirements with `SEPARATE`, while reimports preserve existing student counts and manual workload settings.

Corrected this fresh import's bad defaults in one transaction: 9,955 importer-created group-semester records from 1 to 18, and 514 importer-tracked laboratory requirements from `TOGETHER` to `SEPARATE`. Selection required importer provenance; laboratory correction additionally required hours to match the last imported value and no scheduled events. No non-default student counts were selected. This repairs the newly imported records affected by the deployment regression, rather than changing the policy for reimporting existing groups. Before-data backup and executed SQL: `/tmp/milk-subgroup-repair-20261028/before.sql` and `repair.sql` (local temporary artifacts).

Verification: all 138 processor tests passed in a disposable container using the deployed image. Database still contains 3,191 workload requirements and 8,993 stored hours; the same three scheduled lesson IDs and references remain. Authenticated browser checks show student count 18 and the actual laboratory scheduling form offers “Подгруппа 1” and “Подгруппа 2” (requirement 34, group-semester 8009). Runtime scheduling policy and hours calculator confirm that 10 laboratory hours are available independently to each subgroup; completing subgroup 1 does not consume subgroup 2's budget. No lessons were created by these checks. Processor health is healthy. Only the processor was recreated for this follow-up.
