"""SQLite index for batches and named request images."""
from __future__ import annotations
import json, sqlite3, uuid, re, unicodedata
from pathlib import Path
from .config import DB_PATH

TARGET_LABELS = {
    'individual':'شخص','group':'مجموعة','category':'فئة','area':'منطقة',
    'general':'طلب عام','unknown':'غير محدد',
}
NAMED_TARGETS = {'individual','group','category','area'}
_FAILURE_PREFIX = 'تعذر استخراج الصفحة تلقائياً:'
_DETAIL_BITS = {'subject': 1, 'ministry': 2, 'notes': 4}

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS batches(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, source_path TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, excel_path TEXT DEFAULT '', package_path TEXT DEFAULT '',
 total_pages INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS requests(
 id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
 page_no INTEGER NOT NULL, person_name TEXT NOT NULL DEFAULT '', subject TEXT NOT NULL DEFAULT '',
 ministry TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', confidence REAL NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'review', image_path TEXT DEFAULT '', ocr_text TEXT NOT NULL DEFAULT '',
 suggested_name TEXT NOT NULL DEFAULT '', name_status TEXT NOT NULL DEFAULT 'legacy',
 name_evidence TEXT NOT NULL DEFAULT '', role_evidence TEXT NOT NULL DEFAULT '',
 name_role TEXT NOT NULL DEFAULT '', name_row INTEGER NOT NULL DEFAULT 0,
 name_clear INTEGER NOT NULL DEFAULT 0, prior_name TEXT NOT NULL DEFAULT '',
 target_type TEXT NOT NULL DEFAULT 'unknown', aliases TEXT NOT NULL DEFAULT '[]',
 secondary_evidence TEXT NOT NULL DEFAULT '', name_bbox TEXT NOT NULL DEFAULT '[]',
 details_edited INTEGER NOT NULL DEFAULT 0, edited_fields INTEGER NOT NULL DEFAULT 0, target_column TEXT NOT NULL DEFAULT '',
 column_role TEXT NOT NULL DEFAULT '', sender TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL DEFAULT '',
 outcome TEXT NOT NULL DEFAULT '', representatives TEXT NOT NULL DEFAULT '[]',
 representative_evidence TEXT NOT NULL DEFAULT '', excluded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS source_pages(
 batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE, page_no INTEGER NOT NULL,
 document_kind TEXT NOT NULL DEFAULT '', document_number TEXT NOT NULL DEFAULT '',
 document_date TEXT NOT NULL DEFAULT '', attachment_first TEXT NOT NULL DEFAULT '',
 attachment_last TEXT NOT NULL DEFAULT '', attachment_count INTEGER NOT NULL DEFAULT 0,
 subject TEXT NOT NULL DEFAULT '', sender TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL DEFAULT '',
 ministry TEXT NOT NULL DEFAULT '', outcome TEXT NOT NULL DEFAULT '',
 target_presence TEXT NOT NULL DEFAULT '',
 linked_page INTEGER NOT NULL DEFAULT 0, attachment_image TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(batch_id,page_no)
);
CREATE TABLE IF NOT EXISTS applicant_name_corrections(
 observed_norm TEXT PRIMARY KEY, observed_name TEXT NOT NULL, corrected_name TEXT NOT NULL,
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_requests_name ON requests(person_name);
CREATE TABLE IF NOT EXISTS provider_attempts(
 id INTEGER PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
 page_numbers TEXT NOT NULL, provider TEXT NOT NULL, outcome TEXT NOT NULL,
 elapsed_ms INTEGER NOT NULL, payload_bytes INTEGER NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS archive_image_fingerprints(
 batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
 path TEXT NOT NULL, sha256 TEXT NOT NULL,
 PRIMARY KEY(batch_id, path)
);
CREATE INDEX IF NOT EXISTS idx_requests_batch ON requests(batch_id);
"""

def _init_page_states(db):
    db.execute("""CREATE TABLE page_extractions(
        batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE, page_no INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('success','failed')), last_error TEXT NOT NULL DEFAULT '',
        has_content INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
        elapsed_seconds REAL NOT NULL DEFAULT 0, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(batch_id,page_no))""")
    # Historical failures have an empty source document even when someone edited the note.
    db.execute("""WITH pages AS (
        SELECT batch_id,page_no FROM requests UNION SELECT batch_id,page_no FROM source_pages
    ), legacy AS (
        SELECT p.batch_id,p.page_no,
            max(CASE WHEN instr(r.notes,?)=1 THEN r.notes ELSE '' END) AS error_note,
            max(CASE WHEN r.details_edited=1 AND s.document_kind='' AND r.name_status='review'
                      AND r.person_name='' AND r.name_evidence='' AND r.role_evidence=''
                      AND r.target_type='unknown' AND r.suggested_name='' AND r.name_row=0
                     THEN 1 ELSE 0 END) AS edited_placeholder,
            count(r.id) AS row_count
        FROM pages p LEFT JOIN requests r USING(batch_id,page_no)
                     LEFT JOIN source_pages s USING(batch_id,page_no)
        GROUP BY p.batch_id,p.page_no
    )
    INSERT INTO page_extractions(batch_id,page_no,state,last_error,has_content)
    SELECT batch_id,page_no,
        CASE WHEN error_note<>'' OR (edited_placeholder AND row_count=1) THEN 'failed' ELSE 'success' END,
        CASE WHEN error_note<>'' THEN trim(substr(error_note,length(?)+1,instr(error_note||char(10),char(10))-length(?)-1))
             WHEN edited_placeholder AND row_count=1 THEN 'لم تكتمل قراءة الصفحة في الإصدار السابق.' ELSE '' END,
        CASE WHEN error_note<>'' OR (edited_placeholder AND row_count=1) THEN 0 ELSE 1 END FROM legacy
    """,(_FAILURE_PREFIX,_FAILURE_PREFIX,_FAILURE_PREFIX))
    db.execute("""UPDATE requests AS r SET edited_fields=
        CASE WHEN EXISTS(SELECT 1 FROM page_extractions p WHERE p.batch_id=r.batch_id
                         AND p.page_no=r.page_no AND p.state='failed' AND NOT p.has_content)
             THEN (CASE WHEN subject<>'' THEN 1 ELSE 0 END) |
                  (CASE WHEN ministry<>'' THEN 2 ELSE 0 END) |
                  (CASE WHEN instr(notes,?)<>1 OR instr(notes,char(10))>0 AND
                    substr(notes,instr(notes,char(10))+1)<>'تحتاج قراءة الطرف أو صلته بموضوع الطلب إلى مراجعة صورة الصفحة.'
                    THEN 4 ELSE 0 END)
             ELSE 7 END WHERE details_edited=1""",(_FAILURE_PREFIX,))

class _Connection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type,exc_value,traceback)
        finally:
            self.close()

def connect(path: Path | str = DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db=sqlite3.connect(path, timeout=30, factory=_Connection)
    db.row_factory=sqlite3.Row
    db.executescript(SCHEMA)
    columns={row['name'] for row in db.execute('PRAGMA table_info(batches)')}
    request_columns={row['name'] for row in db.execute('PRAGMA table_info(requests)')}
    additions={'suggested_name':"TEXT NOT NULL DEFAULT ''",'name_status':"TEXT NOT NULL DEFAULT 'legacy'",
               'name_evidence':"TEXT NOT NULL DEFAULT ''",'role_evidence':"TEXT NOT NULL DEFAULT ''",
               'name_role':"TEXT NOT NULL DEFAULT ''",'name_row':"INTEGER NOT NULL DEFAULT 0",
               'name_clear':"INTEGER NOT NULL DEFAULT 0",'prior_name':"TEXT NOT NULL DEFAULT ''",
               'target_type':"TEXT NOT NULL DEFAULT 'unknown'",'aliases':"TEXT NOT NULL DEFAULT '[]'",
               'secondary_evidence':"TEXT NOT NULL DEFAULT ''",'name_bbox':"TEXT NOT NULL DEFAULT '[]'",
               'details_edited':"INTEGER NOT NULL DEFAULT 0",'edited_fields':"INTEGER NOT NULL DEFAULT 0",
               'target_column':"TEXT NOT NULL DEFAULT ''",'column_role':"TEXT NOT NULL DEFAULT ''",
               'sender':"TEXT NOT NULL DEFAULT ''",'recipient':"TEXT NOT NULL DEFAULT ''",
               'outcome':"TEXT NOT NULL DEFAULT ''",'representatives':"TEXT NOT NULL DEFAULT '[]'",
               'representative_evidence':"TEXT NOT NULL DEFAULT ''",
               'excluded':"INTEGER NOT NULL DEFAULT 0"}
    state_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='page_extractions'").fetchone()
    source_columns={r['name'] for r in db.execute('PRAGMA table_info(source_pages)')}
    if (additions.keys()-request_columns or {'package_path','total_pages'}-columns or not state_exists
            or 'target_presence' not in source_columns):
        try:
            db.execute('BEGIN IMMEDIATE')
            columns={r['name'] for r in db.execute('PRAGMA table_info(batches)')}
            if 'package_path' not in columns:
                db.execute("ALTER TABLE batches ADD COLUMN package_path TEXT DEFAULT ''")
            if 'total_pages' not in columns:
                db.execute("ALTER TABLE batches ADD COLUMN total_pages INTEGER NOT NULL DEFAULT 0")
            if 'target_presence' not in {r['name'] for r in db.execute('PRAGMA table_info(source_pages)')}:
                db.execute("ALTER TABLE source_pages ADD COLUMN target_presence TEXT NOT NULL DEFAULT ''")
            request_columns={row['name'] for row in db.execute('PRAGMA table_info(requests)')}
            for key,definition in additions.items():
                if key not in request_columns:
                    db.execute(f'ALTER TABLE requests ADD COLUMN {key} {definition}')
            if 'name_status' not in request_columns:
                db.execute("""UPDATE requests SET name_status='manual'
                              WHERE person_name<>'' AND
                              (instr(notes,'صحح المستخدم الاسم يدوياً.')>0 OR instr(notes,'اعتمد المستخدم اقتراح الاسم.')>0)""")
            if 'target_type' not in request_columns:
                db.execute("""UPDATE requests SET target_type='individual'
                              WHERE name_status IN ('verified','manual') AND trim(person_name)<>''""")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='page_extractions' AND type='table'").fetchone():
                _init_page_states(db)
            db.commit()
        except Exception:
            db.close()
            raise
    return db

def detail_edit_mask(row, subject, ministry, notes):
    return sum(_DETAIL_BITS[field] for field,value in zip(('subject','ministry','notes'),(subject,ministry,notes))
               if row[field]!=value)

def edited_detail(row, field):
    return bool(row['edited_fields'] & _DETAIL_BITS[field])

def set_batch_total(batch_id, total, db_path=DB_PATH):
    if not isinstance(total,int) or total<1:
        return
    with connect(db_path) as db:
        db.execute('UPDATE batches SET total_pages=? WHERE id=?',(total,batch_id))

def can_export_name(row) -> bool:
    return (not row['excluded'] and bool(str(row['person_name'] or '').strip())
            and row['name_status'] in ('verified','identified','manual'))

def is_general_request(row) -> bool:
    return (not row['excluded'] and row['target_type']=='general' and row['name_status'] in ('general','manual')
            and not str(row['person_name'] or '').strip())

def encode_aliases(values) -> str:
    if not isinstance(values,(list,tuple)):
        return '[]'
    unique=dict.fromkeys(value.strip() for value in values if isinstance(value,str) and value.strip())
    return json.dumps(list(unique),ensure_ascii=False)

def _decode_names(row, key) -> list[str]:
    try:
        items=json.loads(row[key])
    except (KeyError,IndexError,ValueError,TypeError):
        return []
    return [item for item in items if isinstance(item,str) and item] if isinstance(items,list) else []

def search_aliases(row) -> list[str]:
    return _decode_names(row,'aliases')

def representative_names(row) -> list[str]:
    return _decode_names(row,'representatives')

request_representatives=representative_names

def encode_name_bbox(box) -> str:
    if (not isinstance(box,(tuple,list)) or len(box)!=4
            or not all(type(v) is int and 0<=v<=1000 for v in box)
            or box[0]>=box[2] or box[1]>=box[3]):
        return '[]'
    return json.dumps(list(box))

def create_batch(source: str, name: str | None = None, db_path=DB_PATH) -> str:
    ident=uuid.uuid4().hex
    with connect(db_path) as db:
        db.execute("INSERT INTO batches(id,name,source_path) VALUES(?,?,?)",(ident,name or Path(source).stem,source))
    return ident

_INSERT_REQUEST = """INSERT INTO requests
    (id,batch_id,page_no,person_name,subject,ministry,notes,confidence,ocr_text,
     suggested_name,name_status,name_evidence,role_evidence,name_role,name_row,name_clear,
     target_type,aliases,secondary_evidence,name_bbox,target_column,column_role,sender,recipient,
     outcome,representatives,representative_evidence)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""

def verified_reading(data):
    return (bool(str(data.get('name') or '').strip()) and data.get('name_status')=='identified'
            and data.get('target_type') in NAMED_TARGETS and data.get('name_clear') is True
            and bool(data.get('name_evidence')) and bool(data.get('role_evidence'))
            and data.get('name_role') in ('applicant','beneficiary','table'))

def general_reading(data):
    return data.get('name_status')=='general' and data.get('target_type')=='general' and not data.get('name')

def _request_values(batch_id, page_no, data):
    name=str(data.get('name') or '').strip()
    verified=verified_reading(data)
    return (uuid.uuid4().hex,batch_id,page_no,name if verified else '',
            str(data.get('subject') or '').strip(),str(data.get('ministry') or '').strip(),
            str(data.get('notes') or '').strip(),float(data.get('confidence') or 0) if verified else 0,
            str(data.get('ocr_text') or ''),str(data.get('suggested_name') or ''),
            'identified' if verified else 'general' if general_reading(data) else 'review',str(data.get('name_evidence') or ''),
            str(data.get('role_evidence') or ''),str(data.get('name_role') or ''),
            int(data.get('name_row') or 0),int(verified),
            data['target_type'] if data.get('target_type') in TARGET_LABELS else 'unknown',
            encode_aliases(data.get('aliases')) if verified else '[]',
            str(data.get('secondary_evidence') or '') if verified else '',encode_name_bbox(data.get('name_bbox')),
            _text(data,'target_column'),_text(data,'column_role'),_text(data,'sender'),_text(data,'recipient'),
            _text(data,'outcome'),encode_aliases(data.get('representatives')),_text(data,'representative_evidence'))

def _text(data, key):
    value=data.get(key)
    return value.strip() if isinstance(value,str) else ''

def add_request(batch_id: str, page_no: int, data: dict, db_path=DB_PATH) -> str:
    values=_request_values(batch_id,page_no,data)
    with connect(db_path) as db:
        db.execute(_INSERT_REQUEST,values)
        error=_legacy_error([data])
        _record_page_attempt(db,batch_id,page_no,not error,error,not error,0)
    return values[0]

def _legacy_error(applicants):
    for row in applicants:
        note=str(row.get('notes') or '')
        if note.startswith(_FAILURE_PREFIX):
            return note.splitlines()[0].removeprefix(_FAILURE_PREFIX).strip() or _FAILURE_PREFIX
    return ''

def _record_page_attempt(db,batch_id,page_no,success,error,has_content,elapsed_seconds):
    db.execute("""INSERT INTO page_extractions(batch_id,page_no,state,last_error,has_content,attempts,elapsed_seconds)
                  VALUES(?,?,?,?,?,1,?)
                  ON CONFLICT(batch_id,page_no) DO UPDATE SET
                  state=CASE WHEN page_extractions.state='success' THEN 'success' ELSE excluded.state END,
                  last_error=excluded.last_error,has_content=max(page_extractions.has_content,excluded.has_content),
                  attempts=page_extractions.attempts+1,elapsed_seconds=excluded.elapsed_seconds,
                  updated_at=CURRENT_TIMESTAMP""",
               (batch_id,page_no,'success' if success else 'failed',str(error or ''),int(has_content),
                max(0,float(elapsed_seconds or 0))))

def _protected(row):
    return bool(row['name_status']=='manual' or row['status']=='indexed' or row['image_path'] or row['excluded'])

def _restore_details(db, row_id, mask):
    db.execute('UPDATE requests SET details_edited=1,edited_fields=? WHERE id=?',(mask,row_id))

def _recover_edited_page(db,batch_id,page_no,existing,applicants,*,was_placeholder):
    """Preserve explicit edits and match recovered table records by identity or printed row."""
    if was_placeholder and len(existing)==1 and len(applicants)>1 and not _protected(existing[0]):
        # A failed page has one empty row representing the entire page. Its edited
        # context applies to all recovered applicants, independent of table order.
        old=existing[0]
        overrides={field:old[field] for field in _DETAIL_BITS if edited_detail(old,field)}
        db.execute('DELETE FROM requests WHERE id=?',(old['id'],))
        for i,item in enumerate(applicants):
            values=_request_values(batch_id,page_no,{**item,**overrides})
            row_id=values[0] if i else old['id']
            db.execute(_INSERT_REQUEST,(row_id,*values[1:]))
            _restore_details(db,row_id,old['edited_fields'])
        return
    remaining=dict(enumerate(applicants))
    preserved=[row for row in existing if _protected(row) or row['details_edited']]
    db.executemany('DELETE FROM requests WHERE id=?',[(r['id'],) for r in existing if r not in preserved])
    for old in preserved:
        matches=[]
        for old_key,new_key in (('name_row','name_row'),('person_name','name')):
            value=old[old_key]
            if not value or sum(row[old_key]==value for row in existing)!=1:
                continue
            matches=[i for i,row in remaining.items() if row.get(new_key)==value]
            if len(matches)==1:
                break
        if len(existing)==len(applicants)==1 and (not old['name_row'] or
                not applicants[0].get('name_row') or old['name_row']==applicants[0]['name_row']):
            matches=[0]
        if len(matches)!=1:
            # A previous user edit with no reliable identity remains a review row.
            continue
        item=dict(remaining.pop(matches[0]))
        if _protected(old):
            continue
        for field in _DETAIL_BITS:
            if edited_detail(old,field):
                item[field]=old[field]
        db.execute('DELETE FROM requests WHERE id=?',(old['id'],))
        values=_request_values(batch_id,page_no,item)
        db.execute(_INSERT_REQUEST,(old['id'],*values[1:]))
        _restore_details(db,old['id'],old['edited_fields'])
    db.executemany(_INSERT_REQUEST,(_request_values(batch_id,page_no,row) for row in remaining.values()))

def replace_page_requests(batch_id: str, page_no: int, applicants: list[dict], db_path=DB_PATH, *,
                          document=None, error=None, update_existing=None, elapsed_seconds=0) -> bool:
    """Commit page data and technical state together. Return whether the page can be skipped on resume."""
    if error is None:
        error=_legacy_error(applicants)
    # A partial table has genuine row evidence, even though the page needs another attempt.
    has_content=(not error or any(row.get(k) for row in applicants for k in
                                  ('name','suggested_name','name_evidence','subject','role_evidence'))
                 or bool(document and (document.get('subject') or document.get('attachment_count')
                                       or document.get('target_presence')=='present')))
    with connect(db_path) as db:
        db.execute('BEGIN IMMEDIATE')
        previous=db.execute('SELECT state,has_content FROM page_extractions WHERE batch_id=? AND page_no=?',
                            (batch_id,page_no)).fetchone()
        rows=db.execute('SELECT * FROM requests WHERE batch_id=? AND page_no=? ORDER BY rowid',
                        (batch_id,page_no)).fetchall()
        succeeded=bool(previous and previous['state']=='success')
        if rows and all(row['excluded'] for row in rows):
            return True
        if succeeded:
            if update_existing is not None and not error:
                update_existing(db,batch_id,page_no,applicants)
                if document is not None:
                    write_source_page(db,batch_id,page_no,document)
        elif not (error and previous and previous['has_content']):
            if not rows or not any(_protected(row) or row['details_edited'] for row in rows):
                write_page_requests(db,batch_id,page_no,applicants)
            elif has_content:
                _recover_edited_page(db,batch_id,page_no,rows,applicants,
                                     was_placeholder=bool(previous and not previous['has_content']))
            if document is not None:
                write_source_page(db,batch_id,page_no,document)
        _record_page_attempt(db,batch_id,page_no,not error,error,has_content,elapsed_seconds)
        manually_finished=(rows and not has_content and not (previous and previous['has_content'])
                           and all(row['name_status']=='manual' or row['excluded'] for row in rows))
        return bool(succeeded or not error or manually_finished)

def write_page_requests(db, batch_id, page_no, applicants):
    if db.execute('SELECT 1 FROM requests WHERE batch_id=? AND page_no=? AND excluded=1 LIMIT 1',
                  (batch_id,page_no)).fetchone():
        return
    db.execute('DELETE FROM requests WHERE batch_id=? AND page_no=?',(batch_id,page_no))
    db.executemany(_INSERT_REQUEST,(_request_values(batch_id,page_no,data) for data in applicants))

def write_source_page(db, batch_id: str, page_no: int, document: dict) -> None:
    """Upsert the page reading in the caller's transaction while preserving archived links."""
    fields=('document_kind','document_number','document_date','attachment_first','attachment_last',
            'attachment_count','subject','sender','recipient','ministry','outcome','target_presence')
    count=document.get('attachment_count')
    if type(count) is not int or count<0:
        count=0
    values=tuple(count if field=='attachment_count' else _text(document,field) for field in fields)
    placeholders=','.join('?' for _ in values)
    updates=','.join(f'{field}=excluded.{field}' for field in fields)
    db.execute(f"""INSERT INTO source_pages (batch_id,page_no,{','.join(fields)})
                   VALUES(?,?,{placeholders})
                   ON CONFLICT(batch_id,page_no) DO UPDATE SET {updates}""",(batch_id,page_no,*values))

def list_source_pages(batch_id: str, db_path=DB_PATH):
    with connect(db_path) as db:
        return db.execute('SELECT * FROM source_pages WHERE batch_id=? ORDER BY page_no',(batch_id,)).fetchall()

def set_request_exclusion(batch_id: str, request_id: str, excluded: bool, db_path=DB_PATH,
                          *, whole_document: bool = False) -> int:
    """Exclude or restore a row or its page and confirmed attachment group."""
    value=int(bool(excluded))
    with connect(db_path) as db:
        db.execute('BEGIN IMMEDIATE')
        if not whole_document:
            return db.execute('UPDATE requests SET excluded=? WHERE batch_id=? AND id=? AND excluded<>?',
                              (value,batch_id,request_id,value)).rowcount

        selected=db.execute('SELECT page_no FROM requests WHERE batch_id=? AND id=?',
                            (batch_id,request_id)).fetchone()
        if not selected:
            return 0
        page=selected['page_no']
        pages={page}
        table_page=db.execute("""SELECT t.page_no FROM source_pages t
                                 WHERE t.batch_id=? AND t.document_kind='attachment_table'
                                   AND (t.page_no=? OR EXISTS (
                                       SELECT 1 FROM source_pages c
                                       WHERE c.batch_id=t.batch_id AND c.page_no=?
                                         AND c.document_kind='attachment_cover' AND c.linked_page=t.page_no
                                   ))""",(batch_id,page,page)).fetchone()
        if table_page:
            table=table_page['page_no']
            pages.add(table)
            pages.update(row['page_no'] for row in db.execute(
                """SELECT page_no FROM source_pages
                   WHERE batch_id=? AND document_kind='attachment_cover' AND linked_page=?""",
                (batch_id,table)))
        placeholders=','.join('?' for _ in pages)
        return db.execute(f'UPDATE requests SET excluded=? WHERE batch_id=? AND excluded<>? '
                          f'AND page_no IN ({placeholders})',(value,batch_id,value,*pages)).rowcount

def normalize_name(value: str) -> str:
    value=unicodedata.normalize('NFKC',str(value or '')).casefold()
    value=re.sub(r'[\u064b-\u065f\u0670\u0640\s\W_]+','',value)
    return value.translate(str.maketrans({'أ':'ا','إ':'ا','آ':'ا','ٱ':'ا','ى':'ي'}))

def suggest_name_corrections(applicants: list[dict], db_path=DB_PATH) -> list[dict]:
    """Attach a prior human correction as a visible suggestion; never overwrite the model's reading."""
    individuals=[a for a in applicants if a.get('target_type')=='individual' and verified_reading(a)]
    names={normalize_name(a.get('name','')) for a in individuals}
    if not names: return applicants
    with connect(db_path) as db:
        placeholders=','.join('?' for _ in names)
        rows=db.execute(f'SELECT observed_norm,corrected_name FROM applicant_name_corrections WHERE observed_norm IN ({placeholders})',tuple(names)).fetchall()
    suggestions={r['observed_norm']:r['corrected_name'] for r in rows}
    for applicant in individuals:
        applicant['suggested_name']=str(applicant.get('suggested_name') or '') or suggestions.get(normalize_name(applicant.get('name','')),'')
    return applicants

def remember_name_correction(observed: str, corrected: str, db_path=DB_PATH) -> None:
    observed=str(observed or '').strip(); corrected=str(corrected or '').strip()
    key=normalize_name(observed)
    if not key or not corrected or key==normalize_name(corrected): return
    with connect(db_path) as db:
        db.execute('''INSERT INTO applicant_name_corrections(observed_norm,observed_name,corrected_name,updated_at)
                      VALUES(?,?,?,CURRENT_TIMESTAMP)
                      ON CONFLICT(observed_norm) DO UPDATE SET observed_name=excluded.observed_name,
                      corrected_name=excluded.corrected_name,updated_at=CURRENT_TIMESTAMP''',(key,observed,corrected))

def processed_pages(batch_id: str, db_path=DB_PATH) -> tuple[set[int],set[int]]:
    """Return pages to skip on resume and persisted technical failures requiring retry."""
    with connect(db_path) as db:
        rows=db.execute("""SELECT p.page_no,p.state,count(r.id)>0 AND
                   min(CASE WHEN r.excluded OR (NOT p.has_content AND r.name_status='manual')
                            THEN 1 ELSE 0 END) AS handled
                   FROM page_extractions p LEFT JOIN requests r USING(batch_id,page_no)
                   WHERE p.batch_id=? GROUP BY p.batch_id,p.page_no""",(batch_id,)).fetchall()
    return ({r['page_no'] for r in rows if r['state']=='success' or r['handled']},
            {r['page_no'] for r in rows if r['state']=='failed' and not r['handled']})

def set_package_path(batch_id: str, package_path: str, db_path=DB_PATH) -> None:
    with connect(db_path) as db:
        db.execute('UPDATE batches SET package_path=? WHERE id=?',(package_path,batch_id))

def list_batch(batch_id: str, db_path=DB_PATH):
    with connect(db_path) as db:
        return db.execute("SELECT * FROM requests WHERE batch_id=? ORDER BY page_no,rowid",(batch_id,)).fetchall()

def get_batch(batch_id: str, db_path=DB_PATH):
    with connect(db_path) as db:
        return db.execute("SELECT * FROM batches WHERE id=?",(batch_id,)).fetchone()

def delete_batch(batch_id: str, db_path=DB_PATH) -> bool:
    """Remove a batch and its indexed rows; external source/export files are not touched."""
    with connect(db_path) as db:
        cursor=db.execute('DELETE FROM batches WHERE id=?',(batch_id,))
        return cursor.rowcount > 0

def search(query: str, db_path=DB_PATH):
    def normalize(value):
        value=unicodedata.normalize('NFKC',str(value or '')).casefold()
        value=re.sub(r'[\u064b-\u065f\u0670\u0640]','',value)
        value=value.translate(str.maketrans({'أ':'ا','إ':'ا','آ':'ا','ٱ':'ا','ى':'ي'}))
        return ''.join(value.split())
    q=normalize(query)
    with connect(db_path) as db:
        rows=db.execute("""SELECT r.*,b.name AS batch_name FROM requests r JOIN batches b ON b.id=r.batch_id
                           WHERE r.status='indexed' AND r.excluded=0 AND
                             ((r.person_name<>'' AND r.name_status IN ('legacy','verified','identified','manual'))
                               OR (r.target_type='general' AND r.name_status IN ('general','manual')))
                           ORDER BY b.created_at DESC,r.page_no""").fetchall()
    if not q: return rows
    return [r for r in rows if (is_general_request(r) and q in normalize(r['subject']))
            or any(q in normalize(label) for label in (r['person_name'],*search_aliases(r)))]
