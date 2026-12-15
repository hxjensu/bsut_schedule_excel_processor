# Live Excel upload verification — 2026-10-28

## Scope and runtime

All 26 available XLS/XLSX files in `Данные_для_расписания — копия`, covering 20 structures, were submitted sequentially through the authenticated Rails upload endpoint at localhost:80. The browser session used the existing selected context: **2026/2027, semester 1 (semester ID 1)**. The distribution workbook does not independently establish that this is its intended academic semester; the selected application context is the basis of this verification.

The run created 28 successful uploads (two historical files were repeated after retrying the original hours workbook). Four other uploads arrived during the same window. All 32 records, IDs 36–67, finished processing; two reference snapshots subsequently became `invalid` with the normal superseded status after their duplicate copies were imported. None remains pending or failed. All 26 source paths, including the three duplicate copies, were covered.

## Reproduced defect and deployment

`____ВСЕ ЧАСЫ.xls` was initially rejected with HTTP 422. It is a raw BIFF4 stream detected by Marcel as `application/vnd.ms-excel.sheet.4`, rather than an OLE spreadsheet. The API Excel validator now recognizes this subtype and checks every record boundary plus an exact terminating EOF. The real 8,415,753-byte workbook is accepted; a truncated workbook and fake XLS are rejected. After deployment the authenticated browser upload returned HTTP 201, and file 60 completed processing.

At the time of this verification, the API image was `xjensu/table-api:2026-10-28-excel-legacy-mime`. The previous Cyrillic/binary multipart fix remains deployed in `schedule_web` using `xjensu/table-bsut-by:2026-10-28-excel-encoding`. No other service implementation was changed for this run. API_IMAGE and WEB_IMAGE selections are persisted locally. The processor CPU limit was temporarily raised for verification, then restored to 0.25 CPU. All existing service health checks are healthy.

## Saved values and repeat uploads

The final database contains **3,191 requirements, 8,993 assigned hours and 1,422 teacher assignments**. Independent source-derived reconciliation for semester ID 1 found:

- Expected representable requirements: 3,191; saved requirements: 3,191.
- Missing requirements: 0; extra requirements: 0; incorrect hours: 0.
- Unresolved source reference rows for this semester: 10.

The reconciliation command exits nonzero because of those 10 unresolved references. It is not evidence of a complete normalized migration.

Before and after importing the duplicate group, teacher-department and distribution copies, exact ID/value fingerprints were unchanged:

- Requirements: `40f19e7c66a5dabd03b175cb5fc5d6f1` (3,191 rows, 8,993 hours).
- Teacher assignments: `a937417deeed0fdb98daa48f80e92f2f` (1,422 rows).

The source audit checks all source dictionary codes against persisted legacy mappings and actual destination IDs, all legacy group IDs against specialty/year, all subject full names, all unambiguous teacher name fields and all teacher-department pairs. All 32 uploaded byte archives match their stored SHA-256 and an available source workbook. Results follow below.

## Display verification

Authenticated browser checks loaded faculty, department, specialty, subject, student-group, room, teacher search and workload pages successfully. A populated faculty workload rendered 30 rows on the first page out of 666, including subjects, activity names, hours and teacher assignments. Import-history pagination rendered 52 total records. For all 32 records from this verification window, filenames, structures, selected semester and status labels matched PostgreSQL exactly (zero mismatches). The final distribution displays `Обработан — требуется проверка` and provides diagnostic reasons.

Subject catalog pages still use the existing shortened name field; full subject names are retained in `legacy_full_name`. UI checks cover these displayed views and import-history fields; they do not establish that every archived source column is displayed in a normalized application view.

## Remaining source/mapping limitations

- Departments 91 and 92 lack faculty codes; specialty 317 has an absent faculty reference.
- 22 additional specialties referenced by plans remain marked incomplete.
- 948 equipment rows reference 186 rooms absent from the room catalog.
- Two source room values contain both 220 V and 380 V, which cannot fit one integer voltage field.
- 201 cohorts require authoritative group identity mapping; every one of the 1,205 legacy IDs is retained.
- Across all four hours books, 30 subject codes are absent from `Spr_Dis.xls` (listed in the audit output). Ten affected source rows are relevant to the selected semester.
- There are 5,237 pending distribution review cases, which can overlap source rows. Reasons include unsupported activity components, missing requirements/references and ambiguous cohorts. These are retained source cases, not confirmed assignments.
- The specifically named `РАСПРЕДНАГРУЗКА 21_22` workbook is absent. The available `____ВСЕ ЧАСы_21_22.xls` is an hours workbook, not a replacement distribution.

Full normalized migration remains dependent on authoritative missing references, group mappings, intended workload semester and decisions about unsupported components. No records were guessed or deleted to make totals agree.

## Final source audit output

```text
Отделы/Spr_Facult.xls source_codes= 19 mapped= 19 missing= []
Отделы/Spr_Kaf.xls source_codes= 65 mapped= 63 missing= ['91', '92']
преподаватель/Vid_Post.xls source_codes= 21 mapped= 21 missing= []
преподаватель/Vid_UchStep.xls source_codes= 34 mapped= 34 missing= []
преподаватель/Vid_UchZvan.xls source_codes= 5 mapped= 5 missing= []
Spr_Dis.xls source_codes= 5529 mapped= 5529 missing= []
Группы/Spr_Spec.xls source_codes= 323 mapped= 322 missing= ['317']
Аудитории/Vid_TipZan.xls source_codes= 21 mapped= 21 missing= []
Аудитории/Vid_AudType.xls source_codes= 14 mapped= 14 missing= []
Аудитории/Vid_Housing.xls source_codes= 8 mapped= 8 missing= []
Аудитории/Spr_Housing.xls source_codes= 16 mapped= 16 missing= []
Аудитории/Vid_Oborud.xls source_codes= 33 mapped= 33 missing= []
Аудитории/Spr_Aud.xls source_codes= 30 mapped= 30 missing= []
teachers source 1560 missing []
legacy_groups 1205
review equipment [('room_missing', 948)]
review assignments [('load_requirement_missing', 1462), ('speciality_missing', 375), ('group_missing', 339), ('activity_requirement_missing', 7), ('ambiguous_group', 280), ('group_semester_missing', 8), ('unsupported_activity', 2766)]
requirements [(3191, 8993)]
assignments 1422
archive missing 0
legacy group identity mismatches 0
subject full name mismatches 0
teacher department source pairs 542 missing pairs 0
WARNING *** OLE2 inconsistency: SSCS size is 0 but SSAT size is non-zero
WARNING *** OLE2 inconsistency: SSCS size is 0 but SSAT size is non-zero
hours subject codes absent from catalog ['5618', '5619', '5620', '5621', '5622', '5624', '5625', '5626', '5627', '5628', '5629', '5630', '5631', '5632', '5637', '5638', '5640', '5641', '5642', '5651', '5652', '5653', '5654', '5655', '5657', '5658', '5660', '5661', '5662', '5663']
verified byte archives 32 hash errors 0
unambiguous teacher name fields checked 3108 mismatches 0
```
