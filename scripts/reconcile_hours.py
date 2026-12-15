"""Compare source-derived requirements with one isolated PostgreSQL semester.

Example: VERIFY_DB_URL=... python scripts/reconcile_hours.py --data-dir /data --semester-id 1 --start-year 2025 --number 1

Use an isolated import database: unrelated manual requirements appear as extra
and manually edited hours can differ intentionally. Returns non-zero on a mismatch.
"""
import argparse
import collections
import os
import sys
from pathlib import Path
import pandas as pd
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.config import settings
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--data-dir', type=Path, required=True)
parser.add_argument('--semester-id', type=int, required=True)
parser.add_argument('--start-year', type=int, required=True)
parser.add_argument('--number', type=int, choices=(1,2), required=True)
args=parser.parse_args()
p=args.data_dir
u=make_url(os.environ.get('VERIFY_DB_URL') or settings.DATABASE_URL)
if u.drivername in ('postgres', 'postgresql'):
 u=u.set(drivername='postgresql+psycopg2')
engine=create_engine(u)
with engine.connect() as c:
 maps=collections.defaultdict(dict)
 for typ,code,id in c.execute(text('select entity_type,external_code,entity_id from excel_processor_legacy_entities')):
  maps[typ][str(code)]=id
 groups={(sid,int(year)):gid for gid,sid,year in c.execute(text('select id,speciality_id,extract(year from year_of_admission) from student_groups where year_of_admission is not null'))}
 actual={}
 query='''select cs.group_semester_id,cs.subject_id,cs.kafedra_id,cs.course,r.activity_type_id,r.hours_assigned from curriculum_streams cs join student_group_semesters gs on gs.id=cs.group_semester_id join study_load_requirements r on r.stream_id=cs.id where gs.semester_id=:semester_id'''
 for gs,subject,kaf,course,activity,hours in c.execute(text(query), {'semester_id':args.semester_id}):
  key=(gs,subject,kaf,course,activity)
  if key in actual: raise RuntimeError('duplicate requirement key')
  actual[key]=hours
 gs_ids={(group,semester):gid for gid,group,semester in c.execute(text('select id,group_id,semester_id from student_group_semesters'))}
plan=pd.read_excel(p/'Группы/Spr_Sp_Spec.xlsx');legacy_groups=pd.read_excel(p/'Группы/Spr_Grup.xls')
bridge=collections.defaultdict(set);ambiguous=set()
for r in plan.itertuples():
 sp=str(int(r.SpCode)); year=int(r.UchGod); spec=str(int(r.SpecCode))
 if spec not in maps['specialities']:continue
 sid=maps['specialities'][spec];bridge[(sp,year)].add(sid)
 if int(r.CntGrup)>1:ambiguous.add((sid,year))
for (code,year),part in legacy_groups.groupby(['SpecCode','GodBeg']):
 sid=maps['specialities'].get(str(int(code)))
 if sid is not None and part.IdGrup.nunique()>1:ambiguous.add((sid,int(year)))
files=['____ВСЕ ЧАСы_25_26.xls','____ВСЕ ЧАСы_23_24.xls','____ВСЕ ЧАСы_21_22.xls','____ВСЕ ЧАСЫ.xls']
hours=pd.concat([pd.read_excel(p/f) for f in files],ignore_index=True)
hours=hours.drop_duplicates(['GodBeg','SpCode','Semestr','DisCode','KafCode','DisNum','VidObCode','CountWeek'],keep='first')
hours=hours.drop_duplicates(['GodBeg','SpCode','Semestr','DisCode','KafCode','DisNum'],keep='first')
expected=collections.defaultdict(int); missing=collections.Counter()
for row in hours.to_dict('records'):
 if any(pd.isna(row.get(k)) for k in ('GodBeg','SpCode','Semestr','DisCode')): continue
 year=int(row['GodBeg']); sem=int(row['Semestr'])
 if sem!=(args.start_year-year)*2+args.number: continue
 for sid in bridge.get((str(int(row['SpCode'])),year),[]):
  if (sid,year) in ambiguous: continue
  group=groups.get((sid,year));gs=gs_ids.get((group,args.semester_id)) if group is not None else None
  subject=maps['subjects'].get(str(int(row['DisCode'])))
  kaf=maps['kafedras'].get(str(int(row['KafCode']))) if pd.notna(row.get('KafCode')) else None
  if gs is None or subject is None: missing['reference']+=1;continue
  if kaf is None:kaf=0
  course=args.start_year-year+1
  for col,code in [('ChLect','1'),('ChPract','2'),('ChLab','3')]:
   val=row.get(col)
   if pd.notna(val) and int(val)>0:
    expected[(gs,subject,kaf,course,maps['activity_types'][code])]+=int(val)
missing_keys=set(expected)-set(actual);extra=set(actual)-set(expected)
wrong=[key for key,value in expected.items() if key in actual and actual[key]!=value]
print('expected requirements',len(expected),'actual',len(actual),'missing',len(missing_keys),'extra',len(extra),'wrong hours',len(wrong),'unresolved reference rows',dict(missing))
if missing_keys or extra or wrong: print('examples',list(missing_keys)[:3],list(extra)[:3],[(k,expected[k],actual[k]) for k in wrong[:3]])

if missing_keys or extra or wrong or missing:
 sys.exit(1)
